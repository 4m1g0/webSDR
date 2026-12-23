"""LaCrosse/StarMeteo/Conrad TX35 and TX29 protocol (generic LaCrosse "IT+" decoder).

Ported from rtl_433 src/devices/lacrosse_tx35.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.

LaCrosse/StarMeteo/Conrad TX35DTH-IT, TFA Dostmann 30.3155 Temperature/Humidity Sensors, TX29-IT, TFA 30.3159.IT
Temperature Sensors, TX25U at 915 MHz. Found at 868240000Hz.
Frame: preamble 0xaa, sync 0x2dd4, model nibble 9, 6 bit id, new battery, BCD temperature *10 + 40, weak battery,
humidity (0x6a = no humidity sensor, 0x7d = second probe temperature channel), crc8 (poly 0x31 init 0x00).
This decoder synchronizes on 1010 1000 1011 0111 0101 0010 01-- (A8 B7 52 4-).
"""
from ..bit_util import crc8, f32
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

LACROSSE_TX29_NOHUMIDSENSOR = 0x6a  # Sensor do not support humidity
LACROSSE_TX25_PROBE_FLAG = 0x7d  # Humidity flag to indicate probe temperature channel
LACROSSE_TX29_MODEL = 29  # Model number
LACROSSE_TX35_MODEL = 35

_FIELDS = ["model", "id", "battery_ok", "newbattery", "temperature_C", "humidity", "mic"]


def lacrosse_it(decoder, bitbuffer, device29or35):
    # 4 bits of preamble, sync word 2dd4, sensor model 9: 24 bit
    preamble = bytes([0xa2, 0xdd, 0x49])
    events = 0
    for row in range(bitbuffer.num_rows):
        # Validate message and reject it as fast as possible : check for preamble
        start_pos = bitbuffer.search(row, 0, preamble, 24)
        if start_pos >= bitbuffer.bits_per_row[row]:
            continue  # DECODE_ABORT_EARLY
        decoder.logf(1, "lacrosse_it", "LaCrosse TX29/35 detected, buffer is %d bits length, device is TX%d",
                     bitbuffer.bits_per_row[row], device29or35)
        # remove preamble and keep only five octets
        b = bytearray(6)
        bitbuffer.extract_bytes(row, start_pos + 20, b, 40)
        r_crc = b[4]
        c_crc = crc8(b, 4, 0x31, 0x00)
        if r_crc != c_crc:
            decoder.logf(1, "lacrosse_it", "LaCrosse TX29/35 bad CRC: calculated %02x, received %02x", c_crc, r_crc)
            continue  # DECODE_FAIL_MIC
        # message "envelope" has been validated, start parsing data
        sensor_id = ((b[0] & 0x0f) << 2) | (b[1] >> 6)
        temp_c = f32(f32((10 * (b[1] & 0x0f) + 1 * ((b[2] >> 4) & 0x0f)) + f32(f32(0.1) * (b[2] & 0x0f))) - 40.0)
        new_batt = (b[1] >> 5) & 1
        battery_low = b[3] >> 7
        humidity = b[3] & 0x7f
        if humidity == LACROSSE_TX29_NOHUMIDSENSOR or humidity == LACROSSE_TX25_PROBE_FLAG:
            if humidity == LACROSSE_TX25_PROBE_FLAG:
                sensor_id += 0x40  # Change ID to distinguish between the main and probe channels
            data = data_make(
                "model", "", DATA_COND, device29or35 == 29, DATA_STRING, "LaCrosse-TX29IT",
                "model", "", DATA_COND, device29or35 != 29, DATA_STRING, "LaCrosse-TX35DTHIT",
                "id", "", DATA_INT, sensor_id,
                "battery_ok", "Battery", DATA_INT, int(not battery_low),
                "newbattery", "NewBattery", DATA_INT, new_batt,
                "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
                "mic", "Integrity", DATA_STRING, "CRC")
        else:
            data = data_make(
                "model", "", DATA_COND, device29or35 == 29, DATA_STRING, "LaCrosse-TX29IT",
                "model", "", DATA_COND, device29or35 != 29, DATA_STRING, "LaCrosse-TX35DTHIT",
                "id", "", DATA_INT, sensor_id,
                "battery_ok", "Battery", DATA_INT, int(not battery_low),
                "newbattery", "NewBattery", DATA_INT, new_batt,
                "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
                "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
                "mic", "Integrity", DATA_STRING, "CRC")
        decoder.output_data(data)
        events += 1
    return events


@device(key="lacrosse_tx29", name="LaCrosse TX29IT, TFA Dostmann 30.3159.IT Temperature sensor",
        modulation=FSK_PULSE_PCM, short_width=55, long_width=55, reset_limit=4000, fields=_FIELDS)
def lacrossetx29_callback(decoder, bitbuffer):
    return lacrosse_it(decoder, bitbuffer, LACROSSE_TX29_MODEL)


@device(key="lacrosse_tx35", name="LaCrosse TX35DTH-IT, TFA Dostmann 30.3155 Temperature/Humidity sensor",
        modulation=FSK_PULSE_PCM, short_width=105, long_width=105, reset_limit=4000, fields=_FIELDS)
def lacrossetx35_callback(decoder, bitbuffer):
    return lacrosse_it(decoder, bitbuffer, LACROSSE_TX35_MODEL)
