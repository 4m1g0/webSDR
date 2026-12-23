"""Rosstech Digital Control Unit DCU-706/Sundance/Jacuzzi.

Ported from rtl_433 src/devices/rosstech_dcu706.c (GPL-2.0-or-later), Copyright (C) 2023 suaveolent.

Sundance DCU-6560-131, SD-880 Series; Jacuzzi DCU-2560-131, Jac-J300/J400 and SD-780 series. UART 8o1 (11 bits per
byte); layout SS IIII TT CC (sync/type, 16 bit id, temperature in degrees F, checksum).
"""
from ..bit_util import extract_bytes_uart_8o1, xor_bytes
from ..constants import (DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         OOK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="rosstech_dcu706", name="Rosstech Digital Control Unit DCU-706/Sundance/Jacuzzi", modulation=OOK_PULSE_PCM,
        short_width=200, long_width=200, reset_limit=2000,
        fields=["model", "id", "msg_type", "temperature_F", "mic"])
def rosstech_dcu706_decode(decoder, bitbuffer):
    fn = "rosstech_dcu706_decode"
    preamble_data_transmission = bytes([0xDD, 0x40])
    # The Bond command also contains the temperature
    preamble_bond = bytes([0xCD, 0x00])
    preamble_length = 11

    # We need 55 bits
    msg = bytearray(7)

    if bitbuffer.num_rows != 1 or bitbuffer.bits_per_row[0] < 55 or bitbuffer.bits_per_row[0] > 300:
        decoder.logf(2, fn, "bit_per_row %u out of range", bitbuffer.bits_per_row[0])
        return DECODE_ABORT_EARLY  # Unrecognized data

    start_pos = bitbuffer.search(0, 0, preamble_data_transmission, preamble_length)

    if start_pos == bitbuffer.bits_per_row[0]:
        start_pos = bitbuffer.search(0, 0, preamble_bond, preamble_length)

        if start_pos == bitbuffer.bits_per_row[0]:
            return DECODE_ABORT_LENGTH

    if start_pos + 55 > bitbuffer.bits_per_row[0]:
        return DECODE_ABORT_LENGTH

    bitbuffer.extract_bytes(0, start_pos, msg, len(msg) * 8)

    b = bytearray(5)
    r = extract_bytes_uart_8o1(msg, 0, 55, b)
    if r != 5:
        decoder.logf(2, fn, "UART decoding failed. Got %d of 5 bytes", r)
        return DECODE_ABORT_LENGTH

    msg_type = b[0]  # S
    id_ = (b[1] << 8) | b[2]  # I
    temp_f = b[3]  # T
    checksum = b[4]  # C

    calculated = 0xff ^ xor_bytes(b, 4)
    if calculated != checksum:
        decoder.logf(2, fn, "Checksum failed. Expected: %02x, Calculated: %02x", checksum, calculated)
        return DECODE_FAIL_MIC

    decoder.output_data(data_make(
        "model", "Model", DATA_STRING, "Rosstech-Spa",
        "id", "ID", DATA_FORMAT, "%04x", DATA_INT, id_,
        "msg_type", "Transmission Type", DATA_STRING, "Data" if msg_type == 0xba else "Bond",
        "temperature_F", "Temperature", DATA_FORMAT, "%d F", DATA_INT, temp_f,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
