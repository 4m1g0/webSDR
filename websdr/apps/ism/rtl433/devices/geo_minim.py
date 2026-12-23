"""GEO minim+ energy monitor (868.29 MHz, 40 kbps FSK PCM): current sensor and display unit.

Ported from rtl_433 src/devices/geo_minim.c (GPL-2.0-or-later), Copyright (C) 2022 Lawrence Rust, lvr at softsystem
dot co dot uk.

Packet layout: 24 bit preamble of alternating 0s and 1s, 2 sync bytes 0x7b 0xb9, 3 byte header, 1 byte packet length
(0x05 sensor, 0x2a display), data bytes, CRC16.
The display date/time is normalised like C ``mktime`` does (done here with ``datetime`` arithmetic).
"""
from datetime import datetime, timedelta

from ..bit_util import crc16
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

# packet type magic numbers
MLEN_DISPLAY = 0x2a
MLEN_CT = 0x05


def geo_minim_ct_sensor_decode(decoder, bitbuffer, buf, len_):
    """GEO minim+ current sensor. Data format: ID:24h VA:13d 3x UP:24d CRC:16h."""
    if buf[3] != 5:
        decoder.log_bitrow(1, "geo_minim_ct_sensor_decode", buf, 8 * len_,
                           "Incorrect length. Expected payload of 5 got %u bytes" % len_)
        return DECODE_ABORT_LENGTH

    if len_ != 11:
        decoder.log_bitrow(1, "geo_minim_ct_sensor_decode", buf, 8 * len_,
                           "Incorrect length. Expected packet 11 got %u bytes" % len_)
        return DECODE_ABORT_LENGTH

    id_ = "%02X%02X%02X" % (buf[0], buf[1], buf[2])

    # Uptime in ~8 second intervals
    uptime_raw = (buf[6] << 16) + (buf[7] << 8) + buf[8]
    uptime_s = 8 * uptime_raw

    # Bytes 4 & 5 appear to be the instantaneous VA x10.
    va = 10 * (buf[5] + ((buf[4] & 0x0f) << 8))
    if buf[4] & 0x40:
        va += 5

    # TODO (C): what are the flag bits in buf[4] (0x30)? Battery OK, Fault?
    flags4 = buf[4] & ~0x4f & 0xFFFFFFFF

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "GEO-minimCT",
        "id", "", DATA_STRING, id_,
        "power_VA", "Power", DATA_FORMAT, "%u VA", DATA_INT, va,
        "flags4", "Flags", DATA_COND, flags4 != 0x30, DATA_FORMAT, "%#x", DATA_INT, flags4,
        "uptime_s", "Uptime", DATA_INT, uptime_s,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1  # Message successfully decoded


def geo_minim_display_decode(decoder, bitbuffer, buf, len_):
    """GEO minim+ display. Data format: ID:24h PWR:15d 1x 64x WH:11d 5x 64x 48x MIN:8d HRS:8d DAYS:16d 96x CRC:16h."""
    zeroes = bytes(8)
    aaes = bytes([0xaa] * 5)
    trailer = bytes([0xaa, 0xff, 0xff, 0, 0, 0, 0, 0xaa, 0xff, 0xaa, 0xaa, 0])

    if buf[3] != 42:
        decoder.log_bitrow(1, "geo_minim_display_decode", buf, 8 * len_,
                           "Incorrect length. Expected payload of 42 got %u bytes" % len_)
        return DECODE_ABORT_LENGTH

    if len_ != 48:
        decoder.log_bitrow(1, "geo_minim_display_decode", buf, 8 * len_,
                           "Incorrect length. Expected 48, got %u bytes" % len_)
        return DECODE_ABORT_LENGTH

    # Report unexpected values
    if bytes(buf[6:6 + 8]) != zeroes:
        decoder.log_bitrow(1, "geo_minim_display_decode", buf[6:], 8 * 8, "Nonzero @6")
    if bytes(buf[16:16 + 8]) != zeroes:
        decoder.log_bitrow(1, "geo_minim_display_decode", buf[16:], 8 * 8, "Nonzero @16")
    if bytes(buf[24:24 + 5]) != aaes:
        decoder.log_bitrow(1, "geo_minim_display_decode", buf[24:], 8 * 5, "Not 0xaa @24")
    if buf[29] != 0x00:
        decoder.logf(1, "geo_minim_display_decode", "Expected 0x00 but got %#x @29", buf[29])
    if bytes(buf[34:34 + 12]) != trailer:
        decoder.log_bitrow(1, "geo_minim_display_decode", buf[34:], 8 * 12, "Bad trailer @34")

    id_ = "%02X%02X%02X" % (buf[0], buf[1], buf[2])

    # Instantaneous power: 300W => 60: 1 = 5W
    watts = 5 * (buf[4] + ((buf[5] & 0x7f) << 8))
    # TODO (C): what is bit7?
    flags5 = buf[5] & ~0x7f & 0xFFFFFFFF

    # Energy: 480W => 8/min: 1 = 0.06kWm = 0.001kWh
    wh = buf[14] + ((buf[15] & 0x7) << 8)
    # TODO (C): what are bits 3..7 ? 0x40 normally, Battery OK, Fault?
    flags15 = buf[15] & ~0x7 & 0xFFFFFFFF

    # Date/time @30..33; day 0 = 1/1/2007; normalise the date like mktime()
    t = datetime(2007, 1, 1) + timedelta(days=buf[30] + (buf[31] << 8), hours=buf[32] & 0x1f, minutes=buf[33] & 0x3f)
    now = "%04d-%02d-%02d %02d:%02d" % (t.year, t.month, t.day, t.hour, t.minute)

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "GEO-minimDP",
        "id", "", DATA_STRING, id_,
        "power_W", "Power", DATA_FORMAT, "%u W", DATA_INT, watts,
        "energy_kWh", "Energy", DATA_FORMAT, "%.3f kWh", DATA_DOUBLE, wh * 0.001,
        "clock", "Clock", DATA_STRING, now,
        "flags5", "Flags5", DATA_COND, flags5 != 0, DATA_FORMAT, "%#x", DATA_INT, flags5,
        "flags15", "Flags15", DATA_COND, flags15 != 0x40, DATA_FORMAT, "%#x", DATA_INT, flags15,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1  # Message successfully decoded


