"""Schrader TPMS protocols (schraeder, EG53MA4, SMD3MA4, NIS315G3, MRXBC5A4).

Ported from rtl_433 src/devices/schraeder.c (GPL-2.0-or-later), Copyright (C) 2016 Benjamin Larsson and 2017 Christian
W. Zuckschwerdt <zany@triq.net>; EG53MA4 contributed by Leonardo Hamada (hkazu), SMD3MA4 by RonNiles (3039 variant by
MotorvateDIY), MRXBC5A4 by Ilias Daradimos.
"""
from ..bit_util import add_bytes, crc8, f32
from ..bitbuffer import BitBuffer
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, DECODE_FAIL_SANITY, OOK_PULSE_MANCHESTER_ZEROBIT,
                         OOK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="schraeder", name="Schrader TPMS", modulation=OOK_PULSE_MANCHESTER_ZEROBIT, short_width=120,
        long_width=0, reset_limit=480, fields=["model", "type", "id", "flags", "pressure_kPa", "temperature_C", "mic"])
def schraeder_decode(decoder, bitbuffer):
    b = bytearray(8)

    # Reject wrong amount of bits
    if bitbuffer.bits_per_row[0] != 68:
        return DECODE_ABORT_LENGTH

    # Shift the buffer 4 bits to remove the sync bits
    bitbuffer.extract_bytes(0, 4, b, 64)

    # Calculate the crc
    if b[7] != crc8(b, 7, 0x07, 0xf0):
        return DECODE_FAIL_MIC

    # Get data
    serial_id = (b[1] & 0x0F) << 24 | b[2] << 16 | b[3] << 8 | b[4]
    flags = (b[0] & 0x0F) << 4 | b[1] >> 4
    pressure = b[5] * 25  # mbar/hectopascal
    temperature = b[6] - 50  # deg C

    id_str = "%07X" % serial_id
    flags_str = "%02x" % flags

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Schrader",
        "type", "", DATA_STRING, "TPMS",
        "flags", "", DATA_STRING, flags_str,
        "id", "ID", DATA_STRING, id_str,
        "pressure_kPa", "Pressure", DATA_FORMAT, "%.1f kPa", DATA_DOUBLE, f32(pressure * f32(0.1)),
        "temperature_C", "Temperature", DATA_FORMAT, "%.0f C", DATA_DOUBLE, float(temperature),
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1


@device(key="schrader_EG53MA4", name="Schrader TPMS EG53MA4, Saab, Opel, Vauxhall, Chevrolet",
        modulation=OOK_PULSE_MANCHESTER_ZEROBIT, short_width=123, long_width=0, reset_limit=300,
        fields=["model", "type", "id", "flags", "pressure_kPa", "temperature_F", "mic"])
def schrader_EG53MA4_decode(decoder, bitbuffer):
    b = bytearray(10)

    # Check for incorrect number of bits received
    if bitbuffer.bits_per_row[0] != 120:
        return DECODE_ABORT_LENGTH

    # Discard the first 40 bits
    bitbuffer.extract_bytes(0, 40, b, 80)

    # No need to decode/extract values for simple test: check serial flags pressure temperature value not zero
    if not b[1] and not b[2] and not b[4] and not b[5] and not b[7] and not b[8]:
        decoder.log(2, "schrader_EG53MA4_decode", "DECODE_FAIL_SANITY data all 0x00")
        return DECODE_FAIL_SANITY

    # Calculate the checksum
    checksum = add_bytes(b, 9) & 0xff
    if checksum != b[9]:
        return DECODE_FAIL_MIC

    # Get data
    serial_id = (b[4] << 16) | (b[5] << 8) | b[6]
    flags = (b[0] << 24) | (b[1] << 16) | (b[2] << 8) | b[3]
    pressure = b[7] * 25  # mbar
    temperature = b[8]  # degree Fahrenheit
    id_str = "%06X" % serial_id
    flags_str = "%08x" % flags

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Schrader-EG53MA4",
        "type", "", DATA_STRING, "TPMS",
        "flags", "", DATA_STRING, flags_str,
        "id", "ID", DATA_STRING, id_str,
        "pressure_kPa", "Pressure", DATA_FORMAT, "%.1f kPa", DATA_DOUBLE, f32(pressure * f32(0.1)),
        "temperature_F", "Temperature", DATA_FORMAT, "%.1f F", DATA_DOUBLE, float(temperature),
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1


