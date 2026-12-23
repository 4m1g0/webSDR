"""LoRaWAN decoder: published vector, MIC/encryption, joins, FCnt tracking, MAC commands, plans, and full PHY chain."""
import numpy as np
import pytest

from websdr.apps.lora import debug, lorawan as lw, phy, synth
from websdr.apps.lora.crypto import aes_cmac, aes_ecb
from websdr.apps.lora.dsp import Detector

NK = bytes(range(16))
AK = bytes(range(16, 32))
DEV = 0x26011BEF


def uplink(fcnt, pl, port=1, fopts=b"", confirmed=False, adr=True):
    frm = lw.decrypt_frm_payload(AK, pl, DEV, fcnt, True)
    mh = 0x80 if confirmed else 0x40
    m = bytes([mh]) + DEV.to_bytes(4, "little") + bytes([(0x80 if adr else 0) | len(fopts)]) + (fcnt & 0xFFFF).to_bytes(2, "little") + fopts
    if pl is not None:
        m += bytes([port]) + frm
    return m + lw.data_mic_10(NK, m + bytes(4), DEV, fcnt, True)


def keystore():
    ks = lw.KeyStore()
    ks.set_session(DEV, NK, AK)
    return ks


def test_published_vector_lora_packet_readme():
    # From the lora-packet (anthonykirby) README: 40F17DBE4900020001954378762B11FF0D -> "test", FCnt 2
    p = bytes.fromhex("40F17DBE4900020001954378762B11FF0D")
    ks = lw.KeyStore()
    ks.set_session(0x49BE7DF1, "44024241ed4ce9a68c6a8bc055233fd3", "ec925802ae430ca77fd3dd73cb2cc588")
    r = lw.parse(p, keys=ks, tracker=lw.FCntTracker())
    assert r["mic_status"] == "ok" and r["fcnt32"] == 2 and r["devaddr"] == "49BE7DF1"
    assert bytes.fromhex(r["frm_payload_plain_hex"]) == b"test" and r["fport"] == 1
    assert lw.parse(p)["mic_status"] == "unknown"
    ks.set_session(0x49BE7DF1, "00" * 16, "00" * 16)
    assert lw.parse(p, keys=ks)["mic_status"] == "bad"


def test_data_frame_fields_and_flags():
    p = uplink(7, b"hi", confirmed=True, fopts=bytes([0x02]))
    f = lw.parse(p, keys=keystore())
    assert f["mtype"] == "ConfirmedDataUp" and f["confirmed"] and f["fctrl"]["adr"] and f["fctrl"]["fopts_len"] == 1
    assert f["fopts_commands"][0]["name"] == "LinkCheckReq" and f["mic_status"] == "ok"
    assert f["frm_payload_ascii"] == "hi"
    assert lw.parse(bytes([0x7F]) + bytes(20)) is None                      # RFU bits / Major != 0


def test_devaddr_info():
    i = lw.devaddr_info(0x26011BDA)
    assert i["type"] == 0 and i["net_id"] == "000013" and i["nwk_id"] == 0x13
    assert lw.devaddr_info(0xFC000000)["type"] == 6 and lw.devaddr_info(0xE0000000)["type"] == 3


