"""LaCrosse TX141-Bv2, TX141TH-Bv2, TX141-Bv3, TX141W, TX145wsdth sensor (also TFA 30.3221.02, 30.3222.02, ORIA WA50B ...).

Ported from rtl_433 src/devices/lacrosse_tx141x.c (GPL-2.0-or-later), Copyright (C) 2017 Robert Fraczkiewicz <aromring@gmail.com>,
changes by Andrew Rivett <veggiefrog@gmail.com>.

OOK modulated PWM with fixed period of 625 us for data bits, preambled by four long startbit pulses.
Data: [id] [id] [flags] [temp] [temp] [temp] [humi] [humi] [chk] [chk], digest 0x31, 0xf4, reflected.
TX141W/TX145wsdth: PRE5b ID19h BAT1b TEST?1b CH?2h TYPE4h TEMP_WIND12d HUM_DIR12d CHK8h, CRC-8 poly 0x31 init 0x00.
"""
from ..bit_util import crc8, f32, lfsr_digest8_reflect
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_OTHER, DECODE_FAIL_SANITY, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device

# Define the types of devices this file supports (uses expected bitlen)
LACROSSE_TX141B = 32
LACROSSE_TX141 = 37
LACROSSE_TX141TH = 40
LACROSSE_TX141BV3 = 33
LACROSSE_TX141W = 65


@device(key="lacrosse_tx141x", name="LaCrosse TX141-Bv2, TX141TH-Bv2, TX141-Bv3, TX141W, TX145wsdth, (TFA, ORIA) sensor",
        modulation=OOK_PULSE_PWM, short_width=208, long_width=417, sync_width=833, gap_limit=625, reset_limit=1700,
        fields=["model", "id", "channel", "battery_ok", "temperature_C", "humidity", "wind_avg_km_h", "wind_dir_deg",
                "test", "mic"])
