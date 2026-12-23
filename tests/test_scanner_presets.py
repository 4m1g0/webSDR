"""Scanner channel plans: the preset tables (spot-checked against the band plans), combination, custom entries,
estimates, persistence and SSB metering."""
import json

import pytest

from websdr.apps.scanner import channels as ch
from websdr.apps.scanner import presets as P
from websdr.apps.scanner.app import ScannerApp
from websdr.apps.scanner.logic import estimate_cycle, meter_shift, plan_windows


def table(pid):
    return dict((f, lab) for f, lab in P.preset_table(pid))


def test_pmr446_has_16_channels_on_the_band_plan():
    t = [f for f, _ in P.preset_table("pmr446")]
    assert len(t) == 16 and t[0] == 446_006_250 and t[7] == 446_093_750 and t[15] == 446_193_750
    assert all(b - a == 12_500 for a, b in zip(t, t[1:]))
    assert P.preset_meta("pmr446")["mode"] == "nfm" and P.DEFAULT_PRESETS == {"pmr446": True}


def test_lpd433_and_cb_tables():
    lpd = [f for f, _ in P.preset_table("lpd433")]
    assert len(lpd) == 69 and lpd[0] == 433_075_000 and lpd[-1] == 434_775_000
    cb = [f for f, _ in P.preset_table("cb_am")]
    assert len(cb) == 40 and cb[0] == 26_965_000 and cb[3] == 27_005_000 and cb[22] == 27_255_000 and cb[23] == 27_235_000   # EU order quirk
    assert cb[8] == 27_065_000 and cb[18] == 27_185_000 and cb[-1] == 27_405_000
    assert P.preset_meta("cb_am")["mode"] == "am" and P.preset_meta("cb_fm")["mode"] == "nfm"


def test_marine_plan_including_duplex_pairs():
    m = table("marine")
    assert 156_800_000 in m and "Marine 16" in m[156_800_000] and "distress" in m[156_800_000]
    assert 156_525_000 in m and "DSC" in m[156_525_000]                                  # ch 70
    assert m[156_300_000].startswith("Marine 6")                                         # simplex: one frequency
    assert P.marine_ship_hz(1) == 156_050_000 and P.marine_ship_hz(28) == 157_400_000
    assert P.marine_ship_hz(60) == 156_025_000 and P.marine_ship_hz(88) == 157_425_000
    assert m[156_050_000] == "Marine 1 ship Tx" and m[160_650_000] == "Marine 1 coast Tx"   # duplex: both directions scanned
    assert "Marine 84 ship Tx" in m[157_225_000] and m[161_825_000].startswith("Marine 84 coast")
    assert 156_800_000 + 4_600_000 not in m                                              # ch 16 is simplex
    assert len(m) == 28 + 29 + len(P.MARINE_DUPLEX)                                      # every channel + one extra per duplex one
    assert all(24e6 <= f <= 1766e6 for f in m)


def test_airband_tables_and_quick_list():
    a = [f for f, _ in P.preset_table("airband25")]
    assert a[0] == 118_000_000 and a[-1] == 136_975_000 and len(a) == 760
    assert 121_500_000 in table("air_quick") and 123_100_000 in table("air_quick")
    b = [f for f, _ in P.preset_table("airband833")]
    assert len(b) == 2280 and b[0] == 118_000_000 and b[1] == 118_008_333 and b[2] == 118_016_667 and b[-1] < 137_000_000
    assert P.preset_meta("airband25")["mode"] == "am"


def test_other_presets():
    assert len(P.preset_table("frs")) == 22 and 462_562_500 in table("frs") and 467_712_500 in table("frs") and 462_725_000 in table("frs")
    assert [f for f, _ in P.preset_table("noaa_wx")][0] == 162_400_000
    assert P.preset_table("amateur2m")[0][0] == 144_000_000 and P.preset_table("amateur2m")[-1][0] == 146_000_000
    assert P.preset_table("amateur70")[-1][0] == 440_000_000
    info = {p["id"]: p for p in P.presets_info()}
    assert set(info) == set(P.PRESET_IDS) and info["pmr446"]["count"] == 16 and info["marine"]["group"] == "Maritime"
    assert all(i["note"] and i["label"] for i in info.values())
    json.dumps(P.presets_info())


