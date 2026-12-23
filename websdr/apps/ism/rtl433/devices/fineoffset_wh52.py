"""Fine Offset Electronics / Ecowitt WH52 3-in-1 Soil Moisture / Temperature / EC sensor.

Ported from rtl_433 src/devices/fineoffset_wh52.c (GPL-2.0-or-later), Copyright (C) 2026 Andreas Braunlich
<andreasbraunlich@gmail.com>.

FSK PCM, 58 us, preamble aa aa aa 2d d4, 24 byte payload:

    A2 II II II Bt tt MM rr rc cc cc Rr RR RR RR RR RR RR RR RR BB RR YY SS

(family 0xA2, 24 bit id, boost + temperature, moisture %, raw moisture, 20 bit EC, EC range, battery, CRC-8 poly 0x31 at
byte 22, byte sum at byte 23). The WH51 decoder ignores these frames (family byte differs).
"""
from ..bit_util import add_bytes, crc8, f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="fineoffset_wh52", name="Fine Offset Electronics / Ecowitt WH52 Soil Moisture/Temperature/EC Sensor",
        modulation=FSK_PULSE_PCM, short_width=58, long_width=58, reset_limit=5000,
        fields=["model", "id", "temperature_C", "moisture", "moisture_raw", "conductivity_uS_cm", "ec_range",
                "battery_ok", "battery_mV", "boost", "mic"])
def fineoffset_wh52_decode(decoder, bitbuffer):
    fn = "fineoffset_wh52_decode"
    preamble = bytes([0xAA, 0x2D, 0xD4])
    b = bytearray(24)

    # 24-byte payload = 192 bits, plus the sync; require a plausible row length
    if bitbuffer.bits_per_row[0] < 200:
        return DECODE_ABORT_LENGTH

    bit_offset = bitbuffer.search(0, 0, preamble, len(preamble) * 8) + len(preamble) * 8
    if bit_offset + len(b) * 8 > bitbuffer.bits_per_row[0]:
        decoder.log_bitbuffer(1, fn, bitbuffer, "short package. Header index: %u" % bit_offset)
        return DECODE_ABORT_LENGTH
    bitbuffer.extract_bytes(0, bit_offset, b, len(b) * 8)

    if b[0] != 0xa2:
        decoder.logf(1, fn, "Msg family unknown: 0x%02x", b[0])
        return DECODE_ABORT_EARLY

    # Byte 23 is a running sum of bytes 0..22
    if (add_bytes(b, 23) & 0xff) != b[23]:
        decoder.log_bitrow(1, fn, b, len(b) * 8, "Checksum error")
        return DECODE_FAIL_MIC
    # Byte 22 is a CRC-8 (poly 0x31, init 0x00) over bytes 0..21
    if crc8(b, 22, 0x31, 0) != b[22]:
        decoder.log_bitrow(1, fn, b, len(b) * 8, "CRC error")
        return DECODE_FAIL_MIC

    id_ = "%02x%02x%02x" % (b[1], b[2], b[3])

    boost = (b[4] & 0xe0) >> 5
    temp_raw = ((b[4] & 0x1f) << 8) | b[5]
    temp_c = f32(f32(temp_raw * f32(0.1)) - f32(40.0))
    moisture = b[6]
    moist_raw = ((b[8] & 0xf0) << 4) | b[7]  # 12-bit, per-unit scale
    ec_raw = ((b[8] & 0x0f) << 16) | (b[9] << 8) | b[10]
    ec_uscm = f32(f32(ec_raw) / f32(25.6))  # empirical calibration
    ec_range = b[11] >> 4  # auto-ranging gain indicator
    battery_mv = b[20] * 20  # 0.02 V/LSB, no offset (empirical)

    # Battery reported as a percentage of the usable ~1.3-1.6 V range (WH51 sibling breakpoints)
    batt_lvl = f32(f32(battery_mv - 1300) * f32(f32(1.0) / f32(300.0)))
    if batt_lvl < 0.0:
        batt_lvl = 0.0
    if batt_lvl > 1.0:
        batt_lvl = 1.0

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Fineoffset-WH52",
        "id", "ID", DATA_STRING, id_,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "moisture", "Moisture", DATA_FORMAT, "%u %%", DATA_INT, moisture,
        "moisture_raw", "Moisture raw", DATA_INT, moist_raw,
        "conductivity_uS_cm", "Conductivity", DATA_FORMAT, "%.0f uS/cm", DATA_DOUBLE, ec_uscm,
        "ec_range", "EC range", DATA_INT, ec_range,
        "battery_ok", "Battery level", DATA_DOUBLE, batt_lvl,
        "battery_mV", "Battery", DATA_FORMAT, "%d mV", DATA_INT, battery_mv,
        "boost", "Transmission boost", DATA_INT, boost,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
