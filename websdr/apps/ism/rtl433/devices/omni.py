"""Custom Omni Multisensor.

Ported from rtl_433 src/devices/omni.c (GPL-2.0-or-later), Copyright (C) 2025 H. David Todd <hdtodd@gmail.com>.

OOK PWM, 600 us bit period, 4 long preamble pulses, 80 data bits: [fmt:4][id:4] 8 data bytes [crc8] with CRC-8 poly 0x97
init 0xaa. Format 0: core temperature and VCC; format 1: indoor/outdoor temperature, humidity, light, pressure, VCC;
other formats are reported as hex payload (the format is reported as ``channel``).
"""
from ..bit_util import crc8, f32, s16, u16
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device

INITCRC = 0xaa  # change this to match your device for security
OMNI_MSGFMT_00 = 0x00
OMNI_MSGFMT_01 = 0x01


@device(key="omni", name="Custom Omni Multisensor", modulation=OOK_PULSE_PWM, short_width=200,  # short pulse ~200 us
        long_width=400,  # long pulse is ~400 us
        sync_width=600,  # sync pulse is ~600 us
        gap_limit=500,  # long gap (with short pulse) is ~400 us, sync gap is ~600 us
        reset_limit=1250,  # maximum gap is 1250 us (long gap + longer sync gap on last repeat)
        fields=["model", "channel", "id", "temperature_C", "temperature_2_C", "humidity", "pressure_hPa", "light_pct",
                "voltage_V", "payload", "mic"])
def omni_decode(decoder, bitbuffer):
    # Find a row that's a candidate for decoding
    r = bitbuffer.find_repeated_row(2, 80)

    if r < 0 or bitbuffer.bits_per_row[r] > 82:
        decoder.log(1, "omni_decode", "omni: Invalid message")
        return DECODE_ABORT_LENGTH

    # OK, that's our message buffer for decoding
    b = bitbuffer.bb[r]

    # Validate the packet against the CRC8 checksum
    if crc8(b, 9, 0x97, INITCRC) != b[9]:
        decoder.log(1, "omni_decode", "omni: CRC8 checksum error")
        return DECODE_FAIL_MIC

    # OK looks like we have a valid packet. What format?
    message_fmt = b[0] >> 4
    id_ = b[0] & 0x0F

    if message_fmt == OMNI_MSGFMT_00:
        hexstring = "".join("%02x" % b[ij] for ij in range(1, 9))  # just the 8 data bytes as payload data
        itemp_c = f32((s16((b[1] << 8) | b[2]) >> 4) * 0.10)
        volts = f32(f32(b[8]) * 0.01 + 3.00)
        data = data_make(
            "model", "", DATA_STRING, "Omni-Multisensor",
            "id", "Id", DATA_INT, id_,
            "channel", "Format", DATA_INT, message_fmt,
            "temperature_C", "Core Temperature", DATA_FORMAT, "%.2f ˚C", DATA_DOUBLE, itemp_c,
            "voltage_V", "VCC voltage", DATA_FORMAT, "%.2f V", DATA_DOUBLE, volts,
            "payload", "Payload", DATA_STRING, hexstring,
            "mic", "Integrity", DATA_STRING, "CRC")
    elif message_fmt == OMNI_MSGFMT_01:
        itemp_c = f32((s16((b[1] << 8) | b[2]) >> 4) * 0.10)
        otemp_c = f32((s16((b[2] << 12) | (b[3] << 4)) >> 4) * 0.10)
        ihum = f32(b[4])
        light = f32(b[5])
        press = f32(u16(b[6] << 8) | b[7]) * 0.10
        press = f32(press)
        volts = f32(f32(b[8]) * 0.01 + 3.00)
        data = data_make(
            "model", "", DATA_STRING, "Omni-Multisensor",
            "id", "Id", DATA_INT, id_,
            "channel", "Format", DATA_INT, message_fmt,
            "temperature_C", "Indoor Temperature", DATA_FORMAT, "%.2f ˚C", DATA_DOUBLE, itemp_c,
            "temperature_2_C", "Outdoor Temperature", DATA_FORMAT, "%.2f ˚C", DATA_DOUBLE, otemp_c,
            "humidity", "Indoor Humidity", DATA_FORMAT, "%.0f %%", DATA_DOUBLE, ihum,
            "light_pct", "Light", DATA_FORMAT, "%.0f %%", DATA_DOUBLE, light,
            "pressure_hPa", "BarometricPressure", DATA_FORMAT, "%.1f hPa", DATA_DOUBLE, press,
            "voltage_V", "VCC voltage", DATA_FORMAT, "%.2f V", DATA_DOUBLE, volts,
            "mic", "Integrity", DATA_STRING, "CRC")
    else:
        # Print the whole 10 bytes in hex, with id and fmt explicit (just the 8 data bytes as payload data)
        hexstring = "".join("%02x" % b[ij] for ij in range(1, 9))
        data = data_make(
            "model", "", DATA_STRING, "Omni-Multisensor",
            "id", "Id", DATA_INT, id_,
            "channel", "Format", DATA_INT, message_fmt,
            "payload", "Payload", DATA_STRING, hexstring,
            "mic", "Integrity", DATA_STRING, "CRC")

    # And output the field values
    decoder.output_data(data)
    return 1  # if we got here, one valid message was returned
