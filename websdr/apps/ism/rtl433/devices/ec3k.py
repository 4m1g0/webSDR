"""Decoder for Voltcraft EnergyCount 3000 (ec3k, sold by Conrad), tested with RT-110.

Ported from rtl_433 src/devices/ec3k.c (GPL-2.0-or-later), Copyright (C) 2025 Michael Dreher, nospam2000 at github.com.

Also Technoline Cost Control RT-110, Velleman NETBESEM4, La Crosse Remote Cost Control Monitor RS3620.
Bit time 50 us BFSK, HDLC framed (0x7E), NRZI encoded with bit stuffing and scrambling (x^17 + x^12 + 1);
41 byte packet including a 16 bit CRC (reflected, poly 0x8408, init 0xffff, inverted).
"""
from ..bit_util import crc16lsb, u8, u16, u32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

DECODED_PAKET_LEN_BYTES = 41
PAKET_MIN_BITS = 90
PAKET_MAX_BITS = PAKET_MIN_BITS * 5 // 2  # NRZ encoding, stuffing and noise


class _Ctx:
    """``struct ec3k_decode_ctx``"""

    def __init__(self):
        self.resync()

    def resync(self):
        self.packetpos = 0  # number of bytes collected for current packet
        self.packet = 0  # 0=not in packet, 1=in packet
        self.onecount = 0  # count of consecutive 1 bits
        self.recbyte = 0  # currently received byte
        self.recpos = 0  # number of bits received for current byte (0..7)


def bit_at(bytes_, bit):
    return (bytes_[bit >> 3] >> (7 - (bit & 7))) & 1


def symbol_at(bytes_, bit):
    # NRZI decoding
    bit0 = bit_at(bytes_, bit - 1) if bit > 0 else 0
    bit1 = bit_at(bytes_, bit)
    return 1 if bit0 == bit1 else 0


def descrambled_symbol_at(bytes_, bit):
    out = symbol_at(bytes_, bit)
    if bit > 17:
        out = out ^ symbol_at(bytes_, bit - 17)
    if bit > 12:
        out = out ^ symbol_at(bytes_, bit - 12)
    return out


