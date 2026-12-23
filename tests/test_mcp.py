"""MCP server: protocol of both generations, access rules, and the tools end to end on demo receivers."""
import asyncio
import json
import time

import numpy as np
import pytest
from aiohttp.test_utils import TestClient, TestServer

from websdr.apps.adsb.app import AdsbApp
from websdr.apps.aprs.app import AprsApp
from websdr.apps.fm.app import FmApp
from websdr.apps.ism.app import IsmApp
from websdr.apps.lora.app import LoraApp
from websdr.apps.lora.synth import DEMO_APPSKEY, DEMO_DEVADDR, DEMO_NWKSKEY
from websdr.apps.sweep.app import SweepApp
from websdr.device import DeviceManager
from websdr.mcp import stdio
from websdr.mcp.protocol import LEGACY, META, MODERN, Protocol, ToolError, check
from websdr.mcp.schemas import TOOLS
from websdr.mcp.tools import Toolbox, find_signals, mismatch
from websdr.server import create_shell
from websdr.settings import Settings

ENVELOPE = {META + "protocolVersion": MODERN[0], META + "clientCapabilities": {}}


def run(coro, t=90):
    return asyncio.run(asyncio.wait_for(coro, t))


def rpc(method, params=None, id=1):
    return {"jsonrpc": "2.0", "id": id, "method": method, "params": params or {}}


class Rig:
    """The whole server with ``n`` demo receivers."""

    def __init__(self, n=1, token=None, sharing=True):
        self.apps = []
        self.m = DeviceManager.demo(n, lambda d: [a.demo_install(d) for a in self.apps], sharing=sharing)
        self.apps += [FmApp(self.m), SweepApp(self.m), AdsbApp(self.m), IsmApp(self.m), LoraApp(self.m), AprsApp(self.m)]
        self.settings = Settings(None)
        self.shell = create_shell(self.apps, self.m, token, instances=1, settings=self.settings)

    def app(self, id):
        return next(a for a in self.apps if a.id == id)

    async def __aenter__(self):
        self.c = TestClient(TestServer(self.shell))
        await self.c.start_server()
        return self

    async def __aexit__(self, *_):
        await self.c.close()
        assert self.m.free_slots() == self.m.slots

    async def raw(self, name, args=None, **kw):
        head = {"MCP-Protocol-Version": MODERN[0], "Mcp-Method": "tools/call", "Mcp-Name": name, "Accept": "application/json", **kw}
        r = await self.c.post("/mcp", json=rpc("tools/call", {"name": name, "arguments": args or {}, "_meta": ENVELOPE}), headers=head)
        return (await r.json())["result"]

    async def tool(self, name, **args):
        r = await self.raw(name, args)
        assert not r["isError"], r["content"][0]["text"]
        return json.loads(r["content"][0]["text"])

    async def fails(self, name, **args):
        r = await self.raw(name, args)
        assert r["isError"], r["content"][0]["text"]
        return r["content"][0]["text"]


# ---------------------------------------------------------------- protocol
def proto(call=None):
    async def echo(name, args, progress):
        return [{"type": "text", "text": json.dumps(args)}]
    return Protocol(TOOLS, "how to", call or echo)


def test_old_clients_shake_hands_and_new_ones_do_not():
    async def go():
        p = proto()
        for v in LEGACY:
            st, a = await p.handle(rpc("initialize", {"protocolVersion": v, "capabilities": {}, "clientInfo": {}}), {})
            assert st == 200 and a["result"]["protocolVersion"] == v and a["result"]["instructions"] == "how to"
        assert (await p.handle(rpc("initialize", {"protocolVersion": "1999-01-01"}), {}))[1]["result"]["protocolVersion"] == LEGACY[0]
        assert await p.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}, {}) == (202, None)
        a = (await p.handle(rpc("tools/list"), {"MCP-Protocol-Version": LEGACY[0]}))[1]["result"]
        assert set(a) == {"tools"} and len(a["tools"]) == len(TOOLS)
        assert (await p.handle(rpc("ping"), {}))[1]["result"] == {}
        head = {"MCP-Protocol-Version": MODERN[0], "Mcp-Method": "server/discover"}
        a = (await p.handle(rpc("server/discover", {"_meta": ENVELOPE}), head))[1]["result"]
        assert a["resultType"] == "complete" and MODERN[0] in a["supportedVersions"] and a["capabilities"] == {"tools": {}} and a["cacheScope"] == "public"
        assert a["_meta"][META + "serverInfo"]["name"] == "websdr"
    run(go())


