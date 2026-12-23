"""WebSDR shell: app menu, device info, activation API, one token check for everything."""
from __future__ import annotations

import asyncio
import hmac
import json
from pathlib import Path

from aiohttp import web

from .notify import TelegramError, TelegramNotifier
from .settings import Settings

COOKIE = "tetra_token"                 # same cookie name as the standalone TETRA server
STATIC_DIR = Path(__file__).parent / "static"
APPS_KEY = web.AppKey("apps")
MANAGER_KEY = web.AppKey("manager")
TOKEN_KEY = web.AppKey("token", str)
ORIGINALS_KEY = web.AppKey("originals")
INSTANCES_KEY = web.AppKey("instances")
CFG_KEY = web.AppKey("cfg")
SETTINGS_KEY = web.AppKey("settings", Settings)
PUSH_KEY = web.AppKey("push")
NOTIFY_KEY = web.AppKey("notify", TelegramNotifier)
PUSH_SECONDS = 1.0                     # the shell socket looks for changes this often (lease changes are sent at once)
EXTRA_INSTANCES = 3                    # dormant clones pre-mounted per app (aiohttp cannot mount sub-apps after startup)


class _Instance:
    def __init__(self, app) -> None:
        self.app, self.created = app, False


@web.middleware
async def auth_middleware(request: web.Request, handler):
    token = request.app[TOKEN_KEY]
    if not token:
        return await handler(request)
    supplied = request.query.get("token")
    auth = request.headers.get("Authorization", "")
    given = supplied or (auth[7:].strip() if auth[:7].lower() == "bearer " else "") or request.cookies.get(COOKIE) or ""
    if not hmac.compare_digest(given.encode(), token.encode()):
        return web.Response(status=401, text="Unauthorized: a valid ?token= is required")
    try:
        resp = await handler(request)
    except web.HTTPException as e:
        resp = e
    if supplied and isinstance(resp, web.StreamResponse) and not resp.prepared:
        resp.set_cookie(COOKIE, token, httponly=True, samesite="Lax", max_age=30 * 86400)
    if isinstance(resp, web.HTTPException):
        raise resp
    return resp


async def _revalidate_ui_files(request: web.Request, response: web.StreamResponse) -> None:
    """Pages, scripts and styles are revalidated on every load (ETag/304), so a browser never runs a stale copy of an app's UI
    after the server was updated; the cost is one conditional request per file."""
    ctype = (response.content_type or "")
    if "Cache-Control" not in response.headers and ctype in ("text/html", "text/css", "application/javascript",
                                                              "text/javascript", "application/x-javascript"):
        response.headers["Cache-Control"] = "no-cache"


def _entry(app, manager, request_app=None) -> dict:
    status = app.status()
    held = [sl.id for sl in manager.holds(app)]
    out = {"id": app.id, "title": app.title, "icon": app.icon, "description": app.description,
           "running": bool(status.get("running")), "active": bool(held), "status": status,
           "device": held, "device_pref": app.device_pref or "auto", "protected": bool(app.protected),
           "base": app.base_id or app.id, "instance": app.base_id is not None,
           "receiver": bool(getattr(app, "uses_receiver", True)),
           "can_share": [s.id for s in manager.slots if s.leases and s.id not in held and manager.can_share(app, s)]}
    if request_app is not None:
        out["can_instance"] = any(not x.created for x in request_app[INSTANCES_KEY].get(app.base_id or app.id, []))
    return out


def _devices(manager) -> dict:
    """Pool state for the UI: every slot with its owner/role and serial warnings."""
    info = manager.info()
    count: dict[str, int] = {}
    for d in info["devices"]:
        if d["serial"] and d["kind"] == "rtl":
            count[d["serial"]] = count.get(d["serial"], 0) + 1
    devs = []
    for d in info["devices"]:
        dup = bool(d["serial"]) and d["kind"] == "rtl" and count[d["serial"]] > 1
        slot = manager.slot(d["id"])
        if d["owner"] and d["center_hz"] is None and slot.lease is not None:        # TETRA drives rtl_sdr by itself
            mhz = slot.lease.app.status().get("freq_mhz")
            d = {**d, "center_hz": mhz * 1e6 if mhz else None}
        devs.append({**d, "state": "busy" if d["owner"] else ("free" if d["present"] else "absent"),
                     "duplicate_serial": dup,
                     "held_apps": [getattr(le.app, "title", None) for le in slot.leases]})
    return {"kind": info["kind"], "devices": devs,
            "duplicate_serial": any(d["duplicate_serial"] for d in devs),
            "free": sum(1 for d in devs if d["state"] == "free" and not d["reserved"])}


