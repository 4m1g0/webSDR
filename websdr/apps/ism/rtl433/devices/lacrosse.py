"""LaCrosse TX Temperature / Humidity Sensor, TX5U rain gauge.

Ported from rtl_433 src/devices/lacrosse.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.
"""
from ..bit_util import f32
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, DECODE_FAIL_SANITY, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device

LACROSSE_TX_BITLEN = 44
LACROSSE_NYBBLE_CNT = 11


@device(key="lacrossetx", name="LaCrosse TX Temperature / Humidity Sensor, TX5U rain gauge", modulation=OOK_PULSE_PWM,
        short_width=550, long_width=1400, gap_limit=3000, reset_limit=8000, sync_width=0,
        fields=["model", "id", "temperature_C", "humidity", "rain_in", "rain_raw", "mic"])
def lacrossetx_decode(decoder, bitbuffer):
    events = 0
    result = 0

    for row in range(bitbuffer.num_rows):
        p_row = bitbuffer.bb[row]
        msg_nybbles = [0] * LACROSSE_NYBBLE_CNT
        rowlen = bitbuffer.bits_per_row[row]

        # Actual Packet should start with 0x0A and be 6 bytes; message is 44 bit, 11 x 4 bit nybbles.
        if rowlen != LACROSSE_TX_BITLEN:
            result = DECODE_ABORT_LENGTH
            continue
        if p_row[0] != 0x0a:
            result = DECODE_ABORT_EARLY
            continue

        # Move nybbles into a byte array. Compute parity at the same time.
        parity = 0
        for i in range(44):
            rbyte_no = i // 8
            rbit_no = 7 - (i % 8)
            mnybble_no = i // 4
            mbit_no = 3 - (i % 4)
            bit = 1 if (p_row[rbyte_no] & (1 << rbit_no)) else 0
            msg_nybbles[mnybble_no] |= bit << mbit_no
            # Check parity on three bytes of data value
            if 4 < mnybble_no < 8:
                parity += bit

        parity_bit = msg_nybbles[4] & 0x01
        parity += parity_bit

        # Validate Checksum (4 bits in last nybble)
        checksum = 0
        for i in range(10):
            checksum = (checksum + msg_nybbles[i]) & 0x0F

        if checksum != msg_nybbles[10] or (parity % 2 != 0):
            decoder.logf(2, "lacrossetx_decode", "LaCrosse TX Checksum/Parity error: Comp. %d != Recv. %d, Parity %d",
                         checksum, msg_nybbles[10], parity)
            result = DECODE_FAIL_MIC
            continue

        msg_type = msg_nybbles[2]
        sensor_id = ((msg_nybbles[3] << 3) + (msg_nybbles[4] >> 1)) & 0xFF
        msg_value_raw = (msg_nybbles[5] << 8) | (msg_nybbles[6] << 4) | msg_nybbles[7]
        msg_value = f32(f32(msg_nybbles[5] * 10 + msg_nybbles[6]) + f32(msg_nybbles[7] * f32(0.1)))
        msg_value_int = msg_nybbles[8] * 10 + msg_nybbles[9]

        # Check Repeated data values as another way of verifying message integrity.
        if msg_nybbles[5] != msg_nybbles[8] or msg_nybbles[6] != msg_nybbles[9]:
            decoder.logf(1, "lacrossetx_decode", "Sensor %02x, type: %d: message value mismatch int(%.1f) != %d?",
                         sensor_id, msg_type, msg_value, msg_value_int)
            result = DECODE_FAIL_SANITY
            continue

        if msg_type == 0x00:
            temp_c = f32(msg_value - 50.0)
            decoder.output_data(data_make(
                "model", "", DATA_STRING, "LaCrosse-TX",
                "id", "", DATA_INT, sensor_id,
                "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
                "mic", "Integrity", DATA_STRING, "PARITY"))
            events += 1
        elif msg_type == 0x0E:
            decoder.output_data(data_make(
                "model", "", DATA_STRING, "LaCrosse-TX",
                "id", "", DATA_INT, sensor_id,
                "humidity", "Humidity", DATA_COND, msg_value_raw != 0xff, DATA_FORMAT, "%.1f %%", DATA_DOUBLE,
                msg_value,
                "mic", "Integrity", DATA_STRING, "PARITY"))
            events += 1
        elif msg_type == 0x0A:
            rain_in = f32(msg_value_raw * f32(0.0105))
            decoder.output_data(data_make(
                "model", "", DATA_STRING, "LaCrosse-TX5U",
                "id", "", DATA_INT, sensor_id,
                "rain_in", "Total rain", DATA_FORMAT, "%.4f in", DATA_DOUBLE, rain_in,
                "rain_raw", "Raw rain", DATA_INT, msg_value_raw,
                "mic", "Integrity", DATA_STRING, "PARITY"))
            events += 1
        else:
            decoder.logf(1, "lacrossetx_decode", "Sensor %02x: Unknown Reading type %d, % 3.1f (%d)",
                         sensor_id, msg_type, msg_value, msg_value_int)

    if events:
        return events
    return result