@pytest.mark.parametrize("meta, head, code, status", [
    (ENVELOPE, {"MCP-Protocol-Version": MODERN[0], "Mcp-Method": "tools/list"}, None, 200),
    (ENVELOPE, None, None, 200),                                                                       # stdio has no headers
    (ENVELOPE, {"MCP-Protocol-Version": MODERN[0]}, -32020, 400),
    (ENVELOPE, {"Mcp-Method": "tools/list"}, -32020, 400),
    (ENVELOPE, {"MCP-Protocol-Version": MODERN[0], "Mcp-Method": "ping"}, -32020, 400),
    ({}, {"MCP-Protocol-Version": MODERN[0], "Mcp-Method": "tools/list"}, -32020, 400),
    ({META + "protocolVersion": "1900-01-01"}, {"MCP-Protocol-Version": "1900-01-01"}, -32022, 400),
    ({}, {"MCP-Protocol-Version": "1900-01-01"}, -32022, 400),
    ({META + "protocolVersion": MODERN[0]}, None, -32602, 400),
])
def test_envelope_of_the_current_revision(meta, head, code, status):
    st, a = run(proto().handle(rpc("tools/list", {"_meta": meta}), head))
    assert st == status and a.get("error", {}).get("code") == code


def test_errors_of_the_protocol_and_of_the_tools():
    async def go():
        async def bad(name, args, progress):
            raise ToolError("no antenna")
        p = proto(bad)
        assert (await p.handle([], {}))[0] == 400
        assert (await p.handle(rpc("nope"), {}))[1]["error"]["code"] == -32601
        assert (await p.handle(rpc("nope", {"_meta": ENVELOPE}), None))[0] == 404
        assert (await p.handle(rpc("tools/call", {"name": "nope"}), {}))[1]["error"]["code"] == -32602
        a = (await p.handle(rpc("tools/call", {"name": "status"}), {}))[1]["result"]
        assert a["isError"] and a["content"][0]["text"] == "no antenna"
        a = (await p.handle(rpc("tools/call", {"name": "lora_listen", "arguments": {"freq": 1}}), {}))[1]["result"]
        assert a["isError"] and "unknown argument 'freq'" in a["content"][0]["text"]
    run(go())


@pytest.mark.parametrize("value, said", [
    ({"freq_hz": 868e6, "sf": 13}, "sf must be between"), ({"freq_hz": "868"}, "freq_hz must be number"), ({"freq_hz": 868e6, "sf": True}, "sf must be integer"),
    ({"freq_hz": 868e6, "bw_hz": 1}, "bw_hz must be one of"), ({"freq_hz": float("nan")}, "between"), ({"freq_hz": 868e6, "x": 1}, "unknown argument 'x'"),
    ({"freq_hz": 868e6, "implicit_header": {"length": 3}}, "cr is required"), ({"freq_hz": 868e6, "gain_db": None, "sf": 7.0}, None)])
def test_arguments_are_checked(value, said):
    schema = next(t for t in TOOLS if t["name"] == "lora_listen")["inputSchema"]
    if said is None:
        return check(schema, value)
    with pytest.raises(ToolError, match=said):
        check(schema, value)


def test_every_tool_exists_and_its_schema_is_closed():
    for t in TOOLS:
        assert callable(getattr(Toolbox, "t_" + t["name"])) and t["inputSchema"]["additionalProperties"] is False
        assert set(t["inputSchema"].get("required", [])) <= set(t["inputSchema"]["properties"])
    assert not [t for t in TOOLS if "transmit" in t["name"] or t["name"].startswith("tx")]


