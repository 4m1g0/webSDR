"""inFactory outdoor temperature and humidity sensor.

Ported from rtl_433 src/devices/infactory.c (GPL-2.0-or-later), Copyright (C) 2017 Sirius Weiß, (C) 2017 Christian W. Zuckschwerdt, (C) 2020 Hagen Patzke.

inFactory NC-3982-913/NX-5817-902, nor-tec 73383, DAY 73365, Tchibo / Infactory NC-3982-675.
Payload (40 bits):
    iiii iiii | cccc ub?? | tttt tttt | tttt hhhh | hhhh ??nn
i: id, c: CRC-4, u: TX-button, b: battery low, h: humidity (BCD, 'A0' = 100%), t: temperature in F*10 + 90 F, n: channel.
Some NC-3982-675 variants are sliced as 42-bit rows with two trailing bits after the 40-bit payload.
"""
from ..bit_util import crc4, f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


def infactory_crc_check(b):
    msg = bytearray(b[:5])
    msg_crc = msg[1] >> 4
    # for CRC computation, channel bits are at the CRC position(!)
    msg[1] = (msg[1] & 0x0F) | ((msg[4] & 0x0F) << 4)
    # crc4() only works with full bytes
    crc = crc4(msg, 4, 0x13, 0)  # Koopmann 0x9, CCITT-4; FP-4; ITU-T G.704
    crc ^= msg[4] >> 4  # last nibble is only XORed
    return crc == msg_crc


@device(key="infactory", name="inFactory, nor-tec, FreeTec NC-3982-913 temperature humidity sensor",
        modulation=OOK_PULSE_PPM, sync_width=500, short_width=2000, long_width=4000, reset_limit=5000, tolerance=750,
        fields=["model", "id", "channel", "battery_ok", "button", "temperature_F", "humidity", "mic"])
def infactory_decode(decoder, bitbuffer):
    if bitbuffer.bits_per_row[0] not in (40, 41, 42):
        return DECODE_ABORT_LENGTH
    b = bitbuffer.bb[0]
    channel = b[4] & 0x03
    if not channel:
        return DECODE_ABORT_EARLY
    if not infactory_crc_check(b):
        return DECODE_FAIL_MIC
    id_ = b[0]
    button = (b[1] >> 3) & 1
    battery_low = (b[1] >> 2) & 1
    temp_raw = (b[2] << 4) | (b[3] >> 4)
    hum_hi = b[3] & 0x0F
    hum_lo = b[4] >> 4
    humidity = hum_hi * 10 + hum_lo  # BCD, 'A0'=100%rH
    temp_f = f32((temp_raw - 900) * f32(0.1))
    if hum_lo > 9 or humidity < 10 or humidity > 100:
        return DECODE_FAIL_SANITY
    if temp_f < -40.0 or temp_f > 158.0:
        return DECODE_FAIL_SANITY
    decoder.output_data(data_make(
        "model", "", DATA_STRING, "inFactory-TH",
        "id", "ID", DATA_INT, id_,
        "channel", "Channel", DATA_INT, channel,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "button", "Button", DATA_INT, button,
        "temperature_F", "Temperature", DATA_FORMAT, "%.2f F", DATA_DOUBLE, temp_f,
        "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
