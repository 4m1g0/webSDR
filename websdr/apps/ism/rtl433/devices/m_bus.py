"""Wireless M-Bus (EN 13757-4), modes C, T, S, R, F, and the RADIAN/RADIAN0 meter.

Ported from rtl_433 src/devices/m_bus.c (GPL-2.0-or-later), Copyright (C) 2018 Tommy Vestermark and the rtl_433 contributors.

Implements the Physical layer (RF receiver) and Data Link layer of the Wireless M-Bus protocol and decodes the
application layer data records (DIF/VIF) of unencrypted telegrams.

C pointers into the ``m_bus_data_t.data`` arrays (``b = out->data + n``) are expressed as ``(buffer, offset)``.
All data buffers are padded with zero bytes, like the zero initialised 512 byte arrays of C, so that look-ahead reads
past the end of a telegram behave the same.
"""
import math
import struct

from ..bit_util import crc16, crc16lsb, extract_bytes_uart_8n2, f32, s16, s32, s8
from ..bitbuffer import BitBuffer, bitrow_get_byte
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_MANCHESTER_ZEROBIT, FSK_PULSE_PCM)
from ..output import data_dbl, data_hex, data_int, data_make, data_str
from ..registry import device

BLOCK1A_SIZE = 12  # Size of Block 1, format A
BLOCK1B_SIZE = 10  # Size of Block 1, format B
BLOCK2B_SIZE = 118  # Maximum size of Block 2, format B
BLOCK1_2B_SIZE = 128

_DATA_PAD = 1024  # size of the zero padded data buffers (C: 512 bytes)
_U32 = 0xFFFFFFFF
_U64 = 0xFFFFFFFFFFFFFFFF


def _s64(x):
    x &= _U64
    return x - (1 << 64) if x & (1 << 63) else x


def bcd2int(bcd):
    """Convert two BCD encoded nibbles to an integer."""
    return 10 * (bcd >> 4) + (bcd & 0xf)


_3OF6 = {22: 0x00, 13: 0x01, 14: 0x02, 11: 0x03, 28: 0x04, 25: 0x05, 26: 0x06, 19: 0x07, 44: 0x08, 37: 0x09,
         38: 0x0A, 35: 0x0B, 52: 0x0C, 49: 0x0D, 50: 0x0E, 41: 0x0F}


def m_bus_decode_3of6(byte):
    """Mapping from 6 bits to 4 bits. "3of6" coding used for Mode T. 0xF0 on error."""
    return _3OF6.get(byte, 0xF0)


def m_bus_decode_3of6_buffer(bits, bit_offset, output, num_bytes):
    """Decode input 6 bit nibbles to output 4 bit nibbles (packed in bytes). Bad data must be handled with the second
    layer CRC. Returns the number of contiguous successfully decoded bytes."""
    successful_contiguous_bytes = -1
    for n in range(num_bytes):
        nibble_h = m_bus_decode_3of6(bitrow_get_byte(bits, n * 12 + bit_offset) >> 2)
        nibble_l = m_bus_decode_3of6(bitrow_get_byte(bits, n * 12 + bit_offset + 6) >> 2)
        if nibble_h > 0xf or nibble_l > 0xf:
            nibble_l &= 0x0F  # assume logical 0 nibble if 3of6 decoding error, let CRC fail decoding if necessary
            if successful_contiguous_bytes < 0:
                successful_contiguous_bytes = n  # return count found until the first error
        output[n] = ((nibble_h << 4) | nibble_l) & 0xFF
    if successful_contiguous_bytes < 0:
        successful_contiguous_bytes = num_bytes  # if all data decoded successfully
    return successful_contiguous_bytes


def m_bus_crc_valid(decoder, buf, base, crc_offset):
    """Validate the CRC of ``buf[base:base+crc_offset]`` against the two bytes that follow."""
    CRC_POLY = 0x3D65
    crc_calc = ~crc16(buf[base:base + crc_offset], crc_offset, CRC_POLY, 0) & 0xFFFF
    crc_read = (buf[base + crc_offset] << 8) | buf[base + crc_offset + 1]
    if crc_calc != crc_read:
        decoder.logf(1, "m_bus_crc_valid", "M-Bus: CRC error: Calculated 0x%X, Read: 0x%X", crc_calc, crc_read)
        return 0
    return 1


def m_bus_manuf_decode(m_field):
    """Decode two bytes into three letters of five bits."""
    m_field &= 0xFFFF
    return "".join(chr(((m_field >> sh) & 0x1F) + 0x40) for sh in (10, 5, 0))


_DEVICE_TYPES = {
    0x00: "Other", 0x01: "Oil", 0x02: "Electricity", 0x03: "Gas", 0x04: "Heat", 0x05: "Steam", 0x06: "Warm Water",
    0x07: "Water", 0x08: "Heat Cost Allocator", 0x09: "Compressed Air", 0x0A: "Cooling load meter",
    0x0B: "Cooling load meter", 0x0C: "Heat", 0x0D: "Heat/Cooling load meter", 0x0E: "Bus/System component",
    0x0F: "Unknown", 0x15: "Hot Water", 0x16: "Cold Water", 0x17: "Hot/Cold Water meter", 0x18: "Pressure",
    0x19: "A/D Converter", 0x1A: "Smoke detector", 0x1B: "Room sensor", 0x1C: "Gas detector",
    0x20: "Breaker (electricity)", 0x21: "Valve (gas or water)", 0x28: "Waste water meter", 0x29: "Garbage",
    0x2A: "Carbon dioxide", 0x25: "Customer unit (display device)", 0x31: "Communication controller",
    0x32: "Unidirectional repeater", 0x33: "Bidirectional repeater", 0x36: "Radio converter (system side)",
    0x37: "Radio converter (meter side)",
}


def m_bus_device_type_str(dev_type):
    """Decode device type string."""
    return _DEVICE_TYPES.get(dev_type, "")


class MBusBlock2:
    """``m_bus_block2_t``: data structure for the application layer."""

    def __init__(self):
        self.CI = 0  # Control info
        self.AC = 0  # Access number
        self.ST = 0
        self.CW = 0  # Configuration word
        self.pl_offset = 0  # Payload offset
        # Extended Link Layer (EN 13757-4), when the frame has one
        self.ell_ci = 0
        self.ell_cc = 0
        self.ell_acc = 0
        self.ell_sec_mode = 0
        # KNX
        self.knx_ctrl = 0
        self.src = 0
        self.dst = 0
        self.l_npci = 0
        self.tpci = 0
        self.apci = 0
        # Q-walk_by
        self.qds_walk_by = 0  # QDS walk_by DRH found


class MBusBlock1:
    """``m_bus_block1_t``: data structure for block 1."""

    def __init__(self):
        self.L = 0  # Length
        self.C = 0  # Control
        self.M_str = ""  # Manufacturer (encoded as 2 bytes)
        self.A_ID = 0  # Address, ID
        self.A_Version = 0  # Address, Version
        self.A_DevType = 0  # Address, Device Type
        self.CRC = 0  # Optional (Only for Format A)
        self.block2 = MBusBlock2()
        self.knx_mode = 0
        self.knx_sn = bytearray(6)


class MBusData:
    """``m_bus_data_t``: length plus a zero padded 512+ byte data array."""

    def __init__(self):
        self.length = 0
        self.data = bytearray(_DATA_PAD)


humidity_factor = [f32(0.1), f32(1.0)]

oms_hum = [
    ["humidity", "average_humidity_1h", "average_humidity_24h", "error_04"],
    ["maximum_humidity_1h", "maximum_humidity_24h", "error_13", "error_14"],
    ["minimum_humidity_1h", "minimum_humidity_24h", "error_23", "error_24"],
    ["error_31", "error_32", "error_33", "error_34"],
]

