"""BMW Gen4-Gen5 TPMS and Audi TPMS Pressure Alert, multi-brand HUF/Beru, Continental, Schrader/Sensata, Audi.

Ported from rtl_433 src/devices/tpms_bmw.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.
"""
from ..bit_util import crc8, f32
from ..bitbuffer import BitBuffer
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="tpms_bmw",
        name="BMW Gen4-Gen5 TPMS and Audi TPMS Pressure Alert, multi-brand HUF/Beru, Continental, "
             "Schrader/Sensata, Audi",
        modulation=FSK_PULSE_PCM, short_width=25, long_width=25, reset_limit=100,
        fields=["model", "type", "id", "alert", "brand", "pressure_kPa", "temperature_C", "flags1", "flags2",
                "flags3", "msg", "mic"])
def tpms_bmw_decode(decoder, bitbuffer):
    decoded = BitBuffer()
    # preamble is aa59
    preamble_pattern = bytes([0xaa, 0x59])
    len_msg = 11  # default for BMW = 11, if Audi-Alert len_msg = 8
    flags1 = 0
    flags2 = 0
    flags3 = 0

    if bitbuffer.num_rows != 1:
        decoder.logf(2, "tpms_bmw_decode", "row error")
        return DECODE_ABORT_EARLY

    pos = bitbuffer.search(0, 0, preamble_pattern, len(preamble_pattern) * 8)
    if pos >= bitbuffer.bits_per_row[0]:
        decoder.logf(2, "tpms_bmw_decode", "Preamble not found")
        return DECODE_ABORT_EARLY

    decoder.log_bitrow(2, "tpms_bmw_decode", bitbuffer.bb[0], bitbuffer.bits_per_row[0], "MSG")

    bitbuffer.manchester_decode(0, pos + len(preamble_pattern) * 8, decoded, len_msg * 8)

    decoder.log_bitrow(2, "tpms_bmw_decode", decoded.bb[0], decoded.bits_per_row[0], "MC")

    if decoded.bits_per_row[0] < 88:
        # Check if Audi
        if decoded.bits_per_row[0] >= 64:
            len_msg = 8
        else:
            decoder.logf(1, "tpms_bmw_decode", "Too short")
            return DECODE_ABORT_LENGTH

    decoded.invert()  # MC Zerobit
    decoder.log_bitrow(2, "tpms_bmw_decode", decoded.bb[0], decoded.bits_per_row[0], "MC inverted")
    b = decoded.bb[0]
    if crc8(b, len_msg, 0x2f, 0xaa):
        decoder.logf(1, "tpms_bmw_decode", "crc error, expected %02x, calculated %02x", b[11],
                     crc8(b, len_msg, 0x2f, 0xaa))
        return DECODE_FAIL_MIC  # crc mismatch
    decoder.log(2, "tpms_bmw_decode", "BMW or Audi found")
    brand_id = b[0]  # 0x00 = Audi-Alert, 0x03 = HUF/Beru, 0x23 = Schrader/Sensata, 0x80 = Continental, 0x88 = Audi
    pressure_kpa = f32(b[5] * 2.45)
    temperature_c = b[6] - 52

    id_str = "%02x%02x%02x%02x" % (b[1], b[2], b[3], b[4])

    if len_msg == 11:
        flags1 = b[7]
        flags2 = b[8]
        flags3 = b[9]  # Nominal Pressure for brand HUF 0x03
        msg_str = "".join("%02x" % b[i] for i in range(11))
    else:
        msg_str = "".join("%02x" % b[i] for i in range(8))

    decoder.output_data(data_make(
        "model", "", DATA_COND, len_msg == 11, DATA_STRING, "BMW-GEN5",
        "model", "", DATA_COND, len_msg == 8, DATA_STRING, "Audi-PressureAlert",
        "type", "", DATA_STRING, "TPMS",
        "alert", "Alert", DATA_COND, len_msg == 8, DATA_STRING, "Alert Pressure increase/decrease !",
        "brand", "Brand", DATA_INT, brand_id,
        "id", "", DATA_STRING, id_str,
        "pressure_kPa", "Pressure", DATA_FORMAT, "%.1f kPa", DATA_DOUBLE, pressure_kpa,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, float(temperature_c),
        "flags1", "", DATA_COND, len_msg == 11, DATA_INT, flags1,
        "flags2", "", DATA_COND, len_msg == 11, DATA_INT, flags2,
        "flags3", "", DATA_COND, len_msg == 11, DATA_INT, flags3,
        "msg", "msg", DATA_STRING, msg_str,  # To remove after guess all tags
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
