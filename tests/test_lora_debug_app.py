"""Debug features end to end in demo mode: keys -> MIC OK / decrypted payloads, Meshtastic mesh view, exports, auto-try."""
import json

from websdr.apps.lora import synth

from test_lora_app import Env, collect, run

KEYS = {"type": "debug_keys", "lorawan": [{"devaddr": "%08X" % synth.DEMO_DEVADDR, "nwk_skey": synth.DEMO_NWKSKEY.hex(),
                                         "app_skey": synth.DEMO_APPSKEY.hex()}], "app_keys": [], "mesh": []}


def test_lorawan_demo_keys_mic_ok_and_exports():
    async def go():
        async with Env() as e:
            ws = await e.client.ws_connect("/lora/ws")
            await ws.send_json(KEYS)
            await ws.send_json({"type": "channel", "freq_hz": 867.5e6, "bw": 125000})
            got = await collect(ws, 60, lambda g: len([p for p in g.of("packet") if (p.get("debug") or {}).get("network") == "lorawan"
                                                       and p["freq_hz"] == 867.5e6]) >= 2)
            pks = [p for p in got.of("packet") if (p.get("debug") or {}).get("network") == "lorawan" and p["freq_hz"] == 867.5e6]
            assert len(pks) >= 2, [p.get("debug", {}).get("note") for p in got.of("packet")]
            lw = pks[0]["debug"]["lorawan"]
            assert lw["mic_status"] == "ok" and lw["devaddr"] == "26011BEF" and lw["frm_payload_ascii"].startswith("T=")
            assert pks[0]["sync_word"] == 0x34 and pks[0]["debug"]["phy"]["sync"]["network"] == "lorawan"
            assert lw["plans"][0]["plan"] == "EU868"
            st = [m for m in got.of("state")][-1]
            assert "26011BEF" in st["keys"]["sessions"] and "nwk_skey" not in json.dumps(st)
            pid = pks[0]["id"]
            # wrong keys -> bad MIC, re-analysis broadcast
            bad = dict(KEYS, lorawan=[dict(KEYS["lorawan"][0], nwk_skey="00" * 16)])
            await ws.send_json(bad)
            g2 = await collect(ws, 10, lambda g: g.of("debug_update"))
            it = {i["id"]: i for i in g2.of("debug_update")[0]["items"]}
            assert it[pid]["debug"]["lorawan"]["mic_status"] == "bad"
            await ws.send_json(KEYS)
            await collect(ws, 10, lambda g: g.of("debug_update"))
            # detail with stages
            await ws.send_json({"type": "debug_get", "id": pid})
            d = (await collect(ws, 10, lambda g: g.of("debug_detail"))).of("debug_detail")[0]["debug"]
            assert d["stages"]["blocks"][0]["kind"] == "header" and d["lorawan"]["mic_status"] == "ok"
            # decode with other settings (wrong CR/implicit -> fails; right ones -> same payload)
            await ws.send_json({"type": "debug_decode", "id": pid, "explicit": False, "length": 5, "cr": 1, "crc": True})
            r = (await collect(ws, 10, lambda g: g.of("debug_decode"))).of("debug_decode")[0]
            assert r["decoded"]["ok"] is False
            await ws.send_json({"type": "debug_autotry", "id": pid, "iq": True})
            r = (await collect(ws, 30, lambda g: g.of("debug_autotry"))).of("debug_autotry")[0]
            assert r["results"][0]["decoded"]["crc_ok"] is True and r["results"][0]["decoded"]["payload_hex"]
            # exports
            r = await e.client.get(f"/lora/api/packets/{pid}/export.json")
            j = await r.json()
            assert j["payload_hex"] and j["debug"]["lorawan"]["mic_status"] == "ok" and "symbols" in j
            assert (await (await e.client.get(f"/lora/api/packets/{pid}/payload.hex")).text()).strip() == j["payload_hex"]
            r = await e.client.get(f"/lora/api/packets/{pid}/iq.cu8")
            body = await r.read()
            assert r.status == 200 and len(body) > 1000 and len(body) % 2 == 0
            assert len(await (await e.client.get("/lora/api/debug/export.json")).json()) >= 2
            pr = await (await e.client.get("/lora/api/debug/presets")).json()
            assert pr["meshtastic"]["regions"]["US"]["default"]["LongFast"]["freq_hz"] == 906875000
            assert "EU868" in pr["lorawan"]["plans"]
            await ws.close()
    run(go())


def test_meshtastic_demo_mesh_view_and_phy_options():
    async def go():
        async with Env() as e:
            ws = await e.client.ws_connect("/lora/ws")
            await ws.send_json({"type": "channel", "freq_hz": 869.525e6, "bw": 250000})
            await ws.send_json({"type": "sf", "sf": 11})
            got = await collect(ws, 90, lambda g: len([p for p in g.of("packet") if (p.get("debug") or {}).get("network") == "meshtastic"]) >= 3)
            pks = [p for p in got.of("packet") if (p.get("debug") or {}).get("network") == "meshtastic"]
            assert len(pks) >= 3
            m = pks[0]["debug"]["meshtastic"]
            assert m["decrypted"] and m["channel"] == "LongFast" and pks[0]["sync_word"] == 0x2B
            mesh = got.of("mesh")[-1]
            assert mesh["nodes"] and mesh["nodes"][0]["packets"] >= 1
            # phy options are reflected in the state
            await ws.send_json({"type": "phy_options", "iq_inverted": True, "ldro": True, "implicit": {"length": 20, "cr": 2, "crc": True}})
            g2 = await collect(ws, 10, lambda g: any(s["phy"]["iq_inverted"] for s in g.of("state")))
            ph = [s for s in g2.of("state") if s["phy"]["iq_inverted"]][-1]["phy"]
            assert ph["ldro"] is True and ph["implicit"] == {"length": 20, "cr": 2, "crc": True}
            await ws.send_json({"type": "phy_options", "implicit": {"length": 0, "cr": 9}})
            assert (await collect(ws, 5, lambda g: g.of("error"))).of("error")
            await ws.close()
    run(go())