def lacrosse_tx141x_decode(decoder, bitbuffer):
    bitbuffer.invert()
    # Find the most frequent data packet
    # reduce false positives, require at least 5 out of 12 or 3 of 4 repeats.
    r = bitbuffer.find_repeated_row(5 if bitbuffer.num_rows > 5 else 3, 32)
    if r < 0:
        # try again for TX141W/TX145wsdth, require at least 2 out of 3-7 repeats.
        r = bitbuffer.find_repeated_row(2, 64)
    # TX141TH has its own CRC, so a single passing row is enough, no repeats required.
    if r < 0 and bitbuffer.num_rows <= 4:
        for row in range(bitbuffer.num_rows):
            if (bitbuffer.bits_per_row[row] in (40, 41)
                    and lfsr_digest8_reflect(bitbuffer.bb[row], 4, 0x31, 0xf4) == bitbuffer.bb[row][4]):
                r = row
                break
    if r < 0:
        return DECODE_ABORT_LENGTH
    n = bitbuffer.bits_per_row[r]
    if n >= 64:
        device_ = LACROSSE_TX141W
    elif n > 41:
        return DECODE_ABORT_LENGTH
    elif n >= 41:
        if bitbuffer.num_rows > 12:
            return DECODE_ABORT_LENGTH  # false-positive with GT-WT03
        device_ = LACROSSE_TX141TH  # actually TX141TH-BV3
    elif n >= 40:
        device_ = LACROSSE_TX141TH
    elif n >= 37:
        device_ = LACROSSE_TX141
    elif n == 32:
        device_ = LACROSSE_TX141B
    else:
        device_ = LACROSSE_TX141BV3
    b = bitbuffer.bb[r]
    if device_ == LACROSSE_TX141W:
        pre = b[0] >> 3
        if pre != 0x01:
            return DECODE_ABORT_EARLY
        chk = crc8(b, 8, 0x31, 0x00)
        if chk:
            return DECODE_FAIL_MIC
        id_ = ((b[0] & 0x07) << 16) | (b[1] << 8) | b[2]
        battery_low = b[3] >> 7
        test = (b[3] & 0x40) >> 6
        channel = (b[3] & 0x30) >> 4
        type_ = b[3] & 0x0f
        temp_raw = (b[4] << 4) | (b[5] >> 4)
        humidity = ((b[5] & 0x0f) << 8) | b[6]
        if type_ == 1:
            temp_c = f32((temp_raw - 500) * f32(0.1))
            data = data_make(
                "model", "", DATA_STRING, "LaCrosse-TX141W",
                "id", "Sensor ID", DATA_FORMAT, "%05x", DATA_INT, id_,
                "channel", "Channel", DATA_FORMAT, "%01x", DATA_INT, channel,
                "battery_ok", "Battery", DATA_INT, int(not battery_low),
                "temperature_C", "Temperature", DATA_FORMAT, "%.2f C", DATA_DOUBLE, temp_c,
                "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
                "test", "Test?", DATA_INT, test,
                "mic", "Integrity", DATA_STRING, "CRC")
        elif type_ == 2:
            speed_kmh = f32(temp_raw * f32(0.1))
            # wind direction is in humidity field
            data = data_make(
                "model", "", DATA_STRING, "LaCrosse-TX141W",
                "id", "Sensor ID", DATA_FORMAT, "%05x", DATA_INT, id_,
                "channel", "Channel", DATA_FORMAT, "%01x", DATA_INT, channel,
                "battery_ok", "Battery", DATA_INT, int(not battery_low),
                "wind_avg_km_h", "Wind speed", DATA_FORMAT, "%.1f km/h", DATA_DOUBLE, speed_kmh,
                "wind_dir_deg", "Wind direction", DATA_INT, humidity,
                "test", "Test?", DATA_INT, test,
                "mic", "Integrity", DATA_STRING, "CRC")
        else:
            decoder.logf(1, "lacrosse_tx141x_decode", "unknown subtype: %d", type_)
            return DECODE_FAIL_OTHER
        decoder.output_data(data)
        return 1

    id_ = b[0]
    if device_ == LACROSSE_TX141TH:
        battery_low = b[1] >> 7
    else:  # LACROSSE_TX141 || LACROSSE_TX141BV3
        battery_low = int(not (b[1] >> 7))
    test = (b[1] & 0x40) >> 6
    channel = (b[1] & 0x30) >> 4
    temp_raw = ((b[1] & 0x0F) << 8) | b[2]
    temp_c = f32((temp_raw - 500) * f32(0.1))  # Temperature in C
    humidity = 0
    if device_ == LACROSSE_TX141TH:
        humidity = b[3]
    if (0 == id_ or (device_ == LACROSSE_TX141TH and (0 == humidity or humidity > 100))
            or temp_c < -40.0 or temp_c > 140.0):
        decoder.logf(1, "lacrosse_tx141x_decode", "data error, id: %d, humidity:%d, temp:%f", id_, humidity, temp_c)
        return DECODE_FAIL_SANITY
    test_s = "Yes" if test else "No"
    if device_ == LACROSSE_TX141B:
        data = data_make(
            "model", "", DATA_STRING, "LaCrosse-TX141B",
            "id", "Sensor ID", DATA_FORMAT, "%02x", DATA_INT, id_,
            "temperature_C", "Temperature", DATA_FORMAT, "%.2f C", DATA_DOUBLE, temp_c,
            "battery_ok", "Battery", DATA_INT, int(not battery_low),
            "test", "Test?", DATA_STRING, test_s)
    elif device_ == LACROSSE_TX141:
        data = data_make(
            "model", "", DATA_STRING, "LaCrosse-TX141Bv2",
            "id", "Sensor ID", DATA_FORMAT, "%02x", DATA_INT, id_,
            "channel", "Channel", DATA_INT, channel,
            "temperature_C", "Temperature", DATA_FORMAT, "%.2f C", DATA_DOUBLE, temp_c,
            "battery_ok", "Battery", DATA_INT, int(not battery_low),
            "test", "Test?", DATA_STRING, test_s)
    elif device_ == LACROSSE_TX141BV3:
        data = data_make(
            "model", "", DATA_STRING, "LaCrosse-TX141Bv3",
            "id", "Sensor ID", DATA_FORMAT, "%02x", DATA_INT, id_,
            "channel", "Channel", DATA_INT, channel,
            "battery_ok", "Battery", DATA_INT, int(not battery_low),
            "temperature_C", "Temperature", DATA_FORMAT, "%.2f C", DATA_DOUBLE, temp_c,
            "test", "Test?", DATA_STRING, test_s)
    else:
        # Digest check for TX141TH-Bv2
        if lfsr_digest8_reflect(b, 4, 0x31, 0xf4) != b[4]:
            decoder.logf(1, "lacrosse_tx141x_decode", "Checksum digest TX141TH failed")
            return DECODE_FAIL_MIC
        data = data_make(
            "model", "", DATA_STRING, "LaCrosse-TX141THBv2",
            "id", "Sensor ID", DATA_FORMAT, "%02x", DATA_INT, id_,
            "channel", "Channel", DATA_INT, channel,
            "battery_ok", "Battery", DATA_INT, int(not battery_low),
            "temperature_C", "Temperature", DATA_FORMAT, "%.2f C", DATA_DOUBLE, temp_c,
            "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
            "test", "Test?", DATA_STRING, test_s,
            "mic", "Integrity", DATA_STRING, "CRC")
    decoder.output_data(data)
    return 1
