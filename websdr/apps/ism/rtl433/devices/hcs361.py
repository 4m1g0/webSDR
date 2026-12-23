"""Microchip HCS361 KeeLoq Code Hopping Encoder based remotes.

Ported from rtl_433 src/devices/hcs361.c (GPL-2.0-or-later), Copyright (C) 2024 Ethan Halsall.

66 bits transmitted, LSB first (encrypted portion, serial number, button status S3 S0 S1 S2, battery low, 2 bit CRC).
Known devices: Leer OUTE_ELC (FCC ID KOBLEAR1XT), Marelli (KBRASTU15), Jeep / Chrysler remote.
PWM timings vary with the EEPROM flags TXWAK / BSEL (6 variants below, 2 of them PIWM).
"""
from ..bit_util import reverse8
from ..constants import (DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, DECODE_FAIL_SANITY,
                         OOK_PULSE_PIWM_DC, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device


def hcs361_decode(decoder, bitbuffer):
    if bitbuffer.num_rows < 2 or bitbuffer.bits_per_row[1] != 67:
        return DECODE_ABORT_LENGTH

    # sync
    if bitbuffer.bits_per_row[0] == 6 and bitbuffer.bb[0][0] != 0xfc:
        return DECODE_FAIL_SANITY
    # no sync, short header (real captures observed at this length always have row 0 == 0xfe)
    if bitbuffer.bits_per_row[0] == 7 and bitbuffer.bb[0][0] != 0xfe:
        return DECODE_FAIL_SANITY
    # no sync
    if bitbuffer.bits_per_row[0] == 12:
        preamble = (bitbuffer.bb[0][0] << 8) | bitbuffer.bb[0][1]
        if preamble != 0xaaa0 and preamble != 0xfff0:  # PIWM modulation / PWM modulation
            return DECODE_FAIL_SANITY

    # Second row is data
    b = bitbuffer.bb[1]

    # No need to decode/extract values for simple test
    if (b[0] == 0xff and b[1] == 0xff and b[2] == 0xff and b[3] == 0xff and b[4] == 0xff and b[5] == 0xff
            and b[6] == 0xff and b[7] == 0xff):
        decoder.log(2, "hcs361_decode", "DECODE_FAIL_SANITY data all 0xff")
        return DECODE_FAIL_SANITY

    crc = 0
    crc_bat_low = 0
    actual_crc = (b[8] >> 5) & 0x3

    for i in range(65):
        bit = b[i // 8] >> (7 - (i % 8))
        crc_bit = ((crc >> 1) ^ bit) & 0x1

        # datasheet recommends checking the final crc bit for bat low flag if it is flipped
        if i == 64:
            crc_bit_bat_low = ((crc >> 1) ^ ~bit) & 0x1
            crc_bat_low = crc_bit_bat_low | (((crc_bit_bat_low ^ crc) << 1) & 0x2)

        crc = crc_bit | (((crc_bit ^ crc) << 1) & 0x2)

    if actual_crc != crc and actual_crc != crc_bat_low:
        return DECODE_FAIL_MIC

    # The transmission is LSB first, big endian.
    encrypted = (reverse8(b[3]) << 24) | (reverse8(b[2]) << 16) | (reverse8(b[1]) << 8) | reverse8(b[0])
    serial = (reverse8(b[7] & 0xf0) << 24) | (reverse8(b[6]) << 16) | (reverse8(b[5]) << 8) | reverse8(b[4])
    btn = b[7] & 0x0f
    btn_num = (btn & 0x08) | ((btn & 0x01) << 2) | (btn & 0x02) | ((btn & 0x04) >> 2)  # S3, S0, S1, S2
    battery_ok = int((b[8] & 0x80) == 0x80)

    # The 2-bit CRC above is inherently weak; reject an all-zero serial as an additional filter.
    if serial == 0:
        decoder.log(2, "hcs361_decode", "DECODE_FAIL_SANITY serial all 0x00")
        return DECODE_FAIL_SANITY

    encrypted_str = "%08X" % encrypted
    serial_str = "%08X" % serial

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Microchip-HCS361",
        "id", "", DATA_STRING, serial_str,
        "battery_ok", "Battery", DATA_INT, battery_ok,
        "button", "Button", DATA_INT, btn_num,
        "encrypted", "", DATA_STRING, encrypted_str,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1


_FIELDS = ["model", "id", "battery_ok", "button", "encrypted", "mic"]

# PWM Mode: TXWAK 0, BSEL 0. TE: (min: 260us), (avg: 400us), (max: 620us)
device(key="hcs361_txwak_0_bsel_0",
       name="Microchip HCS361 KeeLoq Hopping Encoder based remotes (-f 315.1M) (Sync, 833 bit/s)",
       modulation=OOK_PULSE_PWM, short_width=400, long_width=800, gap_limit=1200, reset_limit=7200, tolerance=140,
       sync_width=4000, fields=_FIELDS)(hcs361_decode)

# PWM Mode: TXWAK 0, BSEL 1. TE: (min: 130us), (avg: 200us), (max: 310us)
device(key="hcs361_txwak_0_bsel_1",
       name="Microchip HCS361 KeeLoq Hopping Encoder based remotes (-f 315.1M) (Sync, 1667 bit/s)",
       modulation=OOK_PULSE_PWM, short_width=200, long_width=400, gap_limit=600, reset_limit=13600, tolerance=70,
       sync_width=2000, fields=_FIELDS)(hcs361_decode)

# PWM Mode: TXWAK 1, BSEL 0. TE: (min: 130us), (avg: 200us), (max: 310us)
device(key="hcs361_txwak_1_bsel_0",
       name="Microchip HCS361 KeeLoq Hopping Encoder based remotes (-f 315.1M) (No Sync, 833 bit/s)",
       modulation=OOK_PULSE_PWM, short_width=200, long_width=400, gap_limit=1200, reset_limit=6800, tolerance=140,
       fields=_FIELDS)(hcs361_decode)

# PWM Mode: TXWAK 1, BSEL 1. TE: (min: 65us), (avg: 100us), (max: 155us)
device(key="hcs361_txwak_1_bsel_1",
       name="Microchip HCS361 KeeLoq Hopping Encoder based remotes (-f 315.1M) (No Sync, 1667 bit/s)",
       modulation=OOK_PULSE_PWM, short_width=100, long_width=200, gap_limit=600, reset_limit=6600, tolerance=70,
       fields=_FIELDS)(hcs361_decode)

# VPWM Mode: BSEL 0. TE: (min: 260us), (avg: 400us), (max: 620us)
device(key="hcs361_vpwm_1_bsel_0",
       name="Microchip HCS361 KeeLoq Hopping Encoder based remotes (-f 315.1M) (PIWM, 2500 bit/s)",
       modulation=OOK_PULSE_PIWM_DC, short_width=400, long_width=800, gap_limit=4000, reset_limit=45600,
       tolerance=140, sync_width=4000, fields=_FIELDS)(hcs361_decode)

# VPWM Mode: BSEL 1. TE: (min: 130us), (avg: 200us), (max: 310us)
device(key="hcs361_vpwm_1_bsel_1",
       name="Microchip HCS361 KeeLoq Hopping Encoder based remotes (-f 315.1M) (PIWM, 5000 bit/s)",
       modulation=OOK_PULSE_PIWM_DC, short_width=200, long_width=400, gap_limit=2000, reset_limit=45200,
       tolerance=70, sync_width=2000, fields=_FIELDS)(hcs361_decode)
