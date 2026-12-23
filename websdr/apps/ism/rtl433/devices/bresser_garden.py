"""Bresser SmartHome Garden set: soil moisture sensor, water timer valve and gateway (Baldr Homgar, RainPoint).

Ported from rtl_433 src/devices/bresser_garden.c (GPL-2.0-or-later), Copyright (C) 2024 Bruno OCTAU (@ProfBoc75),
Copyright (C) 2026 Mattias Jonsson (@mjonss).

433 MHz FSK PCM at 50 us/bit. Every frame is a 33 byte envelope (target id, source id, counter, message type,
length, sub-message, CRC-16 poly 0x1021 init 0xd636); the model is chosen from the device class (top byte of the
source id).
"""
from ..bit_util import crc16, f32, s8, s16
from ..constants import (DATA_ARRAY, DATA_COND, DATA_DATA, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING,
                         DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, DECODE_FAIL_SANITY,
                         FSK_PULSE_PCM)
from ..output import data_array, data_make
from ..registry import device

BRESSER_SOILMOISTURE = 0x47
BRESSER_WATERTIMER = 0x1f
BRESSER_GATEWAY = 0x01
BRESSER_UNKNOWN = 0x00


def _print_payload_hex(b, msg_length):
    """Sub-message payload (from byte 11) as lowercase hex, at most 20 bytes."""
    n = 20 if msg_length > 20 else msg_length
    return "".join("%02x" % b[11 + i] for i in range(n))


def _model(model_id):
    """The four conditional ``model`` entries of the C data_make calls (only the matching one survives)."""
    return ("model", "", DATA_COND, model_id == BRESSER_SOILMOISTURE, DATA_STRING, "Bresser-SoilMoisture",
            "model", "", DATA_COND, model_id == BRESSER_WATERTIMER, DATA_STRING, "Bresser-WaterTimer",
            "model", "", DATA_COND, model_id == BRESSER_GATEWAY, DATA_STRING, "Bresser-Gateway",
            "model", "", DATA_COND, model_id == BRESSER_UNKNOWN, DATA_STRING, "Bresser-Garden")


@device(key="bresser_garden",
        name="Bresser SmartHome Garden soil moisture and water timer valve (Baldr Homgar, RainPoint)",
        modulation=FSK_PULSE_PCM, short_width=50, long_width=50, reset_limit=10000,
        fields=["model", "id", "device_type", "sensor_number", "station_id", "target_id", "msg_counter",
                "temperature_F", "msg_name", "firmware", "moisture", "soil_rssi", "programme", "cycle_counter",
                "trigger", "mode", "duration_s", "remaining_s", "default_duration_s", "mist_run_s",
                "mist_interval_s", "stop_moisture", "flow_rate", "config_counter", "rf_channel", "gateway_time",
                "plans", "more_parts", "plan", "enabled", "irrigation", "start_hour", "start_minute", "day_mode",
                "weekday_mask", "water_limit_l", "water_usage_l", "unknown", "heartbeat_interval_s", "battery_ok",
                "battery_level", "acknowledgement", "msg_type", "msg_length", "msg", "mic"])
