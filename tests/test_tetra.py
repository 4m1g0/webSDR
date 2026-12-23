import numpy as np
import pytest

from tetra_sdr import cli, coding as cd, mac, phy, synth
from tetra_sdr.decoder import Decoder


@pytest.mark.parametrize("geom", [cd.SCH_S, cd.SCH_H, cd.SCH_F])
def test_channel_coding_roundtrip(geom):
    k5, a, k1 = geom
    rng = np.random.default_rng(1)
    t1 = rng.integers(0, 2, k1).astype(np.uint8)
    tx = cd.encode_punctured(t1, 0x12345673, a, k5)
    out, ok, _ = cd.decode_punctured(tx, 0x12345673, a, k1)
    assert ok and (out == t1).all()
    tx[[3, 50]] ^= 1  # two bit errors are corrected
    out, ok, _ = cd.decode_punctured(tx, 0x12345673, a, k1)
    assert ok and (out == t1).all()


def test_wrong_scrambler_fails_crc():
    t1 = np.zeros(124, dtype=np.uint8)
    tx = cd.encode_punctured(t1, 0x1111, 101, 216)
    assert not cd.decode_punctured(tx, 0x2222, 101, 124)[1]


def test_rm3014_corrects_three_errors():
    info = np.random.default_rng(2).integers(0, 2, 14).astype(np.uint8)
    cw = cd.rm3014_encode(info)
    cw[[1, 11, 25]] ^= 1
    out, ok = cd.rm3014_decode(cw)
    assert ok and (out == info).all()


def test_scrambler_is_symmetric():
    x = np.random.default_rng(3).integers(0, 2, 200).astype(np.uint8)
    assert (cd.scramble(cd.scramble(x, 0xDEADBEEF | 3), 0xDEADBEEF | 3) == x).all()


def test_dibit_angle_mapping():
    bits = np.array([0, 0, 0, 1, 1, 1, 1, 0], dtype=np.uint8)
    ang = phy.dibits_to_angles(bits)
    assert np.allclose(ang, np.array([1, 3, -3, -1]) * np.pi / 4)
    assert (phy.angles_to_bits(ang) == bits).all()


def _decode(iq, offset=250_000):
    events = []
    dec = Decoder(events.append)
    n = 262_144 - 262_144 % 25
    cli.run_stream([iq[i:i + n] for i in range(0, len(iq), n)], 1_800_000, offset, dec, status_every=0)
    return dec, events


def test_tmo_end_to_end():
    dec, ev = _decode(synth.make_downlink(seconds=3.0, snr_db=-8, cfo_hz=-2000))
    assert dec.synced and (dec.state.mcc, dec.state.mnc, dec.state.colour_code) == (214, 9, 17)
    assert dec.state.dl_frequency == 325_500_000
    assert any(e.kind == "sds" and "HELLO WALKIE" in e.text for e in ev)
    assert any(e.text.startswith("D-SETUP") and "call=77" in e.text for e in ev)
    assert dec.state.bursts_bad <= 0.1 * dec.state.bursts_ok


def test_dmo_end_to_end():
    dec, ev = _decode(synth.make_dmo_sync())
    assert dec.synced and dec.state.mode == "DMO"
    assert any("DM-SETUP" in e.text and "from 43981" in e.text for e in ev)


