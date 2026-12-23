"""Detect radios being plugged in or out without polling the (slow, intrusive) enumeration tools.

On Linux the USB bus is listed in sysfs; a signature of the known radios (RTL2832U dongles, HackRF, ADALM-Pluto) is compared
every ``interval`` seconds and the manager is rescanned only when it changes.  Elsewhere (no sysfs) nothing is watched: the
*Rescan* button still works.
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path

log = logging.getLogger("websdr.hotplug")

SYSFS = Path("/sys/bus/usb/devices")
KNOWN = {("0bda", "2832"), ("0bda", "2838"),                       # RTL2832U dongles
         ("1d50", "6089"), ("1d50", "604b"), ("1d50", "cc15"),       # HackRF One / Jawbreaker / Rad1o
         ("0456", "b673")}                                           # ADALM-Pluto


def usb_signature(root: Path = SYSFS) -> frozenset | None:
    """Set of (bus, device, vendor, product) of the known radios on the bus, or None if the bus cannot be read."""
    try:
        entries = list(root.iterdir())
    except OSError:
        return None
    out = set()
    for d in entries:
        try:
            vid = (d / "idVendor").read_text().strip().lower()
            pid = (d / "idProduct").read_text().strip().lower()
        except OSError:
            continue
        if (vid, pid) in KNOWN:
            try:
                out.add((d.name, vid, pid, (d / "devnum").read_text().strip()))
            except OSError:
                out.add((d.name, vid, pid, ""))
    return frozenset(out)


async def watch(manager, interval: float = 2.0, settle: float = 1.5, root: Path = SYSFS) -> None:
    """Rescan ``manager`` whenever the set of known radios on the USB bus changes (runs until cancelled)."""
    last = usb_signature(root)
    if last is None:
        return
    loop = asyncio.get_running_loop()
    while True:
        await asyncio.sleep(interval)
        sig = usb_signature(root)
        if sig is None or sig == last:
            continue
        await asyncio.sleep(settle)                  # let udev / the kernel finish setting the device up
        sig = usb_signature(root) or sig
        try:
            await loop.run_in_executor(None, manager.rescan)
            log.info("radios changed: rescanned")
        except Exception as e:                       # never let a failed enumeration stop the watcher
            log.warning("rescan after a USB change failed: %s", e)
        last = sig