oms_hum_el = [
    ["Humidity", "Average Humidity 1h", "Average Humidity 24h", "Error [0][4]"],
    ["Maximum Humidity 1h", "Maximum Humidity 24h", "Error [1][3]", "Error [1][4]"],
    ["Minimum Humidity 1h", "Minimum Humidity 24h", "Error [2][3]", "Error [2][4]"],
    ["Error 31", "Error 32", "Error 33", "Error 34"],
]

history_hours = ["1h", "24h", "err[2]", "err[3]"]

history_months = [("m%d" % n, "of month -%d" % n) for n in range(1, 13)]

value_types_tab = [("inst", ""), ("max", "Max"), ("min", "Min"), ("err", "Err")]

(kEnergy_Wh, kEnergy_J, kVolume, kMass, kPower_W, kPower_Jh, kVolumeFlow_h, kVolumeFlow_min, kVolumeFlow_s,
 kMassFlow, kTemperatureFlow, kTemperatureReturn, kTemperatureDiff, kTemperatureExtern, kPressure, kTimeDate, kDate,
 kHca, kOnTimeSec, kOnTimeMin, kOnTimeHours, kOnTimeDays, kOperTimeSec, kOperTimeMin, kOperTimeHours,
 kOperTimeDays) = range(26)

unit_names = [
    ("energy_wh", "Energy", "Wh"),
    ("energy_j", "Energy", "J"),
    ("volume", "Volume", "m3"),
    ("mass", "Mass", "kg"),
    ("power_w", "Power", "W"),
    ("power_jh", "Power", "J/h"),
    ("volume_flow_h", "Volume flow", "m3/h"),
    ("volume_flow_min", "Volume flow", "m3/min"),
    ("volume_flow_s", "Volume flow", "l/s"),
    ("mass_flow", "Mass flow", "kg/h"),
    ("temperature_flow", "Flow temperature", "C"),
    ("temperature_return", "Return temperature", "C"),
    ("temperature_diff", "Temperature diff", "K"),
    ("temperature_ext", "Temperature extern", "C"),
    ("pressure", "Pressure", "bar"),
    ("timedate", "TimeDate", ""),
    ("date", "Date", ""),
    ("hca", "HCA", ""),
    ("ontime_s", "OnTime", "s"),
    ("ontime_m", "OnTime", "min"),
    ("ontime_h", "OnTime", "hours"),
    ("ontime_d", "OnTime", "days"),
    ("opertime_s", "OperTime", "s"),
    ("opertime_m", "OperTime", "min"),
    ("opertime_h", "OperTime", "hours"),
    ("opertime_d", "OperTime", "days"),
]

# exponent                    -3     -2    -1    0  1   2    3     4
# index                        0      1     2    3  4   5    6     7
pow10_table = [0.001, 0.01, 0.1, 1, 10, 100, 1000, 10000]


def append_str(data, unit_type, value_type, sn, key_extra, pretty_extra, value):
    """Note: this should process and vif_combinable from a table."""
    value_type &= 0x3
    sn &= 0xFF
    if not key_extra:
        key = "%s_%s_%d" % (value_types_tab[value_type][0], unit_names[unit_type][0], sn)
    else:
        key = "%s_%s_%s_%d" % (value_types_tab[value_type][0], unit_names[unit_type][0], key_extra, sn)
    if not pretty_extra:
        pretty = "%s %s[%d]" % (value_types_tab[value_type][1], unit_names[unit_type][1], sn)
    else:
        pretty = "%s %s %s" % (value_types_tab[value_type][1], unit_names[unit_type][1], pretty_extra)
    return data_str(data, key, pretty, None, value)


def append_val(data, unit_type, value_type, sn, key_extra, pretty_extra, val, exp):
    """key_extra and pretty_extra args only used for history_months and history_hours."""
    prefix = ""
    if exp < -6:
        exp += 6
        prefix = "u"
    elif exp < -3:
        exp += 3
        prefix = "m"
    elif exp <= 0:
        prefix = ""
    elif exp <= 3:
        exp -= 3
        prefix = "k"
    elif exp <= 6:
        exp -= 6
        prefix = "M"
    elif exp <= 9:
        exp -= 9
        prefix = "G"
    # adapt for table index
    exp += 3
    if exp < 0 or exp > 7:
        return data  # C: "M-Bus: Program error, exp (%d) is out of bounds" on stderr
    fvalue = float(val) * pow10_table[exp]
    buffer_val = "%.3f %s%s" % (fvalue, prefix, unit_names[unit_type][2])
    return append_str(data, unit_type, value_type, sn, key_extra, pretty_extra, buffer_val)


def m_bus_tm_decode(b, p, data_size):
    """Decode a time/date value of ``data_size`` bytes at ``b[p:]``; returns the (possibly truncated to 17 characters,
    like ``snprintf`` into an 18 byte buffer) string and the untruncated length."""
    if data_size == 6:  # Type I = Compound CP48: Date and Time
        if (b[p + 1] & 0x80) != 0:  # Time valid ?
            out = "invalid"
        else:
            out = "%02d-%02d-%02dT%02d:%02d:%02d" % (
                ((b[p + 3] & 0xE0) >> 5) | ((b[p + 4] & 0xF0) >> 1), b[p + 4] & 0x0F, b[p + 3] & 0x1F,
                b[p + 2] & 0x1F, b[p + 1] & 0x3F, b[p + 0] & 0x3F)
    elif data_size == 4:  # Type F = Compound CP32: Date and Time
        if (b[p + 0] & 0x80) != 0:  # Time valid ?
            out = "invalid"
        else:
            out = "%02d-%02d-%02dT%02d:%02d:00" % (
                ((b[p + 2] & 0xE0) >> 5) | ((b[p + 3] & 0xF0) >> 1), b[p + 3] & 0x0F, b[p + 2] & 0x1F,
                b[p + 1] & 0x1F, b[p + 0] & 0x3F)
    elif data_size == 2:  # Type G: Compound CP16: Date
        if (b[p + 1] & 0x0F) > 12:  # Date valid ?
            out = "invalid"
        else:
            out = "%02d-%02d-%02d" % (((b[p + 0] & 0xE0) >> 5) | ((b[p + 1] & 0xF0) >> 1), b[p + 1] & 0x0F,
                                      b[p + 0] & 0x1F)
    else:
        out = "unknown"
    return out[:17], len(out)


