"""``POST /mcp`` of the shell, and what the MCP panel of the page shows."""
from __future__ import annotations

import asyncio
import json
import shutil
import sys
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import web

from .protocol import Protocol, ToolError
from .schemas import INSTRUCTIONS, TOOLS
from .tools import Toolbox

QUICK = 0.5                     # an answer that takes longer goes out as an event stream, so that nobody times out meanwhile
BEAT = 5.0
MAX_CALLS = 8                   # at the same time


def _local(host: str) -> bool:
    name = (urlsplit("//" + host).hostname or "").lower()
    return name in ("localhost", "::1") or name.startswith("127.")


def command(request: web.Request) -> list[str]:
    """How to start the stdio side with this very installation and for this very server."""
    exe = Path(sys.executable).parent / "websdr"
    cmd = [str(exe) if exe.exists() else shutil.which("websdr") or "websdr", "mcp"]
    host, port = (request.transport.get_extra_info("sockname") or ("127.0.0.1", 8080))[:2]
    host = f"[{host}]" if ":" in host else host
    return cmd if (host, port) == ("127.0.0.1", 8080) else [*cmd, "--url", f"http://{host}:{port}"]


class Endpoint:
    def __init__(self, toolbox: Toolbox, settings, token: str) -> None:
        self.box, self.settings, self.token = toolbox, settings, token
        self.running = 0

    def _guard(self, request: web.Request) -> None:
        """No page of another site may drive the receivers, not even one that points its own name at this machine."""
        origin = request.headers.get("Origin")
        if origin and urlsplit(origin).netloc.lower() != request.host.lower():
            raise web.HTTPForbidden(text="request from another site")
        if not self.token and not _local(request.host):
            raise web.HTTPForbidden(text="without an access token only this computer may connect")

    async def info(self, request: web.Request):
        self._guard(request)
        if request.method == "POST":
            try:
                body = await request.json()
                if "enabled" in body:
                    self.settings.mcp = bool(body["enabled"])
                    self.settings.save()
                    if not self.settings.mcp:
                        await self.box.close()
                if body.get("stop"):
                    await self.box.drop(str(body["stop"]))
            except (ValueError, TypeError) as e:
                return web.json_response({"error": str(e)}, status=400)
        return web.json_response({"enabled": self.settings.mcp, "command": command(request), "url": f"{request.scheme}://{request.host}/mcp",
                                  "needs_token": bool(self.token), **self.box.activity()})

    async def post(self, request: web.Request):
        self._guard(request)
        if not self.settings.mcp:
            raise web.HTTPForbidden(text="MCP is switched off in WebSDR (robot button of the top bar)")
        if request.content_type != "application/json":
            raise web.HTTPUnsupportedMediaType(text="application/json expected")
        try:
            msg = await request.json()
        except ValueError:
            return web.json_response({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}, status=400)
        base = f"{request.scheme}://{request.host}"
        latest: list = []

        async def call(name, args, progress):
            if self.running >= MAX_CALLS:
                raise ToolError(f"{MAX_CALLS} calls are already waiting; let them finish first")
            self.running += 1
            try:
                return await self.box.call(name, args, progress, base)
            finally:
                self.running -= 1
        proto = Protocol(TOOLS, INSTRUCTIONS, call)
        task = asyncio.ensure_future(proto.handle(msg, request.headers, lambda t, total, m: latest.append((t, total, m))))
        try:
            return await self._answer(request, task, msg, latest)
        finally:
            task.cancel()                          # the client left: stop waiting for it

    async def _answer(self, request, task, msg, latest):
        await asyncio.wait({task}, timeout=QUICK)
        if not task.done() and "text/event-stream" in request.headers.get("Accept", ""):
            return await self._stream(request, task, msg, latest)
        while not task.done():
            await asyncio.wait({task}, timeout=QUICK)
            if request.transport is None or request.transport.is_closing():
                raise asyncio.CancelledError
        status, answer = task.result()
        return web.Response(status=status) if answer is None else web.json_response(answer, status=status)

    async def _stream(self, request, task, msg, latest):
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
        await resp.prepare(request)
        meta = (msg.get("params") or {}).get("_meta") or {}
        ticket = meta.get("progressToken")
        loop = asyncio.get_running_loop()
        beat, sent = loop.time() - BEAT, -1.0

        async def send(obj) -> None:
            await resp.write(b"event: message\ndata: " + json.dumps(obj).encode() + b"\n\n")
        try:
            while not task.done():
                if loop.time() - beat >= BEAT:
                    beat = loop.time()
                    if ticket is not None and latest and latest[-1][0] > sent:
                        sent, total, note = latest[-1]
                        await send({"jsonrpc": "2.0", "method": "notifications/progress",
                                    "params": {"progressToken": ticket, "progress": sent, "total": total, "message": note}})
                    else:
                        await resp.write(b": waiting\n\n")
                    latest.clear()
                await asyncio.wait({task}, timeout=QUICK)
                if request.transport is None or request.transport.is_closing():
                    return resp
            await send(task.result()[1])
            await resp.write_eof()
        except ConnectionResetError:
            pass
        return resp


async def _no_stream(_request):
    raise web.HTTPMethodNotAllowed(_request.method, ["POST"])


def mount(shell: web.Application, toolbox: Toolbox, settings, token: str) -> Endpoint:
    ep = Endpoint(toolbox, settings, token)
    shell.router.add_post("/mcp", ep.post)
    shell.router.add_get("/mcp", _no_stream)
    shell.router.add_delete("/mcp", _no_stream)
    shell.router.add_get("/api/mcp", ep.info)
    shell.router.add_post("/api/mcp", ep.info)
    return ep
