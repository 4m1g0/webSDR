"""TyreGuard 400 TPMS.

Ported from rtl_433 src/devices/tpms_tyreguard400.c (GPL-2.0-or-later), Copyright (C) 2022 R ALVERGNAT.

OOK Manchester zero-bit; 88 bit message after a 28 bit frame sync, CRC-8 poly 0x31 start value 0xdd.
"""
from ..bit_util import crc8
from ..constants import DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_FAIL_MIC, OOK_PULSE_MANCHESTER_ZEROBIT
from ..output import data_make
from ..registry import device

TPMS_TYREGUARD400_MESSAGE_BITLEN = 88


def tpms_tyreguard400_decode(decoder, bitbuffer, row, bitpos):
    b = bytearray((TPMS_TYREGUARD400_MESSAGE_BITLEN + 7) // 8)

    # Extract the message
    bitbuffer.extract_bytes(row, bitpos, b, TPMS_TYREGUARD400_MESSAGE_BITLEN)

    # CRC poly 0x31 start value 0xdd final 0x00 from 1st bit to 80bits
    if crc8(b, 11, 0x31, 0xdd) != 0:
        decoder.log_bitrow(2, "tpms_tyreguard400_decode", b, TPMS_TYREGUARD400_MESSAGE_BITLEN, "CRC error")
        return DECODE_FAIL_MIC

    flags = b[9]
    peering_request = flags & 0x3  # bytes = 0b00000011
    ack_leaking = flags & 0x8  # byte = 0b00001000 :: ack_leaking = 1 means ack
    # test if bits 1st or 2nd is set to 1 of 0b000000XX
    leaking = flags & 0x3

    id_str = "%07x" % ((((b[3] & 0xf) << 24)) | (b[4] << 16) | (b[5] << 8) | b[6])  # 28 bits ID
    pressure_kpa = b[7] | ((flags & 0x70) << 4)
    temp_c = b[8] - 40

    decoder.output_data(data_make(
        "model", "Model", DATA_STRING, "TyreGuard400",
        "type", "Type", DATA_STRING, "TPMS",
        "id", "ID", DATA_STRING, id_str,
        "pressure_kPa", "Pressure", DATA_FORMAT, "%.1f kPa", DATA_DOUBLE, float(pressure_kpa),
        "temperature_C", "Temperature", DATA_FORMAT, "%.0f C", DATA_DOUBLE, float(temp_c),
        "peering_request", "Peering req", DATA_INT, peering_request,
        "leaking", "Leaking detected", DATA_INT, leaking,
        "ack_leaking", "Ack leaking", DATA_INT, ack_leaking,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1


@device(key="tpms_tyreguard400", name="TyreGuard 400 TPMS", modulation=OOK_PULSE_MANCHESTER_ZEROBIT, short_width=100,
        long_width=100, gap_limit=0, reset_limit=500,
        fields=["model", "type", "id", "pressure_kPa", "temperature_C", "peering_request", "leaking", "ack_leaking",
                "mic"])
def tpms_tyreguard400_callback(decoder, bitbuffer):
    # needs to shift sync to align bytes 28x bits useful
    tyreguard_frame_sync = b"\xfd\x5f\xd5\xf0"

    ret = 0
    events = 0

    for row in range(bitbuffer.num_rows):
        if bitbuffer.bits_per_row[row] < TPMS_TYREGUARD400_MESSAGE_BITLEN:
            # bail out of this "too short" row early
            decoder.log_bitrow(2, "tpms_tyreguard400_callback", bitbuffer.bb[row], bitbuffer.bits_per_row[row],
                               "Bad message in row %d need %d bits got %d" % (
                                   row, TPMS_TYREGUARD400_MESSAGE_BITLEN, bitbuffer.bits_per_row[row]))
            continue  # DECODE_ABORT_LENGTH
        bitpos = 0
        # Find a preamble with enough bits after it that it could be a complete packet
        while True:
            bitpos = bitbuffer.search(row, bitpos, tyreguard_frame_sync, 28)
            if bitpos + TPMS_TYREGUARD400_MESSAGE_BITLEN > bitbuffer.bits_per_row[row]:
                break
            decoder.log_bitrow(2, "tpms_tyreguard400_callback", bitbuffer.bb[row], bitbuffer.bits_per_row[row],
                               "Find bitpos with preamble row %d at %u" % (row, bitpos))
            ret = tpms_tyreguard400_decode(decoder, bitbuffer, row, bitpos)
            if ret > 0:
                events += ret
            bitpos += TPMS_TYREGUARD400_MESSAGE_BITLEN

    # (Only) for future regression tests.
    if events == 0:
        decoder.logf(3, "tpms_tyreguard400_callback", "Bad transmission")

    return events if events > 0 else ret