def m_bus_decode_val(b, p, dif_coding):
    """Decode a value from the data stream ``b[p:]``. Returns (consumed bytes or -1 if error/unknown coding, value)."""
    val = 0
    out_value = 0
    if dif_coding == 15:  # special function
        return -1, 0
    elif dif_coding == 14:  # 12 digit BCD
        for i in range(5, -1, -1):
            out_value = _s64(out_value * 10 + (b[p + i] >> 4))
            out_value = _s64(out_value * 10 + (b[p + i] & 0xF))
        return 6, out_value
    elif dif_coding == 13:  # variable len
        # consume given bytes to skip ahead
        b0 = b[p]
        if b0 <= 0xbf:  # LVAR = 00h .. BFh : ASCII string with LVAR characters
            return b0 + 1, 0
        if b0 <= 0xcf:  # LVAR = C0h .. CFh : positive BCD number with (LVAR - C0h) * 2 digits
            return (b0 - 0xc0) * 2, 0
        if b0 <= 0xdf:  # LVAR = D0h .. DFH : negative BCD number with (LVAR - D0h) * 2 digits
            return (b0 - 0xd0) * 2, 0
        if b0 <= 0xef:  # LVAR = E0h .. EFh : binary number with (LVAR - E0h) bytes
            return b0 - 0xe0, 0
        if b0 <= 0xfa:  # LVAR = F0h .. FAh : floating point number with (LVAR - F0h) bytes [to be defined]
            return b0 - 0xf0, 0
        return -1, 0  # LVAR = FBh .. FFh : Reserved
    elif dif_coding == 12:  # 8 digit BCD
        for i in range(3, -1, -1):
            out_value = _s64(out_value * 10 + (b[p + i] >> 4))
            out_value = _s64(out_value * 10 + (b[p + i] & 0xF))
        return 4, out_value
    elif dif_coding == 11:  # 6 digit BCD
        for i in range(2, -1, -1):
            out_value = _s64(out_value * 10 + (b[p + i] >> 4))
            out_value = _s64(out_value * 10 + (b[p + i] & 0xF))
        return 3, out_value
    elif dif_coding == 10:  # 4 digit BCD
        for i in range(1, -1, -1):
            out_value = _s64(out_value * 10 + (b[p + i] >> 4))
            out_value = _s64(out_value * 10 + (b[p + i] & 0xF))
        return 2, out_value
    elif dif_coding == 9:  # 2 digit BCD
        out_value = (b[p] >> 4) * 10
        out_value += b[p] & 0xF
        return 1, out_value
    elif dif_coding == 8:  # Selection for Readout
        return -1, 0
    elif dif_coding == 7:  # 64bit
        for i in range(7, -1, -1):
            out_value = _s64((out_value << 8) | b[p + i])
        return 8, out_value
    elif dif_coding == 6:  # 48bit
        if b[p + 5] & 0x80:
            val = 0xFFFFFF
        for i in range(5, -1, -1):
            val = ((val << 8) | b[p + i]) & _U64
        return 6, _s64(val)
    elif dif_coding == 5:  # 32bit float, IEEE-754 single precision, little-endian
        f = struct.unpack("<f", bytes(b[p:p + 4]))[0]
        # out_value carries the raw numeric magnitude, the caller's VIF-derived exponent scales it from there,
        # so round to the nearest integer (llround: half away from zero).
        if math.isnan(f) or math.isinf(f) or abs(f) >= 2.0 ** 63:
            out_value = -(1 << 63)  # x86 conversion of an out of range value
        else:
            out_value = int(math.floor(abs(f) + 0.5)) * (-1 if f < 0 else 1)
        return 4, out_value
    elif dif_coding == 4:  # 32bit
        return 4, s32(b[p + 3] << 24 | b[p + 2] << 16 | b[p + 1] << 8 | b[p])
    elif dif_coding == 3:  # 24bit
        if b[p + 2] & 0x80:
            val = 0xFFFFFFFFFF
        val = (val << 8) | b[p + 2]
        val = (val << 8) | b[p + 1]
        val = (val << 8) | b[p]
        return 3, _s64(val)
    elif dif_coding == 2:  # 16bit
        return 2, s16(b[p + 1] << 8 | b[p])
    elif dif_coding == 1:  # 8bit
        return 1, s8(b[p])
    elif dif_coding == 0:  # no data
        return 0, 0
    return -1, 0


def m_bus_decode_records(data, b, p, dif_coding, vif_linear, vif_uam, vif_combinable, dif_sn, dif_ff, dif_su):
    """Decode wireless mbus records, appending to ``data`` (a dict). Returns the number of consumed bytes (-1 on error).

    ``dif_coding``: length and coding of data, ``vif_linear``/``vif_uam``/``vif_combinable``: value information
    (linear extension, unit type + multiplier, combinable extension), ``dif_sn`` storage number, ``dif_ff`` function
    field (0 instantaneous, 1 maximum, 2 minimum, 3 value during error state), ``dif_su`` subunit."""
    ret, val = m_bus_decode_val(b, p, dif_coding)

    if vif_linear == 0:
        if (vif_uam & 0xF8) == 0:
            # E000 0nnn Energy 10^nnn-3 Wh  0.001Wh to 10000Wh
            append_val(data, kEnergy_Wh, dif_ff, dif_sn, "", "", val, -3 + (vif_uam & 0x7))
        elif (vif_uam & 0xF8) == 0x08:
            # E000 1nnn Energy 10^nnn-3 J 0.001kJ to 10000kJ
            append_val(data, kEnergy_J, dif_ff, dif_sn, "", "", val, vif_uam & 0x7)
        elif (vif_uam & 0xF8) == 0x10:
            # E001 0nnn Volume 10^nnn-6 m3  0.001l to 10000l
            if dif_sn < 8:
                append_val(data, kVolume, dif_ff, dif_sn, "", "", val, -6 + (vif_uam & 0x7))
            elif dif_sn <= 19:
                dif_sn -= 8
                append_val(data, kVolume, dif_ff, dif_sn, history_months[dif_sn][0], history_months[dif_sn][1], val,
                           -6 + (vif_uam & 0x7))
        elif (vif_uam & 0xF8) == 0x18:
            # E001 1nnn Mass 10^nnn-3 kg  0.001kg to 10000kg (the C code reports it as kEnergy_J)
            append_val(data, kEnergy_J, dif_ff, dif_sn, "", "", val, -3 + (vif_uam & 0x7))
        elif (vif_uam & 0xFC) == 0x20:
            # E010 00nn On Time nn = 00 seconds, 01 minutes, 10 hours, 11 days
            append_val(data, (kOnTimeSec, kOnTimeMin, kOnTimeHours, kOnTimeDays)[vif_uam & 3], dif_ff, dif_sn, "", "",
                       val, 0)
        elif (vif_uam & 0xFC) == 0x24:
            # E010 01nn Operating Time coded like OnTime
            append_val(data, (kOperTimeSec, kOperTimeMin, kOperTimeHours, kOperTimeDays)[vif_uam & 3], dif_ff,
                       dif_sn, "", "", val, 0)
        elif (vif_uam & 0xF8) == 0x28:
            # E010 1nnn Power 10n^nn-3 W    0.001W to 10000W
            append_val(data, kPower_W, dif_ff, dif_sn, "", "", val, -3 + (vif_uam & 0x7))
        elif (vif_uam & 0xF8) == 0x30:
            # E011 0nnn Power 10^nnn J/h   0.001kJ/h to 10000kJ/h
            append_val(data, kPower_Jh, dif_ff, dif_sn, "", "", val, vif_uam & 0x7)
        elif (vif_uam & 0xF8) == 0x38:
            # E011 1nnn Volume Flow 10^nnn-6 m3/h   0.001l/h to 10000l/h
            append_val(data, kVolumeFlow_h, dif_ff, dif_sn, "", "", val, -6 + (vif_uam & 0x7))
        elif (vif_uam & 0xF8) == 0x40:
            # E100 0nnn Volume Flow ext. 10^nnn-7 m3/min  0.0001l/min to 1000l/min
            append_val(data, kVolumeFlow_min, dif_ff, dif_sn, "", "", val, -7 + (vif_uam & 0x7))
        elif (vif_uam & 0xF8) == 0x48:
            # E100 1nnn Volume Flow ext. 10^nnn-9 m3/s, in litres so exp -3
            append_val(data, kVolumeFlow_s, dif_ff, dif_sn, "", "", val, -3 + (vif_uam & 0x7))
        elif (vif_uam & 0xF8) == 0x50:
            # E101 0nnn Mass flow 10^nnn-3 kg/h
            append_val(data, kMassFlow, dif_ff, dif_sn, "", "", val, -3 + (vif_uam & 0x7))
        elif (vif_uam & 0xFC) == 0x58:
            # E101 10nn Flow Temperature 10^nn-3 C
            append_val(data, kTemperatureFlow, dif_ff, dif_sn, "", "", val, -3 + (vif_uam & 0x3))
        elif (vif_uam & 0xFC) == 0x5C:
            # E101 11nn Return Temperature 10^nn-3 C
            append_val(data, kTemperatureReturn, dif_ff, dif_sn, "", "", val, -3 + (vif_uam & 0x3))
        elif (vif_uam & 0xFC) == 0x60:
            # E110 00nn Temperature Difference 10^nn-3 K
            append_val(data, kTemperatureDiff, dif_ff, dif_sn, "", "", val, -3 + (vif_uam & 0x3))
        elif (vif_uam & 0xFC) == 0x64:
            # E110 01nn External temperature 10^nn-3 C
            append_val(data, kTemperatureExtern, dif_ff, dif_sn, "", history_hours[dif_sn & 0x3], val,
                       -3 + (vif_uam & 0x3))
        elif (vif_uam & 0xFC) == 0x68:
            # E110 10nn Pressure 10^nn-3 bar
            append_val(data, kPressure, dif_ff, dif_sn, "", "", val, -3 + (vif_uam & 0x3))
        elif (vif_uam & 0xFE) == 0x6C:
            # E110 110n Time Point n = 0 date, n = 1 time & date
            buff_time, n = m_bus_tm_decode(b, p, dif_coding)
            if vif_uam & 1:
                if n:
                    # 0x39 combinable vif (StartDateTimeOfAB)
                    if vif_combinable == 0x39:
                        append_str(data, kTimeDate, dif_ff, dif_sn, "start", "Start", buff_time)
                    else:
                        append_str(data, kTimeDate, dif_ff, dif_sn, "", "", buff_time)
            else:
                if n:
                    append_str(data, kDate, dif_ff, dif_sn, "", "", buff_time)
        elif vif_uam == 0x6E:
            # E110 1110 Units for H.C.A. dimensionless
            append_val(data, kHca, dif_ff, dif_sn, "", "", val, 0)
        elif (vif_uam & 0xFC) == 0x70:
            pass  # E111 00nn Averaging Duration coded like OnTime
        elif (vif_uam & 0xFC) == 0x74:
            pass  # E111 01nn Actuality Duration coded like OnTime
        elif vif_uam == 0x78:
            pass  # E111 1000 Fabrication No
        elif vif_uam == 0x79:
            pass  # E111 1001 Enhanced Identification
        elif vif_uam == 0x7A:
            pass  # E111 1010 Bus Address data type C (x=8)
        else:
            data_str(data, "unknown", "Unknown", None, "none")  # reserved
    elif vif_linear == 0x7B:
        if (vif_uam >> 1) == 0xD:
            data_dbl(data, oms_hum[dif_ff & 0x3][dif_sn & 0x3], oms_hum_el[dif_ff & 0x3][dif_sn & 0x3], "%.1f %%",
                     f32(f32(val) * humidity_factor[vif_uam & 0x1]))
    elif vif_linear == 0x7D:
        if vif_uam == 0x0c:
            data_int(data, "model_version", "Model/Version", None, val)
        elif vif_uam == 0x0d:
            data_int(data, "hardware_version", "Hardware Version", None, val)
        elif vif_uam == 0x0e:
            data_int(data, "firmware_version", "Firmware Version", None, val)
        elif vif_uam == 0x0f:
            data_int(data, "software_version", "Software Version", None, val)
        elif vif_uam == 0x1b:
            # If tamper is triggered the bit 0 and 4 is set. Open sets bits 2 and 6 to 1, Close sets them to 0
            state = b[p] & 0x44
            data_str(data, "switch", "Switch", None, "open" if state == 0x44 else "closed")
        elif vif_uam == 0x3a:
            # Only use 32 bits of 48 available
            data_int(data, "counter_0" if dif_su == 0 else "counter_1", "Counter 0" if dif_su == 0 else "Counter 1",
                     "%d", s32(b[p + 3] << 24 | b[p + 2] << 16 | b[p + 1] << 8 | b[p]))
    elif vif_linear == 0x7F:
        pass  # Manufacturer specific VIFE
    return ret


