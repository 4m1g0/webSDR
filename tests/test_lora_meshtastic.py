"""Meshtastic decoder: presets/slots (published values), header, AES-CTR, protobuf ports, mesh view, full PHY chain."""
import struct

import numpy as np
import pytest

from websdr.apps.lora import debug, meshtastic as mt, synth
from websdr.apps.lora.dsp import Detector

pb = mt.pb


def frame(data, sender=0x0A1B2C3D, pid=1234, dest=0xFFFFFFFF, key=mt.DEFAULT_PSK, name="LongFast", **kw):
    return mt.build_packet(dest, sender, pid, data, key, mt.channel_hash(name, key), **kw)


def test_default_key_and_channel_hash():
    assert mt.expand_psk("AQ==") == mt.DEFAULT_PSK
    assert mt.expand_psk("Ag==")[-1] == 0x02 and mt.expand_psk("Ag==")[:15] == mt.DEFAULT_PSK[:15]
    assert mt.expand_psk("") == b"" and mt.expand_psk("AA==") == b""
    assert mt.channel_hash("LongFast", mt.expand_psk("AQ==")) == 8              # the well known default-channel hash
    assert len(mt.expand_psk("00" * 32)) == 32


def test_published_default_frequencies():
    # meshtastic.org radio-settings: LongFast default slot / frequency
    us = mt.slot_frequency("US", "LongFast")
    assert (us["slot"], us["freq_hz"], us["num_slots"]) == (20, 906875000, 104)
    assert mt.slot_frequency("EU_868", "LongFast")["freq_hz"] == 869525000
    e433 = mt.slot_frequency("EU_433", "LongFast")
    assert (e433["slot"], e433["freq_hz"]) == (4, 433875000)
    assert mt.slot_frequency("US", "LongFast", slot=1)["freq_hz"] == 902125000
    assert mt.PRESETS["LongFast"] == (11, 250000, 5) and mt.PRESETS["LongModerate"] == (11, 125000, 8)
    assert mt.PRESETS["ShortTurbo"][1] == 500000 and mt.PRESETS["LongTurbo"] == (11, 500000, 8)
    assert len(mt.all_slots("US", "LongFast")) == 104


def test_header_flags_and_roundtrip_text():
    data = pb(1, "varint", 1) + pb(2, "bytes", b"hello mesh")
    p = frame(data, want_ack=True, hop_limit=2, hop_start=3, via_mqtt=True, next_hop=0xAB, relay=0xCD)
    h = mt.parse_header(p)
    assert h["sender"] == 0x0A1B2C3D and h["dest_str"] == "broadcast" and h["packet_id"] == 1234
    assert (h["hop_limit"], h["hop_start"], h["hops_away"]) == (2, 3, 1) and h["want_ack"] and h["via_mqtt"]
    assert (h["channel_hash"], h["next_hop"], h["relay_node"]) == (8, 0xAB, 0xCD)
    r = mt.parse(p)
    assert r["decrypted"] and r["channel"] == "LongFast" and r["data"]["decoded"]["text"] == "hello mesh"
    assert p[16:] != data                                                     # really encrypted
    assert mt.parse(p[:20])["decrypted"] is False


def test_custom_channel_and_wrong_key():
    key = bytes(range(16))
    data = pb(1, "varint", 1) + pb(2, "bytes", b"secret")
    p = frame(data, key=key, name="Private")
    assert not mt.parse(p)["decrypted"]
    r = mt.parse(p, [mt.Channel("Private", key)])
    assert r["decrypted"] and r["data"]["decoded"]["text"] == "secret"
    wrong = mt.Channel("Private", bytes(16))
    assert not mt.parse(p, [wrong])["decrypted"]                              # hash differs -> no candidate


def test_aes256_psk():
    key = bytes(range(32))
    data = pb(1, "varint", 1) + pb(2, "bytes", b"x256")
    r = mt.parse(frame(data, key=key, name="Big"), [mt.Channel("Big", key.hex())])
    assert r["decrypted"] and r["data"]["decoded"]["text"] == "x256"


