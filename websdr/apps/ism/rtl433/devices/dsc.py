"""DSC - Digital Security Controls 433 MHz wireless security contacts (doors, windows, smoke, CO2, water).

Ported from rtl_433 src/devices/dsc.c (GPL-2.0-or-later), Copyright (C) 2015 Tommy Vestermark,
Copyright (C) 2015 Robert C. Terzi.

48 bit packets: sync bits every 8 data bits (SSSSdddd ddddSddd ...), status, ESN, CRC8 (reflected, poly 0xf5, init 0x3d).
"""
from ..bit_util import crc8le
from ..constants import (DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_FAIL_MIC, DECODE_FAIL_SANITY,
                         OOK_PULSE_RZ)
from ..output import data_make
from ..registry import device

DSC_CT_MSGLEN = 5

_FIELDS = ["model", "id", "closed", "event", "tamper", "status", "battery_ok", "esn", "exception", "status_hex",
           "xactivity", "xtamper1", "xtamper2", "mic"]


def dsc_callback(decoder, bitbuffer):
    valid_cnt = 0
    bytes_ = bytearray(5)
    result = 0

    for row in range(bitbuffer.num_rows):
        if bitbuffer.bits_per_row[row] > 0:
            decoder.logf(2, "dsc_callback", "row %d bit count %d", row, bitbuffer.bits_per_row[row])

        # Number of bits in the packet should be 48 but due to the encoding of trailing zeros up to 10 zero
        # bits could be added, so it is normal to get a 58 bit packet.
        if bitbuffer.bits_per_row[row] < 48 or bitbuffer.bits_per_row[row] > 70:  # should be 48 at most
            if bitbuffer.bits_per_row[row] > 0:
                decoder.logf(2, "dsc_callback", "row %d invalid bit count %d", row, bitbuffer.bits_per_row[row])
            result = DECODE_ABORT_EARLY
            continue  # DECODE_ABORT_EARLY

        b = bitbuffer.bb[row]

        # Validate Sync/Start bits == 1 and are in the right position
        if not ((b[0] & 0xF0) and  # First 4 bits are start/sync bits
                (b[1] & 0x08) and  # Another sync/start bit between
                (b[2] & 0x04) and  # every 8 data bits
                (b[3] & 0x02) and
                (b[4] & 0x01)):
            decoder.log_bitrow(2, "dsc_callback", b, 40, "Invalid start/sync bits ")
            result = DECODE_ABORT_EARLY
            continue  # DECODE_ABORT_EARLY

        bytes_[0] = ((b[0] & 0x0F) << 4) | ((b[1] & 0xF0) >> 4)
        bytes_[1] = ((b[1] & 0x07) << 5) | ((b[2] & 0xF8) >> 3)
        bytes_[2] = ((b[2] & 0x03) << 6) | ((b[3] & 0xFC) >> 2)
        bytes_[3] = ((b[3] & 0x01) << 7) | ((b[4] & 0xFE) >> 1)
        bytes_[4] = b[5]

        # prevent false positive of: ff ff ff ff 00
        if bytes_[0] == 0xff and bytes_[1] == 0xff and bytes_[2] == 0xff and bytes_[3] == 0xff:
            result = DECODE_FAIL_SANITY
            continue  # DECODE_FAIL_SANITY

        decoder.log_bitrow(1, "dsc_callback", bytes_, 40, "Contact Raw Data")

        status = bytes_[0]
        esn = (bytes_[1] << 16) | (bytes_[2] << 8) | bytes_[3]
        crc = bytes_[4]

        if crc8le(bytes_, DSC_CT_MSGLEN, 0xf5, 0x3d) != 0:
            decoder.logf(1, "dsc_callback", "Contact bad CRC: %06X, Status: %02X, CRC: %02X", esn, status, crc)
            result = DECODE_FAIL_MIC
            continue  # DECODE_FAIL_MIC

        # Decode status bits:
        s_closed = int((status & 0x02) == 0x02)  # 0x02 = Closed/OK/Restored
        s_event = int((status & 0x40) != 0x40)  # 0x40 = Heartbeat (not an open/close event)
        s_battery_low = int((status & 0x08) == 0x08)  # 0x08 Battery Low
        # Tamper: 0x10 set or 0x01 unset indicate tamper
        s_tamper = int(((status & 0x01) != 0x01) or ((status & 0x10) == 0x10))
        # "experimental" (naming might change)
        s_xactivity = int((status & 0x20) == 0x20)
        # Break out 2 tamper bits
        s_xtamper1 = int((status & 0x01) != 0x01)  # 0x01 set: case closed/no tamper
        s_xtamper2 = int((status & 0x10) == 0x10)  # tamper event or EOL problem
        # exception/states not seen: 0x80 is always set and 0x04 has never been set.
        s_exception = int(((status & 0x80) != 0x80) or ((status & 0x04) == 0x04))

        status_str = "%02x" % status
        esn_str = "%06x" % esn

        data = data_make(
            "model", "", DATA_STRING, "DSC-Security",
            "id", "", DATA_INT, esn,
            "closed", "", DATA_INT, s_closed,
            "event", "", DATA_INT, s_event,
            "tamper", "", DATA_INT, s_tamper,
            "battery_ok", "Battery", DATA_INT, int(not s_battery_low),
            "xactivity", "", DATA_INT, s_xactivity,
            "xtamper1", "", DATA_INT, s_xtamper1,
            "xtamper2", "", DATA_INT, s_xtamper2,
            "exception", "", DATA_INT, s_exception,
            "esn", "", DATA_STRING, esn_str,
            "status", "", DATA_INT, status,
            "status_hex", "", DATA_STRING, status_str,
            "mic", "Integrity", DATA_STRING, "CRC",
            None)
        decoder.output_data(data)
        valid_cnt += 1  # Have a valid packet.

    if valid_cnt:
        return 1
    # Only returns the latest result, but better than nothing.
    return result


device(key="dsc_security", name="DSC Security Contact", modulation=OOK_PULSE_RZ, short_width=250, long_width=500,
       reset_limit=5000, fields=_FIELDS)(dsc_callback)

# Used for EV-DW4927, WS4975 and WS4945.
device(key="dsc_security_ws4945", name="DSC Security Contact (WS4945)", modulation=OOK_PULSE_RZ, short_width=536,
       long_width=1072, reset_limit=9000, fields=_FIELDS)(dsc_callback)