def test_join_request_accept_and_key_derivation():
    appkey = bytes.fromhex("2b7e151628aed2a6abf7158809cf4f3c")
    jr = bytes([0x00]) + bytes(range(8)) + bytes(range(8, 16)) + (0x1234).to_bytes(2, "little")
    jr += aes_cmac(appkey, jr)[:4]
    ks = lw.KeyStore()
    ks.add_app_key(appkey, "demo")
    r = lw.parse(jr, keys=ks)
    assert r["mic_status"] == "ok" and r["dev_nonce"] == 0x1234 and r["dev_eui"] == bytes(range(8, 16))[::-1].hex().upper()
    bad = lw.KeyStore(); bad.add_app_key(bytes(16))
    assert lw.parse(jr, keys=bad)["mic_status"] == "bad"
    # network side: join-accept = MHDR | AES-DECRYPT(AppNonce NetID DevAddr DLSettings RxDelay [CFList] MIC)
    app_nonce, net_id = bytes([1, 2, 3]), bytes([0x13, 0, 0])
    body = app_nonce + net_id + DEV.to_bytes(4, "little") + bytes([0x03, 0x01])
    body += aes_cmac(appkey, bytes([0x20]) + body)[:4]
    ja = bytes([0x20]) + aes_ecb(appkey, body, decrypt=True)
    r = lw.parse(ja, keys=ks)
    assert r["mic_status"] == "ok" and r["devaddr"] == f"{DEV:08X}" and r["session_keys_derived"] is True
    assert r["join_accept"]["rx2_dr"] == 3 and r["join_accept"]["rx_delay_s"] == 1
    want = lw.derive_session_keys(appkey, app_nonce, net_id, 0x1234)
    assert ks.sessions[DEV]["nwk_skey"] == want["nwk_skey"] and ks.sessions[DEV]["app_skey"] == want["app_skey"]
    # derived keys then verify a data frame
    frm = lw.decrypt_frm_payload(want["app_skey"], b"joined", DEV, 0, True)
    m = bytes([0x40]) + DEV.to_bytes(4, "little") + b"\x00\x00\x00" + b"\x01" + frm
    m += lw.data_mic_10(want["nwk_skey"], m + bytes(4), DEV, 0, True)
    f = lw.parse(m, keys=ks)
    assert f["mic_status"] == "ok" and f["frm_payload_ascii"] == "joined"


def test_fcnt_tracking_rollover_reset_gap_duplicate():
    ks, tr = keystore(), lw.FCntTracker()
    seq = [0xFFFE, 0xFFFF, 0x10000, 0x10001, 0x10001, 0x10005, 3]
    res = []
    for n in seq:
        res.append(lw.parse(uplink(n, b"x"), keys=ks, tracker=tr))
    assert [r["fcnt32"] for r in res] == seq and all(r["mic_status"] == "ok" for r in res)
    assert res[2]["fcnt_track"]["rollover"] and res[2]["fcnt_source"] == "mic"
    assert res[4]["fcnt_track"]["duplicate"]
    assert res[5]["fcnt_track"]["gap"] == 3
    assert res[6]["fcnt_track"]["reset"]


def test_fcnt_inference_without_keys():
    tr = lw.FCntTracker()
    out = [lw.parse(uplink(n, b"x"), tracker=tr)["fcnt32"] for n in (0xFFFF, 0x0000, 0x0001)]
    assert out == [0xFFFF, 0x10000, 0x10001]                      # rollover assumed (no key to disprove it)


def test_mac_command_parsing():
    c = lw.parse_mac_commands(bytes([0x03, 0x51, 0x07, 0x00, 0x01, 0x05, 0x01, 0x10, 0x4E, 0x84, 0x06, 0x02, 0x0D, 0x03]), False)
    assert [x["name"] for x in c] == ["LinkADRReq", "RXParamSetupReq", "DevStatusReq", "LinkCheckAns"]
    assert c[0]["fields"] == {"data_rate": 5, "tx_power": 1, "ch_mask": "0000000000000111", "redundancy": {"ch_mask_cntl": 0, "nb_trans": 1}}
    assert c[1]["fields"] == {"rx1_dr_offset": 0, "rx2_data_rate": 1, "rx2_freq_hz": 0x844E10 * 100}
    assert c[3]["fields"] == {"margin_db": 13, "gateway_count": 3}
    up = lw.parse_mac_commands(bytes([0x06, 0x40, 0x1E, 0x02, 0x03, 0x07]), True)
    assert up[0]["fields"]["battery"] == 0x40 and up[0]["fields"]["snr_db"] == 30
    assert up[1]["name"] == "LinkCheckReq" and up[2]["fields"]["power_ack"] and up[2]["fields"]["channel_mask_ack"]
    nc = lw.parse_mac_commands(bytes([0x07, 0x03, 0x18, 0xA5, 0x84, 0x50]), False)[0]["fields"]
    assert nc["ch_index"] == 3 and nc["freq_hz"] == 0x84A518 * 100 and nc["min_dr"] == 0 and nc["max_dr"] == 5
    assert lw.parse_mac_commands(bytes([0x03, 0x00]), False)[0]["truncated"]
    assert lw.parse_mac_commands(bytes([0x99]), True)[0]["unknown"]