async def index(request: web.Request):
    f = STATIC_DIR / "index.html"
    if not f.exists():
        return web.Response(status=503, text="UI files are missing (websdr/static/index.html)")
    return web.FileResponse(f, headers={"Cache-Control": "no-cache"})


def _visible(request: web.Request):
    """Original apps plus the instances the user has created, in menu order."""
    out = []
    for a in request.app[ORIGINALS_KEY]:
        out.append(a)
        out.extend(i.app for i in request.app[INSTANCES_KEY].get(a.id, []) if i.created)
    return out


async def api_apps(request: web.Request):
    manager = request.app[MANAGER_KEY]
    return web.json_response([_entry(a, manager, request.app) for a in _visible(request)])


def _find(request: web.Request):
    app = request.app[APPS_KEY].get(request.match_info["id"])
    if app is None:
        raise web.HTTPNotFound(text=json.dumps({"error": "unknown app"}), content_type="application/json")
    return app


async def _body(request: web.Request) -> dict:
    body = await request.json() if request.can_read_body else {}
    if not isinstance(body, dict):
        raise ValueError("JSON object expected")
    return body


def _error(e, status: int = 400):
    return web.json_response({"error": str(e)}, status=status)


async def _restart(request: web.Request, app) -> None:
    """Start an app again with the parameters it had."""
    await app.activate(**{**request.app[CFG_KEY].get(app.id, {}), **app.restart_cfg()})


# ---- what is remembered across restarts of the server
def _load_receivers(manager, st: Settings) -> None:
    for s in manager.slots:
        c = st.receivers.get(manager.key(s), {})
        band = c.get("band")
        s.label, s.ppm, s.reserved = str(c.get("label") or ""), int(c.get("ppm") or 0), bool(c.get("reserved"))
        s.antenna = str(c.get("antenna") or "")
        s.bias = s.bias or (c.get("bias") is True and s.has_bias)
        s.band = (float(band[0]), float(band[1])) if isinstance(band, list) and len(band) == 2 else None


def _load_apps(manager, st: Settings, apps: dict) -> None:
    """Receiver choices are stored by serial number; one that is not plugged in now is applied when it appears."""
    by_key = {manager.key(s): s for s in manager.slots if s.present}
    for id, c in st.apps.items():
        a = apps.get(id)
        if a is None:
            continue
        a.protected = bool(c.get("protected"))
        if c.get("device") in by_key and (a.device_pref or "auto") == "auto":
            a.device_pref = by_key[c["device"]].id


def _remember_app(request: web.Request, app) -> None:
    st, manager = request.app[SETTINGS_KEY], request.app[MANAGER_KEY]
    s = manager.slot(app.device_pref) if app.device_pref else None
    c = {k: v for k, v in (("device", manager.key(s) if s else None), ("protected", app.protected)) if v}
    if c:
        st.apps[app.id] = c
    else:
        st.apps.pop(app.id, None)
    st.save()


async def api_activate(request: web.Request):
    app = _find(request)
    try:
        cfg = await _body(request)
        await app.activate(**cfg)
        request.app[CFG_KEY][app.id] = cfg
    except (ValueError, TypeError) as e:
        return web.json_response({"error": str(e)}, status=400)
    except Exception as e:      # device busy, missing binary, ...
        return web.json_response({"error": str(e)}, status=503)
    return web.json_response(_entry(app, request.app[MANAGER_KEY], request.app))


async def api_deactivate(request: web.Request):
    app = _find(request)
    await app.deactivate()
    return web.json_response(_entry(app, request.app[MANAGER_KEY], request.app))


