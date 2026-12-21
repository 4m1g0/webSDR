"""LoRa chirp view: STFT of channel IQ (ridge tracking recovers symbols) and the /lora chirps endpoint."""
import asyncio
import base64

import numpy as np

from websdr.apps.lora import phy
from websdr.apps.lora.dsp import chirp_stft, upchirp
from websdr.apps.lora.synth import modulate

from tests.test_lora_app import Env, collect, run


def _ridge_symbols(db, win, hop, sf, bw, fs, t_first, n, ns):
    """Read symbol values from the ridge of a plain STFT: frequency near the start of each symbol."""
    N = 1 << sf
    rows = db.shape[0]
    out = []
    for j in range(n):
        t = t_first + j * ns + win // 2 + ns // 40            # centre of a window just after the symbol start
        col = int(round((t - win / 2) / hop))
        f = (db[:, col].argmax() + 0.5) / rows               # 0..1 across -bw/2..bw/2
        tau = (win // 2 + ns // 40) / ns
        out.append(int(round(((f - tau) % 1.0) * N)) % N)
    return out


def test_stft_ridge_recovers_symbols():
    sf, bw, os_ = 9, 125000, 2
    fs = bw * os_
    rng = np.random.default_rng(3)
    syms = [int(v) for v in rng.integers(0, 1 << sf, 24)]
    N, ns = 1 << sf, (1 << sf) * os_
    # hand-built frame: 8 preamble up-chirps then the payload symbols (value s = chirp starting at s/N of the band)
    base = upchirp(sf, bw, fs)
    t = np.arange(ns) / fs
    Ts = N / bw
    def sym(s):
        ph = bw / (2 * Ts) * t * t + (s * bw / N - bw / 2) * t - np.where(t >= Ts * (1 - s / N), bw * t, 0.0)
        return np.exp(2j * np.pi * ph).astype(np.complex64)
    iq = np.concatenate([base] * 8 + [sym(s) for s in syms])
    iq = iq + (rng.standard_normal(len(iq)) + 1j * rng.standard_normal(len(iq))).astype(np.complex64) * 0.1
    db, win, hop = chirp_stft(iq, sf, bw, fs, res="high")
    assert db.shape[0] > 32 and db.shape[1] > 100
    got = _ridge_symbols(db, win, hop, sf, bw, fs, 8 * ns, len(syms), ns)
    err = [min((a - b) % N, (b - a) % N) for a, b in zip(got, syms)]
    assert max(err) <= max(3, N // 64), (err, got, syms)
    # dechirp view: tones at s/N of the band, rows ascending 0..bw
    ddb, _, _ = chirp_stft(iq, sf, bw, fs, res="med", dechirp=True, grid0=0)
    rows = ddb.shape[0]
    pre = ddb[:, int(3 * ns / hop)]
    assert abs(pre.argmax() / rows) < 0.05 or pre.argmax() / rows > 0.95   # preamble = symbol 0 = DC tone


def test_chirps_endpoint_demo_packet():
    async def go():
        async with Env() as e:
            ws = await e.client.ws_connect("/lora/ws")
            got = await collect(ws, 40, lambda g: g.of("packet"))
            pk = got.of("packet")[0]
            assert pk["start_sample"] < pk["payload_sample"] < pk["end_sample"]
            r = await e.client.get(f"/lora/api/packets/{pk['id']}/chirps?res=low")
            assert r.status == 200
            b = await r.json()
            assert b["sf"] == pk["sf"] and b["bw"] == 125000 and b["n_syms"] == len(pk["symbols"]) == len(b["symbols"])
            raw = base64.b64decode(b["u8_b64"])
            assert len(raw) == b["rows"] * b["cols"] and b["rows"] >= 16 and b["cols"] >= 50
            assert b["symbol_samples"] == (1 << b["sf"]) * 2 and b["preamble_syms"] >= 6 and b["sync_syms"] == 2
            assert b["header_syms"] + b["payload_syms"] == b["n_syms"]
            assert 0 <= b["packet_start"] < b["sync_start"] < b["sfd_start"] < b["payload_start"] < b["end"]
            # the strongest ridge of the preamble columns sits at the expected (cfo-sized) frequency, i.e. energy exists
            img = np.frombuffer(raw, np.uint8).reshape(b["rows"], b["cols"])
            assert img.max() == 255 and img.mean() < 128
            rd = await e.client.get(f"/lora/api/packets/{pk['id']}/chirps?dechirp=1")
            assert (await rd.json())["dechirp"] is True
            assert (await e.client.get("/lora/api/packets/99999/chirps")).status == 404
            assert (await e.client.get(f"/lora/api/packets/{pk['id']}/chirps?res=x")).status == 400
            await ws.send_json({"type": "get_chirps", "id": pk["id"], "res": "med"})
            g2 = await collect(ws, 20, lambda g: g.of("chirps"))
            assert g2.of("chirps")[0]["id"] == pk["id"]
            lv = await e.client.get("/lora/api/chirps/live")
            assert lv.status in (200, 400)
            await ws.close()
    run(go())
