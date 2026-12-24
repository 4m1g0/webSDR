"""`websdr` command line: serve the multi-app web SDR."""
from __future__ import annotations

import argparse
import os
import sys
import webbrowser

from aiohttp import web

from tetra_sdr.web.server import LOOPBACK, prepare_binding

from . import rates


def _rate(text: str) -> int:
    try:
        return rates.parse(text)
    except ValueError as e:
        raise argparse.ArgumentTypeError(f"{text!r} is not a sample rate such as 1.024M ({e})")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="websdr", description="Multi-app web SDR for RTL-SDR, HackRF One/Pro and ADALM-Pluto (FM, TETRA, ...)")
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
        q.add_argument("--pluto", action="append", default=[], metavar="URI",
                       help="ADALM-Pluto libiio URI that discovery cannot find, e.g. ip:192.168.2.1 (repeatable)")
        q.add_argument("--remote", action="append", default=[], metavar="HOST[:PORT]",
                       help="receiver served by rtl_tcp on another machine (repeatable; port 1234 by default)")
        q.add_argument("--soapy", action="append", default=[], metavar="ARGS",
                       help="SoapySDR device string that discovery cannot find, e.g. driver=remote,remote=tcp://192.168.1.20 (repeatable)")
        q.add_argument("--no-share", action="store_true", help="one application per receiver, even when several would fit in its bandwidth")
        q.add_argument("--max-rate", type=_rate, default=None, metavar="RATE",
                       help="highest sample rate the apps may use, e.g. 1.024M, for a small computer (default: no limit)")
        q.add_argument("--no-scan", action="store_true", help="do not enumerate radios (rtl_test, hackrf_info, iio_info) at startup")
        q.add_argument("--open-app", choices=["fm", "tetra", "lora", "sweep", "adsb", "aprs", "ism", "scanner", "sat", "tx", "ais", "dmr", "sonde", "antennas"], default=None, help="app to open in the browser")
    m = sub.add_parser("mcp", help="MCP server over stdin/stdout for AI assistants (uses the WebSDR that is running)",
                       description="Lets an AI assistant such as Claude Code use the receivers of a running WebSDR. Register it once: "
                                   "claude mcp add --scope user websdr -- websdr mcp")
    m.add_argument("--url", default=os.environ.get("WEBSDR_URL") or "http://127.0.0.1:8080", help="the running WebSDR (or WEBSDR_URL; default %(default)s)")
    m.add_argument("--token", default=os.environ.get("WEBSDR_TOKEN"), help="its access token; better in WEBSDR_TOKEN, where other users cannot see it")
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
    for mod, cls, label in (("adsb", "AdsbApp", "ADS-B"), ("aprs", "AprsApp", "APRS"), ("ism", "IsmApp", "433 MHz sensors"),
                            ("ais", "AisApp", "AIS"), ("sonde", "SondeApp", "Radiosondes"), ("dmr", "DmrApp", "DMR")):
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
    try:
        from .apps.sat.app import SatApp
        apps.append(SatApp(manager, demo=demo))
    except ImportError as e:
        print(f"Satellites app unavailable: {e}", file=sys.stderr, flush=True)
    try:
        from .apps.tx.app import TxApp
        tx = TxApp(manager, demo=demo)
        apps.append(tx)
        ism = next((a for a in apps if a.id == "ism"), None)
        if ism is not None:
            ism.attach_tx(tx)                    # 'Send to Transmit library' on a captured burst
    except ImportError as e:
        print(f"Transmit app unavailable: {e}", file=sys.stderr, flush=True)
    try:
        from .apps.scanner.app import ScannerApp
        scanner = ScannerApp(manager, demo=demo)
        apps.append(scanner)
        tetra = next((a for a in apps if a.id == "tetra"), None)
        if tetra is not None:
            scanner.attach_tetra(tetra)          # transcription hook for TETRA calls (read-only on the TETRA hub)
        dmr = next((a for a in apps if a.id == "dmr"), None)
        if dmr is not None:                      # decoded DMR voice is logged and transcribed by the scanner too
            dmr.on_call_audio = lambda call, pcm, rate: scanner.log_call("dmr", call, pcm, rate)
    except ImportError as e:
        print(f"Auto Scanner app unavailable: {e}", file=sys.stderr, flush=True)
    try:
        from .apps.antennas.app import AntennasApp
        apps.append(AntennasApp(manager, demo=demo))
    except ImportError as e:
        print(f"Antennas app unavailable: {e}", file=sys.stderr, flush=True)
    return apps


def main(argv=None) -> int:
    a = build_parser().parse_args(argv)
    if a.cmd == "mcp":
        from .mcp.stdio import main as mcp_main
        return mcp_main(a.url, a.token)
    from . import backends
    from .device import DeviceManager
    from .notify import TelegramNotifier, default_path as telegram_path
    from .server import create_shell
    from .settings import Settings, default_path

    apps: list = []
    rates.limit = a.max_rate
    if a.max_rate and a.max_rate < 2_000_000:
        print("--max-rate: ADS-B always needs 2 MS/s and uses it when it is opened", file=sys.stderr, flush=True)
    demo = bool(a.demo or a.demo_devices is not None)
    if demo:
        def install(dev):
            dev.retune_latency_samples = 131072      # behave like rtl_tcp after a retune (see RtlTcpDevice)
            for app in apps:
                app.demo_install(dev)
        manager = DeviceManager.demo(a.demo_devices if a.demo_devices is not None else 1, install, sharing=not a.no_share)
    else:
        try:
            manager = DeviceManager.rtl(parse_indices(a.devices), scan=not a.no_scan, plutos=a.pluto, sharing=not a.no_share,
                                        remotes=a.remote, soapy=a.soapy)
        except ValueError as e:
            raise SystemExit(f"websdr: {e}")
        if a.soapy and not backends.SoapyDevice.available():
            print("--soapy ignored: the SoapySDR Python module is not installed (see docs/receivers.md)", file=sys.stderr, flush=True)
    token = prepare_binding(a.host, a.token)
    apps.extend(make_apps(manager, demo))
    shell = create_shell(apps, manager, token, settings=Settings(None if demo else default_path()),
                         notifier=TelegramNotifier(None if demo else telegram_path()))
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
