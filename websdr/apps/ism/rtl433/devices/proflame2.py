"""SmartFire Proflame 2 remote protocol.

Ported from rtl_433 src/devices/proflame2.c (GPL-2.0-or-later), Copyright (C) 2021 Christian W. Zuckschwerdt
<zany@triq.net>, based on protocol decode Copyright (C) 2020 johnellinwood.

Command bursts at 314.973 MHz, OOK, 2400 baud, a variant of Thomas Manchester encoding. A packet is 7 words of 13
bits (sync, guard bit, 8 data bits, padding bit, parity bit, end guard bit); payload: 3 serial bytes, 2 command bytes,
2 error detection bytes.
"""
from ..bit_util import parity8
from ..bitbuffer import BitBuffer, bitrow_get_bit
from ..constants import DATA_FORMAT, DATA_INT, DATA_STRING, OOK_PULSE_PCM
from ..output import data_make
from ..registry import device


def proflame2_mc(bitbuffer, row, start, out, out_len):
    """``out`` needs to be at least (bits / 26, usually 7) bytes long."""
    b = bitbuffer.bb[row]
    pos = start
    for f in range(out_len):
        if bitbuffer.bits_per_row[row] - pos < 26:
            return f
        # expect sync and start bit of "1110"
        sync = (bitrow_get_bit(b, pos + 0) << 3 | bitrow_get_bit(b, pos + 1) << 2
                | bitrow_get_bit(b, pos + 2) << 1 | bitrow_get_bit(b, pos + 3) << 0)
        pos += 4
        if sync != 0xe:
            return f

        decoded = BitBuffer()
        pos = bitbuffer.manchester_decode(row, pos, decoded, 11)
        if decoded.bits_per_row[0] != 11:
            return f

        # invert IEEE MC to G.E.T. MC
        data = decoded.bb[0][0] ^ 0xff
        flag = decoded.bb[0][1] ^ 0xe0

        pad = (flag >> 7) & 1
        par = (flag >> 6) & 1
        end = (flag >> 5) & 1

        if pad != (1 if f == 0 else 0):
            return f

        par_chk = parity8(data) ^ pad ^ par
        if par_chk:
            return f

        if end != 1:
            return f

        out[f] = data
    return out_len


@device(key="proflame2", name="SmartFire Proflame 2 remote control", modulation=OOK_PULSE_PCM, short_width=417,
        long_width=417, gap_limit=1000, reset_limit=6000,
        fields=["model", "id", "pilot", "light", "thermostat", "power", "front", "fan", "aux", "flame", "mic"])
def proflame2_decode(decoder, bitbuffer):
    for row in range(bitbuffer.num_rows):
        b = bytearray(7)
        ret = proflame2_mc(bitbuffer, row, 0, b, 7)

        if ret != 7:
            continue

        id_ = b[0] << 16 | b[1] << 8 | b[2]
        cmd1 = b[3]
        cmd2 = b[4]
        err1 = b[5]
        err2 = b[6]

        pilot = b[3] >> 7
        light = (b[3] & 0x70) >> 4
        thermostat = (b[3] & 0x02) >> 1
        power = b[3] & 0x01
        front = b[4] >> 7
        fan = (b[4] & 0x70) >> 4
        aux = (b[4] & 0x08) >> 3
        flame = b[4] & 0x07

        decoder.output_data(data_make(
            "model", "", DATA_STRING, "Proflame2-Remote",
            "id", "Id", DATA_FORMAT, "%06x", DATA_INT, id_,
            "cmd1", "Cmd1", DATA_FORMAT, "%02x", DATA_INT, cmd1,
            "cmd2", "Cmd2", DATA_FORMAT, "%02x", DATA_INT, cmd2,
            "err1", "Err1", DATA_FORMAT, "%02x", DATA_INT, err1,
            "err2", "Err2", DATA_FORMAT, "%02x", DATA_INT, err2,
            "pilot", "Pilot", DATA_INT, pilot,
            "light", "Light", DATA_INT, light,
            "thermostat", "Thermostat", DATA_INT, thermostat,
            "power", "Power", DATA_INT, power,
            "front", "Front", DATA_INT, front,
            "fan", "Fan", DATA_INT, fan,
            "aux", "Aux", DATA_INT, aux,
            "flame", "Flame", DATA_INT, flame,
            "mic", "Integrity", DATA_STRING, "CHECKSUM"))
        return 1
    return 0