def test_match_paths_ranges_and_types():
    it = {"a": {"b": [1, 2.0000001]}, "on": True, "s": "Nexus-TH", "none": None}
    assert mismatch(it, {"a.b.1": 2, "on": True, "s": "nexus-th", "a.b.0": {"min": 1, "max": 3}}) is None
    for f in ({"a.b.0": 2}, {"on": 1}, {"zz": 1}, {"none": {"min": 0}}, {"a.b.0": {"min": 2}}, {"a.b.0": True}):
        assert "expected" in mismatch(it, f)


def test_find_signals_level_width_and_share_of_time():
    rng = np.random.default_rng(1)
    x = -90 + rng.normal(0, 1.5, (40, 1000))
    x[:10, 300:306] = -40                                    # on a quarter of the time
    x[:, 700] = -60
    s, noise = find_signals(x, 433e6, 1000.0, 10.0)
    assert [(round(v["centre_hz"]), v["width_hz"], v["on_share"]) for v in s] == [(433302500, 6000, 0.25), (433700000, 1000, 1.0)]
    assert -92 < noise < -88 and abs(s[0]["above_noise_db"] - 50) < 1.5
    assert find_signals(-90 + rng.normal(0, 1.5, (40, 1000)), 0, 1, 10.0)[0] == []


# ---------------------------------------------------------------- access
def test_access_token_origin_host_and_switch(tmp_path):
    async def go():
        body = rpc("tools/list")
        async with Rig() as r:
            async def post(**h):
                return (await r.c.post("/mcp", json=body, headers=h)).status
            assert await post() == 200
            assert await post(Origin="http://evil.example") == 403
            assert await post(Origin="http://evil.example", Host="evil.example") == 403          # a name of theirs that points here
            assert await post(Host="localhost:8080") == 200
            assert (await r.c.post("/mcp", data=json.dumps(body), headers={"Content-Type": "text/plain"})).status == 415
            assert (await r.c.post("/mcp", data="{", headers={"Content-Type": "application/json"})).status == 400
            assert (await r.c.get("/mcp")).status == 405 and (await r.c.delete("/mcp")).status == 405
            i = await (await r.c.get("/api/mcp")).json()
            assert i["enabled"] and i["command"][1] == "mcp" and i["command"][3].startswith("http://127.0.0.1:")
            assert (await r.c.post("/api/mcp", json={"enabled": False}, headers={"Origin": "http://evil.example"})).status == 403
            assert not (await (await r.c.post("/api/mcp", json={"enabled": False})).json())["enabled"]
            assert await post() == 403
        async with Rig(token="s3cret") as r:
            assert (await r.c.post("/mcp", json=body)).status == 401
            assert (await r.c.post("/mcp", json=body, headers={"Authorization": "Bearer nope"})).status == 401
            assert (await r.c.post("/mcp", json=body, headers={"Authorization": "Bearer s3cret", "Host": "sdr.lan"})).status == 200
        s = Settings(tmp_path / "r.json")
        assert s.mcp
        s.mcp = False
        s.save()
        assert Settings(tmp_path / "r.json").mcp is False
    run(go())


