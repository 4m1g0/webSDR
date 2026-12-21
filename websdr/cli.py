"""`websdr` command line: serve the multi-app web SDR."""
from __future__ import annotations

import argparse
import sys
import webbrowser

from aiohttp import web

from tetra_sdr.web.server import LOOPBACK, prepare_binding


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="websdr", description="Multi-app web SDR for an RTL-SDR dongle (FM, TETRA, ...)")
    sub = p.add_subparsers(dest="cmd")
    s = sub.add_parser("serve", help="start the web server (default)")
    for q in (p, s):
        q.add_argument("--host", default="127.0.0.1", help="bind address (non-loopback requires/generates a token)")
        q.add_argument("--port", type=int, default=8080)
        q.add_argument("--token", default=None, help="access token (?token=...)")
        q.add_argument("--demo", action="store_true", help="use synthetic signals instead of the dongle(s)")
        q.add_argument("--demo-devices", type=int, default=None, metavar="N",
                       help="number of synthetic receivers (implies --demo; default 1)")
        q.add_argument("--devices", "-d", "--device", dest="devices", default=None, metavar="0,1",
                       help="RTL-SDR indices to manage, comma separated (default: all found)")
        q.add_argument("--no-scan", action="store_true", help="do not enumerate dongles with rtl_test at startup")
        q.add_argument("--open-app", choices=["fm", "tetra", "lora", "sweep", "adsb", "aprs", "ism"], default=None, help="app to open in the browser")
    return p


def parse_indices(text: str | None) -> list[int] | None:
    if text is None or not str(text).strip():
        return None
    try:
        out = [int(x) for x in str(text).split(",") if x.strip() != ""]
    except ValueError:
        raise SystemExit(f"websdr: --devices expects comma separated integers, got {text!r}")
    if any(i < 0 for i in out):
        raise SystemExit("websdr: device indices must be >= 0")
    return list(dict.fromkeys(out)) or None


def make_apps(manager, demo: bool):
    from .apps.tetra.app import TetraApp
    apps = []
    try:
        from .apps.fm.app import FmApp
        apps.append(FmApp(manager))
    except ImportError as e:
        print(f"FM app unavailable: {e}", file=sys.stderr, flush=True)
    apps.append(TetraApp(manager, demo=demo))
    try:
        from .apps.sweep.app import SweepApp
        apps.append(SweepApp(manager))
    except ImportError as e:
        print(f"Spectrum analyzer app unavailable: {e}", file=sys.stderr, flush=True)
    for mod, cls, label in (("adsb", "AdsbApp", "ADS-B"), ("aprs", "AprsApp", "APRS"), ("ism", "IsmApp", "433 MHz sensors")):
        try:
            m = __import__(f"websdr.apps.{mod}.app", fromlist=[cls])
            apps.append(getattr(m, cls)(manager))
        except ImportError as e:
            print(f"{label} app unavailable: {e}", file=sys.stderr, flush=True)
    try:
        from .apps.lora.app import LoraApp
        apps.append(LoraApp(manager))
    except ImportError as e:
        print(f"LoRa app unavailable: {e}", file=sys.stderr, flush=True)
    return apps


def main(argv=None) -> int:
    a = build_parser().parse_args(argv)
    from .device import DeviceManager
    from .server import create_shell

    apps: list = []
    demo = bool(a.demo or a.demo_devices is not None)
    if demo:
        def install(dev):
            dev.retune_latency_samples = 131072      # behave like rtl_tcp after a retune (see RtlTcpDevice)
            for app in apps:
                app.demo_install(dev)
        manager = DeviceManager.demo(a.demo_devices if a.demo_devices is not None else 1, install)
    else:
        manager = DeviceManager.rtl(parse_indices(a.devices), scan=not a.no_scan)
    token = prepare_binding(a.host, a.token)
    apps.extend(make_apps(manager, demo))
    shell = create_shell(apps, manager, token)
    shown = "localhost" if a.host in ("0.0.0.0", "::") else a.host
    params = [f"token={token}"] if token else []
    if a.open_app:
        params.append(f"app={a.open_app}")
    url = f"http://{shown}:{a.port}/" + ("?" + "&".join(params) if params else "")
    print(f"websdr: {url}", flush=True)
    if a.host not in LOOPBACK:
        print("Listening beyond loopback: use this machine's address from the other computer.", flush=True)
    if a.open_app:
        async def _open(_app):
            webbrowser.open(url)
        shell.on_startup.append(_open)
    web.run_app(shell, host=a.host, port=a.port, print=None, shutdown_timeout=2.0)
    return 0


if __name__ == "__main__":
    sys.exit(main())