def test_find_channels_locates_narrowband_signal():
    fs, c = 2_400_000, 392_000_000
    n = np.arange(fs // 2)
    rng = np.random.default_rng(0)
    sig = np.exp(2j * np.pi * 300_000 * n / fs) * (1 + 0.3 * rng.standard_normal(len(n)))
    iq = (sig + 0.2 * (rng.standard_normal(len(n)) + 1j * rng.standard_normal(len(n)))).astype(np.complex64)
    found = cli.find_channels(iq, fs, c)
    assert found and abs(found[0][0] - (c + 300_000)) < 30_000


def test_parse_freq():
    assert cli.parse_freq("392.1") == 392_100_000
    assert cli.parse_freq("392.1M") == 392_100_000
    assert cli.parse_freq("392100000") == 392_100_000


def test_codec_block_layout():
    from tetra_sdr import codec
    bits = np.zeros(432, dtype=np.uint8)
    bits[[0, 114, 228, 342, 431]] = 1
    blk = codec._block(bits)
    assert len(blk) == 690 and blk[0] == 0x6B21 and blk[115] == 0x6B22 and blk[575] == 0x6B26
    assert blk[1] == -127 and blk[2] == 127 and blk[116] == -127 and blk[231] == -127
    assert blk[346] == -127 and blk[435] == -127 and blk[436] == 0


def test_compiler_is_installed_only_when_missing(monkeypatch):
    import pytest
    from tetra_sdr import codec
    have, calls = [None], []

    def run(cmd, **kw):
        calls.append(cmd)
        have[0] = ["zig", "cc"]
        return codec.subprocess.CompletedProcess(cmd, 0, "", "")
    monkeypatch.setattr(codec, "find_compiler", lambda: have[0])
    monkeypatch.setattr(codec.subprocess, "run", run)
    monkeypatch.setenv("WEBSDR_OFFLINE", "1")
    with pytest.raises(RuntimeError, match="WEBSDR_OFFLINE"):
        codec.ensure_compiler(lambda m: None)
    assert not calls
    monkeypatch.delenv("WEBSDR_OFFLINE")
    assert codec.ensure_compiler(lambda m: None) == codec.ensure_compiler(lambda m: None) == ["zig", "cc"]
    assert len(calls) == 1 and calls[0][1:4] == ["-m", "pip", "install"] and codec.ZIG_SPEC in calls[0]


def test_radio_worker_prepares_the_codec_by_itself(monkeypatch, tmp_path):
    from tetra_sdr import codec
    from tetra_sdr.web.server import RadioWorker
    events = []

    class Hub:
        def on_event(self, e):
            events.append(e.text)
    monkeypatch.setattr(codec, "binaries", lambda: None)
    monkeypatch.setattr(codec, "setup", lambda log: log("Building"))
    w = RadioWorker(Hub(), freq_hz=390e6)
    w._prepare_codec().join(5)
    assert events == ["voice: Building"] and w.codec_error is None
    assert RadioWorker(Hub(), freq_hz=390e6, speech=object())._prepare_codec() is None


def test_voice_talkspurt_grouping():
    from tetra_sdr import voice

    class Fake:
        def decode(self, frames):
            return np.zeros(480 * len(frames), dtype=np.int16), 0.0

    msgs = []
    sink = voice.VoiceSink.__new__(voice.VoiceSink)
    sink.speech, sink.player, sink.save_dir, sink.say = Fake(), None, None, msgs.append
    sink._open, sink._n = {}, 0
    import queue, threading
    sink._jobs = queue.Queue()
    threading.Thread(target=sink._worker, daemon=True).start()
    for i in range(10):
        sink.frame((1, 5), np.zeros(432, dtype=np.uint8), i * 0.0567)
    sink.tick(0.5 + 2.0)          # gap -> talk-spurt closes
    sink._jobs.join()
    assert len(msgs) == 1 and "voice TN1 usage 5" in msgs[0]


def test_traffic_bursts_reach_voice_sink():
    rng = np.random.default_rng(5)
    frames = [rng.integers(0, 2, 432).astype(np.uint8) for _ in range(40)]
    iq = synth.make_voice_call(frames, snr_db=-4)
    got = []

    class Sink:
        def tick(self, t):
            pass

        def frame(self, key, type4, t):
            got.append((key, type4))

    events = []
    dec = Decoder(events.append)
    dec.voice = Sink()
    n = 262_144 - 262_144 % 25
    cli.run_stream([iq[i:i + n] for i in range(0, len(iq), n)], 1_800_000, 250_000, dec, status_every=0)
    assert len(got) >= 20 and got[0][0] == (1, 5)
    # raw traffic bits carry no CRC (the speech FEC handles residual errors): compare with the closest sent frame
    bers = [min(np.mean(t != f) for f in frames) for _, t in got]
    assert np.mean(bers) < 0.02 and np.mean(np.array(bers) < 0.05) > 0.9


def test_carriers_discovered_from_channel_allocation():
    dec, ev = _decode(synth.make_downlink(seconds=3.0, snr_db=-8))
    cars = dec.state.carriers
    assert set(cars) == {325_500_000, 326_000_000}           # main (SYSINFO) + allocated traffic carrier
    assert cars[325_500_000]["role"] == "main" and cars[326_000_000]["role"] == "traffic"
    assert cars[326_000_000]["slots"] == {2}                  # timeslot_assigned mask 4 -> TS2
    report = cli.carrier_report(cars)
    assert "+500 kHz" in report and "fits in one RTL-SDR" in report
    assert "too wide" in cli.carrier_report({420_000_000: {"role": "main", "count": 1, "slots": set()},
                                            423_000_000: {"role": "traffic", "count": 1, "slots": set()}})
