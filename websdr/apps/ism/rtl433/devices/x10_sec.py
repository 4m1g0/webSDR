"""X10 Security sensor decoder.

Ported from rtl_433 src/devices/x10_sec.c (GPL-2.0-or-later), Copyright (C) 2018 Anthony Kava.
"""
from ..constants import (DATA_COND, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         DECODE_FAIL_SANITY, OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device

# code (b[2] & 0xfe) -> (event string, reads delay + tamper, reads tamper only)
_OPEN = "DOOR/WINDOW OPEN"
_CLOSED = "DOOR/WINDOW CLOSED"
_EVENTS = {
    0x00: _OPEN, 0x04: _OPEN, 0x40: _OPEN, 0x44: _OPEN,
    0x80: _CLOSED, 0x84: _CLOSED, 0xc0: _CLOSED, 0xc4: _CLOSED,
    0x06: "KEY-FOB ARM",
    0x0c: "MOTION TRIPPED", 0x4c: "MOTION TRIPPED",
    0x26: "KR18 PANIC",
    0x42: "KEY-FOB LIGHTS A ON",
    0x46: "KEY-FOB LIGHTS B ON",
    0x82: "SH624 SEC-REMOTE DISARM",
    0x86: "KEY-FOB DISARM",
    0x88: "KR15 PANIC",
    0x8c: "MOTION READY", 0xcc: "MOTION READY",
    0x98: "KR15 PANIC-3SECOND",
    0xc2: "KEY-FOB LIGHTS A OFF",
    0xc6: "KEY-FOB LIGHTS B OFF",
}


@device(key="x10_sec", name="X10 Security", modulation=OOK_PULSE_PPM, short_width=562, long_width=1687,
        gap_limit=2200, reset_limit=6000,
        fields=["model", "id", "code", "event", "delay", "battery_ok", "tamper", "mic"])
def x10_sec_callback(decoder, bitbuffer):
    fn = "x10_sec_callback"
    event_str = "UNKNOWN"
    delay = 0
    tamper = 0

    if bitbuffer.num_rows != 2:
        return DECODE_ABORT_EARLY

    if bitbuffer.bits_per_row[1] < 41:
        if bitbuffer.bits_per_row[1] != 0:
            decoder.logf(1, fn, "DECODE_ABORT_LENGTH, Received message length=%d", bitbuffer.bits_per_row[1])
        return DECODE_ABORT_LENGTH

    b = bitbuffer.bb[1]

    if (b[0] ^ b[1]) != 0x0f or (b[2] ^ b[3]) != 0xff:
        decoder.logf(1, fn, "DECODE_FAIL_SANITY, %02x %02x %02x %02x", b[0], b[1], b[2], b[3])
        return DECODE_FAIL_SANITY

    parity = b[0] ^ b[1] ^ b[2] ^ b[3] ^ b[4] ^ (b[5] & 0x80)
    parity = (parity >> 4) ^ (parity & 0xf)
    parity = (parity >> 2) ^ (parity & 0x3)
    parity = (parity >> 1) ^ (parity & 0x1)
    if parity:
        decoder.logf(1, fn, "DECODE_FAIL_MIC CRC Fail, %02x %02x %02x %02x %02x %02x",
                     b[0], b[1], b[2], b[3], b[4], b[5] & 0x80)
        return DECODE_FAIL_MIC

    battery_low = b[2] & 0x01

    code = b[2] & 0xfe
    if code in _EVENTS:
        event_str = _EVENTS[code]
        if event_str in (_OPEN, _CLOSED):
            delay = int(not (b[2] & 0x04))
            tamper = (b[2] & 0x40) >> 6
        elif event_str in ("MOTION TRIPPED", "MOTION READY"):
            tamper = (b[2] & 0x40) >> 6

    x10_id_str = "%02x%02x" % (b[0], b[4])
    x10_code_str = "%02x" % b[2]

    decoder.log_bitbuffer(1, fn, bitbuffer, "id=%02x%02x code=%02x event_str=%s" % (b[0], b[4], b[2], event_str))

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "X10-Security",
        "id", "Device ID", DATA_STRING, x10_id_str,
        "code", "Code", DATA_STRING, x10_code_str,
        "event", "Event", DATA_STRING, event_str,
        "delay", "Delay", DATA_COND, delay, DATA_INT, delay,
        "battery_ok", "Battery", DATA_COND, battery_low, DATA_INT, int(not battery_low),
        "tamper", "Tamper", DATA_COND, tamper, DATA_INT, tamper,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