async def api_app_device(request: web.Request):
    """Choose the receiver of an app; a running app is restarted on the new slot.  With ``"swap": true`` the app that has that
    receiver gets the old one of this app (or a free one) instead of being stopped."""
    app = _find(request)
    manager = request.app[MANAGER_KEY]
    try:
        body = await _body(request)
        want = body.get("device")
        if want in (None, ""):
            want = "auto"
        if not isinstance(want, str):
            raise ValueError("device must be a slot id or 'auto'")
        if want != "auto":
            sl = manager.slot(want)
            if sl is None or not sl.present:
                raise ValueError(f"unknown or absent device {want!r}")
    except (ValueError, TypeError) as e:
        return web.json_response({"error": str(e)}, status=400)
    other = None
    if want != "auto" and not manager.can_share(app, manager.slot(want)):        # apps that fit together just share it
        rivals = [le for le in manager.slot(want).leases if le.app is not app and not le.elastic]
        guard = next((le.app for le in rivals if le.app.protected), None)
        if guard is not None:
            return _error(f"{manager.slot(want).title} is protected by {guard.title}", 409)
        other = rivals[0].app if rivals and body.get("swap") else None
    mine = [s for s in manager.holds(app) if not s.lease_of(app).elastic]
    was_running = bool(app.status().get("running") or manager.holds(app))
    spare = mine[0] if mine else next(iter(manager.free_slots()), None)
    app.device_pref = want
    _remember_app(request, app)
    if other is not None and spare is not None:
        await other.deactivate()
    if was_running:
        await app.deactivate()
    try:
        if was_running:
            await _restart(request, app)
        if other is not None and spare is not None:
            other.device_pref = spare.id
            _remember_app(request, other)
            await _restart(request, other)
    except Exception as e:
        return web.json_response({"error": str(e), **_entry(app, manager, request.app)}, status=503)
    return web.json_response(_entry(app, manager, request.app))


async def api_app_protect(request: web.Request):
    """``{"protected": bool}``: a protected app keeps its receiver whatever other apps ask for."""
    app = _find(request)
    try:
        app.protected = bool((await _body(request)).get("protected"))
    except ValueError as e:
        return _error(e)
    _remember_app(request, app)
    return web.json_response(_entry(app, request.app[MANAGER_KEY], request.app))


async def api_app_resume(request: web.Request):
    """Give an app its receiver back after another one took it (``{"device": slot}``), without changing its stored choice."""
    app = _find(request)
    try:
        want = (await _body(request)).get("device")
    except ValueError as e:
        return _error(e)
    pref = app.device_pref
    try:
        if want:
            app.device_pref = want
        await _restart(request, app)
    except (ValueError, TypeError) as e:
        return _error(e)
    except Exception as e:
        return _error(e, 503)
    finally:
        app.device_pref = pref
    return web.json_response(_entry(app, request.app[MANAGER_KEY], request.app))