def unpack_nibbles(buf, start_nibble, num_nibbles):
    """maximum 8 nibbles (32 bits)"""
    val = 0
    for i in range(num_nibbles):
        val = u32((val << 4) | ((buf[(start_nibble + i) // 2] >> ((1 - ((start_nibble + i) & 1)) * 4)) & 0x0F))
    return val


def ec3k_extract_fields(decoder, packetbuffer):
    id_ = u16(unpack_nibbles(packetbuffer, 1, 4))
    time_total_low = u16(unpack_nibbles(packetbuffer, 5, 4))
    pad_1 = u16(unpack_nibbles(packetbuffer, 9, 4))
    time_on_low = u16(unpack_nibbles(packetbuffer, 13, 4))
    pad_2 = unpack_nibbles(packetbuffer, 17, 7)
    energy_low = unpack_nibbles(packetbuffer, 24, 7)
    power_current = unpack_nibbles(packetbuffer, 31, 4) / 10.0
    power_max = unpack_nibbles(packetbuffer, 35, 4) / 10.0
    # unknown? (seems to be used for internal calculations)
    energy2 = unpack_nibbles(packetbuffer, 39, 6)
    # nibbles[45:59]
    time_total_high = u16(unpack_nibbles(packetbuffer, 59, 3))
    pad_3 = unpack_nibbles(packetbuffer, 62, 5)
    energy_high = unpack_nibbles(packetbuffer, 67, 4) << 28
    time_on_high = u16(unpack_nibbles(packetbuffer, 71, 3))
    reset_counter = u8(unpack_nibbles(packetbuffer, 74, 2))
    flags = u8(unpack_nibbles(packetbuffer, 76, 1))
    pad_4 = u8(unpack_nibbles(packetbuffer, 77, 1))
    received_crc = u16(0xffff ^ (unpack_nibbles(packetbuffer, 78, 2) | (unpack_nibbles(packetbuffer, 80, 2) << 8)))
    calculated_crc = crc16lsb(packetbuffer, DECODED_PAKET_LEN_BYTES - 2, 0x8408, 0xffff)

    # convert to common units
    energy_Ws = energy_high | energy_low
    energy_kWh = energy_Ws / (1000.0 * 3600.0)  # Ws to kWh
    energy2_kWh = energy2 / (1000.0 * 3600.0)  # Ws to kWh
    time_total = u32(time_total_low | (time_total_high << 16))
    time_on = u32(time_on_low | (time_on_high << 16))

    if pad_1 != 0 or pad_2 != 0 or pad_3 != 0 or pad_4 != 0:
        decoder.logf(1, "ec3k_extract_fields",
                     "Warning: padding bits are not zero, pad_1=%u pad_2=%u pad_3=%u pad_4=%u",
                     pad_1, pad_2, pad_3, pad_4)
        return DECODE_FAIL_SANITY

    if calculated_crc != received_crc:
        decoder.logf(1, "ec3k_extract_fields", "Warning: CRC error, calculated %04X but received %04X",
                     calculated_crc, received_crc)
        return DECODE_FAIL_MIC

    data = data_make(
        "model", "", DATA_STRING, "Voltcraft-EC3k",
        "id", "", DATA_FORMAT, "%04x", DATA_INT, id_,
        "power", "Power", DATA_DOUBLE, power_current,
        "energy", "Energy", DATA_DOUBLE, energy_kWh,
        "energy2", "Energy 2", DATA_DOUBLE, energy2_kWh,
        "time_total", "Time total", DATA_INT, time_total,
        "time_on", "Time on", DATA_INT, time_on,
        "power_max", "Power max", DATA_DOUBLE, power_max,
        "reset_counter", "Reset counter", DATA_INT, reset_counter,
        "flags", "Flags", DATA_INT, flags,
        "mic", "Integrity", DATA_STRING, "CRC",
        None)
    decoder.output_data(data)
    return 1


@device(key="ec3k", name="Voltcraft EnergyCount 3000 (ec3k)", modulation=FSK_PULSE_PCM, short_width=50,
        long_width=50, tolerance=5, gap_limit=3000, reset_limit=5000, disabled=0,
        fields=["model", "id", "power", "energy", "energy2", "time_total", "time_on", "power_max", "reset_counter",
                "flags", "mic"])
def ec3k_decode(decoder, bitbuffer):
    if bitbuffer.num_rows != 1 or bitbuffer.bits_per_row[0] < PAKET_MIN_BITS:
        decoder.logf(3, "ec3k_decode", "bit_per_row %u out of range", bitbuffer.bits_per_row[0])
        return DECODE_ABORT_LENGTH  # Unrecognized data

    rc = DECODE_ABORT_EARLY
    packetbuffer = bytearray(DECODED_PAKET_LEN_BYTES)
    ctx = _Ctx()
    row = bitbuffer.bb[0]

    bufferpos = 17
    while rc != 1 and bufferpos < bitbuffer.bits_per_row[0]:
        out = descrambled_symbol_at(row, bufferpos)
        if out:
            if ctx.onecount < 6 and ctx.packetpos < DECODED_PAKET_LEN_BYTES:
                ctx.onecount += 1
                ctx.recbyte = (ctx.recbyte >> 1) | 0x80
                ctx.recpos = u8(ctx.recpos + 1)
                if ctx.recpos == 8 and ctx.packet:
                    ctx.recpos = 0
                    packetbuffer[ctx.packetpos] = ctx.recbyte
                    ctx.packetpos += 1
            else:
                ctx.resync()
        else:
            if ctx.onecount < 5 and ctx.packetpos < DECODED_PAKET_LEN_BYTES:
                # normal 0 bit
                ctx.recbyte = ctx.recbyte >> 1
                ctx.recpos = u8(ctx.recpos + 1)
                if ctx.recpos == 8 and ctx.packet:
                    ctx.recpos = 0
                    packetbuffer[ctx.packetpos] = ctx.recbyte
                    ctx.packetpos += 1
            elif ctx.onecount == 5:
                pass  # bit unstuffing: 0 after 5 ones is a stuffed 0, skip it
            # start and end of packet is marked by 6 ones surrounded by zero (0x7e)
            elif ctx.onecount == 6:
                ctx.packet = int(not ctx.packet)
                ctx.packetpos = 0
                ctx.recpos = 0
            else:
                ctx.resync()
            ctx.onecount = 0

        if ctx.packetpos >= DECODED_PAKET_LEN_BYTES:
            rc = ec3k_extract_fields(decoder, packetbuffer)
            ctx.resync()
        bufferpos += 1
    return rc