def bresser_garden_decode(decoder, bitbuffer):
    fn = "bresser_garden_decode"
    preamble_pattern = bytes([0xaa, 0xf3, 0xe9, 0x10, 0x5e, 0x51])
    b = bytearray(33)

    if bitbuffer.num_rows != 1:
        decoder.logf(1, fn, "Expected one row: %d", bitbuffer.num_rows)
        return DECODE_FAIL_SANITY
    msg_len = bitbuffer.bits_per_row[0]

    # The Soil Moisture Sensor prepends a long wake-up preamble (~1250 bits of 0xaa),
    # so its frames reach ~1520 bits; the Gateway/Water Timer frames are <= ~630.
    if msg_len > 2000:
        decoder.logf(1, fn, "Packet too long: %d bits", msg_len)
        return DECODE_ABORT_LENGTH

    offset = bitbuffer.search(0, 0, preamble_pattern, len(preamble_pattern) * 8)

    if offset >= msg_len:
        decoder.log(1, fn, "Sync word not found")
        return DECODE_ABORT_EARLY

    offset += len(preamble_pattern) * 8

    # guard AFTER skipping the preamble: we need a full 33-byte frame (264 bits) past it
    if (msg_len - offset) < 33 * 8:
        decoder.logf(1, fn, "Packet too short: %d bits", msg_len)
        return DECODE_ABORT_LENGTH

    bitbuffer.extract_bytes(0, offset, b, 33 * 8)

    if crc16(b, 33, 0x1021, 0xd636):
        decoder.logf(1, fn, "CRC error")
        return DECODE_FAIL_MIC

    decoder.log_bitrow(1, fn, b, 33 * 8, "MSG")

    target_id = (b[3] << 24) | (b[2] << 16) | (b[1] << 8) | b[0]
    source_id = (b[7] << 24) | (b[6] << 16) | (b[5] << 8) | b[4]
    counter = b[8]
    msg_type = b[9]
    msg_length = b[10]
    acknowledgement = msg_type >> 7  # bit 7 is the reply/ack flag

    model_id = source_id >> 24
    model = _model(model_id)

    # The payload runs b[11]..b[30] - the last two of the fixed 33 bytes are the CRC - so a declared
    # length above 20 cannot be real, whatever the CRC says.
    if msg_length > 20:
        decoder.logf(1, fn, "Invalid payload length: %d", msg_length)
        return DECODE_FAIL_SANITY

    # 0x01 Init/Pairing
    if msg_type == 0x01 and (msg_length == 0x07 or msg_length == 0x08):
        device_type = b[11]  # 0x0e soil, 0x06 water timer; same field as 0x09
        firmware = b[17]
        msg = _print_payload_hex(b, msg_length)
        data = data_make(
            *model,
            "msg_name", "", DATA_STRING, "Init Pairing",
            "id", "", DATA_FORMAT, "%u", DATA_INT, source_id,
            "target_id", "", DATA_FORMAT, "%u", DATA_INT, target_id,
            "msg_counter", "Msg Counter", DATA_INT, counter,
            "device_type", "", DATA_FORMAT, "%u", DATA_INT, device_type,
            "firmware", "Firmware", DATA_FORMAT, "%u", DATA_INT, firmware,
            "msg_type", "", DATA_FORMAT, "%X", DATA_INT, msg_type,
            "msg_length", "", DATA_FORMAT, "%02X", DATA_INT, msg_length,
            "msg", "", DATA_STRING, msg,
            "mic", "Integrity", DATA_STRING, "CRC")
        decoder.output_data(data)
        return 1

    # Basestation Acknowledgement for Soil Moisture init message
    elif msg_type == 0x81 and msg_length == 0x10:
        msg = _print_payload_hex(b, msg_length)
        data = data_make(
            *model,
            "msg_name", "", DATA_STRING, "Pairing ack",
            "id", "", DATA_FORMAT, "%u", DATA_INT, source_id,
            "target_id", "", DATA_FORMAT, "%u", DATA_INT, target_id,
            "msg_counter", "Msg Counter", DATA_INT, counter,
            "acknowledgement", "", DATA_INT, acknowledgement,
            "msg_type", "", DATA_FORMAT, "%X", DATA_INT, msg_type,
            "msg_length", "", DATA_FORMAT, "%02X", DATA_INT, msg_length,
            "msg", "", DATA_STRING, msg,
            "mic", "Integrity", DATA_STRING, "CRC")
        decoder.output_data(data)
        return 1

    # 0x03 direct soil -> base telemetry, sent when "Relay Communication" is off
    elif msg_type == 0x03 and msg_length == 0x07:
        device_type = b[11]
        battery_low = (b[12] & 0x10) >> 4
        battery_level = b[12] & 0x0f
        moisture = b[14]  # b[13]=0x88 and b[15]=0x85 are field markers, not data
        temperature_f = s16((b[17] << 8) | b[16])  # signed: below-zero F is two's complement
        data = data_make(
            *model,
            "msg_name", "", DATA_STRING, "Soil telemetry",
            "id", "", DATA_FORMAT, "%u", DATA_INT, source_id,
            "device_type", "", DATA_FORMAT, "%u", DATA_INT, device_type,
            "station_id", "", DATA_FORMAT, "%u", DATA_INT, target_id,
            "msg_counter", "Msg Counter", DATA_INT, counter,
            "msg_type", "", DATA_FORMAT, "%02X", DATA_INT, msg_type,
            "temperature_F", "Temperature", DATA_FORMAT, "%.1f F", DATA_DOUBLE, f32(temperature_f * f32(0.1)),
            "moisture", "Moisture", DATA_FORMAT, "%u %%", DATA_INT, moisture,
            "battery_ok", "Battery OK", DATA_FORMAT, "%u", DATA_INT, int(not battery_low),
            "battery_level", "Battery Level", DATA_INT, battery_level,
            "mic", "Integrity", DATA_STRING, "CRC")
        decoder.output_data(data)
        return 1

    # Acknowledgement (empty 1-byte payload). An ack's type is the acked type with bit 7 set.
    elif msg_type in (0x83, 0x84, 0x89, 0x8a) and msg_length == 0x01:
        data = data_make(
            *model,
            "msg_name", "", DATA_STRING, "Acknowledgement",
            "id", "", DATA_FORMAT, "%u", DATA_INT, source_id,
            "target_id", "", DATA_FORMAT, "%u", DATA_INT, target_id,
            "msg_counter", "Msg Counter", DATA_INT, counter,
            "acknowledgement", "", DATA_INT, acknowledgement,
            "msg_type", "", DATA_FORMAT, "%X", DATA_INT, msg_type,
            "msg_length", "", DATA_FORMAT, "%02X", DATA_INT, msg_length,
            "mic", "Integrity", DATA_STRING, "CRC")
        decoder.output_data(data)
        return 1

    # 0x0a Water Timer -> gateway: relays the soil sensor's 0x09 block and inserts soil_rssi at b[13]
    elif msg_type == 0x0a and msg_length == 0x09:
        device_type = b[11]
        sensor_number = b[12]
        soil_rssi = b[13]  # raw RSSI register the Water Timer reports for the soil sensor
        battery_low = (b[14] & 0x10) >> 4
        battery_level = b[14] & 0x0f
        moisture = b[16]
        temperature_f = s16((b[19] << 8) | b[18])
        data = data_make(
            *model,
            "msg_name", "", DATA_STRING, "Relay telemetry",
            "id", "", DATA_FORMAT, "%u", DATA_INT, source_id,
            "device_type", "", DATA_FORMAT, "%u", DATA_INT, device_type,
            "sensor_number", "", DATA_FORMAT, "%u", DATA_INT, sensor_number,
            "station_id", "", DATA_FORMAT, "%u", DATA_INT, target_id,
            "msg_counter", "Msg Counter", DATA_INT, counter,
            "msg_type", "", DATA_FORMAT, "%02X", DATA_INT, msg_type,
            "temperature_F", "Temperature", DATA_FORMAT, "%.1f F", DATA_DOUBLE, f32(temperature_f * f32(0.1)),
            "moisture", "Moisture", DATA_FORMAT, "%u %%", DATA_INT, moisture,
            "soil_rssi", "Soil RSSI", DATA_INT, soil_rssi,
            "battery_ok", "Battery OK", DATA_FORMAT, "%u", DATA_INT, int(not battery_low),
            "battery_level", "Battery Level", DATA_INT, battery_level,
            "mic", "Integrity", DATA_STRING, "CRC")
        decoder.output_data(data)
        return 1

    # 0x09 soil sensor -> Water Timer telemetry
    elif msg_type == 0x09 and msg_length == 0x09:
        device_type = b[11]
        sensor_number = b[12]
        battery_low = (b[14] & 0x10) >> 4
        battery_level = b[14] & 0x0f
        moisture = b[16]
        temperature_f = s16((b[19] << 8) | b[18])
        data = data_make(
            *model,
            "msg_name", "", DATA_STRING, "Soil telemetry",
            "id", "", DATA_FORMAT, "%u", DATA_INT, source_id,
            "device_type", "", DATA_FORMAT, "%u", DATA_INT, device_type,
            "sensor_number", "", DATA_FORMAT, "%u", DATA_INT, sensor_number,
            "station_id", "", DATA_FORMAT, "%u", DATA_INT, target_id,
            "msg_counter", "Msg Counter", DATA_INT, counter,
            "msg_type", "", DATA_FORMAT, "%02X", DATA_INT, msg_type,
            "temperature_F", "Temperature", DATA_FORMAT, "%.1f F", DATA_DOUBLE, f32(temperature_f * f32(0.1)),
            "moisture", "Moisture", DATA_FORMAT, "%u %%", DATA_INT, moisture,
            "battery_ok", "Battery OK", DATA_FORMAT, "%u", DATA_INT, int(not battery_low),
            "battery_level", "Battery Level", DATA_INT, battery_level,
            "mic", "Integrity", DATA_STRING, "CRC")
        decoder.output_data(data)
        return 1

    # 0x04 watering event
    elif msg_type == 0x04 and msg_length == 0x0e:
        sensor_number = b[11]
        programme = (b[14] << 8) | b[15]  # opaque slot id, big-endian on purpose
        cycle_counter = b[16] | (b[17] << 8)
        trigger = b[18]
        water_usage = b[19] | (b[20] << 8)  # 0.1 L units
        duration_s = b[23] | (b[24] << 8)
        data = data_make(
            *model,
            "msg_name", "", DATA_STRING, "Watering",
            "id", "", DATA_FORMAT, "%u", DATA_INT, source_id,
            "sensor_number", "", DATA_FORMAT, "%u", DATA_INT, sensor_number,
            "station_id", "", DATA_FORMAT, "%u", DATA_INT, target_id,
            "msg_counter", "Msg Counter", DATA_INT, counter,
            "msg_type", "", DATA_FORMAT, "%02X", DATA_INT, msg_type,
            "programme", "", DATA_FORMAT, "%04x", DATA_INT, programme,
            "cycle_counter", "", DATA_INT, cycle_counter,
            "trigger", "", DATA_FORMAT, "%02x", DATA_INT, trigger,
            "water_usage_l", "Water Usage", DATA_FORMAT, "%.1f l", DATA_DOUBLE, f32(water_usage * f32(0.1)),
            "duration_s", "Duration", DATA_FORMAT, "%u s", DATA_INT, duration_s,
            "mic", "Integrity", DATA_STRING, "CRC")
        decoder.output_data(data)
        return 1

    # 0x85 schedule/duration config
    elif msg_type == 0x85 and msg_length == 0x0f:
        default_duration_s = b[12] | (b[13] << 8)
        mist_run_s = b[14] | (b[15] << 8)
        mist_interval_s = b[16] | (b[17] << 8)
        sensor_number = b[18]
        stop_moisture = b[19]
        unknown = b[22]  # 0x42 observed, meaning unknown
        flow_rate = s8(b[24])  # signed: app range -20..+20 %, e.g. -20 -> 0xec
        data = data_make(
            *model,
            "msg_name", "", DATA_STRING, "Schedule config",
            "id", "", DATA_FORMAT, "%u", DATA_INT, source_id,
            "target_id", "", DATA_FORMAT, "%u", DATA_INT, target_id,
            "sensor_number", "", DATA_FORMAT, "%u", DATA_INT, sensor_number,
            "msg_counter", "Msg Counter", DATA_INT, counter,
            "msg_type", "", DATA_FORMAT, "%02X", DATA_INT, msg_type,
            "default_duration_s", "Default Duration", DATA_FORMAT, "%u s", DATA_INT, default_duration_s,
            "mist_run_s", "Mist Run", DATA_FORMAT, "%u s", DATA_INT, mist_run_s,
            "mist_interval_s", "Mist Interval", DATA_FORMAT, "%u s", DATA_INT, mist_interval_s,
            "stop_moisture", "Stop Moisture", DATA_FORMAT, "%u %%", DATA_INT, stop_moisture,
            "flow_rate", "Flow Rate", DATA_FORMAT, "%d %%", DATA_INT, flow_rate,
            "unknown", "Unknown", DATA_FORMAT, "%02x", DATA_INT, unknown,
            "mic", "Integrity", DATA_STRING, "CRC")
        decoder.output_data(data)
        return 1

    # Config-change counter (0x20)
    elif msg_type == 0x20 and (msg_length == 0x02 or msg_length == 0x03):
        has_channel = msg_length == 0x03 and b[12] == 0x04  # b[13] = RF channel (1/2/3)
        data = data_make(
            *model,
            "msg_name", "", DATA_STRING, "Config change",
            "id", "", DATA_FORMAT, "%u", DATA_INT, source_id,
            "target_id", "", DATA_FORMAT, "%u", DATA_INT, target_id,
            "msg_counter", "Msg Counter", DATA_INT, counter,
            "msg_type", "", DATA_FORMAT, "%02X", DATA_INT, msg_type,
            "config_counter", "", DATA_INT, b[11],
            "rf_channel", "RF Channel", DATA_COND, has_channel, DATA_INT, b[13],
            "mic", "Integrity", DATA_STRING, "CRC")
        decoder.output_data(data)
        return 1

    # 0x86 schedule table: a 1-byte more_parts header (b[11]) then one 7-byte record per watering plan
    elif msg_type == 0x86 and (msg_length == 0x08 or msg_length == 0x0f):
        day_mode = ["unknown", "every day", "odd days", "even days", "weekly", "unknown", "unknown", "unknown"]
        plan_data = []
        n_plans = (msg_length - 1) // 7  # 1-byte header, then 7 bytes per record
        p = 0
        while p < n_plans and len(plan_data) < 2 and (12 + p * 7 + 6) < len(b):
            r = b[12 + p * 7:]
            enabled = 1 if (r[0] & 0x80) else 0
            weekday_mask = r[0] & 0x7f
            minute = r[1] & 0x3f
            hour = ((r[2] & 0x07) << 2) | (r[1] >> 6)
            mode = (r[2] >> 3) & 0x07
            duration_s = r[3] | (r[4] << 8)
            water_dl = r[5] | (r[6] << 8)
            plan_data.append(data_make(
                "plan", "", DATA_INT, len(plan_data) + 1,
                "enabled", "", DATA_INT, enabled,
                "irrigation", "", DATA_STRING, "misting" if (r[2] & 0x80) else "normal",
                "start_hour", "", DATA_INT, hour,
                "start_minute", "", DATA_INT, minute,
                "day_mode", "", DATA_STRING, day_mode[mode],
                "weekday_mask", "", DATA_FORMAT, "%02x", DATA_INT, weekday_mask,
                "duration_s", "Duration", DATA_FORMAT, "%u s", DATA_INT, duration_s,
                "water_limit_l", "", DATA_FORMAT, "%.1f L", DATA_DOUBLE, water_dl / 10.0))
            p += 1

        data = data_make(
            *model,
            "msg_name", "", DATA_STRING, "Schedule",
            "id", "", DATA_FORMAT, "%u", DATA_INT, source_id,
            "target_id", "", DATA_FORMAT, "%u", DATA_INT, target_id,
            "msg_counter", "Msg Counter", DATA_INT, counter,
            "more_parts", "", DATA_INT, 1 if b[11] else 0,
            "msg_type", "", DATA_FORMAT, "%02X", DATA_INT, msg_type,
            "plans", "", DATA_ARRAY, data_array(DATA_DATA, plan_data),
            "mic", "Integrity", DATA_STRING, "CRC")
        decoder.output_data(data)
        return 1

    # 0x21 base -> Water Timer run command / heartbeat
    elif msg_type == 0x21 and msg_length >= 0x03:
        variant = b[12]
        mode = b[13]
        duration_s = b[14] if msg_length >= 0x04 else 0
        if msg_length >= 0x05:
            duration_s |= b[15] << 8  # 2-byte LE, like every other duration in this decoder
        is_run = variant == 0x02
        status = "Heartbeat" if not is_run else ("Run stop" if mode == 0 else "Run start")
        msg = _print_payload_hex(b, msg_length)
        data = data_make(
            *model,
            "msg_name", "", DATA_STRING, status,
            "id", "", DATA_FORMAT, "%u", DATA_INT, source_id,
            "target_id", "", DATA_FORMAT, "%u", DATA_INT, target_id,
            "msg_counter", "Msg Counter", DATA_INT, counter,
            "msg_type", "", DATA_FORMAT, "%02X", DATA_INT, msg_type,
            "mode", "", DATA_COND, is_run, DATA_INT, mode,
            "duration_s", "Duration", DATA_COND, is_run and msg_length >= 0x04, DATA_FORMAT, "%u s", DATA_INT,
            duration_s,
            "heartbeat_interval_s", "", DATA_COND, (not is_run) and msg_length >= 0x04, DATA_INT, duration_s,
            "msg", "", DATA_STRING, msg,
            "mic", "Integrity", DATA_STRING, "CRC")
        decoder.output_data(data)
        return 1

    # 0xa0/0xa1 Water Timer replies to the gateway's control frames
    elif msg_type == 0xa1 or msg_type == 0xa0:
        has_run = (msg_type == 0xa1 and msg_length >= 0x0d and b[13] == 0x9f and b[18] == 0x81
                   and b[21] == 0xad)
        trigger = b[12] if has_run else 0
        water_usage = (b[14] | (b[15] << 8)) if has_run else 0  # last COMPLETED run, 0.1 L units
        remaining_s = (b[19] | (b[20] << 8)) if has_run else 0
        duration_s = (b[22] | (b[23] << 8)) if has_run else 0

        status = "Acknowledgement" if msg_type == 0xa0 else ("Run response" if has_run else "Beacon")
        msg = _print_payload_hex(b, msg_length)
        data = data_make(
            *model,
            "msg_name", "", DATA_STRING, status,
            "id", "", DATA_FORMAT, "%u", DATA_INT, source_id,
            "target_id", "", DATA_FORMAT, "%u", DATA_INT, target_id,
            "msg_counter", "Msg Counter", DATA_INT, counter,
            "msg_type", "", DATA_FORMAT, "%02X", DATA_INT, msg_type,
            "trigger", "", DATA_COND, has_run, DATA_FORMAT, "%02x", DATA_INT, trigger,
            "duration_s", "Duration", DATA_COND, has_run, DATA_FORMAT, "%u s", DATA_INT, duration_s,
            "remaining_s", "Remaining", DATA_COND, has_run, DATA_FORMAT, "%u s", DATA_INT, remaining_s,
            "water_usage_l", "Water Usage", DATA_COND, has_run, DATA_FORMAT, "%.1f l", DATA_DOUBLE,
            f32(water_usage * f32(0.1)),
            "acknowledgement", "", DATA_INT, acknowledgement,
            "msg", "", DATA_STRING, msg,
            "mic", "Integrity", DATA_STRING, "CRC")
        decoder.output_data(data)
        return 1

    # 0x82 gateway reply to the Water Timer's 0x02 status request
    elif msg_type == 0x82 and msg_length >= 0x02:
        config_counter = b[12]  # payload[1]
        gateway_time = (b[13] | (b[14] << 8) | (b[15] << 16)) if msg_length >= 0x05 else 0
        msg = _print_payload_hex(b, msg_length)
        data = data_make(
            *model,
            "msg_name", "", DATA_STRING, "Status response",
            "id", "", DATA_FORMAT, "%u", DATA_INT, source_id,
            "target_id", "", DATA_FORMAT, "%u", DATA_INT, target_id,
            "msg_counter", "Msg Counter", DATA_INT, counter,
            "msg_type", "", DATA_FORMAT, "%02X", DATA_INT, msg_type,
            "config_counter", "", DATA_INT, config_counter,
            "gateway_time", "", DATA_COND, msg_length >= 0x05, DATA_INT, gateway_time,
            "msg", "", DATA_STRING, msg,
            "mic", "Integrity", DATA_STRING, "CRC")
        decoder.output_data(data)
        return 1

    # 0x88 gateway reply to the 0x08 moisture request
    elif msg_type == 0x88 and msg_length >= 0x03:
        moisture = b[13]  # payload[2]
        msg = _print_payload_hex(b, msg_length)
        data = data_make(
            *model,
            "msg_name", "", DATA_STRING, "Moisture response",
            "id", "", DATA_FORMAT, "%u", DATA_INT, source_id,
            "target_id", "", DATA_FORMAT, "%u", DATA_INT, target_id,
            "msg_counter", "Msg Counter", DATA_INT, counter,
            "msg_type", "", DATA_FORMAT, "%02X", DATA_INT, msg_type,
            "moisture", "Moisture", DATA_FORMAT, "%u %%", DATA_INT, moisture,
            "msg", "", DATA_STRING, msg,
            "mic", "Integrity", DATA_STRING, "CRC")
        decoder.output_data(data)
        return 1

    # Water Timer -> gateway polls; only the 0x02 poll carries data (live run state)
    elif msg_type in (0x02, 0x05, 0x06, 0x08):
        status = ("Status report" if msg_type == 0x02 else "Config request" if msg_type == 0x05
                  else "Moisture request" if msg_type == 0x08 else "Schedule request")
        msg = _print_payload_hex(b, msg_length)

        # Only the 0x02 poll carries the run state, and only when both markers are in place.
        has_run = msg_type == 0x02 and msg_length >= 0x0f and b[20] == 0x81 and b[23] == 0xad
        trigger = b[14] if has_run else 0
        water_usage = (b[16] | (b[17] << 8)) if has_run else 0  # last COMPLETED run, 0.1 L units
        remaining_s = (b[21] | (b[22] << 8)) if has_run else 0
        duration_s = (b[24] | (b[25] << 8)) if has_run else 0
        data = data_make(
            *model,
            "msg_name", "", DATA_STRING, status,
            "id", "", DATA_FORMAT, "%u", DATA_INT, source_id,
            "target_id", "", DATA_FORMAT, "%u", DATA_INT, target_id,
            "msg_counter", "Msg Counter", DATA_INT, counter,
            "msg_type", "", DATA_FORMAT, "%02X", DATA_INT, msg_type,
            "msg_length", "", DATA_FORMAT, "%02X", DATA_INT, msg_length,
            "trigger", "", DATA_COND, has_run, DATA_FORMAT, "%02x", DATA_INT, trigger,
            "duration_s", "Duration", DATA_COND, has_run, DATA_FORMAT, "%u s", DATA_INT, duration_s,
            "remaining_s", "Remaining", DATA_COND, has_run, DATA_FORMAT, "%u s", DATA_INT, remaining_s,
            "water_usage_l", "Water Usage", DATA_COND, has_run, DATA_FORMAT, "%.1f l", DATA_DOUBLE,
            f32(water_usage * f32(0.1)),
            "msg", "", DATA_STRING, msg,
            "mic", "Integrity", DATA_STRING, "CRC")
        decoder.output_data(data)
        return 1

    # Not-yet-decoded control frames are emitted with their raw `msg`
    else:
        msg = _print_payload_hex(b, msg_length)
        data = data_make(
            *model,
            "msg_name", "", DATA_STRING, "Unknown msg",
            "id", "", DATA_FORMAT, "%u", DATA_INT, source_id,
            "target_id", "", DATA_FORMAT, "%u", DATA_INT, target_id,
            "msg_counter", "Msg Counter", DATA_INT, counter,
            "acknowledgement", "", DATA_INT, acknowledgement,
            "msg_type", "", DATA_FORMAT, "%02X", DATA_INT, msg_type,
            "msg_length", "", DATA_FORMAT, "%02X", DATA_INT, msg_length,
            "msg", "", DATA_STRING, msg,
            "mic", "Integrity", DATA_STRING, "CRC")
        decoder.output_data(data)
        return 1
