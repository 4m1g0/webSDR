"""Model Context Protocol, tools only, without sessions.

Serves the current revision (2026-07-28: every request stands alone and carries its version in ``_meta``) and the ones that
start with ``initialize`` (2025-06-18, 2025-11-25), which most clients still speak.
"""
from __future__ import annotations

import base64
import json
from importlib.metadata import PackageNotFoundError, version as _pkg_version

MODERN = ("2026-07-28",)
LEGACY = ("2025-11-25", "2025-06-18")
META = "io.modelcontextprotocol/"
HEADER_MISMATCH, UNSUPPORTED_VERSION = -32020, -32022
INVALID_REQUEST, NO_METHOD, BAD_PARAMS, INTERNAL = -32600, -32601, -32602, -32603

try:
    VERSION = _pkg_version("web-sdr")
except PackageNotFoundError:
    VERSION = "0"
SERVER_INFO = {"name": "websdr", "title": "WebSDR", "version": VERSION}


class ToolError(Exception):
    """Something the caller can read and act on: returned as a tool result with ``isError``."""


class RpcError(Exception):
    def __init__(self, code: int, message: str, status: int = 200, data=None) -> None:
        super().__init__(message)
        self.code, self.message, self.status, self.data = code, message, status, data


_TYPES = {"object": dict, "array": list, "string": str, "boolean": bool, "integer": int, "number": (int, float), "null": type(None)}


def _is(v, t: str) -> bool:
    if t in ("integer", "number") and isinstance(v, bool):
        return False
    if t == "integer" and isinstance(v, float):
        return v.is_integer()
    return isinstance(v, _TYPES[t])


def check(schema: dict, v, where: str = "") -> None:
    """The part of JSON Schema that the tools use; raises ``ToolError`` with the name of the bad argument."""
    name = where or "arguments"
    t = schema.get("type")
    if t is not None and not any(_is(v, x) for x in ([t] if isinstance(t, str) else t)):
        raise ToolError(f"{name} must be {t if isinstance(t, str) else ' or '.join(t)}")
    if "enum" in schema and v not in schema["enum"]:
        raise ToolError(f"{name} must be one of {', '.join(map(str, schema['enum']))}")
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        if not schema.get("minimum", v) <= v <= schema.get("maximum", v):             # also refuses NaN
            raise ToolError(f"{name} must be between {schema.get('minimum', '-inf')} and {schema.get('maximum', 'inf')}")
    if isinstance(v, dict):
        props = schema.get("properties", {})
        for k in schema.get("required", ()):
            if k not in v:
                raise ToolError(f"{name}: {k} is required")
        for k, x in v.items():
            if k in props:
                check(props[k], x, f"{where}.{k}" if where else k)
            elif schema.get("additionalProperties") is False:
                raise ToolError(f"{name}: unknown argument {k!r} (known: {', '.join(props) or 'none'})")
    if isinstance(v, list) and "items" in schema:
        for i, x in enumerate(v):
            check(schema["items"], x, f"{name}[{i}]")


def text(value) -> dict:
    return {"type": "text", "text": value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, separators=(",", ":"))}


def _header(v: str | None) -> str | None:
    if v and v.startswith("=?base64?") and v.endswith("?="):
        try:
            return base64.b64decode(v[9:-2]).decode()
        except ValueError:
            return None
    return v