async def api_device_config(request: web.Request):
    """Name, crystal correction, antenna band, reservation and bias tee of a receiver (any subset)."""
    manager, st = request.app[MANAGER_KEY], request.app[SETTINGS_KEY]
    s = manager.slot(request.match_info["slot"])
    if s is None:
        return _error("unknown receiver", 404)
    try:
        body = await _body(request)
        label, ppm, reserved, band, antenna = s.label, s.ppm, s.reserved, s.band, s.antenna
        if "antenna" in body:
            antenna = str(body["antenna"] or "").strip()[:64]
        if "label" in body:
            label = str(body["label"] or "").strip()[:40]
        if "ppm" in body:
            ppm = int(body["ppm"] or 0)
            if abs(ppm) > 200:
                raise ValueError("ppm must be between -200 and 200")
        if "bias" in body and not isinstance(body["bias"], bool):
            raise ValueError("bias must be true or false")
        if "bias" in body and not s.has_bias:
            raise ValueError(f"the bias tee of {s.title} cannot be switched from here")
        if "reserved" in body:
            reserved = bool(body["reserved"])
        if "band" in body:
            band = body["band"]
            if band is not None:
                if not isinstance(band, (list, tuple)) or len(band) != 2:
                    raise ValueError("band must be [low_hz, high_hz] or null")
                band = (float(band[0]), float(band[1]))
                if not 0 <= band[0] < band[1] <= 1e10:
                    raise ValueError("the band must go from a lower to a higher frequency")
    except (ValueError, TypeError) as e:
        return _error(e)
    retune = ppm != s.ppm
    s.label, s.ppm, s.reserved, s.band, s.antenna = label, ppm, reserved, band, antenna
    failed, again = None, []
    if "bias" in body and body["bias"] != s.bias:
        try:
            again = await manager.set_bias(s, body["bias"])
        except Exception as e:
            failed = e
    # power goes into a cable: it is only remembered for a dongle that its serial number identifies, never for "the second one"
    known = s.kind != "rtl" or manager.key(s) != s.id
    c = {k: v for k, v in (("label", label), ("ppm", ppm), ("bias", s.bias and known), ("reserved", reserved), ("band", list(band) if band else None), ("antenna", antenna)) if v}
    if c:
        st.receivers[manager.key(s)] = c
    else:
        st.receivers.pop(manager.key(s), None)
    st.save()
    if retune and s.lease is not None:
        for d in [d for le in s.leases for d in le.devices if d._is_open]:
            try:
                await asyncio.get_running_loop().run_in_executor(None, d.refresh_ppm)
            except Exception:                  # closed meanwhile: the next open applies it
                pass
    manager._notify()
    if failed is not None:
        return _error(f"bias tee not switched: {failed}", 503)
    for app in again:
        try:
            await _restart(request, app)
        except Exception as e:
            return _error(f"bias tee on, but {app.title} did not start again: {e}", 503)
    return web.json_response(_devices(manager))


async def api_remote(request: web.Request):
    """``{"add": "host:port"}`` or ``{"remove": slot}``: receivers served by rtl_tcp on other machines."""
    manager, st = request.app[MANAGER_KEY], request.app[SETTINGS_KEY]
    try:
        body = await _body(request)
        if body.get("remove"):
            s = manager.slot(str(body["remove"]))
            if s is None:
                return _error("unknown receiver", 404)
            manager.remove_remote(s)
            st.receivers.pop(f"rtl:{s.remote}", None)
        else:
            s = manager.add_remote(str(body.get("add") or ""))
            _load_receivers(manager, st)
    except (ValueError, TypeError) as e:
        return _error(e)
    except Exception as e:
        return _error(e, 409)
    st.remotes = [s.remote for s in manager.slots if s.remote]
    st.save()
    return web.json_response(_devices(manager))


def _same_origin(request: web.Request) -> None:
    """A page of another site open in the same browser must not be able to redirect the messages."""
    from urllib.parse import urlsplit
    o = request.headers.get("Origin")
    if o and urlsplit(o).netloc.lower() != request.host.lower():
        raise web.HTTPForbidden(text=json.dumps({"error": "request from another site"}), content_type="application/json")


async def api_telegram(request: web.Request):
    """Settings of the Telegram channel (the token goes in but never comes out)."""
    n = request.app[NOTIFY_KEY]
    if request.method == "POST":
        _same_origin(request)
        try:
            n.configure(await _body(request))
        except (ValueError, TypeError, AttributeError) as e:
            return _error(e)
    return web.json_response(n.info())


async def api_telegram_test(request: web.Request):
    _same_origin(request)
    n = request.app[NOTIFY_KEY]
    try:
        await asyncio.get_running_loop().run_in_executor(None, n.test)
    except TelegramError as e:
        return _error(e, 502)
    return web.json_response(n.info())


# ---- push channel of the shell
class _Push:
    """Wakes the shell sockets when leases change (the manager may notify from another thread)."""

    def __init__(self) -> None:
        self.loop: asyncio.AbstractEventLoop | None = None
        self.waiters: set[asyncio.Event] = set()
        self.sockets: set[web.WebSocketResponse] = set()

    def notify(self) -> None:
        if self.loop is not None and not self.loop.is_closed():
            self.loop.call_soon_threadsafe(lambda: [w.set() for w in self.waiters])


def _snapshot(request: web.Request) -> dict:
    manager = request.app[MANAGER_KEY]
    apps = []
    for a in _visible(request):
        e = _entry(a, manager, request.app)
        st = e.pop("status")
        apps.append({**e, "clients": st.get("clients"), "error": st.get("error")})
    return {"type": "state", "apps": apps, "devices": _devices(manager), "events": list(manager.events)}