def parse_payload(data, block1, out):
    """Parse the application layer payload of ``out`` and append the records to ``data``."""
    # check for vendor specific non-standard payload

    # Q-walk_by (QUNDIS): CI:0x78 vendor specific, magic 0x780dff5f, then total volume, due date records ...
    if block1.block2.qds_walk_by:
        bb = out.data
        base = BLOCK1A_SIZE - 2  # start of block2
        if block1.A_DevType == 6:
            # WarmWater. Value factor is 0.001, e.g. 123.456 m3
            m_bus_decode_records(data, bb, base + 17, 0x0c, 0x00, 0x13, 0, 0, 0, 0, 0)  # DRH:0C13 total Volume
            m_bus_decode_records(data, bb, base + 21, 0x02, 0x00, 0x6c, 0, 1, 0, 0, 0)  # DRH:426C due Date
            m_bus_decode_records(data, bb, base + 23, 0x0c, 0x00, 0x13, 0, 1, 0, 0, 0)  # DRH:4C13 due_date Volume
            m_bus_decode_records(data, bb, base + 27, 0x02, 0x00, 0x6c, 0, 17, 0, 0, 0)  # DRH:C2086C due_17 Date
            m_bus_decode_records(data, bb, base + 29, 0x0c, 0x00, 0x13, 0, 17, 0, 0, 0)  # DRH:CC0813 due_17_date
        if block1.A_DevType == 8:
            # Heat Cost Allocator. Value factor is K (from an invoice), e.g. 123456*K kWh
            m_bus_decode_records(data, bb, base + 17, 0x0c, 0x00, 0x6e, 0, 0, 0, 0, 0)  # DRH:0C6E total Volume
            m_bus_decode_records(data, bb, base + 21, 0x02, 0x00, 0x6c, 0, 1, 0, 0, 0)  # DRH:426C due Date
            m_bus_decode_records(data, bb, base + 23, 0x0c, 0x00, 0x6e, 0, 1, 0, 0, 0)  # DRH:4C6E due_date Volume
            m_bus_decode_records(data, bb, base + 27, 0x02, 0x00, 0x6c, 0, 17, 0, 0, 0)  # DRH:C2086C due_17 Date
            m_bus_decode_records(data, bb, base + 29, 0x0c, 0x00, 0x6e, 0, 17, 0, 0, 0)  # DRH:CC086E due_17_date

    # process standard payload
    off = block1.block2.pl_offset  # must not wrap around like a uint8_t (variable length fields can consume 192)
    b = out.data

    # Data Record Header DRH, contains Data Information Block DIB and Value Information Block VIB

    # Align offset pointer, there might be 2 0x2F bytes
    if b[off] == 0x2F:
        off += 1
    if b[off] == 0x2F:
        off += 1

    # Payload must start with a DIF
    while off < block1.L and off < out.length:
        dife_array = [0] * 10
        vife_array = [0] * 10
        vif_combinable = 0
        dife_cnt = 0
        vife_cnt = 0

        # Data Information Block (DIB): DIF is ESFFDDDD (Extension, Storage LSB, Function, Data),
        # DIFE is EUTTSSSS (Extension, Unit, Tariff, Storage)
        dif = b[off]
        dif_sn = (dif & 0x40) >> 6
        while b[off] & 0x80:
            off += 1
            dife_array[dife_cnt] = b[off]
            dife_cnt += 1
            if dife_cnt >= 10:
                return
        # Only use first dife in dife_array
        dif_sn = ((dife_array[0] & 0x0F) << 1) | dif_sn
        dif_su = (dife_array[0] & 0x40) >> 6
        off += 1
        dif_coding = dif & 0x0F
        dif_ff = (dif & 0x30) >> 4

        # Value Information Block (VIB): VIF extended by up to 10 VIFE
        vif = b[off]
        while b[off] & 0x80:
            off += 1
            vife_array[vife_cnt] = b[off] & 0x7F
            vife_cnt += 1
            if vife_cnt >= 10:
                return
        off += 1
        # Linear VIF-extension
        if vif == 0xFB:
            vif_linear = 0x7B
            vif_uam = vife_array[0]
        elif vif == 0xFD:
            vif_linear = 0x7D
            vif_uam = vife_array[0]
        elif vif == 0xFF:  # Manufacturer specific
            vif_linear = 0x7F
            vif_uam = vife_array[0]  # Manufacturer specific VIFE
        else:
            vif_linear = 0
            vif_uam = vif & 0x7F
            vif_combinable = vife_array[0]  # Combinable (Orthogonal) VIFE-Code Extension table

        consumed = m_bus_decode_records(data, b, off, dif_coding, vif_linear, vif_uam, vif_combinable, dif_sn, dif_ff,
                                        dif_su)
        if consumed == -1:
            return
        off += consumed


