"""``websdr mcp``: MCP over stdin/stdout for assistants that start their servers as a command.

The protocol is answered here, so the tools are listed even while WebSDR is not running; each call goes to the ``/mcp`` endpoint of
the running server, which has the receivers.
"""
from __future__ import annotations

import asyncio
import json
import sys

import aiohttp

from .protocol import META, MODERN, SERVER_INFO, Protocol, ToolError
from .schemas import INSTRUCTIONS, TOOLS

SILENCE = 60.0                  # the server says something every 5 s while a call is waiting


class Remote:
    def __init__(self, url: str, token: str | None) -> None:
        self.url, self.token = url.rstrip("/"), token
        self.http: aiohttp.ClientSession | None = None

    async def call(self, name: str, args: dict, progress) -> list[dict]:
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args, "_meta": {
            META + "protocolVersion": MODERN[0], META + "clientInfo": SERVER_INFO, META + "clientCapabilities": {}, "progressToken": 1}}}
        head = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": MODERN[0], "Mcp-Method": "tools/call", "Mcp-Name": name}
        if self.token:
            head["Authorization"] = f"Bearer {self.token}"
        try:
            async with self.http.post(self.url + "/mcp", json=body, headers=head,
                                      timeout=aiohttp.ClientTimeout(total=None, sock_connect=5, sock_read=SILENCE)) as r:
                if r.content_type == "text/event-stream":
                    answer = await self._events(r, progress)
                elif r.content_type == "application/json":
                    answer = await r.json()
                else:
                    raise ToolError(self._refused(r.status, (await r.text())[:300]))
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
            if isinstance(e, aiohttp.ClientConnectorError):
                raise ToolError(f"WebSDR is not running at {self.url}. Start it with `websdr` (`websdr --demo` for synthetic signals "
                                "without a radio) and call again.") from None
            raise ToolError(f"the connection to WebSDR at {self.url} failed: {e or type(e).__name__}") from None
        if not answer or "result" not in answer:
            raise ToolError("WebSDR refused the call: " + str(((answer or {}).get("error") or {}).get("message", "no answer")))
        result = answer["result"]
        if result.get("isError"):
            raise ToolError("\n".join(c.get("text", "") for c in result["content"]))
        return result["content"]

    def _refused(self, status: int, said: str) -> str:
        if status == 401:
            return f"WebSDR at {self.url} asks for its access token: give it in the WEBSDR_TOKEN environment variable of this MCP server."
        if status in (404, 405):
            return f"the program at {self.url} has no MCP endpoint: it is an older WebSDR (restart it after updating) or something else."
        return f"WebSDR answered {status}: {said}"

    @staticmethod
    async def _events(r, progress) -> dict | None:
        data = b""
        async for chunk in r.content.iter_any():             # an image makes a line longer than readline() accepts
            data += chunk
            while b"\n\n" in data:
                event, data = data.split(b"\n\n", 1)
                for line in event.split(b"\n"):
                    if line.startswith(b"data:"):
                        m = json.loads(line[5:])
                        if "method" not in m:
                            return m
                        p = m.get("params", {})
                        if progress is not None:
                            progress(p.get("progress"), p.get("total"), p.get("message"))
        return None


async def serve(url: str, token: str | None, read=None, write=None) -> None:
    """``read()`` blocks for a line (b"" at the end), ``write(bytes)``."""
    read = read or sys.stdin.buffer.readline

    def out(data: bytes) -> None:
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
    write = write or out
    remote = Remote(url, token)
    proto = Protocol(TOOLS, INSTRUCTIONS, remote.call)
    tasks: dict = {}

    def send(obj) -> None:
        write(json.dumps(obj, separators=(",", ":")).encode() + b"\n")

    async def one(msg) -> None:
        params = msg.get("params") if isinstance(msg, dict) else None
        meta = params.get("_meta") if isinstance(params, dict) else None
        ticket = meta.get("progressToken") if isinstance(meta, dict) else None

        def progress(t, total, note) -> None:
            if ticket is not None:
                send({"jsonrpc": "2.0", "method": "notifications/progress",
                      "params": {"progressToken": ticket, "progress": t, "total": total, "message": note}})
        _, answer = await proto.handle(msg, None, progress)
        if answer is not None:
            send(answer)
    loop = asyncio.get_running_loop()
    async with aiohttp.ClientSession() as remote.http:
        while True:
            line = await loop.run_in_executor(None, read)
            if not line:
                break
            if not line.strip():
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
                continue
            if isinstance(msg, dict) and msg.get("method") == "notifications/cancelled":
                t = tasks.get(json.dumps((msg.get("params") or {}).get("requestId")))
                if t is not None:
                    t.cancel()
                continue
            key = json.dumps(msg.get("id") if isinstance(msg, dict) else None)
            t = tasks[key] = asyncio.ensure_future(one(msg))
            t.add_done_callback(lambda t, key=key: tasks.pop(key) if tasks.get(key) is t else None)
        for t in list(tasks.values()):                       # the assistant has gone
            t.cancel()
        await asyncio.gather(*list(tasks.values()), return_exceptions=True)


def main(url: str, token: str | None) -> int:
    try:
        asyncio.run(serve(url, token))
    except KeyboardInterrupt:
        pass
    return 0