class Protocol:
    """``call(name, arguments, progress)`` runs a tool and returns its content blocks."""

    def __init__(self, tools: list[dict], instructions: str, call) -> None:
        self.tools, self.instructions, self.call = tools, instructions, call
        self._by_name = {t["name"]: t for t in tools}

    async def handle(self, msg, headers=None, progress=None) -> tuple[int, dict | None]:
        """(HTTP status, answer or None for a notification).  ``headers``: those of the HTTP request; None over stdio."""
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            return 400, self._error(None, RpcError(INVALID_REQUEST, "one JSON-RPC 2.0 object expected"))
        id, method = msg.get("id"), msg.get("method")
        if id is None or method is None:                       # a notification, or an answer to something we never ask
            return 202, None
        try:
            if isinstance(id, bool) or not isinstance(id, (str, int)) or not isinstance(method, str):
                raise RpcError(INVALID_REQUEST, "id must be a string or an integer and method a string", 400)
            params = msg.get("params") or {}
            if not isinstance(params, dict):
                raise RpcError(BAD_PARAMS, "params must be an object", 400)
            modern = self._era(method, params, headers)
            result = await self._run(method, params, modern, progress)
        except RpcError as e:
            return e.status, self._error(id, e)
        if modern:
            result = {"resultType": "complete", **result, "_meta": {META + "serverInfo": SERVER_INFO}}
        return 200, {"jsonrpc": "2.0", "id": id, "result": result}

    @staticmethod
    def _error(id, e: RpcError) -> dict:
        err = {"code": e.code, "message": e.message}
        if e.data is not None:
            err["data"] = e.data
        return {"jsonrpc": "2.0", "id": id, "error": err}

    @staticmethod
    def _era(method: str, params: dict, headers) -> bool:
        """True for a request of the current revision, after checking that its envelope is right."""
        if method == "initialize":
            return False
        meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
        said = meta.get(META + "protocolVersion")
        head = headers.get("MCP-Protocol-Version") if headers is not None else said
        if (said is None or said in LEGACY) and (head is None or head in LEGACY):
            return False
        for v in (said, head):
            if v is not None and v not in MODERN + LEGACY:
                raise RpcError(UNSUPPORTED_VERSION, "Unsupported protocol version", 400,
                               {"supported": [*MODERN, *LEGACY], "requested": v})
        if head != said:
            raise RpcError(HEADER_MISMATCH, f"Header mismatch: MCP-Protocol-Version is {head!r} and _meta says {said!r}", 400)
        if not isinstance(meta.get(META + "clientCapabilities"), dict):
            raise RpcError(BAD_PARAMS, f"_meta must carry {META}clientCapabilities", 400)
        if headers is not None:
            for h, want in (("Mcp-Method", method), ("Mcp-Name", params.get("name") if method == "tools/call" else None)):
                got = _header(headers.get(h))
                if want is not None and got != want:
                    raise RpcError(HEADER_MISMATCH, f"Header mismatch: {h} header value {got!r} does not match body value {want!r}", 400)
        return True

    async def _run(self, method: str, params: dict, modern: bool, progress) -> dict:
        if method == "tools/call":
            return await self._tool(params, progress)
        listed = {"ttlMs": 300000, "cacheScope": "public"} if modern else {}
        if method == "tools/list":
            return {"tools": self.tools, **listed}
        if method == "server/discover":
            return {"supportedVersions": [*MODERN, *LEGACY], "capabilities": {"tools": {}}, "instructions": self.instructions,
                    "ttlMs": 300000, "cacheScope": "public"}
        if method == "initialize" and not modern:
            want = params.get("protocolVersion")
            return {"protocolVersion": want if want in LEGACY else LEGACY[0], "capabilities": {"tools": {}},
                    "serverInfo": SERVER_INFO, "instructions": self.instructions}
        if method == "ping" and not modern:
            return {}
        raise RpcError(NO_METHOD, f"Method not found: {method}", 404 if modern else 200)

    async def _tool(self, params: dict, progress) -> dict:
        name, args = params.get("name"), params.get("arguments")
        tool = self._by_name.get(name) if isinstance(name, str) else None
        if tool is None:
            raise RpcError(BAD_PARAMS, f"Unknown tool: {name}")
        try:
            args = {} if args is None else args
            check(tool["inputSchema"], args)
            return {"content": await self.call(name, args, progress), "isError": False}
        except ToolError as e:
            return {"content": [text(str(e))], "isError": True}