# ---------------------------------------------------------------- LoRa
def test_lora_end_to_end():
    async def go():
        async with Rig() as r:
            assert "lora_listen first" in await r.fails("lora_frames")
            a = await r.tool("lora_listen", freq_hz=867.5e6, sf=7, sync_word=0x34)
            assert a["receiver"]["synthetic_signals"] and a["settings"]["sf"] == 7 and a["app"] == "lora"
            await r.tool("lora_keys", sessions=[{"devaddr": f"{DEMO_DEVADDR:08X}", "nwk_skey": DEMO_NWKSKEY.hex(), "app_skey": DEMO_APPSKEY.hex()}])
            f = await r.tool("lora_frames", since=a["cursor"], timeout_s=20, match={"crc_ok": True, "fields": {"lorawan.mic_status": "ok"}})
            assert f["ok"] and f["items"][0]["lorawan"]["devaddr"] == f"{DEMO_DEVADDR:08X}" and f["items"][0]["bw_hz"] == 125000
            first = f["items"][0]
            again = await r.tool("lora_frames", since=a["cursor"], timeout_s=0, match={"payload_hex": first["payload_hex"].upper()})
            assert again["ok"] and again["items"][0]["id"] == first["id"]                     # it is still there: nothing is lost between calls
            no = await r.tool("lora_frames", since=a["cursor"], timeout_s=0, match={"text_contains": "not this"})
            assert not no["ok"] and "text" in no["others"][0]["why_not"] and "others" in no["hint"]
            n = await r.tool("lora_frames", since=f["cursor"], timeout_s=20)
            assert n["items"][0]["id"] > first["id"]
            assert "restart" in await r.fails("lora_frames", since=10 ** 6)
            res = await r.raw("lora_inspect", {"id": first["id"]})
            d = json.loads(res["content"][0]["text"])
            assert res["content"][1]["mimeType"] == "image/png" and d["frame"]["payload_hex"] == first["payload_hex"] and d["stages"]
            url = d["links"]["iq_cu8"]
            assert len(await (await r.c.get(url[url.index("/lora"):])).read()) > 1000
            rec = await r.tool("lora_record", seconds=0.5)
            assert rec["bytes"] == 2 * 512000
            st = await r.tool("status")
            assert st["listening"][0]["app"] == "lora" and st["receivers"][0]["used_by"] == ["LoRa"]
            assert "DEMO" not in json.dumps(st) and DEMO_APPSKEY.hex() not in json.dumps(st).lower()
            assert (await r.tool("stop"))["stopped"] == ["lora"]
            assert r.m.free_slots() == r.m.slots
    run(go())


def test_lora_says_why_nothing_came():
    async def go():
        async with Rig() as r:
            await r.tool("lora_listen", freq_hz=868.1e6, sf=12)                                  # the demo node there sends SF7
            f = await r.tool("lora_frames", timeout_s=5)
            assert not f["ok"] and f["waited_s"] >= 5 and "not a frame with SF12" in f["hint"], f
            for bw in (500000, 125000):
                s = (await r.tool("lora_listen", freq_hz=868.1e6, bw_hz=bw))["settings"]
                assert s["bw"] == bw and not r.app("lora")._out_of_span
            await r.fails("lora_listen", freq_hz=868.1e6, receiver="rtl9")
    run(go())


def test_wide_channel_stays_inside_the_capture_after_a_retune():
    async def go():
        a = LoraApp(None)
        a.hw["center_hz"] = 860e6
        await a._channel({"freq_hz": 868.1e6, "bw": 500000})
        assert not a._out_of_span and a._det is not None
    run(go())


# ---------------------------------------------------------------- sensors, other decoders, spectrum
def test_sensors_end_to_end():
    async def go():
        async with Rig() as r:
            a = await r.tool("sensors_listen")
            f = await r.tool("sensors_frames", since=a["cursor"], timeout_s=30, count=2, include_unknown=True)
            assert f["ok"] and all(x["burst_id"] > a["cursor"] for x in f["items"])
            g = await r.tool("sensors_frames", since=a["cursor"], timeout_s=30, match={"model": "nexus", "fields": {"fields.temperature_C": {"min": -40, "max": 60}}})
            assert g["ok"] and "humidity" in g["items"][0]["fields"], g
            res = await r.raw("sensors_inspect", {"burst_id": g["items"][0]["burst_id"]})
            d = json.loads(res["content"][0]["text"])
            assert d["pulses_us"] and any("Nexus" in x["model"] for x in d["accepted_by"]) and res["content"][1]["type"] == "image"
            url = d["links"]["pulses"]
            assert (await (await r.c.get(url[url.index("/ism"):])).text()).startswith(";pulse data")
            assert "too old" in await r.fails("sensors_inspect", burst_id=99999)
    run(go())


def test_a_reading_that_repeats_is_returned_after_every_cursor():
    from collections import OrderedDict
    from types import SimpleNamespace as N
    import threading
    b = lambda: N(t=1.0, freq_hz=433.92e6, mode="ook", snr_db=20.0, rssi_db=-20.0, train=None)       # noqa: E731
    ev = {"seq": 1, "burst_id": 1, "model": "X", "id": 5, "channel": 1, "fields": {"temperature_C": 20}, "mic": "CRC"}
    app = N(_dsp_lock=threading.RLock(), events=[ev], bursts=OrderedDict({1: {"burst": b(), "event": {"seq": 1}, "guess": None},
                                                                          2: {"burst": b(), "event": {"seq": 1, "repeat_of": 1}, "guess": None}}))
    from websdr.mcp.tools import sensor_items
    assert [x["burst_id"] for x in sensor_items(app, 0)] == [1, 2] and [x["model"] for x in sensor_items(app, 1)] == ["X"]


