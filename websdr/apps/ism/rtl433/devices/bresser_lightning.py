"""Bresser Lightning outdoor sensor, PN 7009976.

Ported from rtl_433 src/devices/bresser_lightning.c (GPL-2.0-or-later), Copyright (C) 2023 The rtl_433 Project.
"""
from ..bit_util import lfsr_digest16
from ..constants import (DATA_COND, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

SENSOR_TYPE_LIGHTNING = 9


@device(key="bresser_lightning", name="Bresser lightning", modulation=FSK_PULSE_PCM, short_width=124,
        long_width=124, reset_limit=25000,
        fields=["model", "id", "startup", "battery_ok", "storm_dist_km", "strike_count", "unknown1", "unknown2"])
def bresser_lightning_decode(decoder, bitbuffer):
    fn = "bresser_lightning_decode"
    preamble_pattern = bytes([0xaa, 0xaa, 0x2d, 0xd4])
    msg = bytearray(10)  # not 25

    if bitbuffer.num_rows != 1 or bitbuffer.bits_per_row[0] < 112 or bitbuffer.bits_per_row[0] > 440:
        decoder.logf(2, fn, "bit_per_row %u out of range", bitbuffer.bits_per_row[0])
        return DECODE_ABORT_EARLY  # Unrecognized data

    start_pos = bitbuffer.search(0, 0, preamble_pattern, len(preamble_pattern) * 8)

    if start_pos >= bitbuffer.bits_per_row[0]:
        return DECODE_ABORT_LENGTH
    start_pos += len(preamble_pattern) * 8
    length = bitbuffer.bits_per_row[0] - start_pos
    if length < len(msg) * 8:
        decoder.logf(2, fn, "%u too short", length)
        return DECODE_ABORT_LENGTH  # message too short

    bitbuffer.extract_bytes(0, start_pos, msg, len(msg) * 8)
    decoder.log_bitrow(2, fn, msg, len(msg) * 8, "MSG")

    s_type = msg[6] >> 4
    chan = msg[6] & 0x07
    battery_low = (msg[5] & 0x08) >> 3
    nstartup = (msg[6] & 0x08) >> 3

    # data de-whitening
    for i in range(len(msg)):
        msg[i] ^= 0xaa
    decoder.log_bitrow(2, fn, msg, len(msg) * 8, "XOR")

    # LFSR-16 digest, generator 0x8810 key 0xabf9 with a final xor 0x899e
    chk = (msg[0] << 8) | msg[1]
    digest = lfsr_digest16(msg[2:], 8, 0x8810, 0xabf9)
    if (chk ^ digest) != 0x899e:
        decoder.logf(2, fn, "Digest check failed %04x vs %04x (%04x)", chk, digest, chk ^ digest)
        return DECODE_FAIL_MIC

    sensor_id = (msg[2] << 8) | msg[3]
    distance_km = msg[7]
    # Counter encoded as BCD with most significant digit counting up to 15! -> Maximum value: 1599
    count = (msg[4] >> 4) * 100 + (msg[4] & 0xf) * 10 + (msg[5] >> 4)
    unknown1 = ((msg[5] & 0x0f) << 8) | msg[6]
    unknown2 = (msg[8] << 8) | msg[9]

    # Sanity checks
    if s_type != SENSOR_TYPE_LIGHTNING or chan != 0:
        return DECODE_FAIL_SANITY

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Bresser-Lightning",
        "id", "", DATA_FORMAT, "%08x", DATA_INT, sensor_id,
        "startup", "Startup", DATA_COND, not nstartup, DATA_INT, int(not nstartup),
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "storm_dist_km", "Storm Distance", DATA_FORMAT, "%d km", DATA_INT, distance_km,
        "strike_count", "Strike Count", DATA_INT, count,
        "unknown1", "Unknown1", DATA_FORMAT, "%03x", DATA_INT, unknown1,
        "unknown2", "Unknown2", DATA_FORMAT, "%04x", DATA_INT, unknown2,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