NUM_BITS_PREAMBLE = 36
NUM_BITS_DATA = 38  # 1 fixed bit + 3 flags + 24 id + 8 pressure + 2 checksum
NUM_BITS_TOTAL_MIN = NUM_BITS_PREAMBLE // 2 + 2 * NUM_BITS_DATA
NUM_BITS_TOTAL_MAX = NUM_BITS_PREAMBLE + 2 * NUM_BITS_DATA + 8
SCHRADER_SMD3MA4 = 1
SCHRADER_NIS315G3 = 2


def schrader_SMD3MA4_family_decode(decoder, bitbuffer, model):
    """Shared by schrader_SMD3MA4 and schrader_NIS315G3: wire-format identical, only the pressure scale and model
    name differ."""
    fn = "schrader_SMD3MA4_family_decode"
    # full preamble is 0xF5555555E, this is its last 16 bits
    preamble_pattern = bytes([0x55, 0x5e])

    # Reject wrong length, with margin of error for a short preamble or extra bits at the end
    if bitbuffer.bits_per_row[0] < NUM_BITS_TOTAL_MIN or bitbuffer.bits_per_row[0] >= NUM_BITS_TOTAL_MAX:
        return DECODE_ABORT_LENGTH

    # Find the preamble tail, keeping its last two (fixed) bits as the start of the data
    bitpos = bitbuffer.search(0, 0, preamble_pattern, 16)
    bitpos += 14
    if bitpos + NUM_BITS_DATA * 2 > bitbuffer.bits_per_row[0]:
        return DECODE_ABORT_EARLY

    # Check and decode the Manchester bits
    decoded = BitBuffer()
    ret = bitbuffer.manchester_decode(0, bitpos, decoded, NUM_BITS_DATA)
    if ret != bitpos + NUM_BITS_DATA * 2:
        decoder.log(2, fn, "invalid Manchester data")
        return DECODE_FAIL_MIC
    decoded.invert()
    b = decoded.bb[0]

    # reject all-zero data
    if not b[0] and not b[1] and not b[2] and not b[3]:
        decoder.log(2, fn, "DECODE_FAIL_SANITY data all 0x00")
        return DECODE_FAIL_SANITY

    # Checksum: add all 2-bit groups (including the fixed leading 1-bit) modulo 4, expect 1
    sum_ = 0
    for i in range(5):
        sum_ += ((b[i] >> 0) & 0x3) + ((b[i] >> 2) & 0x3) + ((b[i] >> 4) & 0x3) + ((b[i] >> 6) & 0x3)
    if (sum_ & 0x3) != 1:
        decoder.log(2, fn, "checksum failed")
        return DECODE_FAIL_MIC

    # 1FFFSSSS SSSSSSSS SSSSSSSS SSSSPPPP PPPPXX..
    flags = (b[0] & 0x70) >> 4
    serial_id = ((b[0] & 0x0f) << 20) | (b[1] << 12) | (b[2] << 4) | (b[3] >> 4)
    pressure = ((b[3] & 0x0f) << 4) | (b[4] >> 4)

    # normal driving is flags == 0x7
    flag_learn = flags == 0x0
    flag_alarm = flags == 0x3
    flag_wakeup = flags == 0x5

    id_str = "%06X" % serial_id

    pressure_scale = f32(0.2)  # SCHRADER_SMD3MA4
    if model != SCHRADER_SMD3MA4:
        pressure_scale = f32(0.25)  # SCHRADER_NIS315G3

    decoder.output_data(data_make(
        "model", "", DATA_COND, model == SCHRADER_SMD3MA4, DATA_STRING, "Schrader-SMD3MA4",
        "model", "", DATA_COND, model == SCHRADER_NIS315G3, DATA_STRING, "Schrader-NIS315G3",
        "type", "", DATA_STRING, "TPMS",
        "id", "ID", DATA_STRING, id_str,
        "flags", "Flags", DATA_INT, flags,
        "learn", "Learn", DATA_COND, flag_learn, DATA_INT, 1,
        "alarm", "Alarm", DATA_COND, flag_alarm, DATA_INT, 1,
        "wakeup", "Wakeup", DATA_COND, flag_wakeup, DATA_INT, 1,
        "pressure_PSI", "Pressure", DATA_FORMAT, "%.1f PSI", DATA_DOUBLE, f32(pressure * pressure_scale),
        "mic", "Integrity", DATA_STRING, "PARITY"))
    return 1


_SMD3MA4_FIELDS = ["model", "type", "id", "flags", "learn", "alarm", "wakeup", "pressure_PSI", "mic"]


