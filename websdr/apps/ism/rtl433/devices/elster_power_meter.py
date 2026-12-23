"""Elster/Honeywell R2S/REXU family power meters.

Ported from rtl_433 src/devices/elster_power_meter.c (GPL-2.0-or-later), Copyright (C) 2026 Benjamin Larsson.

Frequency hopping FSK meters (902.4-927.6 MHz). Type-1 frames (``elster_power_meter``) are Manchester coded and
whitened with 0x55 (LEN:8 FLAG SRC:32 DST:32 ... CRC-16/X-25); type-2 frames (``elster_power_meter2``) are plain FSK
PCM at 7 us/bit, whitened with 0xaa with a 16 bit length. Both decoders brute-force search every bit position for a
frame whose CRC-16/X-25 is valid.
"""
from ..bit_util import crc16lsb, f32
from ..bitbuffer import bitrow_get_byte
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, FSK_PULSE_MANCHESTER_ZEROBIT, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

ELSTER_MIN_LEN = 9  # at least LEN FLAG SRC(4) DST(4)
ELSTER_MAX_LEN = 200  # sanity bound; longest confirmed real frame is a 189-byte mesh neighbour table


@device(key="elster_power_meter", name="Elster/Honeywell R2S/REXU power meter",
        modulation=FSK_PULSE_MANCHESTER_ZEROBIT, short_width=28, long_width=28, reset_limit=3000,
        fields=["model", "id", "dst", "flags", "frame_type", "ctr", "cur_hour", "last_hour", "hourly_kWh",
                "reading_kWh", "data_raw", "mic"])
def elster_power_meter_decode(decoder, bitbuffer):
    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY

    row_bits = bitbuffer.bits_per_row[0]
    if row_bits < (ELSTER_MIN_LEN + 2) * 8:
        return DECODE_ABORT_LENGTH

    row = bitbuffer.bb[0]
    buf = bytearray(ELSTER_MAX_LEN + 2)
    found_pos = -1
    len_ = 0

    pos = 0
    while pos + (ELSTER_MIN_LEN + 2) * 8 <= row_bits:
        cand_len = bitrow_get_byte(row, pos) ^ 0x55
        if cand_len < ELSTER_MIN_LEN or cand_len > ELSTER_MAX_LEN:
            pos += 1
            continue
        if pos + (cand_len + 2) * 8 > row_bits:
            pos += 1
            continue
        for i in range(cand_len + 2):
            buf[i] = bitrow_get_byte(row, pos + i * 8) ^ 0x55
        chk = crc16lsb(buf, cand_len, 0x8408, 0xffff) ^ 0xffff
        chk_recv = buf[cand_len] | (buf[cand_len + 1] << 8)
        if chk == chk_recv:
            found_pos = pos
            len_ = cand_len
            break
        pos += 1

    if found_pos < 0:
        decoder.log(2, "elster_power_meter_decode", "CRC fail")
        return DECODE_FAIL_MIC

    flags = buf[1]
    src = (buf[2] << 24) | (buf[3] << 16) | (buf[4] << 8) | buf[5]
    dst = (buf[6] << 24) | (buf[7] << 16) | (buf[8] << 8) | buf[9]

    # Decimal strings: matches the meter's printed LAN ID and avoids a negative JSON int for addresses with the high bit.
    src_str = "%u" % src
    dst_str = "%u" % dst

    # "Beacon" template, see file doc comment.
    is_beacon = int(len_ == 40 and flags == 0x08 and dst == 0)

    # Raw DATA region (after LEN/FLAG/SRC/DST, before the CRC).
    data_len = len_ - 10
    data_raw = "".join("%02x" % buf[10 + i] for i in range(data_len))

    has_reading = 0
    meter_kwh = 0.0
    has_hourly = 0
    ctr = 0
    cur_hour = 0
    last_hour = 0
    hourly_str = ""

    # optional hourly-usage sub-command, only sent by plain meter reports, not mesh-routing packets
    if not (src & 0x80000000) and len_ - 1 > 15:
        cmd_start = 15
        cmd_len = buf[1 + cmd_start]
        if cmd_len == 0x33 and len_ - 1 >= cmd_start + 1 + cmd_len:
            c0 = 1 + cmd_start + 1  # offset of ``cmd`` inside buf
            cmd_id = buf[c0 + 1]
            if cmd_id == 0xce and cmd_len >= 10:
                ctr = buf[c0 + 2]
                cur_hour = (buf[c0 + 5] << 8) | buf[c0 + 6]
                last_hour = (buf[c0 + 7] << 8) | buf[c0 + 8]
                n_hours = buf[c0 + 9]
                if n_hours > 17:
                    n_hours = 17
                has_hourly = 1
                parts = []
                h = 0
                while h < n_hours and cmd_len >= 10 + 2 * (h + 1):
                    raw = (buf[c0 + 10 + 2 * h] << 8) | buf[c0 + 10 + 2 * h + 1]
                    parts.append(("," if h else "") + "%.2f" % f32(raw * f32(0.01)))
                    h += 1
                hourly_str = "".join(parts)
            # unconfirmed even by decode_pcap.py, the more careful reference dissector
            if cmd_id == 0xce and cmd_len >= 47:
                reading_raw = (buf[c0 + 44] << 16) | (buf[c0 + 45] << 8) | buf[c0 + 46]
                meter_kwh = f32(reading_raw)
                has_reading = 1

    data = data_make(
        "model", "", DATA_STRING, "Elster-PowerMeter",
        "id", "Meter ID", DATA_STRING, src_str,
        "dst", "Collector ID (LAN ID)", DATA_STRING, dst_str,
        "flags", "Flags", DATA_FORMAT, "%02x", DATA_INT, flags,
        "frame_type", "Frame Type", DATA_COND, is_beacon, DATA_STRING, "beacon",
        "ctr", "Counter", DATA_COND, has_hourly, DATA_INT, ctr,
        "cur_hour", "Current Hour", DATA_COND, has_hourly, DATA_INT, cur_hour,
        "last_hour", "Last Hour", DATA_COND, has_hourly, DATA_INT, last_hour,
        "hourly_kWh", "Hourly", DATA_COND, has_hourly, DATA_STRING, hourly_str,
        "reading_kWh", "Reading", DATA_COND, has_reading, DATA_FORMAT, "%.0f kWh", DATA_DOUBLE, float(meter_kwh),
        "data_raw", "Undecoded data", DATA_STRING, data_raw,
        "mic", "Integrity", DATA_STRING, "CRC",
        None)
    decoder.output_data(data)
    return 1


