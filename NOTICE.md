# Third-party notices

web-sdr as a whole is distributed under the GNU General Public License v3.0 or later (see `LICENSE`).
The projects below inspired or were ported/adapted into parts of this repository; their licenses and credits are kept here.
Everything under GPL-2.0-or-later or MIT is compatible with distribution under GPL-3.0-or-later.

| Part | Based on | License | Notes |
|---|---|---|---|
| `tetra_sdr/` TETRA decoder | [SDR-Tetra-Plugin](https://github.com/vgpastor/SDR-Tetra-Plugin) (C#) by Víctor García | MIT (`LICENSES/MIT-SDR-Tetra-Plugin.txt`) | feature set and protocol tables |
| `tetra_sdr/codec.py` | ETSI EN 300 395-2 reference codec (downloaded from etsi.org at setup time, not redistributed) | ETSI terms | patches are applied locally |
| `websdr/apps/lora/phy.py`, `synth.py` | [gr-lora_sdr](https://github.com/tapparelj/gr-lora_sdr) by Joachim Tapparel et al. | GPL-3.0 | whitening table, Hamming/interleaver/CRC details |
| `websdr/apps/ism/` protocol decoders | [rtl_433](https://github.com/merbanan/rtl_433) by Benjamin Larsson, Christian W. Zuckschwerdt and contributors | GPL-2.0-or-later | decoders are ports; each ported file names its origin in its header |
| `websdr/apps/sat/lrpt/` Meteor-M LRPT decoder | [meteor_decoder / medet](https://github.com/artlav/meteor_decoder) by Artyom Litvinovich | GPL-3.0 | numpy reimplementation; follows its frame/packet/MCU layout, convolutional-code and Reed-Solomon conventions, quantisation rule, packet-to-row placement and the 0x4F/0x6D polynomials. Tables are cross-checked against its sources (randomiser, RS generator, Huffman = ITU-T T.81 K.3) |
| `websdr/apps/sat/lrpt/` pipeline parameters | [SatDump](https://github.com/SatDump/SatDump) `resources/pipelines/Meteor-M.json` | GPL-3.0 | read as documentation only (OQPSK 72k for M2-x, NRZ-M, RRC 0.5, conventional RS basis); no code copied |
| `websdr/apps/sat/orbit.py` SGP4 | Hoots & Roehrich, *Spacetrack Report No. 3* (1980) and Vallado, Crawford, Hujsak & Kelso, *Revisiting Spacetrack Report #3* (AIAA 2006-6753) | published algorithm (public domain) | own reimplementation from the published equations (near-earth branch); verified against the reference vectors of the SGP4 verification set; no third-party code |
| `websdr/apps/dmr/` | ETSI TS 102 361; constants typed from or checked against [MMDVMHost](https://github.com/g4klx/MMDVMHost) by Jonathan Naylor (GPL-2.0) and [dsd-fme](https://github.com/lwvmobile/dsd-fme) | published standard | own implementation, no code copied; `coding.py` names the source of each table |
| `websdr/apps/dmr/mbelib/` AMBE+2 vocoder | [mbelib](https://github.com/szechyjs/mbelib) 1.3.0 (commit 9a04ed5) | ISC (`LICENSES/ISC-mbelib.txt`) | unmodified subset of its sources, compiled at first use; AMBE+2 may be patented where you live |
| `websdr/apps/dmr/parser.py` manufacturer names, `tests/test_dmr.py` captured bursts | [ok-dmrlib](https://github.com/OK-DMR/ok-dmrlib) | AGPL-3.0 | data only: a list of ids and test vectors |
| `websdr/apps/ais/` | ITU-R M.1371; [pyais](https://github.com/M0r13n/pyais) for four test sentences | published standard | own implementation; the sentences are only used in the tests |
| `websdr/apps/sonde/` | [rs1729/RS](https://github.com/rs1729/RS) (`rs41mod.c`, `dfm09mod.c`, `m10mod.c`) and [radiosonde_auto_rx](https://github.com/projecthorus/radiosonde_auto_rx) (`m20mod.c`, `imet4iq.c`) | GPL-3.0 | frame layouts, constants and sensor formulas; `m10_check` is a direct transcription |
| `websdr/apps/antennas/` | NBS TN 688, Cebik's Moxon formulas, Coppens' QFH calculator, DK7ZB, DL6WU | published data and formulas | own method-of-moments solver; the header of each file names its sources |

If you notice a missing attribution, please open an issue.