def m_bus_ell_len(ci):
    """EN 13757-4 Extended Link Layer (ELL) sub-header length after the CI byte, -1 if CI is not an ELL CI."""
    return {0x8C: 2, 0x8D: 8, 0x8E: 10, 0x8F: 16}.get(ci, -1)


def m_bus_parse_ci(b, p, remaining, pl_base, b2):
    """Parse the CI (and ELL/AFL/transport layer headers) of ``b[p:]`` with ``remaining`` bytes available.

    CI=0x72: long data header, CI=0x7a: short data header, CI=0x78: no data header. ``pl_base`` is added to the
    resulting pl_offset so callers can express it relative to their own buffer origin."""
    if remaining < 1:
        return
    b2.CI = b[p]

    ell_len = m_bus_ell_len(b2.CI)
    if ell_len >= 0:
        if remaining < 1 + ell_len:
            return  # truncated capture, leave pl_offset at 0 (unparsed)
        b2.ell_ci = b[p]
        b2.ell_cc = b[p + 1]
        b2.ell_acc = b[p + 2]

        has_sn = b2.CI == 0x8D or b2.CI == 0x8F
        if has_sn:
            sn_off = 11 if b2.CI == 0x8F else 3  # after M2/A2/VER/TYPE if present
            sn = b[p + sn_off] | b[p + sn_off + 1] << 8 | b[p + sn_off + 2] << 16 | b[p + sn_off + 3] << 24
            b2.ell_sec_mode = (sn >> 29) & 0x7
        else:
            b2.ell_sec_mode = 0  # ELL I/III carry no session number/security mode

        if b2.ell_sec_mode != 0:
            return  # Encrypted (or an unrecognized mode) -- can't safely parse further.

        # Not encrypted: the real Transport/Application Layer CI follows immediately after this ELL sub-header.
        m_bus_parse_ci(b, p + 1 + ell_len, remaining - 1 - ell_len, pl_base + 1 + ell_len, b2)
        return

    # AFL (Authentication and Fragmentation Layer, EN 13757-7): skip it by its explicit length byte
    if b2.CI == 0x90:
        if remaining < 2:
            return
        afl_len = b[p + 1]
        if remaining < 2 + afl_len:
            return  # truncated capture
        m_bus_parse_ci(b, p + 2 + afl_len, remaining - 2 - afl_len, pl_base + 2 + afl_len, b2)
        return

    if b2.CI == 0x7A:  # Short transport layer
        b2.AC = b[p + 1]
        b2.ST = b[p + 2]
        b2.CW = b[p + 4] << 8 | b[p + 3]
        b2.pl_offset = pl_base + 5
    elif b2.CI == 0x72:  # Long transport layer: short header plus an 8-byte secondary address first
        b2.AC = b[p + 9]
        b2.ST = b[p + 10]
        b2.CW = b[p + 12] << 8 | b[p + 11]
        b2.pl_offset = pl_base + 13
    elif b2.CI == 0x78:
        # No transport layer at all: the DIF/VIF payload starts right after the CI byte.
        b2.pl_offset = pl_base + 1

    # QDS walk_by: CI 0x78, DIF 0x0D, VIF 0xFF, VIFE 0x5F, LVAR 0x35, then ST, 0x82, AC, CW(2)
    if b2.CI == 0x78 and b[p + 1] == 0x0d and b[p + 2] == 0xff and b[p + 3] == 0x5f and b[p + 4] == 0x35:
        b2.AC = b[p + 7]
        b2.ST = b[p + 5]
        b2.CW = (b[p + 9] << 8) | b[p + 8]
        b2.pl_offset = pl_base + 1
        b2.qds_walk_by = 1


def parse_block2(inp, block1, block1_size, pl_base):
    b2 = block1.block2
    b = inp.data
    p = block1_size
    if block1.knx_mode:
        b2.knx_ctrl = b[p]
        b2.src = b[p + 1] << 8 | b[p + 2]
        b2.dst = b[p + 3] << 8 | b[p + 4]
        b2.l_npci = b[p + 5]
        b2.tpci = b[p + 6]
        b2.apci = b[p + 7]
        # data
    else:
        remaining = inp.length - block1_size if inp.length > block1_size else 0
        m_bus_parse_ci(b, p, remaining, pl_base, b2)
    return 0


def m_bus_decode_format_a(decoder, inp, out, block1):
    d = inp.data
    # Get Block 1
    block1.L = d[0]
    block1.C = d[1]

    # Check for KNX RF default values
    if d[2] == 0xFF and d[3] == 0x03:
        block1.knx_mode = 1
        block1.knx_sn[:] = d[4:10]
    else:
        block1.M_str = m_bus_manuf_decode(d[3] << 8 | d[2])  # Decode Manufacturer
        block1.A_ID = (bcd2int(d[7]) * 1000000 + bcd2int(d[6]) * 10000 + bcd2int(d[5]) * 100 + bcd2int(d[4])) & _U32
        block1.A_Version = d[8]
        block1.A_DevType = d[9]

    # Store length of data
    out.length = (block1.L - 9 + BLOCK1A_SIZE - 2) & _U32

    # Validate CRC
    if not m_bus_crc_valid(decoder, d, 0, 10):
        return 0

    # Check length of package is sufficient
    num_data_blocks = (block1.L - 9 + 15) // 16  # Data blocks are 16 bytes long + 2 CRC bytes (not counted in L)
    if block1.L < 9 or (((block1.L - 9) + num_data_blocks * 2) & _U32) > ((inp.length - BLOCK1A_SIZE) & _U32):
        decoder.logf(1, "m_bus_decode_format_a", "M-Bus: Package (%u) too short for packet Length: %u", inp.length,
                     block1.L)
        decoder.logf(1, "m_bus_decode_format_a", "M-Bus: %u > %u", (block1.L - 9) + num_data_blocks * 2,
                     (inp.length - BLOCK1A_SIZE) & _U32)
        return 0

    out.data[0:BLOCK1A_SIZE - 2] = d[0:BLOCK1A_SIZE - 2]
    # Get all remaining data blocks and concatenate into data array (removing CRC bytes)
    for n in range(num_data_blocks):
        in_ptr = BLOCK1A_SIZE + n * 18  # Each block is 18 bytes
        out_ptr = n * 16 + BLOCK1A_SIZE - 2
        block_size = (min(block1.L - 9 - n * 16, 16) + 2) & 0xFF  # Maximum block size is 16 Data + 2 CRC

        # Validate CRC
        if not m_bus_crc_valid(decoder, d, in_ptr, block_size - 2):
            return 0

        # Get block data
        out.data[out_ptr:out_ptr + block_size] = d[in_ptr:in_ptr + block_size]

    parse_block2(inp, block1, BLOCK1A_SIZE, BLOCK1A_SIZE - 2)
    return 1


def m_bus_decode_format_b(decoder, inp, out, block1):
    d = inp.data
    # Get Block 1
    block1.L = d[0]
    block1.C = d[1]
    block1.M_str = m_bus_manuf_decode(d[3] << 8 | d[2])  # Decode Manufacturer
    block1.A_ID = (bcd2int(d[7]) * 1000000 + bcd2int(d[6]) * 10000 + bcd2int(d[5]) * 100 + bcd2int(d[4])) & _U32
    block1.A_Version = d[8]
    block1.A_DevType = d[9]

    # Store length of data
    out.length = (block1.L - (9 + 2) + BLOCK1B_SIZE - 2) & _U32

    # Check length of package is sufficient
    if block1.L < 12 or block1.L + 1 > inp.length:  # L includes all bytes except itself
        decoder.logf(1, "m_bus_decode_format_b", "M-Bus: Package too short for Length: %u", block1.L)
        return 0

    # Validate CRC
    if not m_bus_crc_valid(decoder, d, 0, min(block1.L - 1, (BLOCK1B_SIZE + BLOCK2B_SIZE) - 2)):
        return 0

    # Get data from Block 2
    n = min(block1.L - 11, BLOCK2B_SIZE - 2) + BLOCK1B_SIZE
    out.data[0:n] = d[0:n]

    # Extract extra block for long telegrams (not tested!)
    L_OFFSET = BLOCK1B_SIZE + BLOCK2B_SIZE - 1  # How much to subtract from L (127)
    if block1.L > (L_OFFSET + 2):  # Any more data? (besides 2 extra CRC)
        # Validate CRC
        if not m_bus_crc_valid(decoder, d, BLOCK1B_SIZE + BLOCK2B_SIZE, block1.L - L_OFFSET - 2):
            return 0

        # Get Block 3
        n3 = block1.L - L_OFFSET - 2
        out.data[BLOCK2B_SIZE - 2:BLOCK2B_SIZE - 2 + n3] = d[BLOCK2B_SIZE:BLOCK2B_SIZE + n3]

        out.length = (out.length - 2) & _U32  # Subtract the two extra CRC bytes
    # Include the final CRC, for wmbusmeters to verify decryption
    out.length = (out.length + 2) & _U32

    parse_block2(inp, block1, BLOCK1B_SIZE, BLOCK1B_SIZE)
    return 1


