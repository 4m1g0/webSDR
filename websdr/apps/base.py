"""Interface every WebSDR app implements."""
from __future__ import annotations

from aiohttp import web


class SdrApp:
    """One selectable application of the shell. Each running app leases one receiver (slot) of the pool."""

    id = "app"
    title = "App"
    icon = "📻"
    description = ""
    device_pref: str | None = None      # slot id ("rtl1", "demo0") or "auto"/None; read by DeviceManager.acquire
    base_id: str | None = None          # id of the app this one is an instance of (None for the originals)
    instance_no = 1
    uses_receiver = True                # False: a tool that never asks for a receiver
    protected = False                   # True: no other app may take its receiver

    def __init__(self, manager, **opts) -> None:
        self.manager = manager
        self.opts = opts

    def make_instance(self, n: int) -> "SdrApp":
        """A clone of this app (same class and options) for a second/third receiver: id ``<id>-<n>``, title ``<title> #<n>``."""
        inst = type(self)(self.manager, **self.opts)
        inst.base_id, inst.instance_no = self.id, n
        inst.id, inst.title = f"{self.id}-{n}", f"{self.title} #{n}"
        inst.device_pref = "auto"
        return inst

    def subapp(self) -> web.Application:
        """Sub-application mounted by the shell at /<id>/ (its own UI at '/', plus ws/api)."""
        raise NotImplementedError

    async def activate(self, **cfg) -> None:
        """Take the device (`await self.manager.acquire(self)`) and start."""
        raise NotImplementedError

    def share_need(self, slot) -> tuple | None:
        """(centre, sample rate, width really used or None) if the app can share ``slot`` with others; None: it wants the receiver for
        itself.  Asked when the receiver is requested, with the settings of the app already in place."""
        return None

    def restart_cfg(self) -> dict:
        """What ``activate`` needs to go on as before after a stop (apps that keep their settings themselves need nothing)."""
        return {}

    async def deactivate(self) -> None:
        """Stop and free the device. Must be idempotent."""
        raise NotImplementedError

    def demo_install(self, device) -> None:
        """Demo mode only: add this app's synthetic signals to a `SyntheticDevice` (see its `extra_signals`/`extra_mpx`)."""

    def status(self) -> dict:
        return {"running": False}

    async def shutdown(self) -> None:
        """Called when the server exits."""
        await self.deactivate()
