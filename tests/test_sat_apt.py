"""NOAA APT decoder: synthetic round trips (audio and FM IQ), noise, mid-stream start, telemetry, false colour."""
import numpy as np

from websdr.apps.sat import apt, decoders as D, synth


def decode(audio, chunk=5200):
    dec = apt.AptDecoder(20800)
    ev = []
    for i in range(0, len(audio), chunk):
        ev += dec.feed_audio(audio[i:i + chunk])
    ev += dec.finish()
    return ev


def corr(a, b):
    n = min(len(a), len(b))
    return float(np.corrcoef(a[:n].astype(float).ravel(), b[:n].astype(float).ravel())[0, 1])


def best_corr(dec_img, ref):
    """The decoder may start 0-2 lines after the encoder: compare at the best small line shift."""
    return max(corr(dec_img[k:], ref) for k in range(0, 4))


def test_layout_constants():
    assert apt.LINE_PX == 2080 == 2 * (39 + 47 + 909 + 45) and apt.PX_RATE == 4160
    assert apt.OFF_B == 1040 and apt.OFF_B_IMG - apt.OFF_B == 86 and len(synth.SYNC_A) == len(synth.SYNC_B) == 39


def test_clean_roundtrip_both_channels_and_telemetry():
    a, b = synth.apt_test_images(300)
    ev = decode(synth.apt_encode(a, b))
    img = [e for e in ev if e.kind == "image"]
    assert len(img) == 1
    ex = img[0].data["extra"]
    assert ex["A"].shape[1] == 909 and 296 <= len(ex["A"]) <= 302
    assert best_corr(ex["A"], a) > 0.99 and best_corr(ex["B"], b) > 0.99
    assert img[0].data["image"].shape[1] == 2 * 909 and ex["colour"].shape == ex["A"].shape + (3,)
    tel = img[0].data["meta"]["telemetry"]
    assert tel and tel["valid"] and tel["channel"] == 2 and img[0].data["meta"]["calibration"] == "telemetry"
    assert tel["wedges"][8] < tel["wedges"][0] < tel["wedges"][7]
    # live preview rows exist for every line
    assert sum(e.kind == "rows" for e in ev) >= 296


def test_start_in_the_middle_and_noise():
    a, b = synth.apt_test_images(260)
    audio = synth.add_audio_noise(synth.apt_encode(a, b)[7777:], 8.0, seed=2)
    ev = decode(audio)
    img = [e for e in ev if e.kind == "image"]
    assert img and best_corr(img[0].data["extra"]["A"], a[1:]) > 0.8


def test_fm_iq_roundtrip_with_offset():
    fs = 240000
    a, b = synth.apt_test_images(130)
    audio = synth.apt_encode(a, b)
    iq = synth.fm_modulate(audio, 20800, fs, 15000.0, offset_hz=-7000.0, noise=0.04, amplitude=0.5)
    dec = D.create("apt", fs, -7000.0)
    ev = []
    for i in range(0, len(iq), 24000):
        ev += dec.feed(iq[i:i + 24000])
    ev += dec.finish()
    img = [e for e in ev if e.kind == "image"]
    assert img and best_corr(img[0].data["extra"]["A"], a) > 0.95


def test_no_signal_gives_no_image():
    rng = np.random.default_rng(1)
    assert not [e for e in decode((rng.standard_normal(20800 * 20) * 0.1).astype(np.float32)) if e.kind == "image"]


def test_signal_loss_closes_the_image():
    a, b = synth.apt_test_images(150)
    audio = synth.apt_encode(a, b)
    rng = np.random.default_rng(3)
    tail = (rng.standard_normal(20800 * 30) * 0.05).astype(np.float32)
    ev = decode(np.concatenate((audio, tail)))
    img = [e for e in ev if e.kind == "image"]
    assert len(img) == 1 and img[0].data["complete"] is False and 100 <= len(img[0].data["extra"]["A"]) <= 152


def test_false_colour_palette():
    vis = np.array([[20, 200, 120]], np.uint8)
    ir = np.array([[20, 250, 60]], np.uint8)
    c = apt.false_colour(vis, ir)
    assert c.shape == (1, 3, 3)
    assert c[0, 0, 2] > c[0, 0, 0]                    # dark visible + warm: sea is blue
    assert c[0, 1].min() > 150                        # bright + cold: cloud is white
    assert c[0, 2, 1] > c[0, 2, 2]                    # land is greenish


def test_stretch():
    x = np.linspace(40, 90, 100).reshape(10, 10)
    y = apt.stretch(x)
    assert y.min() == 0 and y.max() == 255