def m_bus_output_data(decoder, bitbuffer, out, block1, mode):
    b2 = block1.block2
    # Output data
    if block1.knx_mode:
        sn_str = "".join("%02x" % block1.knx_sn[n] for n in range(6))
        data = data_make(
            "model", "", DATA_STRING, "KNX-RF",
            "sn", "SN", DATA_STRING, sn_str,
            "knx_ctrl", "KNX-Ctrl", DATA_FORMAT, "0x%02X", DATA_INT, b2.knx_ctrl,
            "src", "Src", DATA_FORMAT, "0x%04X", DATA_INT, b2.src,
            "dst", "Dst", DATA_FORMAT, "0x%04X", DATA_INT, b2.dst,
            "l_npci", "L/NPCI", DATA_FORMAT, "0x%02X", DATA_INT, b2.l_npci,
            "tpci", "TPCI", DATA_FORMAT, "0x%02X", DATA_INT, b2.tpci,
            "apci", "APCI", DATA_FORMAT, "0x%02X", DATA_INT, b2.apci)
    else:
        data = data_make(
            "model", "", DATA_STRING, "Wireless-MBus",
            "mode", "Mode", DATA_STRING, mode,
            "M", "Manufacturer", DATA_STRING, block1.M_str,
            "id", "ID", DATA_INT, block1.A_ID,
            "version", "Version", DATA_INT, block1.A_Version,
            "type", "Device Type", DATA_FORMAT, "0x%02X", DATA_INT, block1.A_DevType,  # FIXME: reserved key
            "type_string", "Device Type String", DATA_STRING, m_bus_device_type_str(block1.A_DevType),
            "C", "Control", DATA_FORMAT, "0x%02X", DATA_INT, block1.C)
    # Buffer for data string (str_buf[1024]: at most 512 bytes of hex)
    data_hex(data, "data", "Data", None, out.data, min(out.length, 512))

    if b2.ell_ci:
        data_int(data, "ell_ci", "ELL Control Info", "0x%02X", b2.ell_ci)
        data_int(data, "ell_cc", "ELL Comm Control", "0x%02X", b2.ell_cc)
        data_int(data, "ell_acc", "ELL Access number", "0x%02X", b2.ell_acc)
    if b2.CI and b2.CI != b2.ell_ci:
        data_int(data, "CI", "Control Info", "0x%02X", b2.CI)
        if b2.pl_offset:
            data_int(data, "AC", "Access number", "0x%02X", b2.AC)
            data_int(data, "ST", "Status", "0x%02X", b2.ST)
            data_int(data, "CW", "Configuration Word", "0x%04X", b2.CW)
    # Encryption not supported. Only parse the payload if the CI byte was one of the recognized header formats
    # (pl_offset is 0 otherwise). KNX mode has its own fixed header, so it is exempt from this check.
    if not block1.knx_mode and not b2.pl_offset:
        if b2.ell_ci and b2.ell_sec_mode:
            data_int(data, "payload_encrypted", "Payload Encrypted", None, 1)
        # else: header not recognized at all, leave "data" as the only output
    elif b2.CW & 0x0500:
        data_int(data, "payload_encrypted", "Payload Encrypted", None, 1)
    else:
        parse_payload(data, block1, out)

    data_str(data, "mic", "Integrity", None, "CRC")
    decoder.output_data(data)
    return 1


_FIELDS = ["model", "mode", "id", "version", "type", "type_string", "ell_ci", "ell_cc", "ell_acc", "CI", "AC", "ST",
           "CW", "payload_encrypted", "sn", "knx_ctrl", "src", "dst", "l_npci", "tpci", "apci", "crc", "M", "C",
           "data_length", "data", "mic", "temperature_C", "average_temperature_1h_C", "average_temperature_24h_C",
           "humidity", "average_humidity_1h", "average_humidity_24h", "minimum_temperature_1h_C",
           "maximum_temperature_1h_C", "minimum_temperature_24h_C", "maximum_temperature_24h_C",
           "minimum_humidity_1h", "maximum_humidity_1h", "minimum_humidity_24h", "maximum_humidity_24h", "switch",
           "counter_0", "counter_1"]


@device(key="m_bus_mode_c_t", name="Wireless M-Bus, Mode C&T, 100kbps (-f 868.95M -s 1200k)",
        modulation=FSK_PULSE_PCM, short_width=10, long_width=10, reset_limit=500, fields=_FIELDS)
@device(key="m_bus_mode_c_t_downlink", name="Wireless M-Bus, Mode T, 32.768kbps (-f 868.3M -s 1000k)",
        modulation=FSK_PULSE_PCM, short_width=(1000.0 / 32.768), long_width=(1000.0 / 32.768),
        reset_limit=((1000.0 / 32.768) * 9), fields=_FIELDS)
def m_bus_mode_c_t_callback(decoder, bitbuffer):
    """Wireless M-Bus, Mode C&T (mode T downlink uses the same decoder)."""
    PREAMBLE_T = bytes([0x54, 0x3D])  # Mode T Preamble (always format A - 3of6 encoded)

    data_in = MBusData()  # Data from Physical layer decoded to bytes
    data_out = MBusData()  # Data from Data Link layer
    block1 = MBusBlock1()  # Block1 fields from Data Link layer

    # Validate package length
    if bitbuffer.bits_per_row[0] < (32 + 13 * 8) or bitbuffer.bits_per_row[0] > (64 + 256 * 12):  # Min/Max
        return DECODE_ABORT_LENGTH

    # Find a Mode T or C data package
    bit_offset = bitbuffer.search(0, 0, PREAMBLE_T, len(PREAMBLE_T) * 8)
    if bit_offset + 13 * 8 >= bitbuffer.bits_per_row[0]:  # Did not find a big enough package
        return DECODE_ABORT_EARLY

    decoder.logf(1, "m_bus_mode_c_t_callback", "PREAMBLE_T: found at: %u", bit_offset)
    bit_offset += len(PREAMBLE_T) * 8  # skip preamble

    next_byte = bitrow_get_byte(bitbuffer.bb[0], bit_offset)
    bit_offset += 8
    if next_byte == 0x54:  # Mode C
        mode = "C"
        next_byte = bitrow_get_byte(bitbuffer.bb[0], bit_offset)
        bit_offset += 8
        if next_byte == 0xCD:  # Format A
            decoder.log(1, "m_bus_mode_c_t_callback", "M-Bus: Mode C, Format A")
            data_in.length = (bitbuffer.bits_per_row[0] - bit_offset) // 8
            bitbuffer.extract_bytes(0, bit_offset, data_in.data, data_in.length * 8)
            if not m_bus_decode_format_a(decoder, data_in, data_out, block1):
                return DECODE_FAIL_SANITY
        elif next_byte == 0x3D:  # Format B
            decoder.log(1, "m_bus_mode_c_t_callback", "M-Bus: Mode C, Format B")
            data_in.length = (bitbuffer.bits_per_row[0] - bit_offset) // 8
            bitbuffer.extract_bytes(0, bit_offset, data_in.data, data_in.length * 8)
            if not m_bus_decode_format_b(decoder, data_in, data_out, block1):
                return DECODE_FAIL_SANITY
        else:  # Unknown Format
            decoder.logf(1, "m_bus_mode_c_t_callback", "M-Bus: Mode C, Unknown format: 0x%X", next_byte)
            return 0
    else:  # Mode T
        mode = "T"
        bit_offset -= 8  # Rewind offset to start of telegram
        decoder.log(1, "m_bus_mode_c_t_callback", "M-Bus: Mode T")
        decoder.log(1, "m_bus_mode_c_t_callback", "Experimental - Not tested")
        data_in.length = (bitbuffer.bits_per_row[0] - bit_offset) // 12  # Each byte is encoded into 12 bits
        decoder.logf(1, "m_bus_mode_c_t_callback", "MBus telegram length: %u", data_in.length)
        if m_bus_decode_3of6_buffer(bitbuffer.bb[0], bit_offset, data_in.data, data_in.length) < 0:
            decoder.log(1, "m_bus_mode_c_t_callback", "M-Bus: Decoding error")
            return DECODE_FAIL_SANITY
        if not m_bus_decode_format_a(decoder, data_in, data_out, block1):
            decoder.log_bitrow(1, "m_bus_mode_c_t_callback", data_in.data, data_in.length, "MBus telegram unknown format")
            return DECODE_FAIL_SANITY

    m_bus_output_data(decoder, bitbuffer, data_out, block1, mode)
    return 1


