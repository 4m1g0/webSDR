"""SSTV decoder: round trips through the synthetic encoder (audio and FM IQ), noise, carrier offset, manual mode, slant."""
import numpy as np
import pytest

from websdr.apps.sat import decoders as D
from websdr.apps.sat import sstv as S
from websdr.apps.sat import synth


def decode(audio, fs=24000, chunk=4800, **kw):
    dec = S.SstvDecoder(fs, **kw)
    ev = []
    for i in range(0, len(audio), chunk):
        ev += dec.feed_audio(audio[i:i + chunk])
    ev += dec.finish()
    return ev


def mae(a, b):
    return float(np.abs(a.astype(np.float32) - b.astype(np.float32)).mean())


def images(ev):
    return [e for e in ev if e.kind == "image"]


def test_mode_table_is_consistent():
    for m in S.MODES.values():
        scan_end = max(s.start_ms + s.dur_ms for s in m.scans)
        if m.kind == "rgb" and m.name.startswith("Scottie"):
            scan_end = max(s.start_ms + s.dur_ms for s in m.scans)           # last scan ends before the next line's sync
            assert scan_end <= m.line_ms + 1e-6
        else:
            assert scan_end <= m.line_ms + 1e-6
        assert m.lines * m.rows_per_line == m.height
    assert sorted(S.BY_VIS) == sorted(m.vis for m in S.MODES.values()) and len(S.BY_VIS) == 10
    assert (S.MODES["Robot36"].vis, S.MODES["PD120"].vis, S.MODES["MartinM1"].vis, S.MODES["ScottieS1"].vis) == (8, 95, 44, 60)
    assert abs(S.MODES["MartinM1"].line_ms - 446.446) < 1e-6 and abs(S.MODES["ScottieS1"].line_ms - 428.22) < 1e-6
    assert abs(S.MODES["PD120"].line_ms - 508.48) < 1e-6 and S.find_mode("robot 36").name == "Robot36" and S.find_mode("auto") is None
    with pytest.raises(ValueError):
        S.find_mode("nope")


def test_encoder_vis_header_bits():
    assert synth.vis_bits(8) == [0, 0, 0, 1, 0, 0, 0, 1]            # Robot36: 0001000 + even parity
    assert synth.vis_bits(95) == [1, 1, 1, 1, 1, 0, 1, 0]           # PD120: 1011111 LSB first + even parity
    assert sum(synth.vis_bits(95)) % 2 == 0


@pytest.mark.parametrize("name", list(S.MODES))
def test_roundtrip_clean_all_modes(name):
    m = S.MODES[name]
    img = synth.test_image(m.height, m.width)
    ev = decode(synth.sstv_encode(img, name))
    out = images(ev)
    assert len(out) == 1 and out[0].data["complete"] and out[0].data["mode"] == name
    assert out[0].data["image"].shape == img.shape
    assert mae(out[0].data["image"], img) < 6.0
    starts = [e for e in ev if e.kind == "image_start"]
    assert starts and starts[0].data["vis"] == m.vis and starts[0].data["vis_ok"]
    assert out[0].data["meta"]["sync_missed"] <= 1


def test_live_rows_arrive_before_the_end_and_cover_the_image():
    img = synth.test_image(240, 320)
    audio = synth.sstv_encode(img, "Robot36")
    dec = S.SstvDecoder(24000)
    first_rows_at = None
    rows_seen = set()
    for i in range(0, len(audio), 4800):
        for e in dec.feed_audio(audio[i:i + 4800]):
            if e.kind == "rows":
                first_rows_at = first_rows_at or i / 24000
                rows_seen.update(range(e.data["y0"], e.data["y0"] + len(e.data["rows"])))
    assert first_rows_at is not None and first_rows_at < 6.0         # image appears line by line while receiving
    assert rows_seen == set(range(240))


@pytest.mark.parametrize("name,snr", [("Robot36", 12.0), ("MartinM2", 10.0), ("PD50", 12.0)])
def test_roundtrip_with_audio_noise(name, snr):
    m = S.MODES[name]
    img = synth.test_image(m.height, m.width)
    ev = decode(synth.add_audio_noise(synth.sstv_encode(img, name), snr, seed=3))
    out = images(ev)
    assert out and out[0].data["complete"]
    assert mae(out[0].data["image"], img) < 22.0


