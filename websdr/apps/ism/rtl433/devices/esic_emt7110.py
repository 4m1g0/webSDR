"""ESIC EMT7110 power meter (for EMR7370 receiver).

Ported from rtl_433 src/devices/esic_emt7110.c (GPL-2.0-or-later), Copyright (C) 2019 Christian W. Zuckschwerdt
<zany@triq.net>, samples and analysis by Petter Reinholdtsen.

868.28 MHz FSK, 9.579 kbit/s, preamble 0xAAAA, sync word 0x2DD4. Data layout:

    II II II II FP PP CC CC VV UE EE XX
"""
from ..bit_util import add_bytes, f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="esic_emt7110", name="ESIC EMT7110 power meter", modulation=FSK_PULSE_PCM, short_width=104,
        long_width=104, reset_limit=10000,
        fields=["model", "id", "power_W", "current_A", "voltage_V", "energy_kWh", "pairing", "connected", "mic"])
def esic_emt7110_decode(decoder, bitbuffer):
    preamble = bytes([0xAA, 0x2D, 0xD4])
    b = bytearray(12)

    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY
    if bitbuffer.bits_per_row[0] < 120 or bitbuffer.bits_per_row[0] > 140:
        return DECODE_ABORT_LENGTH

    offset = bitbuffer.search(0, 0, preamble, len(preamble) * 8)
    offset += len(preamble) * 8  # skip preamble
    if offset > bitbuffer.bits_per_row[0]:
        return DECODE_ABORT_EARLY
    bitbuffer.extract_bytes(0, offset, b, 96)

    chk = add_bytes(b, 12)
    if chk & 0xff:
        return DECODE_FAIL_MIC

    id_ = (b[0] << 24) | (b[1] << 16) | (b[2] << 8) | b[3]
    pairing = (b[4] & 0x80) >> 7
    connected = (b[4] & 0x40) >> 6
    power_raw = ((b[4] & 0x3f) << 8) | b[5]
    power_w = f32(power_raw * f32(0.5))
    current_ma = (b[6] << 8) | b[7]
    current_a = f32(current_ma * f32(0.001))
    voltage_v = f32((b[8] + 256) * f32(0.5))
    energy_raw = ((b[9] & 0x3f) << 8) | b[10]
    energy_kwh = f32(energy_raw * f32(0.01))

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "ESIC-EMT7110",
        "id", "Sensor ID", DATA_FORMAT, "%08x", DATA_INT, id_,
        "power_W", "Power", DATA_FORMAT, "%.1f W", DATA_DOUBLE, power_w,
        "current_A", "Current", DATA_FORMAT, "%.3f A", DATA_DOUBLE, current_a,
        "voltage_V", "Voltage", DATA_FORMAT, "%.1f V", DATA_DOUBLE, voltage_v,
        "energy_kWh", "Energy", DATA_FORMAT, "%.2f kWh", DATA_DOUBLE, energy_kwh,
        "pairing", "Pairing?", DATA_INT, pairing,
        "connected", "Connected?", DATA_INT, connected,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
