"""Optional checks against REAL / third-party data.  Skipped unless the files are present (never downloaded by the
tests).  Set:

  LRPT_REAL_SOFT=/path/extrait.s        soft symbols of a real Meteor-M2 pass (jmfriedt/meteor-m2, int8 I/Q pairs)
  LRPT_REAL_CADU=/path/meteor_m2-x_lrpt.cadu   CADU frames produced by SatDump from a Meteor M2-x style signal
                                         (ktauchathuranga/lrpt-encoder, satdumped/)
  LRPT_REAL_CADU_REF=/dir               directory with SatDump's decoded satdump1.png..satdump3.png (MSU-MR-1..3.png)

See docs/lrpt.md ("Validation") for what these prove.
"""
import os

import numpy as np
import pytest

from websdr.apps.sat.lrpt import LrptDecoder, rs
from websdr.apps.sat.lrpt.framing import PacketAssembler, parse_vcdu
from websdr.apps.sat.lrpt.image import ImageAssembler

SOFT = os.environ.get("LRPT_REAL_SOFT")
CADU = os.environ.get("LRPT_REAL_CADU")
REF = os.environ.get("LRPT_REAL_CADU_REF")


@pytest.mark.skipif(not SOFT or not os.path.exists(SOFT or ""), reason="LRPT_REAL_SOFT not set")
def test_real_meteor_m2_soft_symbols():
    s = np.fromfile(SOFT, dtype=np.int8).astype(np.float32)
    d = LrptDecoder(288000, modulation="qpsk")
    for i in range(0, len(s), 1 << 18):
        d.feed_symbols(s[i:i + (1 << 18):2], s[i + 1:i + (1 << 18):2])
    d.flush()
    st = d.status()
    print(st)
    assert st["frames_ok"] > 500 and st["packets"] > 1800 and st["bad_packets"] == 0
    assert st["diff"] in (None, "none")
    im = d.images()
    assert sorted(im) == [64, 65, 68] and im[64].shape[0] >= 400
    # the first part of the recording is a clean pass: the top of the image is a real picture, not noise
    top = im[64][:200]
    assert top.std() > 25 and np.abs(np.diff(top.astype(int), axis=0)).mean() < 30


@pytest.mark.skipif(not CADU or not os.path.exists(CADU or ""), reason="LRPT_REAL_CADU not set")
def test_satdump_cadu_frames_decode_to_satdump_images():
    frames = np.fromfile(CADU, dtype=np.uint8)
    frames = frames[:len(frames) // 1024 * 1024].reshape(-1, 1024)
    pa, ia = PacketAssembler(), ImageAssembler()
    bad = 0
    for f in frames:
        fixed, res = rs.decode_frame(f[4:])  # SatDump CADUs are already de-randomised
        if any(r < 0 for r in res):
            bad += 1
            continue
        for p in pa.feed(parse_vcdu(bytes(fixed[:892]))):
            ia.add(p.apid, p.seq, p.data)
    assert bad == 0 and ia.stride == 43
    im = ia.images()
    assert sorted(im) == [64, 65, 66] and all(v.shape == (1568, 1568) for v in im.values())
    if REF:
        from PIL import Image
        for n, apid in ((1, 64), (2, 65), (3, 66)):
            path = os.path.join(REF, f"satdump{n}.png")
            ref = np.array(Image.open(path)).astype(int)
            assert np.abs(im[apid].astype(int) - ref).mean() < 0.05  # identical up to +-1 rounding