@device(key="schrader_SMD3MA4", name="Schrader TPMS SMD3MA4 (Subaru)", modulation=OOK_PULSE_PCM, short_width=120,
        long_width=120, reset_limit=480, fields=_SMD3MA4_FIELDS)
def schrader_SMD3MA4_decode(decoder, bitbuffer):
    return schrader_SMD3MA4_family_decode(decoder, bitbuffer, SCHRADER_SMD3MA4)


@device(key="schrader_NIS315G3",
        name="Schrader TPMS MRXNIS315G3, 3039 (Infiniti, Nissan, Renault), aka Redi-Sensor SE10001HP/SE10001HPR",
        modulation=OOK_PULSE_PCM, short_width=120, long_width=120, reset_limit=480, fields=_SMD3MA4_FIELDS)
def schrader_NIS315G3_decode(decoder, bitbuffer):
    return schrader_SMD3MA4_family_decode(decoder, bitbuffer, SCHRADER_NIS315G3)


@device(key="schrader_MRXBC5A4", name="Schrader TPMS MRXBC5A4 (BMW)", modulation=OOK_PULSE_MANCHESTER_ZEROBIT,
        short_width=123, long_width=0, reset_limit=800,
        fields=["model", "type", "id", "flags", "sleep", "pressure_kPa", "temperature_C", "mic"])
def schrader_MRXBC5A4_decode(decoder, bitbuffer):
    fn = "schrader_MRXBC5A4_decode"
    b = bytearray(6)

    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY

    # Check for incorrect number of bits received
    if bitbuffer.bits_per_row[0] != 61:
        return DECODE_ABORT_LENGTH

    # Verify the fixed 16-bit wake+sync+start prefix instead of assuming it
    sync_pattern = bytes([0x7f, 0xff])
    if bitbuffer.search(0, 0, sync_pattern, 16) != 0:
        decoder.log(2, fn, "sync pattern not found")
        return DECODE_ABORT_EARLY

    # Discard the first 16 bits (wake + sync + start)
    bitbuffer.extract_bytes(0, 16, b, 46)

    # b[0]: FFFIIIII, b[1], b[2]: IIIIIIII, b[3]: IIIPPPPP, b[4]: PPPPCCTT, b[5]: TTTTTTxx
    serial_id = ((b[0] & 0x1f) << 19) | (b[1] << 11) | (b[2] << 3) | (b[3] >> 5)

    # Check serial value not zero or all ones
    if serial_id == 0 or serial_id == 0xFFFFFF:
        decoder.log(2, fn, "DECODE_FAIL_SANITY data all 0x00")
        return DECODE_FAIL_SANITY

    # Verify 2-bit integrity check (C1C2) over the 35-bit payload (III+PPP+CC):
    # C1C2 = (even_ones + 2*n - 1) mod 4, the payload spans bits 3-37 of the extracted 46-bit data.
    even_ones = 0
    n = 0
    for i in range(3, 38):
        bit = (b[i // 8] >> (7 - (i % 8))) & 1
        if bit:
            n += 1
            if (i - 3) % 2 == 0:
                even_ones += 1
    c1c2 = (even_ones + 2 * n - 1) & 0x3
    c1 = (b[4] >> 3) & 1
    c2 = (b[4] >> 2) & 1
    if c1c2 != ((c1 << 1) | c2):
        return DECODE_FAIL_MIC

    flags = (b[0] >> 5) & 0x7
    pressure = ((b[3] & 0x1f) << 4) | (b[4] >> 4)
    temperature = ((b[4] & 0x03) << 5) | (b[5] >> 3)

    # Plausibility bound on pressure and temperature as a second, independent filter.
    if pressure > 450 or temperature - 50 < -40 or temperature - 50 > 85:
        decoder.logf(2, fn, "implausible pressure/temperature: %u kPa, %d C", pressure, temperature - 50)
        return DECODE_FAIL_SANITY

    id_str = "%06X" % serial_id
    flags_str = "%01x" % flags

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Schrader-MRXBC5A4",
        "type", "", DATA_STRING, "TPMS",
        "flags", "", DATA_STRING, flags_str,
        "id", "ID", DATA_STRING, id_str,
        "pressure_kPa", "Pressure", DATA_FORMAT, "%.1f kPa", DATA_DOUBLE, f32(pressure * f32(1.0)),
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, float(temperature) - 50,
        "sleep", "Sleep", DATA_STRING, "True" if flags == 2 else "False",
        "mic", "Integrity", DATA_STRING, "PARITY"))
    return 1
