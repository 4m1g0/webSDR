"""X10 sensor (Non-security devices).

Ported from rtl_433 src/devices/x10_rf.c (GPL-2.0-or-later), Copyright (C) 2015 Tommy Vestermark, Mods. by Dave Fleck 2021.
"""
from ..constants import DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_SANITY, OOK_PULSE_PPM
from ..output import data_make
from ..registry import device


@device(key="X10_RF", name="X10 RF", modulation=OOK_PULSE_PPM, short_width=562, long_width=1687, gap_limit=2200,
        reset_limit=6000, fields=["model", "channel", "id", "state", "data", "mic"])
def x10_rf_callback(decoder, bitbuffer):
    fn = "x10_rf_callback"
    b = bitbuffer.bb[1]

    known_const_bit_mask = (0x0B, 0x0B, 0x07, 0x07)
    known_const_bit_value = (0x00, 0x0B, 0x00, 0x07)

    if bitbuffer.bits_per_row[1] != 32:
        if bitbuffer.bits_per_row[1] != 0:
            decoder.logf(1, fn, "DECODE_ABORT_LENGTH, Received message length=%d", bitbuffer.bits_per_row[1])
        return DECODE_ABORT_LENGTH

    if (b[0] ^ b[1]) != 0xff or (b[2] ^ b[3]) != 0xff:
        decoder.logf(1, fn, "DECODE_FAIL_SANITY, b0=%02x b1=%02x b2=%02x b3=%02x", b[0], b[1], b[2], b[3])
        return DECODE_FAIL_SANITY

    for b_idx in range(4):
        b_test = known_const_bit_mask[b_idx] & b[b_idx]
        if b_test != known_const_bit_value[b_idx]:
            decoder.logf(1, fn, "DECODE_FAIL_SANITY, b0=%02x b1=%02x b2=%02x b3=%02x", b[0], b[1], b[2], b[3])
            return DECODE_FAIL_SANITY

    code = (b[0] << 24) | (b[1] << 16) | (b[2] << 8) | b[3]

    house_bits = [(b[0] & 0x80) >> 7, (b[0] & 0x40) >> 6, (b[0] & 0x20) >> 5, (b[0] & 0x10) >> 4]

    b_house_code = (~(house_bits[0] ^ house_bits[1]) & 0x01) << 3
    b_house_code |= (~house_bits[1] & 0x01) << 2
    b_house_code |= ((house_bits[1] ^ house_bits[2]) & 0x01) << 1
    b_house_code |= house_bits[3] & 0x01

    b_device_code = (b[0] & 0x04) << 1
    b_device_code |= (b[2] & 0x40) >> 4
    b_device_code |= (b[2] & 0x08) >> 2
    b_device_code |= (b[2] & 0x10) >> 4
    b_device_code = (b_device_code + 1) & 0xFF

    housecode = chr(b_house_code + ord('A'))

    state = int((b[2] & 0x20) == 0x00)

    event_str = "UNKNOWN"

    if (b[2] & 0x80) == 0x80:
        b_device_code = 0
        event_str = {0x98: "DIM", 0x88: "BRI", 0x90: "ALL LTS ON", 0x80: "ALL OFF"}.get(b[2], event_str)
    else:
        event_str = "ON" if state else "OFF"

    decoder.log_bitbuffer(1, fn, bitbuffer, "id=%s%d event_str=%s" % (housecode, b_device_code, event_str))

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "X10-RF",
        "id", "", DATA_INT, b_device_code,
        "channel", "", DATA_STRING, housecode,
        "state", "State", DATA_STRING, event_str,
        "data", "Data", DATA_FORMAT, "%08x", DATA_INT, code,
        "mic", "Integrity", DATA_STRING, "PARITY"))
    return 1
