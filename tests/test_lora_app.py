"""LoRa app end to end: SyntheticDevice + LoraDemo -> LoraApp -> websocket client."""
import asyncio
import base64
import json
import struct
import time

import numpy as np
from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer

from websdr.apps.lora import app as lora_app
from websdr.apps.lora.app import LoraApp, _clean
from websdr.device import DeviceManager, SyntheticDevice


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 120))


class Env:
    def __init__(self):
        self.lora = LoraApp(None)
        self.manager = DeviceManager(self._factory)
        self.lora.manager = self.manager

    def _factory(self):
        dev = SyntheticDevice(realtime=True)
        self.lora.demo_install(dev)
        return dev

    async def __aenter__(self):
        main = web.Application()
        main.add_subapp("/lora/", self.lora.subapp())
        self.client = TestClient(TestServer(main))
        await self.client.start_server()
        return self

    async def __aexit__(self, *exc):
        await self.client.close()
        await self.lora.shutdown()


class Got:
    def __init__(self):
        self.json, self.S, self.C, self.D = [], [], [], []

    def of(self, kind):
        return [m for m in self.json if m["type"] == kind]


async def collect(ws, seconds, until=None, got=None):
    got = got or Got()
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            m = await ws.receive(timeout=max(0.01, end - time.monotonic()))
        except asyncio.TimeoutError:
            break
        if m.type == WSMsgType.TEXT:
            got.json.append(json.loads(m.data))
        elif m.type == WSMsgType.BINARY:
            {b"S": got.S, b"C": got.C, b"D": got.D}[m.data[:1]].append(m.data)
        else:
            break
        if until and until(got):
            break
    return got


def test_clean_makes_numpy_json_safe():
    out = _clean({np.int64(7): np.float32(1.5), "a": [np.int32(2), np.array([1, 2])], "n": float("nan")})
    assert json.dumps(out) == '{"7": 1.5, "a": [2, [1, 2]], "n": null}'


def test_lazy_state_frames_and_packets():
    async def go():
        async with Env() as e:
            assert not e.lora.status()["running"] and e.manager.owner is None
            ws = await e.client.ws_connect("/lora/ws")
            got = await collect(ws, 40, lambda g: g.of("packet") and g.S and g.C and g.D)
            assert e.lora.status()["running"] and e.manager.owner is e.lora
            st = got.of("state")[0]
            assert st["channel"]["freq_hz"] == 868.1e6 and st["channel"]["bw"] == 125000 and st["channel"]["sf"] == "auto"
            assert st["hardware"]["sample_rate"] == 1024000
            # 'S' as in the FM app
            _, fs, n = struct.unpack_from("<dfH", got.S[0], 1)
            assert fs == 1024000 and n == 1024 and len(got.S[0]) == 15 + n
            # 'C' channel line
            fs_ch, nb = struct.unpack_from("<fH", got.C[0], 1)
            assert fs_ch >= 2 * 125000 * 0.99 and nb in (64, 128, 256) and len(got.C[0]) == 7 + nb
            # 'D' dechirp line: nbins = 2**sf
            sf, nb = struct.unpack_from("<BH", got.D[0], 1)
            assert 7 <= sf <= 12 and nb == 1 << sf and len(got.D[0]) == 4 + nb
            pk = got.of("packet")[0]
            assert pk["id"] >= 1 and pk["bw"] == 125000 and pk["airtime_ms"] > 0 and pk["symbols"]
            assert pk["sf"] == 7 and abs(pk["freq_hz"] - 868.1e6) < 1
            # state carries detector statistics
            last = got.of("state")[-1]
            assert set(last["stats"]) >= {"noise_db", "activity", "best_sf", "sf_confidence", "sf_scores", "cfo_hz"}
            await ws.close()
    run(go())