def test_presets_combine_and_custom_entries_override():
    cfg = ch.clean_config({"presets": {"pmr446": True, "marine": True, "air_quick": True},
                           "channels": [{"freq_hz": 156_800_000, "mode": "am", "label": "mine", "priority": True},
                                        {"freq_hz": 446_006_250, "lockout": True}]})
    out = {c.freq_hz: c for c in ch.expand(cfg)}
    assert 446_006_250 not in out and 446_018_750 in out                                # locked-out entry removes the preset channel
    assert out[156_800_000].mode == "am" and out[156_800_000].label == "mine" and out[156_800_000].priority
    assert out[156_525_000].mode == "nfm" and out[121_500_000].mode == "am"
    assert ch.clean_config({}, cfg)["presets"] == cfg["presets"]
    assert ch.clean_config({"presets": {"pmr446": False}}, cfg)["presets"] == {}        # replaced wholesale, off = absent
    assert ch.expand(ch.clean_config({}))[0].freq_hz == 446_006_250 and len(ch.expand(ch.clean_config({}))) == 16
    with pytest.raises(ch.ConfigError):
        ch.clean_config({"presets": {"nope": True}})
    with pytest.raises(ch.ConfigError):
        ch.clean_config({"presets": ["pmr446"]})


def test_custom_ranges_modes_priority_lockout_and_ssb():
    cfg = ch.clean_config({"presets": {}, "ranges": [
        {"start_hz": 7_100_000 * 4, "stop_hz": 28_800_000, "step_hz": 5000, "mode": "usb", "label": "ssb", "priority": True},
        {"start_hz": 145_000_000, "stop_hz": 145_100_000, "step_hz": 12500, "mode": "nfm", "lockout": True}]})
    out = ch.expand(cfg)
    assert [c.mode for c in out] == ["usb"] * len(out) and out[0].bw_hz == 2400.0 and out[0].priority
    assert not any(c.freq_hz > 145e6 for c in out)                                      # the locked-out range is not scanned
    assert ch.clean_config({"channels": [{"freq_hz": 27_555_000, "mode": "lsb"}]})["channels"][0]["bw_hz"] == 2400.0
    for m in ch.MODES:
        assert ch.clean_channel({"freq_hz": 100e6, "mode": m})["mode"] == m
    assert meter_shift(ch.Channel(14_200_000, "usb", 2400.0)) > 0 > meter_shift(ch.Channel(3_700_000, "lsb", 2400.0))
    assert meter_shift(ch.Channel(446_006_250)) == 0


def test_cycle_time_estimate():
    one = estimate_cycle(ch.expand(ch.clean_config({})), 1_024_000)
    assert one["channels"] == 16 and one["windows"] == 1 and 0.1 < one["cycle_s"] < 1.0
    big = estimate_cycle(ch.expand(ch.clean_config({"presets": {"airband833": True}})), 1_024_000)
    assert big["channels"] == 2280 and big["windows"] >= 20 and big["cycle_s"] > 4 * one["cycle_s"]
    assert estimate_cycle([], 1_024_000) == {"channels": 0, "windows": 0, "cycle_s": 0.0}
    assert len(plan_windows(ch.expand(ch.clean_config({"presets": {"marine": True}})), 1_024_000)) >= 2


def test_selection_persists_on_disk_and_is_loaded_at_start(tmp_path):
    a = ScannerApp(None, base_dir=tmp_path)
    _ = a.store
    a.cfg = ch.clean_config({"presets": {"marine": True, "cb_fm": True},
                             "ranges": [{"start_hz": 433_000_000, "stop_hz": 433_050_000, "step_hz": 25000, "mode": "nfm", "label": "x"}],
                             "channels": [{"freq_hz": 121_500_000, "mode": "am", "label": "guard"}]})
    a._save_config()
    assert json.loads((tmp_path / "settings.json").read_text())["presets"] == {"marine": True, "cb_fm": True}
    b = ScannerApp(None, base_dir=tmp_path)
    _ = b.store                                                                          # loading happens when the store opens
    assert b.cfg["presets"] == {"marine": True, "cb_fm": True} and b.cfg["channels"][0]["label"] == "guard"
    assert len(ch.expand(b.cfg)) == len(ch.expand(a.cfg)) > 100
    p = b._config_payload()                                                              # what the UI receives
    assert p["estimate"]["channels"] == len(ch.expand(b.cfg)) and p["presets"][0]["id"] == "pmr446"


def test_exported_list_imports_back():
    cfg = ch.clean_config({"presets": {"pmr446": True, "frs": True}, "ranges": [{"start_hz": 145_000_000, "stop_hz": 145_100_000,
                           "step_hz": 12500, "mode": "nfm"}], "channels": [{"freq_hz": 121_500_000, "mode": "am", "priority": True}]})
    exported = json.loads(json.dumps({k: cfg[k] for k in ("presets", "ranges", "channels", "lockout")}))
    again = ch.clean_config(exported)
    assert ch.expand(again) == ch.expand(cfg)
