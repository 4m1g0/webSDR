"""Govee Water Leak Detector H5054, Door Contact Sensor B5023.

Ported from rtl_433 src/devices/govee.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.

``govee``: data layout ``II II ?E DD ?? XX`` (48 bits, inverted, parity in the last byte 101PPPP1 over the first 5 bytes).
``govee_h5054``: newer boards, ``II II XE DD CC CC`` with CRC-16/AUG-CCITT (poly 0x1021, init 0x1d0f).
"""
from ..bit_util import crc16, f32, xor_bytes
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device

GOVEE_WATER = 5054
GOVEE_CONTACT = 5023

GOVEE_H5054_BYTELEN = 6
GOVEE_H5054_BITLEN = 48

_FIELDS = ["model", "id", "battery_ok", "battery_mV", "detect_wet", "event", "code", "mic"]


@device(key="govee", name="Govee Water Leak Detector H5054, Door Contact Sensor B5023", modulation=OOK_PULSE_PWM,
        short_width=440, long_width=940, gap_limit=900, reset_limit=9000, fields=_FIELDS)
def govee_decode(decoder, bitbuffer):
    model_num = GOVEE_WATER

    if bitbuffer.num_rows < 3:
        return DECODE_ABORT_EARLY  # truncated transmission

    r = bitbuffer.find_repeated_row(3, 6 * 8)
    if r < 0:
        return DECODE_ABORT_EARLY

    if bitbuffer.bits_per_row[r] > 6 * 8:
        return DECODE_ABORT_LENGTH

    b = bitbuffer.bb[r]

    # dump raw input code
    code_str = "%02x%02x%02x%02x%02x%02x" % (b[0], b[1], b[2], b[3], b[4], b[5])

    bitbuffer.invert()

    # reject all-zero 5 bytes #3695
    if (b[0] | b[1] | b[2] | b[3] | b[4]) == 0:
        decoder.log(1, "govee_decode", "all-zero 5 bytes, not valid")
        return DECODE_ABORT_EARLY

    id_ = (b[0] << 8) | b[1]
    # reduce false positives
    if id_ == 0xffff:
        return DECODE_ABORT_EARLY
    if b[5] == 0:
        return DECODE_ABORT_EARLY

    event_type = b[2] & 0x0f

    event = (b[2] << 8) | b[3]
    if event == 0xffff:
        return DECODE_ABORT_EARLY

    decoder.logf(1, "govee_decode", "Original Bytes: %02x%02x%02x%02x%02x%02x", b[0], b[1], b[2], b[3], b[4], b[5])

    parity = (b[5] >> 1) & 0x0F  # Shift 101PPPP1 -> 0101PPPP, then and with 0x0F so we're left with 000PPPP

    decoder.logf(1, "govee_decode", "Parity: %02x", parity)

    chk = xor_bytes(b, 5)
    chk = (chk >> 4) ^ (chk & 0xf)

    # Parity arguments were discovered using revdgst's RevSum
    if chk != parity:
        decoder.log(1, "govee_decode", "Parity did NOT match.")
        return DECODE_FAIL_MIC

    # Only valid for event nibble 0xc
    # voltage fit value from 8 different sensor units, observed 2 to 3.1 volts
    battery = b[3] if event_type == 0xc else 0  # percentage gauge
    battery_level = f32(battery * f32(0.01))
    battery_mv = 1800 + 12 * battery

    # Strip off the upper nibble
    event &= 0x0FFF

    wet = -1
    # Figure out what event was triggered
    if event == 0xafa:
        event_str = "Button Press"
        # The H5054 water sensor does not send a message when it transitions from wet to dry; since the sensor only
        # sends "button press" while dry, "detect_wet:0" is reported as a workaround.
        wet = 0
    elif event == 0xbfb:
        event_str = "Water Leak"
        wet = 1
    elif event_type == 0xc:
        event_str = "Battery Report"
    elif event == 0xdfd:
        event_str = "Heartbeat"
    elif event == 0xe7f:
        # Only sent by the Contact sensor
        model_num = GOVEE_CONTACT
        event_str = "Open"
    else:
        event_str = "Unknown"

    decoder.output_data(data_make(
        "model", "", DATA_COND, model_num == GOVEE_WATER, DATA_STRING, "Govee-Water",
        "model", "", DATA_COND, model_num == GOVEE_CONTACT, DATA_STRING, "Govee-Contact",
        "id", "", DATA_INT, id_,
        "battery_ok", "Battery level", DATA_COND, battery, DATA_DOUBLE, battery_level,
        "battery_mV", "Battery", DATA_COND, battery, DATA_FORMAT, "%d mV", DATA_INT, battery_mv,
        "detect_wet", "", DATA_COND, wet >= 0, DATA_INT, wet,
        "event", "", DATA_STRING, event_str,
        "code", "Raw Code", DATA_STRING, code_str,
        "mic", "Integrity", DATA_STRING, "PARITY"))
    return 1


