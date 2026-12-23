"""DecoderApp: lifecycle, protocol and errors with a trivial decoder on a demo receiver."""
import asyncio
import json

from aiohttp import WSMsgType
from aiohttp.test_utils import TestClient, TestServer

from websdr.apps.decoder import DecoderApp
from websdr.device import DeviceManager
from websdr.server import create_shell


class Toy(DecoderApp):
    id, title, default_center_hz = "toy", "Toy", 145.5e6

    def __init__(self, manager, static_dir=None, **o):
        super().__init__(manager, static_dir=static_dir, **o)
        self.static_dir = static_dir
        self.conf = []

    def configure(self, center_hz, fs): self.conf.append((center_hz, fs))
    def extra_state(self): return {"n": len(self.conf)}
    def backlog(self): return [{"type": "old"}]

    def process(self, iq):
        self.push_audio(8000, iq.real[:80] * 1000)
        return [{"type": "blk", "n": len(iq)}]


async def until(ws, pred, t=4.0):
    end = asyncio.get_running_loop().time() + t
    while True:
        m = await ws.receive(timeout=max(0.01, end - asyncio.get_running_loop().time()))
        v = json.loads(m.data) if m.type == WSMsgType.TEXT else m.data
        if pred(v):
            return v


def test_lifecycle_protocol_and_errors(tmp_path):
    (tmp_path / "index.html").write_text("hi")

    async def go():
        m = DeviceManager.demo(1)
        a = Toy(m, static_dir=tmp_path)
        c = TestClient(TestServer(create_shell([a], m)))
        await c.start_server()
        assert await (await c.get("/toy/")).text() == "hi"
        ws = await c.ws_connect("/toy/ws")
        assert (await until(ws, lambda v: isinstance(v, dict)))["type"] == "state"
        await until(ws, lambda v: v == {"type": "old"})
        s = await until(ws, lambda v: isinstance(v, dict) and v.get("running"))
        assert s["demo"] and s["hardware"]["center_hz"] == 145.5e6
        assert (await until(ws, lambda v: isinstance(v, dict) and v["type"] == "blk"))["n"] == 102400
        assert len(await until(ws, lambda v: isinstance(v, bytes) and v[0] == ord("S"))) == 15 + 1024
        await ws.send_json({"type": "audio", "enabled": True})
        assert len(await until(ws, lambda v: isinstance(v, bytes) and v[0] == ord("A"))) == 6 + 160
        await ws.send_json({"type": "hardware", "center_hz": 146e6, "gain": 20})
        s = await until(ws, lambda v: isinstance(v, dict) and v["type"] == "state" and v["hardware"]["gain"] == 20)
        assert a.conf[-1] == (146e6, 1024000.0) and s["n"] == 2
        for bad in ({"type": "zzz"}, {"type": "hardware", "center_hz": 5}, {"type": "hardware", "ppm": "x"}):
            await ws.send_json(bad)
            assert await until(ws, lambda v: isinstance(v, dict) and v["type"] == "error")
        await a.deactivate()
        s = await until(ws, lambda v: isinstance(v, dict) and v["type"] == "state" and not v["running"])
        assert "another application" in s["error"] and m.free_slots() == m.slots
        await ws.send_json({"type": "resume"})
        await until(ws, lambda v: isinstance(v, dict) and v["type"] == "state" and v["running"] and v["error"] is None)
        tuner = m.slots[0].tuner
        (tuner.raw if tuner else a.device)._opened = False                      # the radio dies
        await until(ws, lambda v: isinstance(v, dict) and v["type"] == "state" and v["error"] == "device is closed")
        await c.close()
        assert m.free_slots() == m.slots
    asyncio.run(asyncio.wait_for(go(), 25))
