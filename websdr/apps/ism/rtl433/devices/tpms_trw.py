"""TRW TPMS Sensor (FCC-ID: GQ4-70T), OEM and Clone OEM models, OOK then FSK RF signals (used in Chrysler cars 2014-2022).

Ported from rtl_433 src/devices/tpms_trw.c (GPL-2.0-or-later), Copyright (C) 2025 Bruno OCTAU @ProfBoc75.

Data layout:

    Byte Position xx xx 0  1  2  3  4  5  6  7  8  9  10
    Sample OOK    00 01 5c 3e 52 85 2e 61 53 4b 0e 52 4
    Sample FSK    7f ff 5c 3e 52 85 2e 62 53 4b 0e 68 4
                   PRE  MM II II II II FN PP TT SS CC X

- PRE : 7FFF (FSK) or 0001 (OOK); M: Mode/Model; I: Sensor ID; F: Flag status; N: Seq number; P: Pressure PSI, scale 2.5;
  T: Temperature C, offset 50; S: Motion status; C: CRC-8/SMBUS poly 0x07 init 0x00; X: trailing nibble (0x4 OEM, 0x0 Clone)
"""
from ..bit_util import crc8, f32
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, FSK_PULSE_MANCHESTER_ZEROBIT,
                         OOK_PULSE_MANCHESTER_ZEROBIT)
from ..output import data_make
from ..registry import device

_PREAMBLE_OOK = b"\x00\x01"
_PREAMBLE_FSK = b"\x7f\xff"
_FIELDS = ["model", "type", "mode", "id", "flags", "alert", "seq_num", "pressure_PSI", "temperature_C", "motion_flags",
           "motion_status", "oem_model", "mic"]


def tpms_trw_decode(decoder, bitbuffer, type_):
    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY

    msg_len = bitbuffer.bits_per_row[0]
    if msg_len > 98:
        decoder.logf(1, "tpms_trw_decode", "Packet too long: %d bits", msg_len)
        return DECODE_ABORT_LENGTH

    pos = 0
    if type_ == 0:
        pos = bitbuffer.search(0, pos, _PREAMBLE_OOK, len(_PREAMBLE_OOK) * 8)
    if type_ == 1:
        pos = bitbuffer.search(0, pos, _PREAMBLE_FSK, len(_PREAMBLE_FSK) * 8)

    if pos >= bitbuffer.bits_per_row[0]:
        decoder.log(2, "tpms_trw_decode", "Preamble not found")
        return DECODE_ABORT_EARLY

    if pos + 8 * 11 > bitbuffer.bits_per_row[0]:
        decoder.log(2, "tpms_trw_decode", "Length check fail")
        return DECODE_ABORT_LENGTH

    b = bytearray(11)
    pos += 16
    if (msg_len - pos) < 81:
        decoder.logf(1, "tpms_trw_decode", "Packet too short: %d bits", msg_len)
        return DECODE_ABORT_LENGTH

    bitbuffer.extract_bytes(0, pos, b, 11 * 8)

    if crc8(b, 10, 0x07, 0x00):
        decoder.logf(1, "tpms_trw_decode", "CRC Error, expected: %02x", crc8(b, 9, 0x07, 0x00))
        return DECODE_FAIL_MIC
    decoder.log_bitrow(2, "tpms_trw_decode", b, 88, "MSG")

    mode = b[0]
    id_ = b[1] << 24 | b[2] << 16 | b[3] << 8 | b[4]
    flags = (b[5] & 0xF0) >> 4
    seq_num = b[5] & 0x0F
    pressure_raw = b[6]
    pressure_psi = f32(pressure_raw * f32(0.4))
    temp_raw = b[7]
    temperature_c = temp_raw - 50
    motion_flags = b[8]
    oem_model = (b[10] & 0xf0) >> 4

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "TRW",
        "type", "", DATA_STRING, "TPMS",
        "mode", "", DATA_FORMAT, "%02x", DATA_INT, mode,
        "id", "", DATA_FORMAT, "%08x", DATA_INT, id_,
        "flags", "Flags", DATA_FORMAT, "%01x", DATA_INT, flags,
        "alert", "Alert", DATA_COND, flags == 0x6 or flags == 0x9, DATA_STRING, "Pressure increase/decrease !",
        "seq_num", "Seq Num", DATA_INT, seq_num,
        "pressure_PSI", "Pressure", DATA_FORMAT, "%.1f PSI", DATA_DOUBLE, pressure_psi,
        "temperature_C", "Temperature", DATA_FORMAT, "%.0f C", DATA_DOUBLE, float(temperature_c),
        "motion_flags", "Motion flags", DATA_FORMAT, "%02x", DATA_INT, motion_flags,
        "motion_status", "Motion", DATA_STRING, "Parked" if motion_flags == 0x0e else "Moving",
        "oem_model", "OEM Model", DATA_COND, oem_model == 0x4, DATA_STRING, "OEM",
        "oem_model", "OEM Model", DATA_COND, oem_model == 0x0, DATA_STRING, "Clone",
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1


@device(key="tpms_trw_ook", name="TRW TPMS OOK OEM and Clone models", modulation=OOK_PULSE_MANCHESTER_ZEROBIT,
        short_width=52, long_width=52, reset_limit=150, fields=_FIELDS)
def tpms_trw_callback_ook(decoder, bitbuffer):
    return tpms_trw_decode(decoder, bitbuffer, 0)


@device(key="tpms_trw_fsk", name="TRW TPMS FSK OEM and Clone models", modulation=FSK_PULSE_MANCHESTER_ZEROBIT,
        short_width=52, long_width=52, reset_limit=150, fields=_FIELDS)
def tpms_trw_callback_fsk(decoder, bitbuffer):
    return tpms_trw_decode(decoder, bitbuffer, 1)