@device(key="govee_h5054", name="Govee Water Leak Detector H5054", modulation=OOK_PULSE_PWM, short_width=440,
        long_width=940, gap_limit=900, reset_limit=9000, fields=_FIELDS)
def govee_h5054_decode(decoder, bitbuffer):
    if bitbuffer.num_rows < 3:
        return DECODE_ABORT_EARLY

    r = bitbuffer.find_repeated_row(3, GOVEE_H5054_BITLEN)
    if r < 0:
        return DECODE_ABORT_EARLY

    if bitbuffer.bits_per_row[r] > GOVEE_H5054_BITLEN:
        return DECODE_ABORT_LENGTH

    bitbuffer.invert()

    b = bitbuffer.bb[r]

    code_str = "%02x%02x%02x%02x%02x%02x" % (b[0], b[1], b[2], b[3], b[4], b[5])

    chk = crc16(b, 6, 0x1021, 0x1d0f)
    if chk != 0:
        return DECODE_FAIL_MIC

    id_ = b[0] << 8 | b[1]
    unk16 = (b[2] & 0xf0) >> 4
    event = b[2] & 0xf
    event_data = b[3]
    crc_sum = b[4] << 8 | b[5]

    decoder.logf(1, "govee_h5054_decode", "Original Bytes: %02x%02x%02x%02x%02x%02x", b[0], b[1], b[2], b[3], b[4],
                 b[5])
    decoder.logf(1, "govee_h5054_decode", "id=%04x", id_)
    decoder.logf(1, "govee_h5054_decode", "unk16=%x", unk16)
    decoder.logf(1, "govee_h5054_decode", "event=%x", event)
    decoder.logf(1, "govee_h5054_decode", "event_data=%02x", event_data)
    decoder.logf(1, "govee_h5054_decode", "crc_sum=%04x", crc_sum)

    wet = -1
    leak_num = -1
    battery = -1
    if event == 0x0:
        event_str = "Button Press"
        wet = 0
    elif event == 0x1:
        event_str = "Battery Report"
        battery = event_data
    elif event == 0x2:
        event_str = "Water Leak"
        wet = 1
        leak_num = event_data
    else:
        event_str = "Unknown"

    battery_level = f32(battery * f32(0.01))
    battery_mv = 1800 + 12 * battery

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Govee-Water",
        "id", "", DATA_INT, id_,
        "battery_ok", "Battery level", DATA_COND, battery >= 0, DATA_DOUBLE, battery_level,
        "battery_mV", "Battery", DATA_COND, battery >= 0, DATA_FORMAT, "%d mV", DATA_INT, battery_mv,
        "event", "", DATA_STRING, event_str,
        "detect_wet", "", DATA_COND, wet >= 0, DATA_INT, wet,
        "leak_num", "Leak Num", DATA_COND, leak_num >= 0, DATA_INT, leak_num,
        "code", "Raw Code", DATA_STRING, code_str,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
