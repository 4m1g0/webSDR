"""BlueLine Innovations Power Cost Monitor, tested with BLI-28000 and Black & Decker EM100B.

Ported from rtl_433 src/devices/blueline.c (GPL-2.0-or-later), Copyright (C) 2020 Justin Brzozoski.

OOK pulse-position modulation, 3 bursts of 32 bits every ~30 seconds: header 0xFE, a 2 byte payload (message type in the
two lowest bits: 0 ID, 1 power (ms gap between impulses), 2 temperature/status, 3 energy (impulse counter)) and a CRC-8
(poly 0x07). Messages other than the ID message are offset by the transmitter ID, which has to be known: pass it as
the decoder argument (``blueline_create("45364")``) or ``"auto"`` to try to learn it (see the C source for the usage
hints).
"""
import re

from ..bit_util import crc8, f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device, get_devices

BLUELINE_BITLEN = 32
BLUELINE_STARTBYTE = 0xFE
BLUELINE_CRC_POLY = 0x07
BLUELINE_CRC_INIT = 0x00
BLUELINE_CRC_BYTELEN = 2

BLUELINE_TXID_MSG = 0x00
BLUELINE_POWER_MSG = 0x01
BLUELINE_TEMPERATURE_MSG = 0x02
BLUELINE_ENERGY_MSG = 0x03

BLUELINE_ID_STEP_SIZE = 4
MAX_POSSIBLE_BLUELINE_IDS = 65536 // BLUELINE_ID_STEP_SIZE
BLUELINE_ID_GUESS_THRESHOLD = 4


class BluelineCtx:
    """``struct blueline_stateful_context``."""

    def __init__(self):
        self.id_guess_hits = [0] * MAX_POSSIBLE_BLUELINE_IDS
        self.current_sensor_id = 0
        self.searching_for_new_id = 0


def rev_crc8(message, n_bytes, polynomial, remainder):
    """Run a CRC backwards to find out what the init value would have been."""
    if (polynomial & 0x01) == 0:
        return 0xFF
    polynomial = (polynomial >> 1) | 0x80
    byte = n_bytes
    while byte:
        byte -= 1
        for _ in range(8):
            if remainder & 0x01:
                remainder = (remainder >> 1) ^ polynomial
            else:
                remainder = remainder >> 1
        remainder ^= message[byte]
    return remainder & 0xFF


def guess_blueline_id(decoder, ctx, current_row):
    """Try all possible IDs against every incoming message and count how many times each one succeeds."""
    start_value = (current_row[2] << 8) | current_row[1]
    recv_crc = current_row[3]
    rcv_msg_type = current_row[1] & 0x03
    working_buffer = bytearray([BLUELINE_CRC_INIT, current_row[2]])
    best_id = 0
    best_hits = 0
    num_at_best_hits = 0

    for _ in range(256):
        reverse_crc_result = rev_crc8(working_buffer, BLUELINE_CRC_BYTELEN, BLUELINE_CRC_POLY, recv_crc)
        # Would this byte value have been usable while still being the same type of message we received?
        if (reverse_crc_result & 0x03) == rcv_msg_type:
            working_value = (working_buffer[1] << 8) | reverse_crc_result
            working_value = (start_value - working_value) & 0xFFFF
            idx = working_value // BLUELINE_ID_STEP_SIZE
            ctx.id_guess_hits[idx] += 1
            if ctx.id_guess_hits[idx] >= best_hits:
                if ctx.id_guess_hits[idx] > best_hits:
                    best_hits = ctx.id_guess_hits[idx]
                    best_id = working_value
                    num_at_best_hits = 1
                else:
                    num_at_best_hits += 1
        working_buffer[1] = (working_buffer[1] + 1) & 0xFF

    decoder.logf(1, "guess_blueline_id", "Attempting Blueline autodetect: best_hits=%u num_at_best_hits=%u",
                 best_hits, num_at_best_hits)
    return best_id if (best_hits >= BLUELINE_ID_GUESS_THRESHOLD and num_at_best_hits == 1) else 0


def _strtoul(arg):
    """``strtoul(arg, NULL, 0)``."""
    m = re.match(r"[ \t\n\v\f\r]*([+-]?)(0[xX][0-9a-fA-F]+|0[0-7]*|[1-9][0-9]*)", arg)
    if not m:
        return 0
    txt = m.group(2)
    v = int(txt, 16) if txt[:2] in ("0x", "0X") else (int(txt, 8) if txt.startswith("0") else int(txt))
    return -v if m.group(1) == "-" else v


def blueline_create(arg=None):
    """``blueline_create``: a decoder instance; ``arg`` is the transmitter ID or ``"auto"``."""
    dev = get_devices(keys=["blueline"])[0]
    ctx = BluelineCtx()
    dev.decode_ctx = ctx
    if arg is not None:
        if arg == "auto":
            ctx.searching_for_new_id = 1  # Setup for auto identification
        else:
            ctx.current_sensor_id = _strtoul(arg) & 0xFFFF  # Assume user is trying to pass in hex ID
    return dev