def test_http_get_packet_symbols_csv_clear_and_commands():
    async def go():
        async with Env() as e:
            ws = await e.client.ws_connect("/lora/ws")
            got = await collect(ws, 40, lambda g: len(g.of("packet")) >= 2)
            pk = got.of("packet")[0]
            r = await e.client.get("/lora/api/packets")
            lst = await r.json()
            assert len(lst) >= 2 and lst[0]["id"] == pk["id"]
            r = await e.client.get("/lora/api/packets?format=csv")
            txt = await r.text()
            assert r.headers["Content-Type"].startswith("text/csv") and txt.splitlines()[0].startswith("id,time,freq_hz")
            r = await e.client.get(f"/lora/api/packets/{pk['id']}/symbols.json")
            assert (await r.json())["symbols"] == pk["symbols"]
            assert (await e.client.get("/lora/api/packets/99999/symbols.json")).status == 404
            assert (await e.client.get("/lora/api/status")).status == 200
            # get_packet -> packet + symbols (with the spectra matrix)
            await ws.send_json({"type": "get_packet", "id": pk["id"]})
            g2 = await collect(ws, 10, lambda g: g.of("symbols"))
            sy = g2.of("symbols")[0]
            assert sy["id"] == pk["id"] and sy["symbols"] == pk["symbols"]
            if "spectra_u8_b64" in sy:
                raw = base64.b64decode(sy["spectra_u8_b64"])
                assert len(raw) == sy["n_syms"] * sy["nbins"] and sy["nbins"] == 1 << pk["sf"]
            await ws.send_json({"type": "get_packet", "id": 99999})
            g3 = await collect(ws, 5, lambda g: g.of("error"))
            assert g3.of("error")
            # commands: sf / sync / bw validation and state echo
            await ws.send_json({"type": "sf", "sf": 9})
            await ws.send_json({"type": "sync", "sync_word": 0x34})
            await ws.send_json({"type": "channel", "bw": 250000})
            g4 = await collect(ws, 10, lambda g: g.of("state") and g.of("state")[-1]["channel"]["bw"] == 250000)
            ch = g4.of("state")[-1]["channel"]
            assert ch["sf"] == 9 and ch["fixed_sf"] and ch["sync_word"] == 0x34 and ch["bw"] == 250000
            for bad in ({"type": "sf", "sf": 99}, {"type": "channel", "bw": 100}, {"type": "sync", "sync_word": 999},
                        {"type": "nope"}, {"type": "record", "seconds": 0}):
                await ws.send_json(bad)
            g5 = await collect(ws, 5, lambda g: len(g.of("error")) >= 5)
            assert len(g5.of("error")) == 5
            await ws.send_json({"type": "clear"})
            g6 = await collect(ws, 5, lambda g: g.of("cleared"))
            assert g6.of("cleared") and not e.lora.packets
            await ws.close()
    run(go())


def test_channel_outside_span_retunes_hardware():
    async def go():
        async with Env() as e:
            ws = await e.client.ws_connect("/lora/ws")
            await collect(ws, 10, lambda g: g.S)
            await ws.send_json({"type": "channel", "freq_hz": 869.525e6})
            g = await collect(ws, 10, lambda g: g.of("state") and g.of("state")[-1]["channel"]["freq_hz"] == 869.525e6
                              and g.of("state")[-1]["hardware"]["center_hz"] != 868.1e6)
            st = g.of("state")[-1]
            assert st["hardware"]["center_hz"] == 869.525e6 + 0.25 * 1024000 and not st["channel"]["out_of_span"]
            await ws.send_json({"type": "hardware", "sample_rate": 1920000, "gain": 30})
            g = await collect(ws, 10, lambda g: g.of("state") and g.of("state")[-1]["hardware"]["sample_rate"] == 1920000)
            assert g.of("state")[-1]["hardware"]["gain"] == 30
            await ws.close()
    run(go())


def test_record_cu8_and_probe_bw():
    async def go():
        async with Env() as e:
            ws = await e.client.ws_connect("/lora/ws")
            await collect(ws, 10, lambda g: len(g.S) > 25)
            await ws.send_json({"type": "record", "seconds": 1})
            g = await collect(ws, 15, lambda g: g.of("capture"))
            cap = g.of("capture")[0]
            assert cap["bytes"] == 2 * 1024000 and cap["sample_rate"] == 1024000
            r = await e.client.get("/lora/" + cap["url"])
            body = await r.read()
            assert r.status == 200 and len(body) == cap["bytes"]
            x = np.frombuffer(body, np.uint8).astype(np.float32)
            assert 100 < x.mean() < 156 and x.std() > 1           # centred u8 samples with noise
            await ws.send_json({"type": "probe_bw"})
            g = await collect(ws, 60, lambda g: g.of("probe"))
            res = g.of("probe")[0]["results"]
            assert [r["bw"] for r in res] == [125000, 250000, 500000]
            await ws.close()
    run(go())


def test_deactivates_after_last_client_leaves(monkeypatch):
    monkeypatch.setattr(lora_app, "IDLE_SECONDS", 0.5)

    async def go():
        async with Env() as e:
            ws = await e.client.ws_connect("/lora/ws")
            await collect(ws, 10, lambda g: g.S)
            assert e.lora.status()["running"]
            await ws.close()
            await asyncio.sleep(0.2)
            assert e.lora.status()["running"]
            await asyncio.sleep(1.5)
            assert not e.lora.status()["running"] and e.manager.owner is None and e.lora.device is None
            ws = await e.client.ws_connect("/lora/ws")                       # wakes up again
            g = await collect(ws, 10, lambda g: g.S)
            assert g.S and e.lora.status()["running"]
            await ws.close()
    run(go())
