"""Honeywell ActivLink, wireless door bell, PIR Motion sensor, Door/Window Contact sensor.

Ported from rtl_433 src/devices/honeywell_wdb.c (GPL-2.0-or-later), Copyright (C) 2018 Benjamin Larsson.

Frame documentation courtesy of https://github.com/klohner/honeywell-wireless-doorbell. 48 bit frames (inverted):
key id (20 bits), device type, flag data (alert, door/window, secret knock, relay, low battery) and an even parity bit.
"""
from ..bit_util import parity_bytes
from ..constants import (DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         DECODE_FAIL_SANITY, FSK_PULSE_PWM, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device

_FIELDS = ["model", "subtype", "id", "battery_ok", "alert", "secret_knock", "open", "tampered", "relay", "mic"]


def honeywell_wdb_callback(decoder, bitbuffer):
    # The device transmits many rows, check for 4 matching rows.
    row = bitbuffer.find_repeated_row(4, 48)
    if row < 0:
        return DECODE_ABORT_EARLY
    bytes_ = bitbuffer.bb[row]

    if bitbuffer.bits_per_row[row] != 48:
        return DECODE_ABORT_LENGTH

    bitbuffer.invert()

    # Parity check (must be EVEN)
    parity = parity_bytes(bytes_, 6)

    # No need to decode/extract values for simple test
    if ((not bytes_[0] and not bytes_[2] and not bytes_[4] and not bytes_[5])
            or (bytes_[0] == 0xff and bytes_[2] == 0xff and bytes_[4] == 0xff and bytes_[5] == 0xff)):
        decoder.log(2, "honeywell_wdb_callback", "DECODE_FAIL_SANITY data all 0x00 or 0xFF")
        return DECODE_FAIL_SANITY

    if parity:  # ODD parity detected
        decoder.log_bitbuffer(2, "honeywell_wdb_callback", bitbuffer,
                              "Parity check on row %d failed (%d)" % (row, parity))
        return DECODE_FAIL_MIC

    device_ = (bytes_[0] << 12) | (bytes_[1] << 4) | (bytes_[2] >> 4)
    type_ = (bytes_[3] & 0x70) >> 4
    if type_ == 0x1:
        class_ = "PIR-Motion"
    elif type_ == 0x2:
        class_ = "Doorbell"
    elif type_ == 0x5:
        class_ = "Contact"
    else:
        class_ = "Unknown"
    tmp = bytes_[4] & 0x3
    if tmp == 0x0:
        alert = "Normal"
    elif tmp in (0x1, 0x2):
        alert = "High"
    elif tmp == 0x3:
        alert = "Full"
    else:
        alert = "Unknown"
    # this bit appears to have two uses depending on whether the sensor is a bell push or contact sensor
    secret_knock = (bytes_[5] & 0x10) >> 4
    tampered = secret_knock
    if type_ == 0x5:
        secret_knock = 0
    else:
        tampered = 0
    relay = (bytes_[5] & 0x8) >> 3
    battery = (bytes_[5] & 0x2) >> 1
    opened = (bytes_[5] & 0x20) >> 5
    closed = (bytes_[5] & 0x40) >> 6
    # this catches the tamper signal when the open/close is not valid
    if opened and not closed:
        open_ = 1
    elif not opened and closed:
        open_ = 0
    else:
        open_ = -1

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Honeywell-ActivLink",
        "subtype", "Class", DATA_STRING, class_,
        "id", "Id", DATA_FORMAT, "%x", DATA_INT, device_,
        "battery_ok", "Battery", DATA_INT, int(not battery),
        "alert", "Alert", DATA_STRING, alert,
        "secret_knock", "Secret Knock", DATA_FORMAT, "%d", DATA_INT, secret_knock,
        "open", "Open", DATA_FORMAT, "%d", DATA_INT, open_,
        "tampered", "Tampered", DATA_FORMAT, "%d", DATA_INT, tampered,
        "relay", "Relay", DATA_FORMAT, "%d", DATA_INT, relay,
        "mic", "Integrity", DATA_STRING, "PARITY"))
    return 1


device(key="honeywell_wdb", name="Honeywell ActivLink, Wireless Doorbell", modulation=OOK_PULSE_PWM,
       short_width=175, long_width=340, gap_limit=0, reset_limit=5000, sync_width=500,
       fields=_FIELDS)(honeywell_wdb_callback)
device(key="honeywell_wdb_fsk", name="Honeywell ActivLink, Wireless Doorbell (FSK)", modulation=FSK_PULSE_PWM,
       short_width=160, long_width=320, gap_limit=0, reset_limit=560, sync_width=500,
       fields=_FIELDS)(honeywell_wdb_callback)