@pytest.mark.parametrize("offset,noise", [(0.0, 0.0), (4500.0, 0.05), (-6000.0, 0.10)])
def test_fm_iq_roundtrip_with_carrier_offset_and_noise(offset, noise):
    fs = 192000
    img = synth.test_image(240, 320)
    iq = synth.fm_modulate(synth.sstv_encode(img, "Robot36"), 24000, fs, 2500.0, offset_hz=offset, noise=noise)
    dec = D.create("sstv", fs, offset)
    ev = []
    for i in range(0, len(iq), 19200):
        ev += dec.feed(iq[i:i + 19200])
    ev += dec.finish()
    out = images(ev)
    assert out and out[0].data["complete"]
    assert mae(out[0].data["image"], img) < 12.0


def test_follows_a_drifting_carrier_by_set_offset():
    """The app moves the NCO during a pass (Doppler): decoding must survive an offset that changes while receiving."""
    fs = 192000
    img = synth.test_image(240, 320)
    n_audio = synth.sstv_encode(img, "Robot36")
    t = np.arange(int(len(n_audio) * fs / 24000)) / fs
    drift = 3000.0 * np.sin(2 * np.pi * t / 90.0)                    # +-3 kHz carrier wander
    base = synth.fm_modulate(n_audio, 24000, fs, 2500.0, offset_hz=0.0)[:len(t)]
    iq = (base * np.exp(2j * np.pi * np.cumsum(drift) / fs)).astype(np.complex64)
    dec = D.create("sstv", fs, 0.0)
    ev = []
    blk = 9600
    for i in range(0, len(iq), blk):
        dec.set_offset(float(drift[min(i + blk // 2, len(drift) - 1)]))
        ev += dec.feed(iq[i:i + blk])
    ev += dec.finish()
    out = images(ev)
    assert out and mae(out[0].data["image"], img) < 12.0


def test_manual_mode_override_and_unknown_vis():
    img = synth.test_image(256, 320)
    audio = synth.sstv_encode(img, "MartinM2")
    # override with the right mode works; with a wrong one the header is still found but the image is garbage/partial
    ev = decode(audio, mode="MartinM2")
    assert images(ev) and ev[[e.kind for e in ev].index("image_start")].data["forced"] is True
    # documented limit: without a VIS header the decoder has no start time and produces nothing (it does not guess)
    assert not images(decode(synth.sstv_encode(img, "MartinM2", vis=False), mode="MartinM2"))
    # unsupported VIS code: reported, no image, decoder keeps running
    m = S.MODES["Robot36"]
    S.BY_VIS.pop(8)
    try:
        ev2 = decode(synth.sstv_encode(synth.test_image(240, 320), "Robot36"))
    finally:
        S.BY_VIS[8] = m
    assert not images(ev2) and any(e.kind == "status" and "not supported" in e.data["text"] for e in ev2)


def test_two_images_back_to_back_and_garbage_between():
    rng = np.random.default_rng(5)
    a, b = synth.test_image(240, 320), synth.test_image(256, 320)[::-1].copy()
    audio = np.concatenate((synth.sstv_encode(a, "Robot36"), (rng.standard_normal(24000 * 2) * 0.1).astype(np.float32),
                            synth.sstv_encode(b, "MartinM2")))
    out = images(decode(audio))
    assert [o.data["mode"] for o in out] == ["Robot36", "MartinM2"]
    assert mae(out[0].data["image"], a) < 6 and mae(out[1].data["image"], b) < 6


def test_signal_loss_returns_partial_image():
    img = synth.test_image(256, 320)
    audio = synth.sstv_encode(img, "MartinM1")
    cut = audio[:int(24000 * (3 + 100 * 0.446))]                     # stops after ~100 lines
    out = images(decode(cut))
    assert out and out[0].data["complete"] is False and 90 <= out[0].data["image"].shape[0] <= 110


def test_clock_error_is_tracked_and_slant_fit_reports_it():
    """A transmitter/sound-card clock 0.3 % off: per-line sync tracking keeps the image straight."""
    from scipy import signal
    img = synth.test_image(240, 320)
    audio = synth.sstv_encode(img, "Robot36")
    skew = signal.resample_poly(audio, 1000, 1003)                    # 0.3 % faster clock
    for kw in ({}, {"slant": True}):
        out = images(decode(skew.astype(np.float32), **kw))
        assert out and mae(out[0].data["image"], img) < 10.0, kw
    assert "slant" in out[0].data["meta"] and abs(out[0].data["meta"]["slant"]["line_period_ms"] / 150.0 - 1 / 1.003) < 5e-4