def test_aprs_spectrum_and_receiver_etiquette():
    async def go():
        async with Rig() as r:
            s = await r.tool("spectrum", start_hz=433e6, stop_hz=435e6, seconds=2)
            assert s["looks"] >= 3 and s["measured_with"] == "Analyzer" and r.app("sweep").rng["stop_hz"] == 450e6
            assert any(abs(x["freq_hz"] - 433.4e6) < 20e3 for x in s["signals"]) and r.m.free_slots() == r.m.slots
            fm = r.app("fm")
            await fm.activate()
            said = await r.fails("lora_listen", freq_hz=868.1e6)                                 # FM is in use and does not fit
            assert "FM" in said and "take_over" in said and fm.status()["running"]
            assert r.app("lora").ch["freq_hz"] == 868.1e6 and not r.app("lora").status()["running"]
            await r.tool("lora_listen", freq_hz=868.3e6, take_over=True)
            assert not fm.status()["running"]
            s = await r.tool("spectrum", start_hz=868.2e6, stop_hz=868.6e6, seconds=1, image=False)      # what is being received serves
            assert s["measured_with"] == "LoRa"
            assert "call stop with app='lora'" in await r.fails("spectrum", start_hz=100e6, stop_hz=101e6)
            await r.tool("stop", app="lora")
            a = await r.tool("decoder_listen", decoder="aprs")
            m = await r.tool("decoder_messages", decoder="aprs", since=a["cursor"], timeout_s=30)
            assert m["ok"] and m["items"][0]["src"] and m["items"][0]["raw"]
            assert "own frequency" in await r.fails("decoder_listen", decoder="adsb", freq_hz=1e9)
    run(go())


def test_the_browser_tab_goes_on_after_stop_and_two_instances():
    async def go():
        async with Rig(2, sharing=False) as r:
            ws = await r.c.ws_connect("/lora/ws")
            while not r.app("lora").status()["running"]:
                await asyncio.sleep(0.05)
            a = await r.tool("lora_listen", freq_hz=868.3e6)
            assert a["viewers"] == 1
            b = await r.tool("lora_listen", freq_hz=868.1e6, instance=2, iq_inverted=True)
            assert b["app"] == "lora-2" and b["receiver"]["id"] != a["receiver"]["id"]
            assert "lora-2" in [x["id"] for x in await (await r.c.get("/api/apps")).json()]
            assert (await r.tool("stop"))["still_running_for_the_user"] == ["lora"]
            await ws.close()
            await r.app("lora").deactivate()
    run(go())


def test_hold_ends_by_itself_and_from_the_page():
    async def go():
        async with Rig() as r:
            await r.tool("lora_listen", freq_hz=868.1e6)
            i = await (await r.c.get("/api/mcp")).json()
            assert i["listening"][0]["app"] == "lora" and i["calls"][0]["tool"] == "lora_listen"
            assert not (await (await r.c.post("/api/mcp", json={"stop": "lora"})).json())["listening"]
            a = await r.tool("lora_listen", freq_hz=868.1e6)
            wait = asyncio.ensure_future(r.tool("lora_frames", since=a["cursor"], timeout_s=60, count=200))
            await asyncio.sleep(0.5)
            await r.app("lora").deactivate()                                                      # somebody else takes the receiver
            t = time.monotonic()
            f = await wait
            assert f["reception_stopped"] and time.monotonic() - t < 3
    run(go())


