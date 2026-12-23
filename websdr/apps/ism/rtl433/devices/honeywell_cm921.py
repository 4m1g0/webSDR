"""Honeywell CM921 Thermostat (subset of Evohome).

Ported from rtl_433 src/devices/honeywell_cm921.c (GPL-2.0-or-later), Copyright (C) 2020 Christoph M. Wintersteiger
<christoph@winterstiger.at>.

868 MHz FSK, PCM, start/stop bits, reversed, Manchester. The ``_DEBUG`` build variant of the C file (extra raw fields,
tolerated Manchester errors) is not part of this port.
"""
from ..bit_util import add_bytes, f32, s16
from ..bitbuffer import BitBuffer, bitrow_get_bit, bitrow_get_byte
from ..constants import (DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_dbl, data_int, data_str
from ..registry import device


def decode_10to8(b, pos, end, out):
    # we need 10 bits
    if pos + 10 > end:
        return DECODE_ABORT_LENGTH

    # start bit of 0
    if bitrow_get_bit(b, pos) != 0:
        return DECODE_FAIL_SANITY

    # stop bit of 1
    if bitrow_get_bit(b, pos + 9) != 1:
        return DECODE_FAIL_SANITY

    out[0] = bitrow_get_byte(b, pos + 1)

    return 10


class _Message:
    """``message_t``"""

    def __init__(self):
        self.header = 0
        self.num_device_ids = 0
        self.device_id = [[0, 0, 0] for _ in range(4)]
        self.command = 0
        self.payload_length = 0
        self.payload = bytearray(256)
        self.crc = 0


def parse_msg(bmsg, row, msg):
    if bmsg is None or row >= bmsg.num_rows or bmsg.bits_per_row[row] < 8:
        return DECODE_ABORT_LENGTH

    num_bytes = bmsg.bits_per_row[0] // 8
    ipos = 0
    bb = bmsg.bb[row]

    # Checksum: All bytes add up to 0.
    bsum = add_bytes(bb, num_bytes) & 0xff
    checksum_ok = bsum == 0
    msg.crc = bitrow_get_byte(bb, bmsg.bits_per_row[row] - 8)

    if not checksum_ok:
        return DECODE_FAIL_MIC

    msg.header = bb[ipos]
    ipos += 1

    h = msg.header
    if h == 0x14:
        msg.num_device_ids = 1
    elif h in (0x18, 0x1c, 0x10, 0x3c):
        msg.num_device_ids = 2
    else:
        msg.num_device_ids = (h >> 2) & 0x03  # total speculation.

    for i in range(msg.num_device_ids):
        for j in range(3):
            msg.device_id[i][j] = bb[ipos]
            ipos += 1

    msg.command = (bb[ipos] << 8) | bb[ipos + 1]
    ipos += 2
    msg.payload_length = bb[ipos]
    ipos += 1

    # ipos == 56(7*8) or 88(11*8) here, plus one crc byte at the end
    if ipos + msg.payload_length + 1 > num_bytes:
        return DECODE_ABORT_LENGTH  # truncated message

    for i in range(msg.payload_length):
        msg.payload[i] = bb[ipos]
        ipos += 1

    return ipos


@device(key="honeywell_cm921", name="Honeywell CM921 Wireless Programmable Room Thermostat",
        modulation=FSK_PULSE_PCM, short_width=26, long_width=26, sync_width=0, tolerance=5, reset_limit=2000,
        fields=["model", "ids", "unknown", "time_request", "flame_status", "zone", "setpoint", "cycle_rate",
                "minimum_on_time", "minimum_off_time", "proportional_band_width", "device_number", "failsafe_mode",
                "ticker", "heat_demand", "boiler_modulation_level", "datetime", "domain_id", "state", "demand",
                "status", "zone_idx", "max_flow_temp", "pump_run_time", "actuator_run_time", "min_flow_temp", "mic"])
def honeywell_cm921_decode(decoder, bitbuffer):
    # preamble=0x55 0xFF 0x00; preamble with start/stop bits=0101010101 0111111111 0000000001; post=10101100
    # each byte surrounded by start/stop bits (0byte1) then manchester decode.
    preamble_pattern = bytes([0x55, 0x5F, 0xF0, 0x04])
    preamble_bit_length = 30
    row = 0  # we expect a single row only.

    if bitbuffer.num_rows != 1 or bitbuffer.bits_per_row[row] < 60:
        return DECODE_ABORT_LENGTH

    decoder.log_bitrow(1, "honeywell_cm921_decode", bitbuffer.bb[row], bitbuffer.bits_per_row[row], "")

    preamble_start = bitbuffer.search(row, 0, preamble_pattern, preamble_bit_length)
    start = preamble_start + preamble_bit_length
    len_ = bitbuffer.bits_per_row[row] - start
    decoder.logf(1, "honeywell_cm921_decode", "preamble_start=%d start=%d len=%d", preamble_start, start, len_)
    if len_ < 8:
        return DECODE_ABORT_LENGTH
    end = start + len_

    bytes_ = BitBuffer()
    pos = start
    while pos < end:
        byte = bytearray(1)
        if decode_10to8(bitbuffer.bb[row], pos, end, byte) != 10:
            break
        for i in range(8):
            bytes_.add_bit((byte[0] >> i) & 0x1)
        pos += 10

    # Skip Manchester breaking header
    header = (0x33, 0x55, 0x53)
    if (bitrow_get_byte(bytes_.bb[row], 0) != header[0] or bitrow_get_byte(bytes_.bb[row], 8) != header[1]
            or bitrow_get_byte(bytes_.bb[row], 16) != header[2]):
        return DECODE_FAIL_SANITY

    # Find Footer 0x35 (0x55*)
    fi = bytes_.bits_per_row[row] - 8
    seen_aa = 0
    while bitrow_get_byte(bytes_.bb[row], fi) == 0x55:
        seen_aa = 1
        fi -= 8
    if not seen_aa or bitrow_get_byte(bytes_.bb[row], fi) != 0x35:
        return DECODE_FAIL_SANITY

    first_byte = 24
    end_byte = fi
    num_bits = end_byte - first_byte

    packet = BitBuffer()
    fpos = bytes_.manchester_decode(row, first_byte, packet, num_bits)
    man_errors = num_bits - (fpos - first_byte - 2)

    if man_errors != 0:
        return DECODE_FAIL_SANITY

    msg = _Message()

    pr = parse_msg(packet, 0, msg)

    if pr <= 0:
        return pr

    data = data_str(None, "model", "", None, "Honeywell-CM921")

    # Decode Device IDs
    ds = ""
    for i in range(msg.num_device_ids):
        if i != 0:
            ds += " "
        ds += "%02x%02x%02x" % (msg.device_id[i][0], msg.device_id[i][1], msg.device_id[i][2])

    data = data_str(data, "ids", "Device IDs", None, ds)

    # Interpret Message
    payload = msg.payload
    plen = msg.payload_length
    command = msg.command

    if command == 0x1030:
        if plen != 16:
            data = data_int(data, "unknown", "", "%04x", command)
        else:
            data = data_int(data, "zone_idx", "", "%02x", payload[0])
            for i in range(5):  # order fixed?
                p = 1 + 3 * i
                # *(p+1) == 0x01 always?
                value = payload[p + 2]
                k = payload[p]
                if k == 0xC8:
                    data = data_int(data, "max_flow_temp", "", None, value)
                elif k == 0xC9:
                    data = data_int(data, "pump_run_time", "", None, value)
                elif k == 0xCA:
                    data = data_int(data, "actuator_run_time", "", None, value)
                elif k == 0xCB:
                    data = data_int(data, "min_flow_temp", "", None, value)
                elif k == 0xCC:
                    pass  # Unknown, always 0x01?
                else:
                    decoder.logf(1, "honeywell_cm921_decode", "Unknown parameter to 0x1030: %x02d=%04d", k, value)
    elif command == 0x313F:
        if plen != 1 and plen != 9:
            data = data_int(data, "unknown", "", "%04x", command)
        elif plen == 1:
            data = data_int(data, "time_request", "", None, payload[0])
        elif plen == 9:
            second = payload[2]
            minute = payload[3]
            hour = payload[4] & 0x1F
            day = payload[5]
            month = payload[6]
            year = (payload[7], payload[8])
            time_str = "%02d:%02d:%02d %02d-%02d-%04d" % (hour, minute, second, day, month,
                                                           (year[0] << 8) | year[1])
            data = data_str(data, "datetime", "", None, time_str)
    elif command == 0x0008:
        if plen != 2:
            data = data_int(data, "unknown", "", "%04x", command)
        else:
            data = data_int(data, "domain_id", "", None, payload[0])
            data = data_dbl(data, "demand", "", None, f32(payload[1] * f32(1 / 200.0)))  # 0xC8
    elif command == 0x3ef0:
        if plen != 3 and plen != 6:
            data = data_int(data, "unknown", "", "%04x", command)
        elif plen == 3:
            data = data_dbl(data, "status", "", None, f32(payload[1] * f32(1 / 200.0)))  # 0xC8
        elif plen == 6:
            data = data_dbl(data, "boiler_modulation_level", "", None, f32(payload[1] * f32(1 / 200.0)))
            data = data_int(data, "flame_status", "", None, payload[3])
    elif command == 0x2309:
        if plen != 3:
            data = data_int(data, "unknown", "", "%04x", command)
        else:
            data = data_int(data, "zone", "", None, payload[0])
            # Observation: CM921 reports a very high setpoint during binding (0x7eff)
            data = data_dbl(data, "setpoint", "", None, f32(((payload[1] << 8) | payload[2]) * f32(1 / 100.0)))
    elif command == 0x1100:
        if plen != 5 and plen != 8:
            data = data_int(data, "unknown", "", "%04x", command)
        else:
            data = data_int(data, "domain_id", "", None, payload[0])
            data = data_dbl(data, "cycle_rate", "", None, f32(payload[1] * f32(1 / 4.0)))
            data = data_dbl(data, "minimum_on_time", "", None, f32(payload[2] * f32(1 / 4.0)))
            data = data_dbl(data, "minimum_off_time", "", None, f32(payload[3] * f32(1 / 4.0)))
            if plen == 8:
                data = data_dbl(data, "proportional_band_width", "", None,
                                f32(((payload[5] << 8) | payload[6]) * f32(1 / 100.0)))
    elif command == 0x0009:
        if plen != 3:
            data = data_int(data, "unknown", "", "%04x", command)
        else:
            data = data_int(data, "device_number", "", None, payload[0])
            if payload[1] == 0:
                data = data_str(data, "failsafe_mode", "", None, "off")
            elif payload[1] == 1:
                data = data_str(data, "failsafe_mode", "", None, "20-80")
            else:
                data = data_str(data, "failsafe_mode", "", None, "unknown")
    elif command == 0x3B00:
        if plen != 2:
            data = data_int(data, "unknown", "", "%04x", command)
        else:
            data = data_int(data, "domain_id", "", None, payload[0])
            data = data_dbl(data, "state", "", None, f32(payload[1] * f32(1 / 200.0)))  # 0xC8
    elif command == 0x30C9:
        num_zones = plen // 3
        for i in range(num_zones):
            name = "temperature (zone %u)" % payload[3 * i]
            temp = s16((payload[3 * i + 1] << 8) | payload[3 * i + 2])
            data = data_dbl(data, name, "", None, f32(temp * f32(1 / 100.0)))
    elif command == 0x1fd4:
        temp = (payload[1] << 8) | payload[2]
        data = data_int(data, "ticker", "", None, temp)
    elif command == 0x3150:
        # example packet Heat Demand: 18 28ad9a 884dd3 3150 0200c6 88
        data = data_int(data, "zone", "", None, payload[0])
        data = data_int(data, "heat_demand", "", None, payload[1])
    else:  # Unknown command
        data = data_int(data, "unknown", "", "%04x", command)

    data = data_str(data, "mic", "Integrity", None, "CHECKSUM")

    decoder.output_data(data)

    return 1
