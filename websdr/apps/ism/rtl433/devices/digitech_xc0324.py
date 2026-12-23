"""Decoder for Digitech XC-0324 temperature sensor (also AmbientWeather FT005TH).

Ported from rtl_433 src/devices/digitech_xc0324.c (GPL-2.0-or-later), Copyright (C) 2018 Geoff Lee.

PPM, 3 repeats of a 48 bit message per row: 0x5F preamble, id, 12 bit LSB-first temperature (tenths, offset -40.0),
humidity (LSB first), XOR check byte.
"""
from ..bit_util import reverse8, f32, xor_bytes
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_FAIL_MIC, OOK_PULSE_PPM)
from ..output import data_int, data_make
from ..registry import device

XC0324_MESSAGE_BITLEN = 48
XC0324_MESSAGE_BYTELEN = (XC0324_MESSAGE_BITLEN + 7) // 8


def decode_xc0324_message(decoder, bitbuffer, row, bitpos, data_out):
    """Returns ``(ret, data_out)``; ``data_out`` is a one element list used as the ``data_t **`` output."""
    b = bytearray(XC0324_MESSAGE_BYTELEN)
    bitbuffer.extract_bytes(row, bitpos, b, XC0324_MESSAGE_BITLEN)

    # NB : b[0] ^ b[1] ^ b[2] ^ b[3] ^ b[4] ^ b[5] == 0x00 for a clean message
    chksum = xor_bytes(b, 6)
    if chksum != 0x00:
        decoder.log_bitrow(2, "decode_xc0324_message", b, XC0324_MESSAGE_BITLEN,
                           "chksum = 0x%02X not 0x00, row %d bit %d" % (chksum, row, bitpos))
        return DECODE_FAIL_MIC  # No message was able to be decoded

    decoder.log_bitrow(2, "decode_xc0324_message", b, XC0324_MESSAGE_BITLEN, "at row %03d bit %03d" % (row, bitpos))

    # Decode only once, skip if we already have data
    if data_out[0] is None:
        id_ = "%02X" % b[1]
        # Tenths of degrees C, offset from the minimum possible (-40.0 degrees)
        temp = ((reverse8(b[3]) & 0x0f) << 8) | reverse8(b[2])
        temperature = f32((temp - 400) * f32(0.1))
        humidity = reverse8(b[4])

        data_out[0] = data_make(
            "model", "Device Type", DATA_STRING, "Digitech-XC0324",
            "id", "ID", DATA_STRING, id_,
            "temperature_C", "Temperature C", DATA_FORMAT, "%.1f", DATA_DOUBLE, temperature,
            "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
            "mic", "Integrity", DATA_STRING, "CHECKSUM",
            None)
    return 1  # Message successfully decoded


@device(key="digitech_xc0324", name="Digitech XC-0324 / AmbientWeather FT005TH temp/hum sensor",
        modulation=OOK_PULSE_PPM, short_width=520, long_width=1000, reset_limit=3000,
        fields=["model", "id", "temperature_C", "humidity", "mic", "message_num"])
def digitech_xc0324_decode(decoder, bitbuffer):
    preamble_pattern = bytes([0x5F])
    ret = 0
    events = 0
    data = [None]

    # A clean XC0324 transmission contains 3 repeats of a message in a single row.
    # But in case of glitches, loop over all rows and check for salvageable messages.
    for r in range(bitbuffer.num_rows):
        if bitbuffer.bits_per_row[r] < XC0324_MESSAGE_BITLEN:
            decoder.log_bitrow(1, "digitech_xc0324_decode", bitbuffer.bb[r], bitbuffer.bits_per_row[r],
                               "Bad message need %d bits got %d, row %d bit %d"
                               % (XC0324_MESSAGE_BITLEN, bitbuffer.bits_per_row[r], r, 0))
            continue  # DECODE_ABORT_LENGTH

        bitpos = 0
        while True:
            bitpos = bitbuffer.search(r, bitpos, preamble_pattern, 8)
            if bitpos + XC0324_MESSAGE_BITLEN > bitbuffer.bits_per_row[r]:
                break
            ret = decode_xc0324_message(decoder, bitbuffer, r, bitpos, data)
            if ret > 0:
                events += ret
            bitpos += XC0324_MESSAGE_BITLEN

    if events > 0:
        out = data_int(data[0], "message_num", "Message repeat count", None, events)
        decoder.output_data(out)
    return events if events > 0 else ret