async def api_ws(request: web.Request):
    """State of the tabs and the receivers: once on connection and then only when something changes."""
    push = request.app[PUSH_KEY]
    ws = web.WebSocketResponse(heartbeat=20)
    await ws.prepare(request)
    wake = asyncio.Event()
    push.waiters.add(wake)
    push.sockets.add(ws)

    async def send():
        last = None
        try:
            while not ws.closed:
                wake.clear()
                text = json.dumps(_snapshot(request))
                if text != last:
                    last = text
                    await ws.send_str(text)
                try:
                    await asyncio.wait_for(wake.wait(), PUSH_SECONDS)
                except asyncio.TimeoutError:
                    pass
        except (ConnectionResetError, RuntimeError):
            pass
    task = asyncio.ensure_future(send())
    try:
        async for _ in ws:
            pass
    finally:
        push.waiters.discard(wake)
        push.sockets.discard(ws)
        task.cancel()
    return ws


async def api_app_instance(request: web.Request):
    """Create (default, or ``{"id": "fm-2"}``) or remove (``{"remove": "fm-2"}``) an instance of an app."""
    app = _find(request)
    manager = request.app[MANAGER_KEY]
    slots = request.app[INSTANCES_KEY].get(app.id, [])
    try:
        body = await request.json() if request.can_read_body else {}
        if not isinstance(body, dict):
            raise ValueError("JSON object expected")
    except ValueError as e:
        return web.json_response({"error": str(e)}, status=400)
    if body.get("remove"):
        inst = next((i for i in slots if i.app.id == body["remove"] and i.created), None)
        if inst is None:
            return web.json_response({"error": "no such instance"}, status=404)
        await inst.app.deactivate()
        inst.created = False
        inst.app.device_pref, inst.app.protected = "auto", False
        _remember_app(request, inst.app)
        _remember_instances(request)
        return web.json_response({"removed": inst.app.id})
    if not slots:
        return web.json_response({"error": "this app has no instances"}, status=409)
    if body.get("id"):
        inst = next((i for i in slots if i.app.id == body["id"]), None)
        if inst is None:
            return web.json_response({"error": "unknown instance"}, status=404)
    else:
        inst = next((i for i in slots if not i.created), None)
        if inst is None:
            return web.json_response({"error": "instance limit reached"}, status=409)
    inst.created = True
    _remember_instances(request)
    return web.json_response(_entry(inst.app, manager, request.app))


def _remember_instances(request: web.Request) -> None:
    st = request.app[SETTINGS_KEY]
    st.instances = [i.app.id for v in request.app[INSTANCES_KEY].values() for i in v if i.created]
    st.save()
    request.app[MANAGER_KEY]._notify()


async def api_device(request: web.Request):
    return web.json_response(request.app[MANAGER_KEY].info())


async def api_devices(request: web.Request):
    return web.json_response(_devices(request.app[MANAGER_KEY]))


async def api_rescan(request: web.Request):
    manager = request.app[MANAGER_KEY]
    await asyncio.get_running_loop().run_in_executor(None, manager.rescan)
    return web.json_response(_devices(manager))


