"""Vaillant calorMatic VRT340f Central Heating Control.

Ported from rtl_433 src/devices/vaillant_vrt340f.c (GPL-2.0-or-later), Copyright (C) 2017 Reinhold Kainhofer <reinhold@kainhofer.com>.
"""
from ..bit_util import add_bytes, reflect_bytes
from ..bitbuffer import BitBuffer, bitrow_get_bit
from ..constants import (DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, DECODE_FAIL_SANITY,
                         OOK_PULSE_DMC)
from ..output import data_make
from ..registry import device


def validate_checksum(decoder, b, from_, to, cs_from, cs_to):
    # Fields cs_from and cs_to hold the 2-byte checksum as signed int
    expected = (b[cs_from] << 8) | b[cs_to]
    calculated = add_bytes(b[from_:], to - from_ + 1)
    chk = (calculated + expected) & 0xffff
    if chk:
        decoder.logf(1, "validate_checksum",
                     "Checksum error in Vaillant VRT340f.  Expected: %04x  Calculated: %04x", expected, calculated)
        decoder.log_bitrow(1, "validate_checksum", b[from_:], (to - from_ + 1) * 8,
                           "Message (data content of bytes %d-%d)" % (from_, to))
    return not chk


@device(key="vaillant_vrt340f", name="Vaillant calorMatic VRT340f Central Heating Control", modulation=OOK_PULSE_DMC,
        short_width=836, long_width=1648, reset_limit=4000, tolerance=120,
        fields=["model", "id", "heating", "heating_temp", "water", "battery_ok"])
def vaillant_vrt340_callback(decoder, bitbuffer):
    b = bitbuffer.bb[0]

    # each row needs to have at least 128 bits (plus a few more due to bit stuffing)
    if bitbuffer.bits_per_row[0] < 128:
        return DECODE_ABORT_LENGTH

    # The protocol uses bit-stuffing => remove 0 bit after five consecutive 1 bits
    bits = BitBuffer()
    ones = 0
    for k in range(bitbuffer.bits_per_row[0]):
        bit = bitrow_get_bit(b, k)
        if bit == 1:
            bits.add_bit(1)
            ones += 1
        else:
            if ones != 5:  # Ignore a 0 bit after five consecutive 1 bits
                bits.add_bit(0)
            ones = 0

    b = bits.bb[0]
    bitcount = bits.bits_per_row[0]

    # Change to least-significant-bit last (protocol uses least-significant-bit first)
    reflect_bytes(b, (bitcount - 1) // 8)

    # A correct message has 128 bits plus potentially two extra bits for clock sync at the end
    if not (128 <= bitcount <= 131) and not (168 <= bitcount <= 171):
        return DECODE_ABORT_LENGTH

    # "Normal package":
    if b[0] == 0x00 and b[1] == 0x00 and b[2] == 0x7e and 128 <= bitcount <= 131:
        if not validate_checksum(decoder, b, 3, 11, 12, 13):
            return DECODE_FAIL_MIC

        # Device ID starts at byte 4:
        device_id = (b[3] << 8) | b[4]
        heating_mode = b[10] >> 7  # highest bit indicates automatic (2-point) / analogue mode
        target_temperature = b[10] & 0x7f
        water_preheated = int((b[9] & 8) == 0)  # bit 4 indicates water: 1=Pre-heat, 0=no pre-heated water
        battery_low = int(b[11] != 0)  # if not zero, battery is low

        if heating_mode == 0 and target_temperature == 0:
            heating = "OFF"
        elif heating_mode:
            heating = "ON (2-point)"
        else:
            heating = "ON (analogue)"

        decoder.output_data(data_make(
            "model", "", DATA_STRING, "Vaillant-VRT340f",
            "id", "Device ID", DATA_FORMAT, "0x%04X", DATA_INT, device_id,
            "heating", "Heating Mode", DATA_STRING, heating,
            "heating_temp", "Heating Water Temp.", DATA_FORMAT, "%d", DATA_INT, target_temperature,
            "water", "Pre-heated Water", DATA_STRING, "ON" if water_preheated else "off",
            "battery_ok", "Battery", DATA_INT, int(not battery_low)))
        return 1

    # "RF detection package":
    if b[0] == 0x00 and b[1] == 0x00 and b[2] == 0x7E and 168 <= bitcount <= 171:
        if not validate_checksum(decoder, b, 3, 16, 17, 18):
            return DECODE_FAIL_MIC

        # Device ID starts at byte 12:
        device_id = (b[11] << 8) | b[12]
        decoder.output_data(data_make(
            "model", "", DATA_STRING, "Vaillant-VRT340f",
            "id", "Device ID", DATA_INT, device_id))
        return 1

    return DECODE_FAIL_SANITY
