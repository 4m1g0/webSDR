"""LRPT decoder robustness: dropouts, lead-in noise, chunking, file loaders, soft-symbol input (synthetic signals)."""
import os
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.dirname(__file__))
import lrpt_synth as S  # noqa: E402
from websdr.apps.sat.lrpt import LrptDecoder, decode_file  # noqa: E402
from websdr.apps.sat.lrpt import conv, framing  # noqa: E402

FS = 250_000
_cache = {}


def scene(stripes):
    if stripes not in _cache:
        _cache[stripes] = {64: S.test_image(stripes, 1, 0), 65: S.test_image(stripes, 2, 1), 66: S.test_image(stripes, 3, 2)}
    return _cache[stripes]


def row_match(dec, stripes):
    ref = {a: S.reference_image(img) for a, img in scene(stripes).items()}
    im = dec.images()
    return np.mean([np.mean(np.all(im[a][:stripes * 8] == ref[a][:im[a].shape[0]], axis=1)) for a in im])


def test_chunk_size_does_not_matter():
    stripes = 3
    iq, _ = S.make_iq(scene(stripes), FS, oqpsk=True, diff="nrzm", es_n0_db=7, cfo_hz=1800, ppm=10)
    results = []
    for chunk in (997, 20_000, 300_000):
        d = LrptDecoder(FS)
        for i in range(0, len(iq), chunk):
            d.feed(iq[i:i + chunk])
        d.flush()
        st = d.status()
        assert st["locked"] and st["frames_bad"] == 0
        results.append(d.images())
    for a in (64, 65, 66):
        assert np.array_equal(results[0][a], results[1][a]) and np.array_equal(results[0][a], results[2][a])


def test_recovers_after_a_dropout_with_carrier_loss():
    stripes = 9
    iq, _ = S.make_iq(scene(stripes), FS, oqpsk=False, es_n0_db=8, cfo_hz=2000, cfo_drift=20)
    n = len(iq)
    a, b = int(n * 0.35), int(n * 0.55)
    rng = np.random.default_rng(1)
    iq = iq.copy()
    iq[a:b] = ((rng.normal(size=b - a) + 1j * rng.normal(size=b - a)) * np.std(iq)).astype(np.complex64)
    d = LrptDecoder(FS)
    for i in range(0, n, 1 << 16):
        d.feed(iq[i:i + (1 << 16)])
    d.flush()
    st = d.status()
    assert st["locked"] and st["locks"] >= 2, st  # lost and found again
    assert st["lines"] == stripes
    m = row_match(d, stripes)
    assert 0.55 < m < 0.95  # the outage costs its rows, the rest is bit exact and correctly placed


def test_lead_in_noise_before_the_pass():
    stripes = 4
    iq, _ = S.make_iq(scene(stripes), FS, oqpsk=True, es_n0_db=8, cfo_hz=-2800, lead_noise_s=1.2)
    d = LrptDecoder(FS)
    for i in range(0, len(iq), 1 << 16):
        d.feed(iq[i:i + (1 << 16)])
    d.flush()
    assert d.status()["locked"] and row_match(d, stripes) > 0.95


def test_doppler_sweep_across_the_pass():
    """+3 kHz to -3 kHz in 30 s would be 200 Hz/s; real passes are slower (<= ~60 Hz/s): 80 Hz/s here."""
    stripes = 5
    iq, _ = S.make_iq(scene(stripes), FS, oqpsk=True, diff="nrzm", es_n0_db=6, cfo_hz=2500, cfo_drift=-80, ppm=5)
    d = run_all(iq)
    assert d.status()["frames_bad"] == 0 and row_match(d, stripes) > 0.99


def run_all(iq, **kw):
    d = LrptDecoder(FS, **kw)
    for i in range(0, len(iq), 1 << 16):
        d.feed(iq[i:i + (1 << 16)])
    d.flush()
    return d


def test_decode_file_npy_wav_and_array(tmp_path):
    from scipy.io import wavfile
    stripes = 3
    iq, _ = S.make_iq(scene(stripes), FS, oqpsk=False, es_n0_db=12, cfo_hz=500)
    np.save(tmp_path / "pass.npy", iq)
    pk = np.stack([iq.real, iq.imag], axis=1)
    wavfile.write(tmp_path / "pass.wav", FS, (pk / np.abs(pk).max() * 30000).astype(np.int16))
    iq.tofile(tmp_path / "pass.cf32")
    for src, fs in ((str(tmp_path / "pass.npy"), FS), (str(tmp_path / "pass.wav"), None), (iq, FS),
                    (str(tmp_path / "pass.cf32"), FS)):
        d = decode_file(src, fs)
        assert d.status()["locked"] and row_match(d, stripes) > 0.99, src
    with pytest.raises(ValueError):
        decode_file(str(tmp_path / "pass.cf32"))  # sample rate needed for a raw file


def test_soft_symbol_input_all_polarities():
    """feed_symbols(): meteor_decoder style soft files (interleaved I/Q, any polarity / swap / differential)."""
    stripes = 3
    pk = S.image_packets(scene(stripes))
    cadus = S.packets_to_cadus(pk)
    i, q = S.cadus_to_symbols(cadus)
    rng = np.random.default_rng(0)
    for sa, sb, swap in ((1, 1, False), (-1, 1, False), (1, -1, True), (-1, -1, True)):
        x, y = (q, i) if swap else (i, q)
        re = (sa * x * 60 + rng.normal(0, 25, len(x))).astype(np.float32)  # about 6 dB per rail
        im = (sb * y * 60 + rng.normal(0, 25, len(y))).astype(np.float32)
        d = LrptDecoder(288000, modulation="qpsk", diff=False)
        for k in range(0, len(re), 40_000):
            d.feed_symbols(re[k:k + 40_000], im[k:k + 40_000])
        d.flush()
        st = d.status()
        assert st["locked"] and st["frames_bad"] == 0 and st["packets"] > 100, (sa, sb, swap, st)
        assert row_match(d, stripes) > 0.99


def test_decoder_is_thread_safe_for_status_polling():
    import threading
    stripes = 3
    iq, _ = S.make_iq(scene(stripes), FS, oqpsk=False, es_n0_db=10, cfo_hz=900)
    d = LrptDecoder(FS)
    stop = threading.Event()
    errors = []

    def poll():
        while not stop.is_set():
            try:
                d.status()
                d.images()
                d.composite()
            except Exception as e:  # pragma: no cover
                errors.append(e)
                return

    t = threading.Thread(target=poll)
    t.start()
    for i in range(0, len(iq), 1 << 15):
        d.feed(iq[i:i + (1 << 15)])
    d.flush()
    stop.set()
    t.join()
    assert not errors and d.status()["locked"]


def test_constructor_validation():
    with pytest.raises(ValueError):
        LrptDecoder(FS, modulation="bpsk")
    with pytest.raises(ValueError):
        LrptDecoder(FS, diff="gray")


@pytest.mark.parametrize("tx_beta", [0.35, 0.6])
def test_rolloff_mismatch_is_tolerated(tx_beta):
    """The receiver assumes a roll-off of 0.5; a transmitter with another value costs a little SNR, not the decode."""
    stripes = 3
    iq, _ = S.make_iq(scene(stripes), FS, oqpsk=True, diff="nrzm", es_n0_db=7, cfo_hz=1000, beta=tx_beta)
    d = run_all(iq)
    assert d.status()["locked"] and row_match(d, stripes) > 0.99
    d = run_all(iq, rolloff=tx_beta)  # and configuring the right value works too
    assert d.status()["frames_bad"] == 0