def test_protobuf_ports():
    user = pb(1, "str", "!0a1b2c3d") + pb(2, "str", "Long Node") + pb(3, "str", "LN") + pb(4, "bytes", bytes(range(6))) + pb(5, "varint", 43)
    d = mt.parse_data(pb(1, "varint", 4) + pb(2, "bytes", user) + pb(3, "bool", 1) + pb(4, "fixed32", 0xFFFFFFFF) + pb(6, "fixed32", 7))
    u = d["decoded"]
    assert d["portnum_name"] == "NODEINFO_APP" and d["want_response"] and d["dest"] == 0xFFFFFFFF and d["request_id"] == 7
    assert (u["long_name"], u["short_name"], u["hw_model_name"], u["macaddr"]) == ("Long Node", "LN", "HELTEC_V3", "00:01:02:03:04:05")
    pos = pb(1, "sfixed32", int(40.4168e7)) + pb(2, "sfixed32", int(-3.7038e7)) + pb(3, "varint", 650) + pb(4, "fixed32", 1700000000)
    p = mt.parse_data(pb(1, "varint", 3) + pb(2, "bytes", pos))["decoded"]
    assert p["latitude"] == pytest.approx(40.4168) and p["longitude"] == pytest.approx(-3.7038) and p["altitude"] == 650 and p["time"] == 1700000000
    tel = pb(1, "fixed32", 5) + pb(2, "bytes", pb(1, "varint", 87) + pb(2, "float", 4.05) + pb(5, "varint", 3600))
    t = mt.parse_data(pb(1, "varint", 67) + pb(2, "bytes", tel))["decoded"]
    assert t["device_metrics"]["battery_level"] == 87 and t["device_metrics"]["voltage"] == pytest.approx(4.05) and t["device_metrics"]["uptime_seconds"] == 3600
    env = pb(3, "bytes", pb(1, "float", 21.5) + pb(2, "float", 40.0))
    assert mt.parse_data(pb(1, "varint", 67) + pb(2, "bytes", env))["decoded"]["environment_metrics"]["temperature"] == pytest.approx(21.5)
    r = mt.parse_data(pb(1, "varint", 5) + pb(2, "bytes", pb(3, "varint", 1)) + pb(6, "fixed32", 9))["decoded"]
    assert r["error_name"] == "NO_ROUTE"
    tr = pb(1, "fixed32", 0x11) + pb(1, "fixed32", 0x22) + pb(2, "varint", 20)
    t = mt.parse_data(pb(1, "varint", 70) + pb(2, "bytes", tr))["decoded"]
    assert t["route"] == ["!00000011", "!00000022"] and t["snr_towards_db"] == [5.0]
    ni = pb(1, "varint", 1) + pb(4, "bytes", pb(1, "varint", 2) + pb(2, "float", -3.5))
    n = mt.parse_data(pb(1, "varint", 71) + pb(2, "bytes", ni))["decoded"]
    assert n["neighbors"][0]["node_id"] == 2 and n["neighbors"][0]["snr"] == -3.5
    mr = pb(1, "str", "Hill") + pb(5, "str", "2.5.0") + pb(9, "sfixed32", 404168000) + pb(13, "varint", 4)
    m = mt.parse_data(pb(1, "varint", 73) + pb(2, "bytes", mr))["decoded"]
    assert m["long_name"] == "Hill" and m["firmware_version"] == "2.5.0" and m["num_online_local_nodes"] == 4
    a = mt.parse_data(pb(1, "varint", 6) + pb(2, "bytes", pb(1, "varint", 5)))
    assert a["portnum_name"] == "ADMIN_APP" and "AdminMessage" in a["decoded"]["note"]


def test_unknown_port_raw_field_tree():
    inner = pb(1, "varint", 150) + pb(2, "str", "hello") + pb(3, "bytes", pb(1, "varint", 1))
    d = mt.parse_data(pb(1, "varint", 300) + pb(2, "bytes", inner))
    assert d["portnum_name"] == "PORT_300"
    f = d["decoded"]["fields"]
    assert f[0]["value"] == 150 and f[1]["text"] == "hello" and f[2]["fields"][0]["value"] == 1
    assert mt.read_fields(pb(1, "varint", 300))[0] == (1, 0, 300)
    with pytest.raises(ValueError):
        mt.read_fields(b"\x0a\x05ab")


def test_mesh_view():
    mv = mt.MeshView()
    nodeinfo = pb(1, "varint", 4) + pb(2, "bytes", pb(2, "str", "Alpha") + pb(3, "str", "ALPH") + pb(5, "varint", 9))
    text = pb(1, "varint", 1) + pb(2, "bytes", b"hi all")
    for i, (d, t) in enumerate([(nodeinfo, 100.0), (text, 130.0), (text, 160.0)]):
        mv.update(mt.parse(frame(d, pid=i, hop_limit=2)), t, snr_db=-4.0)
    snap = mv.snapshot(170.0)
    n = snap["nodes"][0]
    assert n["packets"] == 3 and n["long_name"] == "Alpha" and n["hw"] == "RAK4631" and n["hops_away"] == 1 and n["age_s"] == 10.0
    assert n["pkts_per_min"] == 0.3 and len(snap["texts"]) == 2 and snap["texts"][0]["text"] == "hi all"


# ---------------------------------------------------------------- through the synthesiser and detector
def test_meshtastic_longfast_through_phy():
    sf, bw, fs = 11, 250000, 500000
    data = pb(1, "varint", 1) + pb(2, "bytes", b"Hello from the synthesiser")
    p = frame(data)
    x = synth.modulate(p, sf, bw, fs, cr=1, sync_word=0x2B, preamble=16, snr_db=10, lead_symbols=12, tail_symbols=12, seed=5, cfo=800)
    ev = Detector(bw, fs, [sf], t0=0.0).process(x)
    assert len(ev) == 1 and ev[0]["sync_word"] == 0x2B and ev[0]["preamble_syms"] >= 14 and ev[0]["decoded"]["ok"]
    a = debug.analyse(dict(ev[0], id=1, freq_hz=869.525e6))
    assert a["network"] == "meshtastic" and a["meshtastic"]["data"]["decoded"]["text"] == "Hello from the synthesiser"
    assert a["phy"]["sync"]["label"] == "Meshtastic" and a["fields"][0]["name"] == "dest"


def test_demo_traffic_generators_decode():
    rng = np.random.default_rng(1)
    for k in range(12):
        r = mt.parse(synth.demo_meshtastic(k, rng))
        assert r["decrypted"], k
    from websdr.apps.lora import lorawan as lw
    ks = lw.KeyStore(); ks.set_session(synth.DEMO_DEVADDR, synth.DEMO_NWKSKEY, synth.DEMO_APPSKEY)
    for k in range(10):
        f = lw.parse(synth.demo_lorawan_uplink(k, rng), keys=ks)
        assert f["mic_status"] == "ok" and f["frm_payload_ascii"].startswith("T=")
