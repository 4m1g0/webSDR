"""Standalone Python port of rtl_433 (GPL-2.0-or-later): OOK/FSK pulse detection, pulse slicers, bit buffers, helpers
and the device decoders.

Public API::

    from websdr.apps.ism.rtl433 import decode_iq, decode_pulses, get_devices, PulseData, BitBuffer, data_make

    events = decode_iq(cu8_bytes, 250_000, freq=433.92e6)          # list of dicts, rtl_433 JSON keys
    events = decode_pulses(PulseData.from_us(pairs), devices=get_devices(keys=["nexus"]))

See ``docs/rtl433-port.md`` ("Writing a device") for how to add a decoder.
"""
from .bitbuffer import BitBuffer
from .output import data_make, to_json
from .pulse_data import PulseData
from .registry import Device, all_templates, device, discover, get_devices
from .runner import Runner, decode_iq, decode_pulses

__all__ = ["BitBuffer", "data_make", "to_json", "PulseData", "Device", "all_templates", "device", "discover",
           "get_devices", "Runner", "decode_iq", "decode_pulses"]