def test_regional_plans():
    r = lw.suggest_plan(868.1e6, 7, 125000)
    assert r[0]["plan"] == "EU868" and r[0]["data_rate"] == 5 and r[0]["channel"]["kind"] == "default uplink"
    assert lw.datarate_for("EU868", 7, 250) == 6 and lw.datarate_for("US915", 8, 500) == 4
    us = lw.channel_for("US915", 904.3e6)
    assert us["index"] == 10 and us["sub_band"] == 2
    assert lw.channel_for("US915", 923.3e6 + 0.6e6)["kind"] == "downlink 500 kHz"
    assert lw.suggest_plan(922.1e6)[0]["plan"] == "KR920"
    assert any(p["plan"] == "IN865" for p in lw.suggest_plan(865.0625e6))


# ---------------------------------------------------------------- through the synthesiser and the detector
@pytest.mark.parametrize("sf", [7, 9])
def test_lorawan_through_phy_and_detector(sf):
    bw, fs = 125000, 250000
    pl = uplink(300, b"temp=21.5C", port=2)
    x = synth.modulate(pl, sf, bw, fs, snr_db=15, lead_symbols=20, tail_symbols=20, seed=3, sync_word=0x34, cfo=1500)
    ev = Detector(bw, fs, [sf], t0=0.0).process(x)
    assert len(ev) == 1 and ev[0]["sync_word"] == 0x34 and ev[0]["decoded"]["ok"]
    pk = dict(ev[0], id=1, freq_hz=868.1e6)
    ks, tr = keystore(), lw.FCntTracker()
    a = debug.analyse(pk, keys=ks, tracker=tr)
    assert a["network"] == "lorawan" and a["lorawan"]["mic_status"] == "ok" and a["lorawan"]["fcnt32"] == 300
    assert a["lorawan"]["frm_payload_ascii"] == "temp=21.5C" and a["phy"]["sync"]["network"] == "lorawan"
    assert a["phy"]["header_checksum_ok"] is True and a["phy"]["preamble_upchirps"] >= 6
    assert {f["name"] for f in a["fields"]} >= {"MHDR", "DevAddr", "FCnt", "FPort", "FRMPayload", "MIC"}
    assert a["lorawan"]["plans"][0]["plan"] == "EU868"


def test_inverted_iq_needs_option_and_auto_try_finds_it():
    bw, fs, sf = 125000, 250000, 7
    pl = uplink(1, b"downlink-ish")
    x = np.conj(synth.modulate(pl, sf, bw, fs, snr_db=15, lead_symbols=20, tail_symbols=20, seed=4))   # inverted chirps on the air
    ev_plain = Detector(bw, fs, [sf], t0=0.0).process(x)
    assert not [e for e in ev_plain if e["decoded"] and e["decoded"]["ok"]]
    ns = 2 ** sf * 2
    res = debug.auto_try_iq(x[ns * 18:-ns * 18], fs, bw, sfs=[7, 8])
    best = res[0]
    assert best["valid_crc"] and best["inverted"] is True and best["sf"] == 7 and best["decoded"]["payload_hex"] == pl.hex()
    assert debug.redetect(x[ns * 18:-ns * 18], fs, bw, 7, inverted=True)["decoded"]["ok"]


def test_auto_try_symbols_implicit_and_ldro():
    sf, bw = 8, 125000
    pl = uplink(9, b"implicit!")
    syms = phy.encode_symbols(pl, sf, bw, 3, True, False)                       # implicit header, CR 4/7
    res = debug.auto_try_symbols(syms, sf, bw)
    top = res[0]
    assert top["valid_crc"] and top["params"]["explicit"] is False and top["params"]["cr"] == 3 and top["params"]["length"] == len(pl)
    syms = phy.encode_symbols(pl, 7, bw, 1, True, True, True)                   # forced LDRO at SF7
    assert debug.auto_try_symbols(syms, 7, bw)[0]["params"]["ldro"] is True
    st = debug.decode_stages(phy.encode_symbols(pl, 7, bw, 1), 7, bw)
    assert st["blocks"][0]["kind"] == "header" and len(st["blocks"][0]["symbols"]) == 8 and st["decoded"]["crc_ok"]
    assert all(s == 0 for b in st["blocks"] for s in b["status"])
    assert debug.network_from_sync(0x2B)["network"] == "meshtastic" and debug.network_from_sync(0x34)["symbols"] == [24, 32]