@device(key="m_bus_mode_r", name="Wireless M-Bus, Mode R, 4.8kbps (-f 868.33M)",
        modulation=FSK_PULSE_MANCHESTER_ZEROBIT, short_width=f32(f32(f32(1000.0) / f32(4.8)) / 2), long_width=0,
        reset_limit=f32(f32(f32(1000.0) / f32(4.8)) * f32(1.5)), disabled=1, fields=[])
def m_bus_mode_r_callback(decoder, bitbuffer):
    """Wireless M-Bus, Mode R (untested stub in rtl_433)."""
    PREAMBLE_RA = bytes([0x55, 0x54, 0x76, 0x96])  # Mode R, format A (B not supported)

    data_in = MBusData()
    data_out = MBusData()
    block1 = MBusBlock1()

    # Validate package length
    if bitbuffer.bits_per_row[0] < (32 + 13 * 8) or bitbuffer.bits_per_row[0] > (64 + 256 * 8):
        return 0

    # Find a data package
    bit_offset = bitbuffer.search(0, 0, PREAMBLE_RA, len(PREAMBLE_RA) * 8)
    if bit_offset + 13 * 8 >= bitbuffer.bits_per_row[0]:  # Did not find a big enough package
        return 0
    bit_offset += len(PREAMBLE_RA) * 8  # skip preamble

    decoder.log(1, "m_bus_mode_r_callback", "M-Bus: Mode R, Format A")
    decoder.log(1, "m_bus_mode_r_callback", "Experimental - Not tested")
    data_in.length = (bitbuffer.bits_per_row[0] - bit_offset) // 8
    bitbuffer.extract_bytes(0, bit_offset, data_in.data, data_in.length * 8)
    if not m_bus_decode_format_a(decoder, data_in, data_out, block1):
        return 0

    m_bus_output_data(decoder, bitbuffer, data_out, block1, "R")
    return 1


@device(key="m_bus_mode_f", name="Wireless M-Bus, Mode F, 2.4kbps", modulation=FSK_PULSE_PCM,
        short_width=f32(f32(1000.0) / f32(2.4)), long_width=f32(f32(1000.0) / f32(2.4)), reset_limit=5000,
        disabled=1, fields=[])
def m_bus_mode_f_callback(decoder, bitbuffer):
    """Wireless M-Bus, Mode F. Untested code in rtl_433, signal samples missing: the format is only recognized.

    Deviation: C returns 1 ("decoded") for a recognized preamble although it emits no event; this port returns 0
    since the framework treats a positive return without an event as a bug."""
    PREAMBLE_F = bytes([0x55, 0xF6])  # Mode F Preamble

    # Validate package length
    if bitbuffer.bits_per_row[0] < (32 + 13 * 8) or bitbuffer.bits_per_row[0] > (64 + 256 * 8):
        return 0

    # Find a Mode F data package
    bit_offset = bitbuffer.search(0, 0, PREAMBLE_F, len(PREAMBLE_F) * 8)
    if bit_offset + 13 * 8 >= bitbuffer.bits_per_row[0]:  # Did not find a big enough package
        return 0
    bit_offset += len(PREAMBLE_F) * 8  # skip preamble

    next_byte = bitrow_get_byte(bitbuffer.bb[0], bit_offset)
    if next_byte == 0x8D:  # Format A
        decoder.log(1, "m_bus_mode_f_callback", "M-Bus: Mode F, Format A")
        decoder.log(1, "m_bus_mode_f_callback", "Not implemented")
        return 0
    elif next_byte == 0x72:  # Format B
        decoder.log(1, "m_bus_mode_f_callback", "M-Bus: Mode F, Format B")
        decoder.log(1, "m_bus_mode_f_callback", "Not implemented")
        return 0
    else:  # Unknown Format
        decoder.logf(1, "m_bus_mode_f_callback", "M-Bus: Mode F, Unknown format: 0x%X", next_byte)
        return 0


@device(key="m_bus_mode_s", name="Wireless M-Bus, Mode S, 32.768kbps (-f 868.3M -s 1000k)", modulation=FSK_PULSE_PCM,
        short_width=(1000.0 / 32.768), long_width=(1000.0 / 32.768), reset_limit=((1000.0 / 32.768) * 9),
        fields=_FIELDS)
def m_bus_mode_s_callback(decoder, bitbuffer):
    """Wireless M-Bus, Mode S."""
    PREAMBLE_S = bytes([0x54, 0x76, 0x96])  # Mode S Preamble
    PREAMBLE_T_DN = bytes([0xaa, 0xab, 0x32])  # Mode T Downlink Preamble
    packet_bits = BitBuffer()
    data_in = MBusData()
    data_out = MBusData()
    block1 = MBusBlock1()

    # Validate package length
    if bitbuffer.bits_per_row[0] < (32 + 13 * 8) or bitbuffer.bits_per_row[0] > (64 + 256 * 8):
        return DECODE_ABORT_LENGTH

    # Find a Mode T-downlink data package
    offset = bitbuffer.search(0, 0, PREAMBLE_T_DN, len(PREAMBLE_T_DN) * 8)
    offset += len(PREAMBLE_T_DN) * 8
    if offset < bitbuffer.bits_per_row[0]:  # Did find a big enough package
        bitbuffer.invert()
        decoder.log_bitbuffer(1, "m_bus_mode_s_callback", bitbuffer, "M-Bus: Mode T Downlink")
        return DECODE_ABORT_EARLY

    # Find a Mode S data package
    bit_offset = bitbuffer.search(0, 0, PREAMBLE_S, len(PREAMBLE_S) * 8)
    bit_offset += len(PREAMBLE_S) * 8
    if bit_offset >= bitbuffer.bits_per_row[0]:  # Did not find a big enough package
        return DECODE_ABORT_EARLY
    bitbuffer.manchester_decode(0, bit_offset, packet_bits, 800)
    data_in.length = bitbuffer.bits_per_row[0]
    packet_bits.extract_bytes(0, 0, data_in.data, data_in.length)

    if not m_bus_decode_format_a(decoder, data_in, data_out, block1):
        return 0

    m_bus_output_data(decoder, bitbuffer, data_out, block1, "S")
    return 1


# ---------------------------------------------------------------------------------------------------------- RADIAN
RADIAN_MAX_FRAME_BYTES = 256
RADIAN_MIN_FRAME_BYTES = 6