# ---------------------------------------------------------------- long answers and stdio
def test_stream_progress_and_a_client_that_leaves():
    async def go():
        async with Rig() as r:
            box = await r.tool("lora_listen", freq_hz=869.9e6)
            body = rpc("tools/call", {"name": "lora_frames", "arguments": {"since": box["cursor"], "timeout_s": 6, "count": 200}, "_meta": {"progressToken": "p"}}, 7)
            res = await r.c.post("/mcp", json=body, headers={"Accept": "application/json, text/event-stream"})
            assert res.content_type == "text/event-stream"
            got = [json.loads(x[5:]) for x in (await res.text()).splitlines() if x.startswith("data:")]
            assert got[0]["method"] == "notifications/progress" and got[0]["params"]["progressToken"] == "p"
            assert got[-1]["id"] == 7 and not got[-1]["result"]["isError"]
            body["params"]["arguments"]["timeout_s"] = 200
            res = await r.c.post("/mcp", json=body, headers={"Accept": "application/json, text/event-stream"})
            res.close()
            for _ in range(40):
                await asyncio.sleep(0.1)
                last = (await (await r.c.get("/api/mcp")).json())["calls"][0]
                if last["ok"] is False:
                    break
            assert last["error"] == "cancelled"
    run(go())


def test_stdio_lists_offline_and_forwards():
    async def go():
        def answered(out, n):
            def wait():
                end = time.time() + 20
                while sum("id" in x for x in out()) < n and time.time() < end:
                    time.sleep(0.02)
            return wait

        async def session(url, msgs, token=None):
            got = []
            q = [*msgs]
            q.append(None)

            def read():
                x = q.pop(0)
                if x is None:
                    answered(lambda: got, len(msgs))()
                    return b""
                return json.dumps(x).encode() + b"\n"
            await stdio.serve(url, token, read, lambda b: got.append(json.loads(b)))
            return {x["id"]: x for x in got}
        calls = [rpc("initialize", {"protocolVersion": LEGACY[0]}, 1), rpc("tools/list", {}, 2), rpc("tools/call", {"name": "status", "arguments": {}}, 3)]
        off = await session("http://127.0.0.1:9", calls)
        assert len(off[2]["result"]["tools"]) == len(TOOLS) and off[3]["result"]["isError"] and "websdr --demo" in off[3]["result"]["content"][0]["text"]
        async with Rig(token="tok") as r:
            url = str(r.c.make_url("")).rstrip("/")
            assert "WEBSDR_TOKEN" in (await session(url, calls))[3]["result"]["content"][0]["text"]
            on = await session(url, calls, "tok")
            assert json.loads(on[3]["result"]["content"][0]["text"])["receivers"][0]["id"] == "demo0"
    run(go())


def test_uplink_and_downlink_on_one_receiver():
    async def go():
        async with Rig(1) as r:
            a = await r.tool("lora_listen", freq_hz=868.1e6)
            b = await r.tool("lora_listen", freq_hz=868.1e6, instance=2, iq_inverted=True)
            assert a["receiver"]["id"] == b["receiver"]["id"] and b["receiver"]["shared_with"] == ["LoRa"]
            up = await r.tool("lora_frames", since=a["cursor"], timeout_s=20, match={"crc_ok": True})
            assert up["ok"] and "reception_stopped" not in up
            down = await r.tool("lora_frames", since=b["cursor"], timeout_s=0, instance=2, match={"crc_ok": True})
            assert not down["ok"] and "reception_stopped" not in down                              # the demo node does not invert
            await r.tool("stop")
    run(go())


def test_all_the_channels_of_a_plan():
    async def go():
        async with Rig(1) as r:
            assert "either freq_hz" in await r.fails("lora_listen") and "either" in await r.fails("lora_listen", freq_hz=868.1e6, channel_plan="EU868")
            a = await r.tool("lora_listen", channel_plan="EU868")
            assert len(a["settings"]["channels_hz"]) == 8
            f = await r.tool("lora_frames", since=a["cursor"], count=8, timeout_s=20, match={"crc_ok": True})
            assert f["ok"] and len({x["freq_hz"] for x in f["items"]}) >= 3
            b = await r.tool("lora_listen", freq_hz=868.3e6)
            assert r.app("lora").multi is None and "channels_hz" not in b["settings"]
            assert (await r.tool("lora_frames", since=b["cursor"], timeout_s=20))["items"][0]["freq_hz"] == 868300000
    run(go())
