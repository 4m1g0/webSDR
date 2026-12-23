"""Automatic detection of radios plugged in / out (fake sysfs tree, no hardware)."""
import asyncio

from websdr import hotplug


def dev(root, name, vid, pid, num="3"):
    d = root / name
    d.mkdir()
    (d / "idVendor").write_text(vid + "\n")
    (d / "idProduct").write_text(pid + "\n")
    (d / "devnum").write_text(num + "\n")
    return d


def test_signature_only_counts_known_radios(tmp_path):
    dev(tmp_path, "1-1", "0bda", "2838")
    dev(tmp_path, "1-2", "046d", "c52b")              # a mouse
    dev(tmp_path, "2-1", "1d50", "6089")
    dev(tmp_path, "2-2", "0456", "B673")              # case-insensitive
    (tmp_path / "usb1").mkdir()                       # root hub entry without ids
    assert {s[0] for s in hotplug.usb_signature(tmp_path)} == {"1-1", "2-1", "2-2"}
    assert hotplug.usb_signature(tmp_path / "missing") is None


def test_watch_rescans_on_plug_and_unplug(tmp_path):
    calls = []

    class M:
        def rescan(self):
            calls.append(1)

    async def run():
        t = asyncio.ensure_future(hotplug.watch(M(), interval=0.05, settle=0.05, root=tmp_path))
        await asyncio.sleep(0.2)
        assert calls == []                              # nothing changed
        d = dev(tmp_path, "1-1", "1d50", "6089")        # plug a HackRF
        await asyncio.sleep(0.4)
        assert len(calls) == 1
        for f in d.iterdir():
            f.unlink()
        d.rmdir()                                       # unplug it
        await asyncio.sleep(0.4)
        assert len(calls) == 2
        t.cancel()

    asyncio.run(run())


def test_watch_survives_a_failing_rescan(tmp_path):
    n = []

    class M:
        def rescan(self):
            n.append(1)
            raise RuntimeError("rtl_test missing")

    async def run():
        t = asyncio.ensure_future(hotplug.watch(M(), interval=0.05, settle=0.02, root=tmp_path))
        await asyncio.sleep(0.15)
        dev(tmp_path, "1-1", "0bda", "2838")
        await asyncio.sleep(0.3)
        dev(tmp_path, "1-2", "0bda", "2832", "4")
        await asyncio.sleep(0.3)
        assert len(n) == 2 and not t.done()
        t.cancel()

    asyncio.run(run())
