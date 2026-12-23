"""ERT Standard Consumption Message (SCM) sensors.

Ported from rtl_433 src/devices/ert_scm.c (GPL-2.0-or-later), Copyright (C) 2020 Benjamin Larsson.

96-bit Itron Standard Consumption Message protocol, see https://github.com/bemasher/rtlamr
Data layout:

    SAAA AAAA  AAAA AAAA  AAAA A
    iiR PPTT TTEE CCCC CCCC CCCC  CCCC CCCC  CCCC IIII  IIII IIII  IIII IIII  IIII XXXX XXXX XXXX  XXXX

S sync bit, A preamble, i ERT ID MSB, R reserved, P physical tamper, T ERT type, E encoder tamper, C consumption data,
I ERT ID LSB, X CRC (polynomial 0x6F63).
"""
from ..bit_util import crc16
from ..constants import (DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, DECODE_FAIL_SANITY,
                         OOK_PULSE_MANCHESTER_ZEROBIT)
from ..output import data_make
from ..registry import device


@device(key="ert_scm", name="ERT Standard Consumption Message (SCM)", modulation=OOK_PULSE_MANCHESTER_ZEROBIT,
        short_width=30, long_width=0, gap_limit=0, reset_limit=64,
        fields=["model", "id", "physical_tamper", "ert_type", "encoder_tamper", "consumption_data", "mic"])
def ert_scm_decode(decoder, bitbuffer):
    if bitbuffer.bits_per_row[0] != 96:
        return DECODE_ABORT_LENGTH

    b = bitbuffer.bb[0]

    # No need to decode/extract values for simple test
    # check id tamper type crc  value not all zero'ed
    if not b[0] and not b[1] and not b[2] and not b[3]:
        decoder.log(2, "ert_scm_decode", "DECODE_FAIL_SANITY data all 0x00")
        return DECODE_FAIL_SANITY

    if crc16(bytes(b[2:12]), 10, 0x6F63, 0):
        return DECODE_FAIL_MIC

    # Instead of detecting the preamble we rely on the CRC and extract the parameters from the back
    physical_tamper = (b[3] & 0xC0) >> 6
    ert_type = (b[3] >> 2) & 0x0F
    encoder_tamper = b[3] & 0x03
    consumption_data = (b[4] << 16) | (b[5] << 8) | b[6]
    ert_id = ((b[2] & 0x06) << 23) | (b[7] << 16) | (b[8] << 8) | b[9]

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "ERT-SCM",
        "id", "Id", DATA_INT, ert_id,
        "physical_tamper", "Physical Tamper", DATA_INT, physical_tamper,
        "ert_type", "ERT Type", DATA_INT, ert_type,
        "encoder_tamper", "Encoder Tamper", DATA_INT, encoder_tamper,
        "consumption_data", "Consumption Data", DATA_INT, consumption_data,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