ELSTER2_MIN_LEN = 12  # at least LEN(2) ?(1) SRC(4) DST(4) ?(1)
ELSTER2_MAX_LEN = 200  # sanity bound; longest confirmed real frame is a 189-byte neighbour table
ELSTER2_NBR_MAX = 8  # sanity bound on the neighbour-table record count


@device(key="elster_power_meter2", name="Elster/Honeywell R2S/REXU power meter, type-2 frames",
        modulation=FSK_PULSE_PCM, short_width=7, long_width=7, reset_limit=4000,
        fields=["model", "id", "dst", "mesh", "msg", "nbr_ids", "data_raw", "mic"])
def elster_power_meter2_decode(decoder, bitbuffer):
    """Elster/Honeywell R2S/REXU power meter, type-2 frames, see issue #3618."""
    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY

    row_bits = bitbuffer.bits_per_row[0]
    if row_bits < (ELSTER2_MIN_LEN + 2) * 8:
        return DECODE_ABORT_LENGTH

    row = bitbuffer.bb[0]
    buf = bytearray(ELSTER2_MAX_LEN + 2)
    found_pos = -1
    len_ = 0

    pos = 0
    while pos + (ELSTER2_MIN_LEN + 2) * 8 <= row_bits:
        len_hi = bitrow_get_byte(row, pos) ^ 0xaa
        len_lo = bitrow_get_byte(row, pos + 8) ^ 0xaa
        cand_len = (len_hi << 8) | len_lo
        if cand_len < ELSTER2_MIN_LEN or cand_len > ELSTER2_MAX_LEN:
            pos += 1
            continue
        if pos + (cand_len + 2) * 8 > row_bits:
            pos += 1
            continue
        for i in range(cand_len + 2):
            buf[i] = bitrow_get_byte(row, pos + i * 8) ^ 0xaa
        # CRC covers the 16 bit LEN value itself (bytes[0:len]), not len+2
        chk = crc16lsb(buf, cand_len, 0x8408, 0xffff) ^ 0xffff
        chk_recv = buf[cand_len] | (buf[cand_len + 1] << 8)
        if chk == chk_recv:
            found_pos = pos
            len_ = cand_len
            break
        pos += 1

    if found_pos < 0:
        decoder.log(2, "elster_power_meter2_decode", "CRC fail")
        return DECODE_FAIL_MIC

    # buf[0:2]=LEN, buf[2]=const, buf[3:7]=SRC, buf[7:11]=DST, buf[11]=const (0x09)
    src = (buf[3] << 24) | (buf[4] << 16) | (buf[5] << 8) | buf[6]
    dst = (buf[7] << 24) | (buf[8] << 16) | (buf[9] << 8) | buf[10]
    src_str = "%u" % src
    dst_str = "%u" % dst

    is_mesh = int((src & 0x80000000) != 0)
    msg = -1
    if not is_mesh and len_ > 16:
        msg = buf[16]

    # Neighbour table: msg 0x57 or 0x7f, a record count at a fixed offset followed by that many 20 byte records.
    nbr_ids = ""
    if (msg == 0x57 or msg == 0x7f) and len_ > 30:
        n = buf[28]
        rec_start = 30 if msg == 0x57 else 29
        if 0 < n <= ELSTER2_NBR_MAX and rec_start + n * 20 <= len_:
            parts = []
            for i in range(n):
                o = rec_start + i * 20
                parts.append(("," if i else "") + "%02x%02x%02x%02x" % (buf[o], buf[o + 1], buf[o + 2], buf[o + 3]))
            nbr_ids = "".join(parts)

    # Raw DATA region (after LEN/?/SRC/DST/?, before the CRC).
    data_len = len_ - 12
    data_raw = "".join("%02x" % buf[12 + i] for i in range(data_len))

    msg_str = ""
    if msg >= 0:
        msg_str = "%02x" % msg

    data = data_make(
        "model", "", DATA_STRING, "Elster-PowerMeter2",
        "id", "Meter ID", DATA_STRING, src_str,
        "dst", "Collector ID (LAN ID)", DATA_STRING, dst_str,
        "mesh", "Mesh Frame", DATA_INT, is_mesh,
        "msg", "Message Class", DATA_COND, msg >= 0, DATA_STRING, msg_str,
        "nbr_ids", "Neighbour IDs", DATA_COND, nbr_ids != "", DATA_STRING, nbr_ids,
        "data_raw", "Undecoded data", DATA_STRING, data_raw,
        "mic", "Integrity", DATA_STRING, "CRC",
        None)
    decoder.output_data(data)
    return 1
