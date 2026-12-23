"""Typhur Sync Gold meat thermometer probe (Dual/Quad variants).

Ported from rtl_433 src/devices/typhur_sync_gold.c (GPL-2.0-or-later), Copyright (C) 2026 Benjamin Larsson.

FSK_PCM at 12.5 us/bit, long 0xaa preamble, 16 bit sync word 0x5754, 24 byte payload:

    ID:24h ?:8h STATUS:8h ?:8h T1:16h T2:16h T3:16h T4:16h T5:16h AMBIENT:16h BATTERY:16h COUNTER:16h CRC:16h

CRC: CRC-16 poly 0x8005 init 0x0000 over the preceding 22 bytes.
"""
from ..bit_util import crc16, f32
from ..constants import DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_FAIL_MIC, FSK_PULSE_PCM
from ..output import data_make
from ..registry import device

TYPHUR_SYNC_GOLD_PAYLOAD_LEN = 24
_SYNC = b"\x57\x54"


@device(key="typhur_sync_gold", name="Typhur Sync Gold meat thermometer probe", modulation=FSK_PULSE_PCM,
        short_width=13, long_width=13, reset_limit=3000,
        fields=["model", "id", "in_base", "counter", "battery_V", "temperature_1_C", "temperature_2_C",
                "temperature_3_C", "temperature_4_C", "temperature_5_C", "ambient_C", "mic"])
def typhur_sync_gold_decode(decoder, bitbuffer):
    for row in range(bitbuffer.num_rows):
        pos = bitbuffer.search(row, 0, _SYNC, 16)
        if pos >= bitbuffer.bits_per_row[row]:
            continue
        pos += 16
        if bitbuffer.bits_per_row[row] - pos < TYPHUR_SYNC_GOLD_PAYLOAD_LEN * 8:
            continue

        b = bytearray(TYPHUR_SYNC_GOLD_PAYLOAD_LEN)
        bitbuffer.extract_bytes(row, pos, b, TYPHUR_SYNC_GOLD_PAYLOAD_LEN * 8)

        crc = crc16(b, 22, 0x8005, 0x0000)
        crc_recv = (b[22] << 8) | b[23]
        if crc != crc_recv:
            decoder.logf(1, "typhur_sync_gold_decode", "CRC invalid %04x != %04x", crc, crc_recv)
            continue

        id_ = (b[0] << 16) | (b[1] << 8) | b[2]
        in_base = int((b[4] & 0x08) != 0)
        c01 = f32(0.01)
        temp_1_c = f32((b[6] | (b[7] << 8)) * c01)
        temp_2_c = f32((b[8] | (b[9] << 8)) * c01)
        temp_3_c = f32((b[10] | (b[11] << 8)) * c01)
        temp_4_c = f32((b[12] | (b[13] << 8)) * c01)
        temp_5_c = f32((b[14] | (b[15] << 8)) * c01)
        ambient_c = f32((b[16] | (b[17] << 8)) * f32(0.1))
        battery_v = f32((b[18] | (b[19] << 8)) * c01)
        counter = b[20] | (b[21] << 8)

        decoder.output_data(data_make(
            "model", "", DATA_STRING, "Typhur-SyncGold",
            "id", "", DATA_FORMAT, "%06x", DATA_INT, id_,
            "in_base", "In base", DATA_INT, in_base,
            "counter", "Counter", DATA_INT, counter,
            "battery_V", "Battery", DATA_FORMAT, "%.2f V", DATA_DOUBLE, battery_v,
            "temperature_1_C", "Probe 1", DATA_FORMAT, "%.2f C", DATA_DOUBLE, temp_1_c,
            "temperature_2_C", "Probe 2", DATA_FORMAT, "%.2f C", DATA_DOUBLE, temp_2_c,
            "temperature_3_C", "Probe 3", DATA_FORMAT, "%.2f C", DATA_DOUBLE, temp_3_c,
            "temperature_4_C", "Probe 4", DATA_FORMAT, "%.2f C", DATA_DOUBLE, temp_4_c,
            "temperature_5_C", "Probe 5", DATA_FORMAT, "%.2f C", DATA_DOUBLE, temp_5_c,
            "ambient_C", "Ambient", DATA_FORMAT, "%.1f C", DATA_DOUBLE, ambient_c,
            "mic", "Integrity", DATA_STRING, "CRC"))
        return 1
    return DECODE_FAIL_MIC