def radian_control_string(control):
    return {0x06: "ack", 0x10: "request", 0x11: "response"}.get(control, "unknown")


def radian_hex(dst_len, src, src_len):
    """``radian_hex``: hex string limited to what fits into a C buffer of ``dst_len`` bytes."""
    return "".join("%02x" % src[i] for i in range(src_len) if 2 * i + 3 <= dst_len)


def radian_find_wmbus_frame(body, body_len):
    """RADIAN's payload wraps a complete wired M-Bus (EN 13757-2) telegram: START(0x68) L L START(0x68) C A CI ...
    checksum STOP(0x16). Find it by its self-verifying markers. Returns (offset of the C byte, declared length) or None."""
    i = 0
    while i + 4 <= body_len:
        if body[i] != 0x68 or body[i + 3] != 0x68 or body[i + 1] != body[i + 2]:
            i += 1
            continue
        wlen = body[i + 1]
        if i + 4 + wlen + 2 > body_len:
            i += 1
            continue  # declared length runs past the body, not a real match
        c = i + 4
        checksum = 0
        for j in range(wlen):
            checksum = (checksum + body[c + j]) & 0xFF
        if checksum != body[c + wlen] or body[c + wlen + 1] != 0x16:
            i += 1
            continue  # checksum or stop byte mismatch, not a real match
        return c, wlen
    return None


def radian_decode_row(decoder, bitbuffer, row):
    """Decode one RADIAN / RADIAN0 bitbuffer row (UART 8N2 frame behind a sync tail)."""
    sync_tail = bytes([0x0f, 0xff, 0xff, 0xff, 0xf0])  # {36}0x0ffffffff
    frame = bytearray(RADIAN_MAX_FRAME_BYTES + 64)
    row_bits = bitbuffer.bits_per_row[row]
    pos = bitbuffer.search(row, 0, sync_tail, 36)

    if pos >= row_bits:
        decoder.log(2, "radian_decode_row", "RADIAN sync tail not found")
        return DECODE_ABORT_EARLY

    pos += 36
    if pos >= row_bits:
        decoder.log(2, "radian_decode_row", "RADIAN row ends at sync tail")
        return DECODE_ABORT_LENGTH

    avail_bits = row_bits - pos
    max_bits = min(avail_bits, RADIAN_MAX_FRAME_BYTES * 11)
    frame_len = extract_bytes_uart_8n2(bitbuffer.bb[row], pos, max_bits, frame)

    if frame_len < RADIAN_MIN_FRAME_BYTES:
        decoder.logf(2, "radian_decode_row", "UART decode too short: %u bytes", frame_len)
        return DECODE_ABORT_LENGTH

    declared_len = frame[0]
    if declared_len < RADIAN_MIN_FRAME_BYTES or declared_len > RADIAN_MAX_FRAME_BYTES:
        decoder.logf(2, "radian_decode_row", "Bad RADIAN length byte: %u", declared_len)
        return DECODE_FAIL_SANITY

    if frame_len < declared_len:
        decoder.logf(2, "radian_decode_row", "UART decode truncated: got %u need %u", frame_len, declared_len)
        return DECODE_ABORT_LENGTH

    crc_rx = frame[declared_len - 2] | frame[declared_len - 1] << 8
    crc_calc = crc16lsb(frame, declared_len - 2, 0x8408, 0x0000)

    if crc_calc != crc_rx:
        decoder.logf(2, "radian_decode_row", "CRC fail: calc=%04x rx=%04x", crc_calc, crc_rx)
        return DECODE_FAIL_MIC

    control = frame[1]

    # Variant A uses zero spacers: L C 00 rx[5] 00 tx[5] 00 body crc; default to the observed compact variant:
    # L C rx[5] tx[5] body crc
    addr_off = 2
    body_off = 12
    spaced_hdr = 0

    if declared_len >= 18 and frame[2] == 0x00 and frame[8] == 0x00 and frame[14] == 0x00:
        addr_off = 3
        body_off = 15
        spaced_hdr = 1

    if body_off + 2 > declared_len:
        decoder.logf(2, "radian_decode_row", "Header longer than frame: body_off=%u len=%u", body_off, declared_len)
        return DECODE_FAIL_SANITY

    body_len = declared_len - body_off - 2

    receiver = radian_hex(11, frame[addr_off:], 5)
    sender = radian_hex(11, frame[addr_off + 5 + spaced_hdr:], 5)
    body = radian_hex(RADIAN_MAX_FRAME_BYTES * 2 + 1, frame[body_off:], body_len)
    frame_hex = radian_hex(RADIAN_MAX_FRAME_BYTES * 2 + 1, frame, declared_len)

    data = data_make(
        "model", "", DATA_STRING, "RADIAN",
        "len", "Length", DATA_INT, declared_len,
        "control", "Control", DATA_FORMAT, "0x%02x", DATA_INT, control,
        "control_string", "Control type", DATA_STRING, radian_control_string(control),
        "header_variant", "Header variant", DATA_STRING, "spaced" if spaced_hdr else "compact",
        "receiver_id", "Receiver ID", DATA_STRING, receiver,
        "sender_id", "Sender ID", DATA_STRING, sender,
        "body_len", "Body length", DATA_INT, body_len,
        "body", "Body", DATA_STRING, body,
        "crc", "CRC", DATA_FORMAT, "0x%04x", DATA_INT, crc_rx,
        "data", "Data", DATA_STRING, frame_hex)

    found = radian_find_wmbus_frame(frame[body_off:body_off + body_len], body_len)
    if found:
        c_off, wmbus_len = found
        block1 = MBusBlock1()
        block1.L = wmbus_len

        wmbus_data = MBusData()
        wmbus_data.length = min(wmbus_len, 512)
        src = frame[body_off + c_off:body_off + c_off + wmbus_data.length]
        wmbus_data.data[0:len(src)] = src

        wmbus_remaining = wmbus_data.length - 2 if wmbus_data.length > 2 else 0
        m_bus_parse_ci(wmbus_data.data, 2, wmbus_remaining, 2, block1.block2)  # data: C A CI ...
        if block1.block2.CI == 0x72 or block1.block2.CI == 0x7A:
            parse_payload(data, block1, wmbus_data)

    data_str(data, "mic", "Integrity", None, "CRC")
    decoder.output_data(data)
    return 1


@device(key="radian", name="RADIAN/RADIAN0 meter", modulation=FSK_PULSE_PCM, short_width=416, long_width=416,
        reset_limit=20000,
        fields=["model", "len", "control", "control_string", "header_variant", "receiver_id", "sender_id", "body_len",
                "body", "crc", "mic", "data", "model_version", "hardware_version", "firmware_version",
                "software_version", "temperature_C", "average_temperature_1h_C", "average_temperature_24h_C",
                "humidity", "average_humidity_1h", "average_humidity_24h", "switch", "counter_0", "counter_1"])
def radian_decode(decoder, bitbuffer):
    """RADIAN / RADIAN0 meter (rtl_433 issue #3408): FSK PCM 2400 baud, UART 8N2, CRC-16/KERMIT; the body wraps a
    wired M-Bus telegram decoded with the wireless M-Bus record parser."""
    events = 0
    aborts = 0
    fails = 0

    for row in range(bitbuffer.num_rows):
        # Need enough bits for sync tail plus a minimum UART frame.
        if bitbuffer.bits_per_row[row] < 36 + RADIAN_MIN_FRAME_BYTES * 11:
            aborts += 1
            continue

        ret = radian_decode_row(decoder, bitbuffer, row)
        if ret > 0:
            events += ret
        elif ret == DECODE_FAIL_MIC or ret == DECODE_FAIL_SANITY:
            fails += 1
        else:
            aborts += 1

    if events:
        return events
    if fails:
        return DECODE_FAIL_MIC
    if aborts:
        return DECODE_ABORT_EARLY
    return DECODE_ABORT_LENGTH
