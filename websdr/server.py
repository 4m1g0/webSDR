"""WebSDR shell: app menu, device info, activation API, one token check for everything."""
from __future__ import annotations

import asyncio
import hmac
import json
from pathlib import Path

from aiohttp import web

COOKIE = "tetra_token"                 # same cookie name as the standalone TETRA server
STATIC_DIR = Path(__file__).parent / "static"
APPS_KEY = web.AppKey("apps")
MANAGER_KEY = web.AppKey("manager")
TOKEN_KEY = web.AppKey("token", str)
ORIGINALS_KEY = web.AppKey("originals")
INSTANCES_KEY = web.AppKey("instances")
CFG_KEY = web.AppKey("cfg")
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
    given = supplied or request.cookies.get(COOKIE) or ""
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


def _entry(app, manager, request_app=None) -> dict:
    status = app.status()
    held = [sl.id for sl in manager.holds(app)]
    out = {"id": app.id, "title": app.title, "icon": app.icon, "description": app.description,
           "running": bool(status.get("running")), "active": bool(held), "status": status,
           "device": held, "device_pref": app.device_pref or "auto",
           "base": app.base_id or app.id, "instance": app.base_id is not None}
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
        devs.append({**d, "state": "busy" if d["owner"] else ("free" if d["present"] else "absent"),
                     "duplicate_serial": dup,
                     "held_apps": [getattr(le.app, "title", None) for le in [slot.lease] if le]})
    return {"kind": info["kind"], "devices": devs,
            "duplicate_serial": any(d["duplicate_serial"] for d in devs),
            "free": sum(1 for d in devs if d["state"] == "free")}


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


async def api_activate(request: web.Request):
    app = _find(request)
    try:
        cfg = await request.json() if request.can_read_body else {}
        if not isinstance(cfg, dict):
            raise ValueError("JSON object expected")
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
    """Choose the receiver of an app; a running app is restarted on the new slot."""
    app = _find(request)
    manager = request.app[MANAGER_KEY]
    try:
        body = await request.json() if request.can_read_body else {}
        want = body.get("device") if isinstance(body, dict) else None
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
    app.device_pref = want
    if app.status().get("running") or manager.holds(app):
        cfg = request.app[CFG_KEY].get(app.id, {})
        await app.deactivate()
        try:
            await app.activate(**cfg)
        except Exception as e:
            return web.json_response({"error": str(e), **_entry(app, manager, request.app)}, status=503)
    return web.json_response(_entry(app, manager, request.app))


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
        inst.app.device_pref = "auto"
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
    return web.json_response(_entry(inst.app, manager, request.app))


async def api_device(request: web.Request):
    return web.json_response(request.app[MANAGER_KEY].info())


async def api_devices(request: web.Request):
    return web.json_response(_devices(request.app[MANAGER_KEY]))


async def api_rescan(request: web.Request):
    manager = request.app[MANAGER_KEY]
    await asyncio.get_running_loop().run_in_executor(None, manager.rescan)
    return web.json_response(_devices(manager))


def create_shell(apps, manager, token: str | None = None, instances: int = EXTRA_INSTANCES) -> web.Application:
    shell = web.Application(middlewares=[auth_middleware])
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
            inst_map[a.id].append(_Instance(clone))
            all_apps[clone.id] = clone
    shell[APPS_KEY] = all_apps
    shell[ORIGINALS_KEY] = originals
    shell[INSTANCES_KEY] = inst_map
    shell[CFG_KEY] = {}
    shell[MANAGER_KEY] = manager
    shell[TOKEN_KEY] = token or ""
    shell.router.add_get("/", index)
    shell.router.add_get("/api/apps", api_apps)
    shell.router.add_post("/api/apps/{id}/activate", api_activate)
    shell.router.add_post("/api/apps/{id}/deactivate", api_deactivate)
    shell.router.add_post("/api/apps/{id}/device", api_app_device)
    shell.router.add_post("/api/apps/{id}/instance", api_app_instance)
    shell.router.add_get("/api/device", api_device)
    shell.router.add_get("/api/devices", api_devices)
    shell.router.add_post("/api/devices/rescan", api_rescan)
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
        await asyncio.gather(*(_stop_app(a) for a in all_apps.values()))

    shell.on_shutdown.append(on_shutdown)
    shell.on_cleanup.append(on_shutdown)           # idempotent; covers embedding without on_shutdown
    return shell
