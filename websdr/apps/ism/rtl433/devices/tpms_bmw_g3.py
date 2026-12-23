"""BMW Gen2 and Gen3 TPMS.

Ported from rtl_433 src/devices/tpms_bmw_g3.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.
"""
from ..bit_util import crc16, f32
from ..bitbuffer import BitBuffer
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="tpms_bmwg3", name="BMW Gen2 and Gen3 TPMS", modulation=FSK_PULSE_PCM, short_width=52, long_width=52,
        reset_limit=160,
        fields=["model", "type", "id", "uid", "battery_ok", "pressure_kPa", "flags1", "flags2", "flags3", "msg",
                "mic"])
def tpms_bmwg3_decode(decoder, bitbuffer):
    decoded = BitBuffer()
    # preamble = 0xcccd
    preamble_pattern = bytes([0xcc, 0xcd])

    if bitbuffer.num_rows != 1:
        decoder.logf(2, "tpms_bmwg3_decode", "row error")
        return DECODE_ABORT_EARLY

    pos = bitbuffer.search(0, 0, preamble_pattern, 16)
    if pos >= bitbuffer.bits_per_row[0]:
        decoder.logf(1, "tpms_bmwg3_decode", "Preamble not found")
        return DECODE_ABORT_EARLY

    decoder.log_bitrow(1, "tpms_bmwg3_decode", bitbuffer.bb[0], bitbuffer.bits_per_row[0], "MSG")

    bitbuffer.differential_manchester_decode(0, pos + len(preamble_pattern) * 8, decoded, 88)  # 11 * 8

    decoder.log_bitrow(2, "tpms_bmwg3_decode", decoded.bb[0], decoded.bits_per_row[0], "DMC")

    # Based on the length decide if Gen2 (10 bytes, 81 bits) or Gen3 (11 bytes, 89 bits).
    msg_len = decoded.bits_per_row[0]
    is_gen2 = 0

    if 80 <= msg_len < 88:  # could be Gen2
        is_gen2 = 1
    if msg_len < 80:
        decoder.logf(2, "tpms_bmwg3_decode", "Too short")
        return DECODE_ABORT_LENGTH

    b = decoded.bb[0]

    if crc16(b, 11 - is_gen2, 0x1021, 0x0000):
        decoder.logf(1, "tpms_bmwg3_decode", "crc error, expected %02x%02x, calculated %04x", b[9 - is_gen2],
                     b[10 - is_gen2], crc16(b, 11 - is_gen2, 0x1021, 0x0000))
        return DECODE_FAIL_MIC  # crc mismatch

    if is_gen2:
        decoder.log(1, "tpms_bmwg3_decode", "BMW Gen 2 found")
    else:
        decoder.log(1, "tpms_bmwg3_decode", "BMW Gen 3 found")

    pressure_kpa = f32((b[4] - 43) * f32(2.5))
    temperature_c = float(b[5] - 40)
    flags1 = b[6]  # fixed value to 0xf8 could be Brand ID ?
    flags2 = b[7]  # Battery , pressure warning ?
    flags3 = b[8]  # fixed value to 0x03 could be Brand ID ?, useless with Gen2

    id_ = (b[0] << 24) | (b[1] << 16) | (b[2] << 8) | b[3]

    id_str = "%u" % id_

    if is_gen2:
        msg_str = "".join("%02x" % b[i] for i in range(10))
    else:
        msg_str = "".join("%02x" % b[i] for i in range(11))

    decoder.output_data(data_make(
        "model", "", DATA_COND, is_gen2, DATA_STRING, "BMW-GEN2",
        "model", "", DATA_COND, not is_gen2, DATA_STRING, "BMW-GEN3",
        "type", "", DATA_STRING, "TPMS",
        "id", "", DATA_FORMAT, "%u", DATA_INT, id_,
        "uid", "", DATA_STRING, id_str,  # unsigned id
        "pressure_kPa", "Pressure", DATA_FORMAT, "%.1f kPa", DATA_DOUBLE, pressure_kpa,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temperature_c,
        "flags1", "", DATA_FORMAT, "%08b", DATA_INT, flags1,
        "flags2", "", DATA_FORMAT, "%08b", DATA_INT, flags2,
        "flags3", "", DATA_COND, not is_gen2, DATA_FORMAT, "%08b", DATA_INT, flags3,
        "msg", "msg", DATA_STRING, msg_str,  # To remove after guess all tags
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
