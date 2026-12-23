"""Revolt ZX-7717-675 433 MHz power meter.

Ported from rtl_433 src/devices/revolt_zx7717.c (GPL-2.0-or-later), Copyright (C) 2024 Christian W. Zuckschwerdt
<zany@triq.net>, Copyright (C) 2024 Boing <dhs_mobil@google.com>.

ASK/OOK with Manchester coding; the packet is up to 18 Manchester encoded bytes with a preamble of 0x2A and an 8-bit
checksum (last byte). Message types: power (0x0d / coldstart 0x11) and energy (0x0e / coldstart 0x12).
"""
from ..bit_util import add_bytes, reflect_bytes
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, DECODE_FAIL_OTHER, DECODE_FAIL_SANITY,
                         OOK_PULSE_MANCHESTER_ZEROBIT)
from ..output import data_make
from ..registry import device


@device(key="revolt_zx7717", name="Revolt ZX-7717 power meter", modulation=OOK_PULSE_MANCHESTER_ZEROBIT,
        short_width=310, long_width=310, reset_limit=900,
        fields=["model", "id", "version", "current_A", "voltage_V", "power_W", "energy_kWh", "mic"])
def revolt_zx7717_decode(decoder, bitbuffer):
    fn = "revolt_zx7717_decode"
    preamble = bytes([0x2a])  # sync is 0x2a

    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY
    # valid message lengths are 0d, 0e, 11, 12, i.e. 13, 14, 17, 18 plus sync and length byte
    row_len = bitbuffer.bits_per_row[0]
    if row_len < 15 * 8 or row_len > 22 * 8:
        return DECODE_ABORT_EARLY  # Unrecognized data

    pos = bitbuffer.search(0, 0, preamble, 8)
    pos += 8  # skip preamble

    if pos > 16:  # match only near the start
        return DECODE_ABORT_LENGTH  # preamble not found
    length = bitbuffer.bits_per_row[0] - pos

    b = bytearray(32)
    bitbuffer.extract_bytes(0, pos, b, length)
    reflect_bytes(b, (length + 7) // 8)

    msg_len = b[0]  # expected: 0d, 0e, 11, 12
    if msg_len < 1:
        return DECODE_FAIL_SANITY

    # Is there enough data for a given length of message?
    if length < (msg_len + 1) * 8:
        return DECODE_ABORT_LENGTH  # short buffer

    sum_ = add_bytes(b, msg_len)
    if b[msg_len] != (sum_ & 0xff):
        return DECODE_FAIL_MIC  # bad checksum

    decoder.log_bitrow(2, fn, b, length, "message")

    is_power = 0
    is_energy = 0
    id_ = (b[2] << 8) | b[1]
    version = b[3]
    current = 0
    voltage = 0
    power = 0
    energy_kwh = 0

    if msg_len == 13:  # power 0x0d
        is_power = 1
        current = (b[8] << 8) | b[7]
        voltage = (b[10] << 8) | b[9]
        power = (b[12] << 8) | b[11]
    elif msg_len == 14:  # energy 0x0e
        is_energy = 1
        energy_kwh = (b[8] << 16) | (b[7] << 8) | b[6]
    elif msg_len == 17:  # 0x11 power at coldstart = initial power
        is_power = 1
        current = (b[12] << 8) | b[11]
        voltage = (b[14] << 8) | b[13]
        power = (b[16] << 8) | b[15]
    elif msg_len == 18:  # 0x12 energy at coldstart / initial energy
        is_energy = 1
        energy_kwh = (b[12] << 16) | (b[11] << 8) | b[10]
    else:
        decoder.log_bitrow(1, fn, b, length, "unhandled message")
        return DECODE_FAIL_OTHER  # unhandled message

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Revolt-ZX7717",
        "id", "Device ID", DATA_INT, id_,
        "version", "Version", DATA_INT, version,
        "current_A", "Current", DATA_COND, is_power, DATA_FORMAT, "%.3f A", DATA_DOUBLE, current * 0.001,
        "voltage_V", "Voltage", DATA_COND, is_power, DATA_FORMAT, "%.1f V", DATA_DOUBLE, voltage * 0.1,
        "power_W", "Power", DATA_COND, is_power, DATA_FORMAT, "%.1f W", DATA_DOUBLE, power * 0.1,
        "energy_kWh", "energy_kWh", DATA_COND, is_energy, DATA_FORMAT, "%.2f kWh", DATA_DOUBLE, energy_kwh * 0.01,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