@device(key="geo_minim", name="GEO minim+ energy monitor", modulation=FSK_PULSE_PCM, short_width=24, long_width=24,
        reset_limit=3000,
        fields=["model", "id", "power_VA", "flags4", "uptime_s", "power_W", "energy_kWh", "clock", "flags5",
                "flags15", "mic"])
def minim_decode(decoder, bitbuffer):
    # preamble and sync can be aaaa7bb9 or 55557bb9
    preamble1 = bytes([0xaa, 0xaa, 0x7b, 0xb9])
    preamble2 = bytes([0x55, 0x55, 0x7b, 0xb9])
    preamble_len = 8 * len(preamble1)

    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_LENGTH

    row = 0  # we expect only one row

    # Search preamble+sync, try alternative
    bitpos = bitbuffer.search(row, 0, preamble1, preamble_len) + preamble_len
    if bitpos >= bitbuffer.bits_per_row[row]:
        bitpos = bitbuffer.search(row, 0, preamble2, preamble_len) + preamble_len
    if bitpos >= bitbuffer.bits_per_row[row]:
        decoder.log_bitbuffer(3, "minim_decode", bitbuffer, "Sync not found")
        return DECODE_ABORT_EARLY

    bits = bitbuffer.bits_per_row[row]

    # Extract frame header
    hdr_len = 4
    hdr_bits = hdr_len * 8
    if bitpos + hdr_bits >= bits:
        return DECODE_ABORT_LENGTH

    bits -= bitpos
    buf = bytearray(128)
    bitbuffer.extract_bytes(row, bitpos, buf, hdr_bits)

    # Determine frame type based on packet length
    data_length = buf[3]
    if data_length != MLEN_DISPLAY and data_length != MLEN_CT:
        decoder.logf(1, "minim_decode", "Unknown header %02x%02x%02x%02x", buf[0], buf[1], buf[2], buf[3])
        return DECODE_ABORT_EARLY

    bytes_ = bits // 8
    maxlen = len(buf)
    if bytes_ > maxlen:
        decoder.logf(1, "minim_decode", "Too big: %u > %u max bytes", bits // 8, maxlen)
        bytes_ = maxlen

    # Check offset to crc16 using data_len @ header[3]
    crc_len = hdr_len + buf[3]
    if crc_len + 2 > bytes_:
        decoder.logf(1, "minim_decode", "Truncated - got %u of %u bytes", bytes_, crc_len + 2)
        return DECODE_FAIL_SANITY

    # Extract byte-aligned data
    tail = bytearray(maxlen - hdr_len)
    bitbuffer.extract_bytes(row, bitpos + hdr_bits, tail, (bytes_ - hdr_len) * 8)
    buf[hdr_len:] = tail

    # Message Integrity Check
    crc = crc16(buf, crc_len, 0x8005, 0)
    crc_rcvd = (buf[crc_len] << 8) | buf[crc_len + 1]
    if crc != crc_rcvd:
        decoder.log_bitrow(1, "minim_decode", buf, (crc_len + 2) * 8,
                           "Bad CRC. Expected %04X got %04X" % (crc, crc_rcvd))
        return DECODE_FAIL_MIC

    if data_length == MLEN_DISPLAY:
        return geo_minim_display_decode(decoder, bitbuffer, buf, bytes_)
    if data_length == MLEN_CT:
        return geo_minim_ct_sensor_decode(decoder, bitbuffer, buf, bytes_)

    return DECODE_FAIL_SANITY
