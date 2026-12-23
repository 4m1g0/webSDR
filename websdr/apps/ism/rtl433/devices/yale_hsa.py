"""Yale HSA (Home Security Alarm) protocol, YES-Alarmkit.

Ported from rtl_433 src/devices/yale_hsa.c (GPL-2.0-or-later), Copyright (C) 2022 Christian W. Zuckschwerdt
<zany@triq.net>.
"""
from ..bit_util import add_bytes
from ..constants import DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, OOK_PULSE_PWM
from ..output import data_make
from ..registry import device


@device(key="yale_hsa", name="Yale HSA (Home Security Alarm), YES-Alarmkit", modulation=OOK_PULSE_PWM,
        short_width=850, long_width=1460, sync_width=5380, reset_limit=1500,
        fields=["model", "id", "stype", "state", "event", "mic"])
def yale_hsa_decode(decoder, bitbuffer):
    if bitbuffer.num_rows < 6:
        return DECODE_ABORT_EARLY

    msg = bytearray(6)
    row = 0
    while row < bitbuffer.num_rows:
        # Find one full message
        ok = 0
        i = 0
        while i < 6:
            if bitbuffer.bits_per_row[row] != 13:
                break  # wrong length
            b = bitbuffer.bb[row]
            if (b[0] & 0xf0) != 0x50:
                break  # wrong sync
            eom = b[0] & 0x08
            if (i < 5 and eom) or (i == 5 and not eom):
                break  # wrong end-of-message
            tmp = bytearray(1)
            bitbuffer.extract_bytes(row, 5, tmp, 8)
            msg[i] = tmp[0]
            if i == 5:
                ok = 1
            i += 1
            row += 1
        # Skip to end-of-message on error
        if not ok:
            while row < bitbuffer.num_rows:
                b = bitbuffer.bb[row]
                eom = b[0] & 0x08
                if eom:
                    break
                row += 1
            row += 1
            continue
        # Message found
        chk = add_bytes(msg, 6)
        if chk & 0xff:
            row += 1
            continue  # bad checksum

        id_ = (msg[0] << 8) | msg[1]
        stype = msg[2]
        state = msg[3]
        event = msg[4]

        decoder.output_data(data_make(
            "model", "", DATA_STRING, "Yale-HSA",
            "id", "", DATA_FORMAT, "%04x", DATA_INT, id_,
            "stype", "Sensor type", DATA_FORMAT, "%02x", DATA_INT, stype,
            "state", "State", DATA_FORMAT, "%02x", DATA_INT, state,
            "event", "Event", DATA_FORMAT, "%02x", DATA_INT, event,
            "mic", "Integrity", DATA_STRING, "CHECKSUM"))
        return 1
    return 0
