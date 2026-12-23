"""Homelead HG9901 soil moisture/temp/light level sensor decoder.

Ported from rtl_433 src/devices/homelead_hg9901.c (GPL-2.0-or-later), Copyright (C) 2025 Boing <dhs.mobil@gmail.com>,
inonoob and Christian W. Zuckschwerdt <zany@triq.net>.

Also sold as Geevon T23033 / T230302, Dr.Meter, Royal Gardineer ZX8859-944 and others. OOK PWM 400/1200 us, inverted bits.
Data layout: ``PPPP IIII MM STT QQBBLL CC X`` (16 bit preamble 0xaa55 inverted, 16 bit ID, moisture, sign + 7 bit
temperature, sequence/battery/light level, 4 bit checksum, 0xf8 trailer).
"""
from ..bit_util import add_nibbles
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device

_PREAMBLE = bytes([0x55, 0xaa])
# Rough estimate of Lux values for light levels 0 - 8.
_LUX_ESTIMATE = (60, 200, 400, 600, 1000, 1500, 2800, 4500, 10000, -1, -1, -1, -1, -1, -1, -1)


@device(key="homelead_hg9901",
        name="Homelead HG9901 (Geevon, Dr.Meter, Royal Gardineer) soil moisture/temp/light level sensor",
        modulation=OOK_PULSE_PWM, short_width=432, long_width=1228, gap_limit=2000, reset_limit=4500,
        fields=["model", "id", "battery_ok", "battery_pct", "temperature_C", "moisture", "light_lvl", "light_lux",
                "sequence", "mic"])
def homelead_hg9901_decoder(decoder, bitbuffer):
    row = bitbuffer.find_repeated_row(1, 65)  # expected are 12 repeats but 1 is enough
    if row < 0:
        return DECODE_ABORT_EARLY  # no good row found

    # Check that bits_per_row is 65 or a few bits more
    row_len = bitbuffer.bits_per_row[row]
    if row_len > 65 + 8:
        return DECODE_ABORT_EARLY  # wrong Data Length (must be 65)

    # Search preamble
    pos = bitbuffer.search(row, 0, _PREAMBLE, 16)
    if pos + 65 > row_len:
        return DECODE_ABORT_LENGTH  # preamble not found or packet truncated

    # Invert data
    bitbuffer.invert()

    b = bitbuffer.bb[row]

    # Nibble-wide checksum validation
    chk = (b[7] & 0xf0) >> 4
    sum_ = add_nibbles(b, 7) & 0x0f

    if sum_ != chk:
        return DECODE_FAIL_MIC  # Checksum mismatch

    id_ = (b[2] << 8) | b[3]
    moisture = b[4]
    t_sign = (b[5] & 0x80) >> 7
    temperature = b[5] & 0x7f
    sequence = (b[6] & 0xc0) >> 6
    batt_lvl = (b[6] & 0x30) >> 4
    light_lvl = b[6] & 0x0f
    light_lux = _LUX_ESTIMATE[light_lvl]

    if t_sign:
        temperature = 0 - temperature

    decoder.output_data(data_make(
        "model", "Model", DATA_STRING, "Homelead-HG9901",
        "id", "ID", DATA_FORMAT, "%04X", DATA_INT, id_,
        "battery_ok", "Battery", DATA_INT, int(batt_lvl > 1),  # Level 1 means "Low"
        "battery_pct", "Battery level", DATA_INT, 100 * batt_lvl // 3,
        "temperature_C", "Temperature", DATA_FORMAT, "%.0f C", DATA_DOUBLE, float(temperature),
        "moisture", "Moisture", DATA_FORMAT, "%d %%", DATA_INT, moisture,
        "light_lvl", "Light level", DATA_INT, light_lvl,
        "light_lux", "Light", DATA_FORMAT, "%d lux", DATA_INT, light_lux,
        "sequence", "TX Sequence", DATA_INT, sequence,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    bitbuffer.invert()  # FIXME (C): DEBUG, remove this once account_event() is fixed
    return 1