def create_shell(apps, manager, token: str | None = None, instances: int = EXTRA_INSTANCES,
                 settings: Settings | None = None, notifier: TelegramNotifier | None = None) -> web.Application:
    shell = web.Application(middlewares=[auth_middleware])
    shell.on_response_prepare.append(_revalidate_ui_files)
    originals = list(apps)
    inst_map: dict[str, list[_Instance]] = {}
    all_apps = {}
    for a in originals:
        all_apps[a.id] = a
        inst_map[a.id] = []
        for n in range(2, 2 + max(0, instances)):
            try:
                clone = a.make_instance(n)
            except Exception:                  # an app that cannot be cloned cheaply simply has no instances
                break
            if getattr(a, "on_call_audio", None) is not None:
                clone.on_call_audio = a.on_call_audio
            inst_map[a.id].append(_Instance(clone))
            all_apps[clone.id] = clone
    shell[APPS_KEY] = all_apps
    shell[ORIGINALS_KEY] = originals
    shell[INSTANCES_KEY] = inst_map
    shell[CFG_KEY] = {}
    st = shell[SETTINGS_KEY] = settings or Settings()
    for addr in st.remotes:
        try:
            manager.add_remote(addr)
        except ValueError as e:
            print(f"remote receiver ignored: {e}", flush=True)
    push = shell[PUSH_KEY] = _Push()
    notify = shell[NOTIFY_KEY] = notifier or TelegramNotifier(None)
    for a in all_apps.values():
        if hasattr(a, "notifier"):
            a.notifier = notify

    def reload_settings():
        _load_receivers(manager, st)
        _load_apps(manager, st, all_apps)
    reload_settings()
    for v in inst_map.values():
        for i in v:
            i.created = i.app.id in st.instances
    known = {(s.id, s.present, s.serial) for s in manager.slots}

    def on_change():
        nonlocal known
        now = {(s.id, s.present, s.serial) for s in manager.slots}
        if now != known:                       # radios plugged in or out: a stored name / choice may apply now
            known = now
            reload_settings()
        push.notify()
    manager.listeners.append(on_change)
    shell[MANAGER_KEY] = manager
    shell[TOKEN_KEY] = token or ""
    shell.router.add_get("/", index)
    shell.router.add_get("/api/apps", api_apps)
    shell.router.add_post("/api/apps/{id}/activate", api_activate)
    shell.router.add_post("/api/apps/{id}/deactivate", api_deactivate)
    shell.router.add_post("/api/apps/{id}/device", api_app_device)
    shell.router.add_post("/api/apps/{id}/instance", api_app_instance)
    shell.router.add_post("/api/apps/{id}/protect", api_app_protect)
    shell.router.add_post("/api/apps/{id}/resume", api_app_resume)
    shell.router.add_get("/api/ws", api_ws)
    shell.router.add_get("/api/telegram", api_telegram)
    shell.router.add_post("/api/telegram", api_telegram)
    shell.router.add_post("/api/telegram/test", api_telegram_test)
    shell.router.add_get("/api/device", api_device)
    shell.router.add_get("/api/devices", api_devices)
    shell.router.add_post("/api/devices/rescan", api_rescan)
    shell.router.add_post("/api/devices/remote", api_remote)
    shell.router.add_post("/api/devices/{slot}", api_device_config)
    from .mcp.http import mount
    from .mcp.tools import Toolbox
    toolbox = Toolbox(manager, all_apps, inst_map)
    mount(shell, toolbox, st, token or "")
    STATIC_DIR.mkdir(parents=True, exist_ok=True)
    shell.router.add_static("/static", STATIC_DIR, show_index=False)
    for a in all_apps.values():
        shell.add_subapp(f"/{a.id}/", a.subapp())

    async def _stop_app(a):
        try:
            await asyncio.wait_for(a.shutdown(), 6.0)
        except asyncio.TimeoutError:
            print(f"{a.id}: shutdown timed out", flush=True)
        except Exception as e:
            print(f"error shutting down {a.id}: {e}", flush=True)

    async def on_shutdown(_app):
        # Runs as soon as the server is told to stop, BEFORE aiohttp waits for open connections: closing the
        # apps closes their websockets, so Ctrl+C does not wait for browsers to disconnect.
        notify.stop()
        await toolbox.close("the server is stopping")
        await asyncio.gather(*(ws.close() for ws in list(push.sockets)), return_exceptions=True)
        await asyncio.gather(*(_stop_app(a) for a in all_apps.values()))

    async def start_hotplug(app):
        from . import hotplug
        push.loop = asyncio.get_running_loop()
        if getattr(manager, "_hw", False):
            app["hotplug"] = asyncio.ensure_future(hotplug.watch(manager))

    async def stop_hotplug(app):
        t = app.get("hotplug")
        if t:
            t.cancel()

    shell.on_startup.append(start_hotplug)
    shell.on_shutdown.append(stop_hotplug)
    shell.on_shutdown.append(on_shutdown)
    shell.on_cleanup.append(on_shutdown)           # idempotent; covers embedding without on_shutdown
    return shell