@device(key="blueline", name="BlueLine Innovations Power Cost Monitor, Black & Decker EM100B",
        modulation=OOK_PULSE_PPM, short_width=500, long_width=1000, gap_limit=2000, reset_limit=8000,
        create_fn=blueline_create,
        fields=["model", "id", "flags", "gap", "impulses", "battery_ok", "temperature_C", "mic"])
def blueline_decode(decoder, bitbuffer):
    fn = "blueline_decode"
    if not isinstance(decoder.decode_ctx, BluelineCtx):
        decoder.decode_ctx = BluelineCtx()
    ctx = decoder.decode_ctx
    payloads_decoded = 0
    most_applicable_failure = 0
    offset_payload_u16 = 0
    offset_payload_u8 = bytearray(BLUELINE_CRC_BYTELEN)

    # Blueline uses inverted 0/1
    bitbuffer.invert()

    # Look at each row we just received independently
    for row_index in range(bitbuffer.num_rows):
        current_row = bitbuffer.bb[row_index]

        # All valid rows will have a fixed length and start with the same byte
        if bitbuffer.bits_per_row[row_index] != BLUELINE_BITLEN or current_row[0] != BLUELINE_STARTBYTE:
            if DECODE_ABORT_LENGTH < most_applicable_failure:
                most_applicable_failure = DECODE_ABORT_LENGTH
            continue

        # We need to know which type of message to decide how to check CRC
        message_type = current_row[1] & 0x03
        recv_crc = current_row[3]

        if message_type == BLUELINE_TXID_MSG:
            # No offset required before CRC or data handling
            calc_crc = crc8(current_row[1:], BLUELINE_CRC_BYTELEN, BLUELINE_CRC_POLY, BLUELINE_CRC_INIT)
        else:
            # Offset required before CRC or datahandling
            offset_payload_u16 = (((current_row[2] << 8) | current_row[1]) - ctx.current_sensor_id) & 0xFFFF
            offset_payload_u8[0] = offset_payload_u16 & 0xFF
            offset_payload_u8[1] = offset_payload_u16 >> 8
            calc_crc = crc8(offset_payload_u8, BLUELINE_CRC_BYTELEN, BLUELINE_CRC_POLY, BLUELINE_CRC_INIT)

        # If the CRC didn't match up, ignore this row!
        if calc_crc != recv_crc:
            if ctx.searching_for_new_id and message_type != BLUELINE_TXID_MSG:
                id_guess = guess_blueline_id(decoder, ctx, current_row)
                if id_guess != 0:
                    decoder.logf(1, fn, "Switching to auto-detected Blueline ID %u", id_guess)
                    ctx.current_sensor_id = id_guess
                    ctx.searching_for_new_id = 0
            if DECODE_FAIL_MIC < most_applicable_failure:
                most_applicable_failure = DECODE_FAIL_MIC
            continue

        if message_type == BLUELINE_TXID_MSG:
            received_sensor_id = (current_row[2] << 8) | current_row[1]
            decoder.output_data(data_make(
                "model", "", DATA_STRING, "Blueline-PowerCost",
                "id", "", DATA_INT, received_sensor_id,
                "mic", "Integrity", DATA_STRING, "CRC"))
            payloads_decoded += 1
            if ctx.searching_for_new_id:
                decoder.logf(1, fn, "Switching to received Blueline ID %u", received_sensor_id)
                ctx.current_sensor_id = received_sensor_id
                ctx.searching_for_new_id = 0
        elif message_type == BLUELINE_POWER_MSG:
            ms_per_pulse = offset_payload_u16
            decoder.output_data(data_make(
                "model", "", DATA_STRING, "Blueline-PowerCost",
                "id", "", DATA_INT, ctx.current_sensor_id,
                "gap", "", DATA_INT, ms_per_pulse,
                "mic", "Integrity", DATA_STRING, "CRC"))
            payloads_decoded += 1
        elif message_type == BLUELINE_TEMPERATURE_MSG:
            temperature = offset_payload_u8[1]
            flags = offset_payload_u8[0] >> 2
            battery = (flags & 0x20) >> 5
            temperature_c = f32(f32(f32(0.436) * temperature) - f32(30.36))
            decoder.output_data(data_make(
                "model", "", DATA_STRING, "Blueline-PowerCost",
                "id", "", DATA_INT, ctx.current_sensor_id,
                "flags", "", DATA_FORMAT, "%02x", DATA_INT, flags,
                "battery_ok", "Battery", DATA_INT, int(not battery),
                "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temperature_c,
                "mic", "Integrity", DATA_STRING, "CRC"))
            payloads_decoded += 1
        else:  # Assume BLUELINE_ENERGY_MSG
            # (The lowest two bits of the pulse count will always be the same because message_type is overlaid there)
            pulses = offset_payload_u16
            decoder.output_data(data_make(
                "model", "", DATA_STRING, "Blueline-PowerCost",
                "id", "", DATA_INT, ctx.current_sensor_id,
                "impulses", "", DATA_INT, pulses,
                "mic", "Integrity", DATA_STRING, "CRC"))
            payloads_decoded += 1

    return payloads_decoded if payloads_decoded > 0 else most_applicable_failure
