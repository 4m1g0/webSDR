"""Baldr HCS528ARF Pool Thermometer sensor (works with the Baldr HCS015T2H display station).

Ported from rtl_433 src/devices/baldr_hcs528arf.c (GPL-2.0-or-later), Copyright (C) 2025 Bruno OCTAU, Christian W.
Zuckschwerdt, @endmarsfr.

OOK PCM, Manchester, inverted and reflected, the message is repeated 10 times (very similar to Rainpoint HCS012ARF, 11
bytes instead of 10). Layout before reflect: ``SS II II II II FB FF TT TF FF CC`` (sync 0xa5, 32 bit sensor id, flags
incl. low battery, 12 bit temperature in Fahrenheit x10, additive checksum).
"""
from ..bit_util import add_bytes, f32, reflect_bytes
from ..bitbuffer import BitBuffer
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, OOK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="baldr_hcs528arf", name="Baldr HCS528ARF Pool Thermometer sensor", modulation=OOK_PULSE_PCM,
        short_width=320, long_width=320, gap_limit=700, reset_limit=1000,
        fields=["model", "id", "battery_ok", "temperature_F"])
def baldr_hcs528arf_decode(decoder, bitbuffer):
    fn = "baldr_hcs528arf_decode"
    decoded = BitBuffer()

    # Find repeats
    row = bitbuffer.find_repeated_row(4, 179)
    if row < 0:
        return DECODE_ABORT_EARLY
    if bitbuffer.bits_per_row[row] > 179:
        return DECODE_ABORT_LENGTH

    bitbuffer.manchester_decode(row, 0, decoded, 11 * 2 * 8)
    decoded.invert()
    b = decoded.bb[0]
    reflect_bytes(b, 11)
    decoder.log_bitrow(2, fn, b, 88, "MSG")

    if b[0] != 0xa5:  # Header sync word
        decoder.logf(2, fn, "Wrong Sync Word %02x expected 0xa5", b[0])
        return DECODE_ABORT_EARLY

    # Checksum
    total = add_bytes(b[1:], 9)  # header not part of the sum
    if (total & 0xff) != b[10]:
        decoder.logf(2, fn, "Checksum failed %04x vs %04x", b[10], total)
        return DECODE_FAIL_MIC

    id_ = b[4] << 24 | b[3] << 16 | b[2] << 8 | b[1]  # little endian
    bat_low = (b[5] & 0x02) >> 1
    temp_raw = (b[8] & 0x0F) << 8 | b[7]  # little endian
    temp_f = f32(temp_raw * f32(0.1))

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Baldr-HCS528ARF",
        "id", "", DATA_FORMAT, "%08x", DATA_INT, id_,
        "battery_ok", "Battery", DATA_INT, int(not bat_low),
        "temperature_F", "Temperature", DATA_FORMAT, "%.1f F", DATA_DOUBLE, temp_f,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
