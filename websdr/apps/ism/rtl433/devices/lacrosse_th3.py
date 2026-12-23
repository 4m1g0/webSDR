"""LaCrosse Technology View LTV-TH3, LTV-TH2 and LTV-TH2i Thermo/Hygro Sensor.

Ported from rtl_433 src/devices/lacrosse_th3.c (GPL-2.0-or-later), Copyright (C) 2020 Mike Bruski (AJ9X) <michael.bruski@gmail.com>.

Data bits are NRZ encoded, 104 us (TH3) or 107 us (TH2/2i).
    SYNC:32h ID:24h ?:4b SEQ:3b ?:1b TEMP:12d HUM:12d CHK:8h END:
CHK is CRC-8 poly 0x31 over 7 bytes following SYN, init 0x00 (TH3), 0xac (TH2) or 0xb2 (TH2i).
"""
from ..bit_util import crc8, f32
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="lacrosse_th3", name="LaCrosse Technology View LTV-TH Thermo/Hygro Sensor", modulation=FSK_PULSE_PCM,
        short_width=104, long_width=104, reset_limit=9600,
        fields=["model", "id", "battery_ok", "retransmit", "seq", "flags", "temperature_C", "humidity", "mic"])
def lacrosse_th_decode(decoder, bitbuffer):
    preamble_pattern = bytes([0xd2, 0xaa, 0x2d, 0xd4])
    n = bitbuffer.bits_per_row[0]
    # TH3 ~256 bits per packet, TH2 (107 us) ~286 bits
    if n < 156:
        decoder.logf(1, "lacrosse_th_decode", "Packet too short: %d bits", n)
        return DECODE_ABORT_LENGTH
    elif n > 290:
        decoder.logf(1, "lacrosse_th_decode", "Packet too long: %d bits", n)
        return DECODE_ABORT_LENGTH
    else:
        decoder.logf(1, "lacrosse_th_decode", "packet length: %d", n)
        model_num = 3 if n < 280 else 2
    offset = bitbuffer.search(0, 0, preamble_pattern, len(preamble_pattern) * 8)
    if offset >= bitbuffer.bits_per_row[0]:
        decoder.log(1, "lacrosse_th_decode", "Sync word not found")
        return DECODE_ABORT_EARLY
    offset += len(preamble_pattern) * 8
    b = bytearray(12)
    bitbuffer.extract_bytes(0, offset, b, 8 * 8)
    # failing the CRC checks indicates the packet is corrupt <OR> this is not a LTV-TH sensor
    chk3 = crc8(b, 8, 0x31, 0x00)
    chk2 = crc8(b, 8, 0x31, 0xac)
    chk2i = crc8(b, 8, 0x31, 0xb2)
    if chk3 != 0 and chk2 != 0 and chk2i != 0:
        decoder.log(1, "lacrosse_th_decode", "CRC failed!")
        return DECODE_FAIL_MIC
    id_ = (b[0] << 16) | (b[1] << 8) | b[2]
    flags = b[3] & 0x31  # masks off seq bits and known flag bits
    batt_low = (b[3] & 0x80) >> 7
    retrans = (b[3] & 0x40) >> 6
    seq = (b[3] & 0x0e) >> 1
    raw_temp = b[4] << 4 | ((b[5] & 0xf0) >> 4)
    humidity = ((b[5] & 0x0f) << 8) | b[6]
    temp_c = f32((raw_temp - 400) * f32(0.1))
    if humidity < 0 or humidity > 100 or temp_c < -50 or temp_c > 70:
        return DECODE_FAIL_SANITY
    decoder.output_data(data_make(
        "model", "", DATA_COND, model_num == 3, DATA_STRING, "LaCrosse-TH3",
        "model", "", DATA_COND, model_num != 3, DATA_STRING, "LaCrosse-TH2",
        "id", "Sensor ID", DATA_FORMAT, "%06x", DATA_INT, id_,
        "battery_ok", "Battery", DATA_INT, int(not batt_low),
        "retransmit", "Retransmit", DATA_COND, retrans, DATA_INT, retrans,
        "seq", "Sequence", DATA_INT, seq,
        "flags", "unknown", DATA_COND, flags, DATA_INT, flags,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
