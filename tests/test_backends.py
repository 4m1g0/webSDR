"""HackRF / Pluto backends against stand-in command line tools (tests/fakebin): argument mapping, decimation, retune, discovery.
No radio is involved; the real tools and hardware are not exercised here."""
import os
from pathlib import Path

import numpy as np
import pytest

from websdr import backends
from websdr.device import DeviceError, DeviceManager

FAKE = str(Path(__file__).parent / "fakebin")


@pytest.fixture
def fake(monkeypatch, tmp_path):
    log = tmp_path / "log.txt"
    log.write_text("")
    monkeypatch.setenv("PATH", FAKE + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("FAKE_LOG", str(log))
    return log


def peak_bin(x):
    sp = np.abs(np.fft.fft(x * np.hanning(len(x))))
    return np.argmax(sp) / len(x)


def test_discovery(fake):
    h = backends.list_hackrf_devices()
    assert [(d["index"], d["name"]) for d in h] == [(0, "HackRF One"), (1, "HackRF Pro")] and h[0]["serial"].endswith("925f")
    p = backends.list_pluto_devices(["ip:10.0.0.9"])
    assert [d["uri"] for d in p] == ["usb:1.5.5", "ip:pluto.local", "ip:10.0.0.9"] and p[0]["serial"] == "104473"


def test_gain_mapping():
    assert backends._hackrf_gains(None) == (24, 16) and backends._hackrf_gains(0) == (0, 0)
    lna, vga = backends._hackrf_gains(49.6)
    assert lna % 8 == 0 and vga % 2 == 0 and lna <= 40 and vga <= 62 and lna + vga > 40


def test_hackrf_stream_decimation_and_retune(fake):
    d = backends.HackRfDevice("abc", 0, "HackRF One")
    d.open(433.92e6, 1_024_000, 30, 0)                      # below the radio minimum: runs at 2.048 MS/s and decimates by 2
    try:
        x = d.read(8192)
        assert x.dtype == np.complex64 and len(x) == 8192 and abs(peak_bin(x) - 0.1) < 0.005     # tone 0.05*2.048M seen at 0.1*1.024M
        d.retune(434.0e6)
        assert len(d.read(4096)) == 4096
        d.set_gain(None)
        d.set_ppm(5)
    finally:
        d.close()
    lines = [x for x in fake.read_text().splitlines() if x]
    assert len(lines) == 4
    first = lines[0].split()
    assert first[first.index("-s") + 1] == "2048000" and first[first.index("-f") + 1] == "433920000" and "-d" in first
    assert lines[1].split()[lines[1].split().index("-f") + 1] == "434000000"
    assert lines[3].split()[lines[3].split().index("-f") + 1] == str(round(434.0e6 * (1 + 5e-6)))


def test_hackrf_missing_radio_is_a_clear_error(fake, monkeypatch):
    monkeypatch.setenv("FAKE_FAIL", "1")
    with pytest.raises(DeviceError, match="NOT_FOUND"):
        backends.HackRfDevice().open(100e6, 2_400_000)


def test_pluto_stream_and_live_retune(fake, monkeypatch):
    monkeypatch.setenv("FAKE_FS", "3072000")
    d = backends.PlutoDevice("ip:pluto.local")
    d.open(1090e6, 1_024_000, None, 0)                      # 3.072 MS/s, decimated by 3
    try:
        x = d.read(4096)
        assert len(x) == 4096 and abs(peak_bin(x) - 0.15) < 0.01 and abs(x).max() < 1.0
        n = len(fake.read_text().splitlines())
        d.retune(1091e6)
        d.set_gain(40)
        assert len(fake.read_text().splitlines()) == n + 3  # frequency, gain mode, gain: no restart of the stream
    finally:
        d.close()
    text = fake.read_text()
    assert "sampling_frequency 3072000" in text and "altvoltage0 frequency 1090000000" in text and "slow_attack" in text
    assert "hardwaregain 40" in text and text.count("iio_readdev") == 1


def test_manager_builds_slots_for_every_radio(fake, monkeypatch):
    monkeypatch.setattr("websdr.device.list_rtl_devices", lambda *a, **k: [{"index": 0, "name": "Generic RTL2832U", "serial": "1"}])
    m = DeviceManager.rtl(None, scan=True)
    assert [s.id for s in m.slots] == ["rtl0", "hackrf0", "hackrf1", "pluto0", "pluto1"]
    assert [s.kind for s in m.slots] == ["rtl", "hackrf", "hackrf", "pluto", "pluto"]
    assert type(m.new_device(m.slot("hackrf1"))).__name__ == "HackRfDevice"
    assert m.info()["available"] and all("receptores" not in str(s) for s in m.info()["devices"])
    monkeypatch.setattr("websdr.device.list_rtl_devices", lambda *a, **k: [])
    m.rescan()
    assert [s.present for s in m.slots] == [False, True, True, True, True]


def test_tetra_device_source(fake):
    from tetra_sdr.sources import DeviceSource
    d = backends.HackRfDevice()
    src = DeviceSource(d, 392.5e6, 1_800_000, None, 0, 250_000)
    try:
        blk = next(src.blocks())
        assert len(blk) == 262_144 and src.center == 392.25e6
    finally:
        src.close()
