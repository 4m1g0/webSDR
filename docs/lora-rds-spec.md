# Spec: RDS in the FM app + new LoRa app

Read first: `docs/websdr-spec.md` (platform, device API, FM protocol). Same rules: Python >=3.10, numpy/scipy/aiohttp only,
code/comments/log strings in English, UI text in English, dark theme consistent with the FM UI. Venv: `~/Proyectos/web-sdr/.venv/bin/python`.
Run tests with `.venv/bin/python -m pytest -q tests/<file>`. Do not run git commands that modify the repo. Do not kill processes you did not start.
Already done by the lead: `SyntheticDevice.extra_signals` / `extra_mpx` hooks (device.py), `SdrApp.demo_install(device)` (base.py),
`websdr/cli.py` registers `LoraApp` from `websdr.apps.lora.app` (id `lora`) and calls `app.demo_install(dev)` for every app in demo mode.

## Ownership
| Owner | Files |
|---|---|
| rds | `websdr/apps/fm/rds.py`, `websdr/apps/fm/rds_synth.py`, edits in `websdr/apps/fm/dsp.py` (expose MPX), `websdr/apps/fm/app.py` (RDS plumbing + `demo_install`), `websdr/apps/fm/static/*` (RDS panel, station name in favourites), `tests/test_rds.py` |
| lora-core | `websdr/apps/lora/__init__.py`, `dsp.py`, `synth.py`, `phy.py` (decode), `tests/test_lora_dsp.py` |
| lora-app | `websdr/apps/lora/app.py`, `websdr/apps/lora/static/*`, `tests/test_lora_app.py`, README section |

lora-core and lora-app agree on the API below; lora-app may stub against it until core lands (core must finish first on `dsp.py` API names, keep them).

---------------------------------------------------------------------------------------------------------

## 1. RDS (FM app)

Decode RDS (EN 62106) automatically from the WFM MPX of the VFO station. 57 kHz subcarrier (3 x 19 kHz pilot phase, or free-running
PLL if pilot weak), BPSK, differential, biphase (Manchester) symbols at 1187.5 baud, 26-bit blocks (16 data + 10 check),
offset words A,B,C,C',D (0x0FC,0x198,0x168,0x350,0x1B4), CRC poly 0x5B9 (x^10+x^8+x^7+x^5+x^4+x^3+1), block/group sync with
tolerance (resync after N bad blocks), single-bit error correction optional.
Fields: PI (hex, plus country/area/ref), PS (8 chars, group 0A/0B, assemble with segment addresses, only publish when all 8 chars seen or
stable), PTY (name table EU and US both; use EU by default), TP, TA, MS, RadioText (2A/2B, 64/32 chars, A/B flag clears text, strip trailing CR),
AF list (0A method A, optional), clock time CT (4A) -> ISO string, group counters / quality (good groups per second, block error rate).
Resolve per **client VFO**: the decoder is part of that client's `Demodulator` pipeline (stateful, resets on retune/mode change).
Only runs in WFM mode (not NFM/AM). Must be cheap: decimate MPX to ~19 kHz-ish before the matched filter; target <5 % of a core per client.

`rds.py` API:
```python
class RdsDecoder:
    def __init__(self, mpx_rate: float)            # MPX sample rate (the discriminator output rate in dsp.py)
    def process(self, mpx: np.ndarray) -> None     # float32 MPX samples
    def reset(self) -> None
    def info(self) -> dict                         # {"pi":"C201"|None,"ps":"RADIO 1 "|None,"pty":10,"pty_name":"Pop Music","tp":bool,"ta":bool,
                                                   #  "ms":"music|speech"|None,"rt":str|None,"clock":"2026-12-20T14:30+01:00"|None,
                                                   #  "af":[float MHz,...],"locked":bool,"groups":int,"ber":float 0..1, "version":int}
                                                   # `version` increments whenever any field changes (cheap change detection)
```
`dsp.py`: `Demodulator._wfm` must make the MPX available (e.g. attribute `last_mpx` + `mpx_rate`, or an optional callback) without extra copies when RDS is off.
`app.py`: each client has a `RdsDecoder` while in WFM; when `info()["version"]` changes (check every ~0.5 s) send
`{"type":"rds", **info, "freq_hz": vfo freq}` JSON to that client; also send `{"type":"rds","reset":true}` on retune/mode change.
Add this message to the FM ws protocol (document it in a short comment at top of app.py). `state.signal` gains `"rds": bool` (locked).
`demo_install(device)`: give 4 of the 8 demo stations RDS through `device.extra_mpx[freq] = fn(idx, fs)` using `rds_synth.py`
(PS names e.g. "RADIO 1", "KISS FM ", "ONDA 100", "COPE 104"; RT such as "Now playing: Demo Song - Demo Artist"; different PI; PTY; rotating RT every ~20 s;
CT). `rds_synth.py` provides `rds_baseband(idx, fs, *, pi, ps, rt, pty, tp, ta, ...) -> float array` (pure function of sample index, 57 kHz DSB-SC BPSK
at ~2 kHz deviation = amplitude 0.0267 of 75 kHz full dev... choose the usual 2 kHz = 0.027, phase-locked to a 19 kHz pilot at 0.0 phase ONLY IF the
station has the pilot; the demo stations have no pilot so synth RDS carrier is free running 57000 Hz; decoder must work with free-running carrier, i.e.
use a Costas-type loop around 57 kHz, not the pilot).
Tests (`tests/test_rds.py`): encode->decode roundtrip of PS/RT/PI/PTY/CT with noise (SNR where decoding must still work: report which), robustness to +-300 Hz
carrier offset, bit-slip/resync, block error correction behaviour, and a full-chain test: `SyntheticDevice` with RDS station -> `Demodulator` WFM -> info() has the PS.
UI (`static/`): in the FM header area a compact "station card": big PS name (or "—"), PI, PTY, radio text (scrolling marquee if long), TP/TA badges,
clock; when PS arrives and the current frequency is bookmarked without a custom name, show it; "+ Add" favourite pre-fills the name with PS;
the spectrum VFO label shows PS. Favourites keep a `ps` field updated when seen. An RDS lock indicator (green dot) next to the S-meter.

---------------------------------------------------------------------------------------------------------

## 2. LoRa app (`id: lora`, title "LoRa", icon "〰️", description "LoRa symbols, SF and packets for development")

Goal: a developer tool for LoRa/LoRaWAN work with an RTL-SDR: see the band, detect chirps/packets, **estimate SF and BW automatically**,
view the demodulated **symbols**, list packets with metrics, try to decode the PHY, and export IQ. RTL-SDR limits: <= 2.4 MS/s, 8-bit,
so one 125 kHz channel (or 250/500 kHz) at a time with oversampling; say so in the UI help.

### Device / capture
Activation takes the device (`manager.acquire`), `sample_rate` default 1_024_000 (allowed 1024000/1920000/2400000), centre default 868.100 MHz, gain auto.
Lazy activation on first ws connection, deactivate after 60 s without clients (same pattern as FM app). Reader thread -> DSP thread -> asyncio ws broadcast.
All clients share one analysis (single shared channel selection, like hardware): selections are broadcast in `state`.
Channel selection = (channel centre freq, BW in {125000,250000,500000}) inside the captured span; software mix + low-pass + decimate to `fs_ch = 2*BW` (or 4*BW option for better CFO handling; keep configurable, default 2*BW... core decides, document it).

### lora dsp API (`websdr/apps/lora/dsp.py`, owner lora-core)
```python
SF_RANGE = range(5, 13)
def upchirp(sf, bw, fs, *, cfo=0.0, phase=0.0) -> np.ndarray      # one base up-chirp, N=2**sf symbols*fs/bw samples, complex64
def downchirp(sf, bw, fs) -> np.ndarray
class ChannelFilter:                                               # stateful mix+lowpass+decimate: wideband IQ -> channel IQ at fs_ch
    def __init__(self, fs_in, offset_hz, bw, oversample=2) ; def process(self, iq) -> np.ndarray ; fs_out attribute
class Detector:                                                    # streaming chirp/packet detector on channel IQ
    def __init__(self, bw, fs, sf_candidates=range(7, 13), sync_word=None)
    def process(self, iq) -> list[dict]                            # events as they complete, see below
    def stats(self) -> dict                                        # {"noise_db","activity":0..1,"sf_scores":{sf: score},"best_sf":int|None,"sf_confidence":0..1,"cfo_hz":float|None}
```
SF detection method (core may improve): for every candidate SF dechirp windows of N samples with the conjugate downchirp, FFT, peak/mean power ratio
(peak-to-average) accumulated over successive windows; repeated preamble up-chirps give a stable bin and a high ratio for the correct SF only. Also detect the 2 sync
down-chirps (2.25 symbols) => packet start, time-sync to symbol boundary and fractional timing/CFO from up/down chirp peak bins (CFO = (bin_up+bin_down)/2 ..., STO = (bin_up-bin_down)/2 ...).
Packet events (all JSON-serialisable):
```
{"kind":"packet","t": epoch seconds of start,"freq_hz":channel centre,"bw":125000,"sf":7..12,"cfo_hz":float,"snr_db":float,"rssi_dbfs":float,
 "preamble_syms": int,"sync_word": 0x34 | None,"duration_ms": float,"symbols":[int,...],"decoded":{...}|None}
```
`symbols` = raw demodulated symbol values (0..2**sf-1), after the preamble/sync (header+payload symbols) up to end of signal (energy-based end, or computed from header when decodable).
Also expose per-symbol dechirped spectra for the UI: `Detector` keeps the last packet's `(n_symbols, 2**sf)` float16 dB matrix (`last_packet_spectra`).
`phy.py` (owner lora-core): `decode_packet(symbols, sf, bw, ldro: bool|None=None, implicit=None) -> dict|None` full LoRa PHY decode: gray (reverse), de-interleave,
Hamming (CR 4/5..4/8) with correction counters, whitening (LFSR 0xFF poly x^8+x^6+x^5+x^4+1), explicit header (length, CR, has_crc, header checksum), reduced-rate header at SF-2,
payload CRC16. Result `{"ok":bool,"header_ok":bool,"length":int,"cr":int,"crc_present":bool,"crc_ok":bool|None,"payload_hex":str,"payload_ascii":str,"corrected":int,"lorawan":{...}|None}`.
LoRaWAN best-effort parse of the MAC header (MType, DevAddr, FCnt, FPort, FRMPayloadlen; no MIC check, no decrypt). Also `airtime_ms(sf,bw,payload_len,cr=1,preamble=8,crc=True,explicit=True,ldro=None)`.
`synth.py` (owner lora-core): `modulate(payload, sf, bw, fs, *, cr=1, crc=True, explicit=True, sync_word=0x34, preamble=8, cfo=0, snr_db=None) -> iq` (full PHY encoder, inverse of decode)
and `LoraDemo` used by `LoraApp.demo_install`: a pure function of sample index render(center, fs, idx) that adds, e.g. every ~1.5 s, a packet on 868.1 (SF7 BW125), 868.3 (SF9),
868.5 (SF12, rare, 2 s long) with random payload text/LoRaWAN-like frames and small CFO; deterministic from a seed so it can be rendered in arbitrary chunk boundaries.
Tests (`tests/test_lora_dsp.py`): modulate->decode roundtrip for SF7..12, CR1..4, BW125/250; SF detection at various SNR (report min SNR for correct SF, e.g. down to -5 dB for SF12 hopefully), CFO +-20 kHz/BW125 tolerance,
timing offsets, chunked streaming equals one-shot; airtime vs known values (SF7/125k/10B payload ~ 41.2 ms with explicit header+CRC, CR4/5, 8 preamble).

### lora app protocol on `GET /lora/ws` (owner lora-app, uses core API)
Server -> client JSON
```
{"type":"state","hardware":{"center_hz","sample_rate","gain","ppm","kind","name"},
 "channel":{"freq_hz","bw":125000,"sf":int|"auto","sync_word":int|null,"fixed_sf":bool},
 "stats":{"noise_db","activity","best_sf","sf_confidence","sf_scores":{"7":..},"cfo_hz"},"clients":int,"error":null|str}
{"type":"packet", ...packet event above incl. decoded..., "id":int,"airtime_ms":float}
{"type":"symbols","id":int,"sf":int,"symbols":[...],"spectra_png"?:...}   # symbols+matrix for the selected/last packet; matrix as base64 u8 (n_syms x 2**sf, dB scaled) 
```
Binary: `'S'` spectrum of the full capture exactly as FM ('S' frame, 1024 bins) so the same spectrum/waterfall code works; `'C'` channel-domain waterfall line:
`[u8 'C'][f32 fs_ch][u16 nbins][nbins x u8]` FFT of the channel signal (zoomed spectrogram of the selected channel, ~25 lines/s); `'D'` dechirp view:
`[u8 'D'][u8 sf][u16 nbins][nbins x u8]` = the dechirped FFT magnitude (dB, u8) of the current detected SF every symbol time (live "symbol waterfall": a vertical line per symbol,
bright pixel at the symbol value) so you can watch symbols scroll in real time; and `'I'` raw IQ for the packet view is NOT sent (use export).
Client -> server: `{"type":"hardware",...}` as FM; `{"type":"channel","freq_hz":F?,"bw":int?}`; `{"type":"sf","sf":"auto"|7..12}`; `{"type":"sync","sync_word":null|int}`;
`{"type":"get_packet","id":n}` (server replies with `packet`+`symbols`); `{"type":"clear"}`; `{"type":"record","seconds":N}` -> server stores N s of raw capture IQ (u8 interleaved, like `rtl_sdr` .cu8) ->
`GET /lora/api/capture/<n>.cu8` plus JSON message `{"type":"capture","id":n,"url":...,"bytes":...}`.
HTTP: `GET /lora/api/packets` (JSON list, last 500, kept in memory, optional `?format=csv`), `GET /lora/api/packets/<id>/symbols.json`, `GET /lora/api/status`, `/lora/` UI + `/lora/static/*`.
Presets in UI (client-side): EU868 channels 868.1/868.3/868.5 (125k), 867.1..867.9, RX2 869.525, 433.175 (ISM EU433), US915 sub-band 2 (903.9...), Meshtastic LongFast 869.525 (BW250 SF11), custom.
`LoraApp.demo_install(device)`: appends `LoraDemo` render to `device.extra_signals`.

### UI (owner lora-app, `websdr/apps/lora/static/index.html`, `lora.js`, `lora.css`) - English, dark, same look as FM
Layout: top controls (channel presets + frequency + BW + SF auto/7..12 + sync word + gain), then a grid:
1. Full-band spectrum + waterfall (reuse FM look: write own small canvas code; do not edit FM files), channel box draggable/clickable.
2. **Channel waterfall** ('C' frames) zoomed on the selected channel (chirps are visible as diagonal lines — the classic LoRa view).
3. **Symbol view**: live dechirp waterfall ('D'): x = time (symbols), y = bin (0..2^SF-1), shows the SF being used; plus for the selected packet a "constellation-like" plot of symbol values over time (line/dots) and histogram.
4. SF detector card: bars for SF7..SF12 scores, best SF + confidence, estimated CFO, noise floor, activity meter, current detected BW hint (try the 3 BWs? offered as button "Probar anchos": runs detection for 125/250/500 on the captured stream and shows scores).
5. Packet table (time, freq, BW, SF, SNR, RSSI, CFO, airtime, len, CRC ok/bad, short payload / LoRaWAN summary), click -> detail drawer: header fields, payload hex/ascii, LoRaWAN fields, symbol array (copyable), per-symbol spectra heatmap, "Copiar CSV/JSON".
6. Tools: "Grabar IQ (cu8)" N seconds with download link, airtime calculator (SF,BW,payload,CR,preamble), duty-cycle counter for the channel (% airtime last minute), packet rate, band occupancy per channel (EU868 list) maybe as a small bar chart.
7. Help panel explaining RTL-SDR limits and how SF detection works.

---------------------------------------------------------------------------------------------------------

## 3. Spectrum analyzer app (`id: sweep`, title "Analyzer", icon "📊", description "Spectrum sweep and activity detection")

Owner "sweep": `websdr/apps/sweep/{__init__,dsp,app}.py`, `websdr/apps/sweep/static/*`, `tests/test_sweep.py`. Registered already in `websdr/cli.py`.
Goal: user selects a range (e.g. 430-440 MHz, up to the whole tuner range 24-1766 MHz) and a resolution; the server steps the dongle across the range as fast as the hardware allows
(rtl_power-style: per step retune, discard settling samples, FFT-average, stitch with overlap trimming of the band edges and DC spike removal) and streams the result. The UI draws a
full-range spectrum line, a scrolling waterfall of sweeps (the "spectrogram of the whole selection"), peak-hold/average traces, and an **activity detector**.
* Params: `start_hz, stop_hz, bin_hz` (resolution, e.g. 1k..100k; FFT size derived), `sample_rate` (default 2.4 MS/s; usable span per step ≈ 75-80 % of rate), `dwell_ms` (min integration per step), `gain`, `ppm`, `settle_ms` (discard after retune; tuner dependent, default ~15 ms). Measure and report achieved sweep time / sweeps per s and the effective step time on the demo device; make the step order configurable (linear).
* Activity detector: running noise-floor estimate per bin (e.g. low percentile / slow median over sweeps), a bin is active if power > floor + threshold_db (default 8). Group adjacent active bins into **signals** (centre freq, bandwidth, peak dB, SNR, first seen, last seen, hits, duty %), keep an activity table (like a frequency log: list sorted by last seen/power), plus an **activity heat strip**: per-bin hit counter (% of sweeps active) drawn under the spectrum. Alert on new signals (UI badge/optional beep). Optional "hold" of signals to avoid flicker (merge within 2 bins, expire after N s).
* Interaction: click on a signal / table row / spectrum frequency -> "Listen in FM" button that opens the FM app at that frequency (shell supports `?app=fm`; add a hash/query like `/fm/?freq=<hz>&mode=nfm|wfm|am` and the FM UI is NOT yours: instead just navigate `window.parent.location` to `/?app=fm&freq=...` and say in the final report that the shell/FM must pass it on; do not edit those files). Export CSV of the signal list and of the last sweep (`GET /sweep/api/export.csv`, `/sweep/api/signals.csv`). Zoom/pan on the frequency axis, freeze/resume sweeping, band presets (FM broadcast 87.5-108, airband 118-137, 2 m 144-146, PMR446 446.0-446.2, 433 ISM 433.05-434.79, ISM 868 863-870, TETRA 380-430, GSM900 925-960, ADS-B 1090 neighbourhood, custom).
* Protocol `GET /sweep/ws`: server -> client JSON `{"type":"state","range":{start_hz,stop_hz,bin_hz},"hardware":{...},"sweeping":bool,"steps":int,"sweep_ms":float,"sweeps_per_s":float,"progress":0..1,"noise_floor_db":float,"clients":int,"error":null|str}`, `{"type":"signals","signals":[...]}` (~1/s or on change), `{"type":"alert","signal":{...}}`;
  binary `'W'` sweep line: `[u8 'W'][u32 LE sweep_id][f64 LE start_hz][f64 LE bin_hz][u32 LE nbins][nbins x u8]` (dB = -130 + v*0.5; one full sweep; if the sweep is long, also send partial updates `'P'` with `[u8 'P'][u32 sweep_id][f64 start_hz][f64 bin_hz][u32 nbins][u32 first_bin][n x u8]` per step so the line fills progressively), `'H'` heat strip: `[u8 'H'][f64 start_hz][f64 bin_hz][u32 nbins][nbins x u8]` (0..255 = 0..100 % hits) ~1/s.
  client -> server: `{"type":"range","start_hz","stop_hz","bin_hz"}`, `{"type":"sweep","sample_rate"?,"gain"?,"ppm"?,"dwell_ms"?,"settle_ms"?}`, `{"type":"threshold","db":8}`, `{"type":"pause"|"resume"|"reset"}`. Shared state across clients (one sweeper).
* Same lifecycle as other apps (lazy activate on first ws, `manager.acquire`, idle deactivate 60 s). `demo_install(device)`: add a handful of synthetic emitters through `device.extra_signals` across the tuner range: a few continuous carriers, some intermittent (on/off every few seconds), a frequency-hopping one, a wideband digital-like block (e.g. 433.92, 446.1, 868.3, 145.5 etc.), so activity detection can be demonstrated; plus note the existing FM demo stations are visible at 88-107 MHz.
* The device `retune()` is cheap on the synthetic device; on `RtlTcpDevice` measure nothing (no hardware tests) but make the settle time configurable and drop the first samples after each retune, and keep reads in the reader thread (never block the event loop). Provide a pure DSP `dsp.py` with `SweepPlan(start, stop, bin_hz, sample_rate) -> steps (centre freqs, fft_size, usable_bins, overlap)`, `StepAnalyzer` (window, average, DC-spike notch/interpolation, trims edges) and `Stitcher` (assemble steps into one array, handle overlap by taking the lower-edge-attenuated center), `NoiseFloor`, `ActivityTracker` with unit tests (known tones at known freqs reported within one bin, stitching seamless across steps, activity grouping, intermittent signal duty %).
* UI: English, dark, same look as FM/LoRa (write own canvas code; do not edit other apps' files): frequency range inputs + presets + resolution selector, start/stop button, sweep speed readout ("12 barridos/s" or s/sweep), full-range spectrum with live/avg/peak traces and the noise floor line + threshold line, heat strip, waterfall of sweeps (time on the vertical axis, selectable history length), activity table, help text with the physical limits (2.4 MS/s => ~2 MHz usable per step, retune+settle dominate speed, 8-bit dynamic range, spurs/images/DC spike).
Final report: achieved sweep rate numbers on demo for a few ranges, limits, anything not tested on real hardware. Screenshot of the UI with demo (headless Chrome script `/tmp/claude-1000/s/528979580274/scratchpad/shot.py url out wait_seconds`; start the demo with `.venv/bin/websdr --demo --port 8796`, stop only that pid).

---------------------------------------------------------------------------------------------------------

## 4. Round 3: LoRa chirp view, ADS-B, APRS, 433 MHz sensors

Same rules as the top of this file (English code/logs, English UI, dark theme like the other apps, `.venv/bin/python`, don't run git commands that modify the repo, stop only processes you started,
don't edit files you don't own, no new runtime deps beyond numpy/scipy/aiohttp; UI JS is plain, no CDN libraries; all UI must work with no internet except the optional map tiles).
All new apps follow the lifecycle pattern of `websdr/apps/fm|sweep|lora/app.py` (lazy activate on first ws, `manager.acquire`, reader thread, idle deactivation 60 s, per-client sender, `demo_install(device)`
adding synthetic signals through `device.extra_signals` (pure functions of the sample index, deterministic; see `websdr/apps/lora/synth.py` `LoraDemo`) and `device.extra_mpx` if needed).
Apps are already registered in `websdr/cli.py` (module `websdr.apps.<id>.app`, classes `AdsbApp` id `adsb`, `AprsApp` id `aprs`, `IsmApp` id `ism`); each must set `id/title/icon/description`.
The `SyntheticDevice` can mimic rtl_tcp latency (`retune_latency_samples`); apps with fixed tuning need not care.

### Shared map component (owner: adsb agent; the aprs agent codes against this API and may start with a stub until it lands)
`websdr/static/map.js` + `websdr/static/map.css` (served by the shell at `/static/`; from a mounted app page use `../static/map.js`). No dependencies. A slippy-map written on canvas:
```js
const map = new WsdrMap(containerEl, {center:[lat,lon], zoom:7, tiles:true, home:[lat,lon]|null, rings:[km,...]});
map.setView(lat, lon, zoom); map.getView() -> {lat,lon,zoom}; map.setTiles(bool); map.setHome(lat, lon|null); map.setRings([50,100,200]);
map.setMarker(id, {lat, lon, kind:'plane'|'dot'|'symbol'|'station', heading:deg|null, color:'#hex', label:'text', symbol:'/>'|null (APRS table+code), trail:[[lat,lon],...]|null, selected:bool, dim:bool});
map.removeMarker(id); map.clear(); map.fitMarkers(); map.on('select', id=>...); map.on('view', v=>...); map.on('click', ({lat,lon})=>...);
```
Tiles: `https://tile.openstreetmap.org/{z}/{x}/{y}.png` loaded lazily by the browser, darkened via CSS filter to fit the dark theme, with attribution text; when tiles fail/offline or `tiles:false` draw a lat/lon graticule on the dark background (still fully usable: range rings, trails, markers). Pan by drag, zoom by wheel/pinch/+- buttons,
HiDPI-aware, 1000+ markers smooth (draw only visible), labels decluttered, plane/APRS-symbol icons drawn procedurally (no image files; APRS: draw a small coloured badge with the symbol code character is acceptable).

### 4.1 LoRa high-resolution chirp view (owner: chirp agent; files: `websdr/apps/lora/app.py`, `websdr/apps/lora/dsp.py` (additions only, keep API), `websdr/apps/lora/static/*`, `tests/test_lora_chirp.py`)
A new "Chirps" panel (didactic) in the LoRa UI, in addition to the current symbol view. For a selected packet (and a live mode for the packet in progress) show the **time-frequency view of the real IQ**: a high-resolution spectrogram
(STFT on the channel-rate IQ, window ~ N/16..N/8 samples with strong overlap, Hann, colour map) where the diagonal chirps are visible: preamble up-chirps, the 2.25 sync down-chirps, then the payload symbols as wrapped chirps whose start frequency is the symbol value.
The app must therefore retain the channel IQ of each packet (ring buffer of channel-rate IQ with absolute sample indices; keep e.g. the last ~20 packets or ~30 s, int8/complex64 as needed; the detector event must carry `start_sample`/`end_sample` in the same index base, add them to `Detector` events if missing without breaking the API) and compute the STFT server-side (`GET /lora/api/packets/<id>/chirps` returns JSON {sf,bw,fs,n_syms,symbol_samples,t0_samples,rows,cols,png_b64|u8_b64, preamble_syms, sync_syms, header_syms, payload_syms, symbols} or a binary frame requested by ws message `{"type":"get_chirps","id":n,"res":"low|med|high"}` -> binary `'K'` frame; choose whatever is clean).
Didactic overlays (toggle-able in the UI): symbol boundaries grid, labels for preamble / sync word / SFD (down-chirps) / header / payload with coloured bands, the symbol value over each payload chirp, and an "ideal chirp" reconstruction overlay computed from the decoded symbols (`upchirp` shifted by the symbol) drawn as a thin line on the measured spectrogram so the user sees measured vs expected; a "dechirp" toggle that shows the same packet after multiplying by the conjugate base chirp (vertical lines/tones instead of diagonals, i.e. what the FFT sees), and hover tooltip (time, frequency offset, symbol index/value). Zoom & pan on time, selectable resolution, and a short help text explaining chirps, SF, symbol = frequency offset and why dechirp+FFT recovers the symbol. Also allow downloading the chirp image as PNG.
Tests: chirp endpoint returns sensible shape for a demo packet; STFT ridge tracking recovers the symbol values of a synthetic packet.

### 4.2 ADS-B (owner: adsb agent; files `websdr/apps/adsb/*`, `websdr/static/map.js|css`, `tests/test_adsb.py`)
App id `adsb`, title "ADS-B", icon "✈️", 1090 MHz, sample rate 2.0 or 2.4 MS/s (choose; document), gain default manual ~40 dB with auto option, ppm. Mode S demodulator: magnitude, preamble detector (8 µs pattern), PPM bit slicing (1 bit per µs, 56/112 bits) with proper resampling to an integer samples-per-bit when fs=2.4 (or use fs=2.0), phase/confidence handling, CRC-24 with single-bit error correction for DF17/18 (optionally 2-bit, off by default), ICAO address filtering of DF11/DF4/5/20/21 (AP-field = CRC xor ICAO) against known ICAOs. Decode: DF17/18 ME types: identification (callsign, category), airborne position (CPR even/odd global decode with pairing ≤10 s, local decode relative to the last position or the configured receiver position, barometric/GNSS altitude), surface position, velocity (ground speed, track, vertical rate, subtypes 1-4), also DF4/5 (altitude, squawk, emergency/special squawk flags e.g. 7500/7600/7700), DF11 (all-call, address), optional BDS 4,0/5,0/6,0 not needed. Aircraft table keeps: icao, callsign, squawk, altitude, speed, heading, vrate, lat/lon, last seen, messages, RSSI, distance/bearing from the receiver, trail (last N positions); expire after 60-120 s.
Server: `GET /adsb/ws` JSON `{"type":"state",...}` (hardware, receiver position, msg/s, aircraft count, errors, stats: df counts, crc-corrected, good/bad preambles), `{"type":"aircraft","aircraft":[...]}` (full list ~1/s, only changed fields optional), `{"type":"message","raw":hex,"df":..,"icao":..}` rate-limited raw feed option; client commands: `hardware`, `home` {lat,lon}, `filter`, `trails`, `fix` options. HTTP: `/adsb/api/aircraft.json` (dump1090-compatible field names where sensible: hex, flight, alt_baro, gs, track, lat, lon, squawk, seen, messages, rssi), `/adsb/api/stats`, CSV export. Optional **raw Beast/AVR output** on a TCP port is NOT required.
UI: big map (shared map component) with plane icons rotated by heading, coloured by altitude, trails, range rings around the receiver position, click -> selected aircraft panel (callsign, ICAO, squawk, altitude chart sparkline, speed, vertical rate, distance, last seen); aircraft table (sortable, searchable, filter by altitude/callsign); stats bar (msg/s, aircraft, max range, positions/min); receiver position input (lat,lon; "Use my location" via the browser geolocation API; saved in localStorage and sent to the server) and **range plot** (polar plot of the max distance per bearing seen: very visual); alerts for emergency squawks; "Play" none. Works with no position set (global CPR only, map centred on the first aircraft).
Demo: `demo_install` adds ~8 synthetic aircraft flying realistic tracks around a fictional centre (e.g. near 40.4N 3.7W unless you prefer another), producing correct DF17 frames (identification, positions with alternating CPR even/odd, velocity) plus DF4/5 and DF11, at realistic rates (position ~2/s, ident ~0.2/s, velocity ~2/s) with realistic amplitude differences, deterministic pure function of the sample index. A mode-S encoder (CRC-24 generator, CPR encode) goes in `websdr/apps/adsb/synth.py` and is used by tests (roundtrip encode->modulate->demod->decode, noise robustness, chunk-boundary independence, CPR known-answer test with the published example (ICAO 40621D even `8D40621D58C382D690C8AC2863A7` / odd `8D40621D58C386435CC412692AD6` → lat 52.2572, lon 3.91937)).
Performance: numpy vectorised demod of 2.4 MS/s must stay under ~40 % of a core; report measured numbers.

### 4.3 APRS (owner: aprs agent; files `websdr/apps/aprs/*`, `tests/test_aprs.py`)
App id `aprs`, title "APRS", icon "📍". Default 144.800 MHz (Europe; presets 144.390 NA, 144.575 Brazil?, 145.825 ISS digipeater, custom), sample rate 1.024 MS/s or 240 kHz-class decimated chain, NFM demod (reuse code from `websdr/apps/fm/dsp.py` Demodulator by importing it; do not edit it) with 12.5 kHz channel, AFSK 1200 Bell 202 (1200/2200 Hz) demodulator (e.g. two correlators / PLL clock recovery at 1200 baud, with a couple of parallel demod variants (different tone filters/offset) to raise decode rate, like Dire Wolf), NRZI, bit-unstuffing, HDLC flag detection, FCS CRC-16-CCITT check, AX.25 UI frame parsing (src, dest, digipeater path with H-bit `*`, PID), APRS information parsing: position (plain lat/lon incl. ambiguity, compressed, Mic-E in destination field + info), timestamped positions, symbols (table + code, with names for the common ones), course/speed, altitude `/A=`, PHG, comment, objects/items, messages (addressee, text, message number, ack/rej), status, telemetry (basic), weather reports (wind, temp, rain, pressure, humidity), NMEA raw `$GP...` basic, `CQ`/Mic-E status. Keep per-station state (last position, track, last heard, packet count, path, type, comment, digi/igate/weather flags, distance from receiver).
Server `GET /aprs/ws`: `state` (hardware, channel, audio level/noise, packets/min, decoded/failed counts), `packet` (decoded packet JSON incl. raw TNC2 string), `stations` (list ~1/s), client commands `hardware`, `channel`, `home`, `audio` {enabled} to listen to the audio over the ws (48 kHz mono 'A' frames exactly like the FM app so the user can hear the modem tones: reuse the WebAudio approach) and `clear`. HTTP: `/aprs/api/stations.json`, `/aprs/api/packets.json`, `?format=csv`, KML/GPX export of stations optional.
UI: map using the shared component (`../static/map.js`, API above; the adsb agent writes it concurrently: poll for the file before integrating, write against the spec, report mismatches), APRS symbols on stations, tracks, click for details; live packet log in TNC2 format with colour by type; stations table; messages view (a conversation-like list); weather stations list; spectrum/waterfall of the 1.024 MS/s capture is optional (a small audio spectrogram of the demodulated audio showing the 1200/2200 Hz tones is a nice didactic touch: 'S' audio spectrum); receiver position (same UX as ADS-B).
Demo: `demo_install` adds an NFM channel at 144.800 with several synthetic stations sending beacons (plain, compressed, Mic-E, weather, a message/ack exchange, an object), TNC-like AFSK with realistic flags/preamble, FCS, at spread-out times, deterministic from the sample index. Include an AX.25/APRS encoder in `websdr/apps/aprs/synth.py`. Tests: AFSK modulate->demod roundtrip with noise, frequency offset, clock drift; HDLC/FCS vectors; Mic-E / compressed / weather parsing known answers from the APRS 1.0.1 spec; chunking independence; full chain with `SyntheticDevice`.

### 4.4 433 MHz sensors (owner: ism agent; files `websdr/apps/ism/*`, `tests/test_ism.py`)
App id `ism`, title "Sensores 433", icon "🌡️". rtl_433-style: default 433.92 MHz (presets 433.92, 868.3, 315, 915 (custom)), sample rate 250 kHz class (decimate from 1.024/2.4 MS/s capture or open the device at 250 kHz-1.024 MS/s; document), AM envelope (OOK) and FM discriminator (FSK) paths, adaptive noise-floor slicer, **pulse detector** producing pulse/gap widths in µs (with min/max, hysteresis), packet/burst grouping (gap > N ms), repeat grouping (many sensors send the same frame 3-10 times) and a **protocol decoder framework** (`Decoder` base class: given pulse train return decoded dict or None; registry; each decoder documents its source) with a useful set of decoders you can implement correctly from the public protocol descriptions (fetch rtl_433 source / docs to cross-check details): at least Nexus/Alecto-style 36-bit temp/humidity (PWM), Oregon Scientific v2.1 (Manchester) temperature/humidity, Fine Offset WH2/WH5, LaCrosse TX, Acurite 592TXR (or 609TXC), Prologue/ THN132N-class if it fits, Hideki/Auriol, generic fixed-code remotes EV1527/PT2262 (24-bit address + 4 data bits, e.g. garage/doorbell/keyfob; show the code but never offer replay/transmit), Somfy-free; decode value units (°C, %RH, battery OK/low, channel, sensor id) and validate checksums/CRCs. Unknown signals are NOT thrown away: they appear in the **pulse analyzer** (didactic and very useful for reverse engineering): histogram of pulse/gap widths with clustering into short/long (guessing PWM/PPM/Manchester/NRZ and the bit timings), the plotted pulse train (envelope with slicer line), the guessed bitstring in hex/binary, and a button "Intentar decodificar" that tries all decoders / modulation guesses; export the raw pulse train (rtl_433 `.ook`-like text or JSON) and the IQ of the burst as `.cu8`.
Server `GET /ism/ws`: `state`, `event` (decoded device reading: model, id, channel, fields, rssi/snr, freq, time, count of repeats), `burst` (undecoded pulse info for the analyzer, rate limited), `devices` (table of devices seen with last reading, first/last seen, readings count, history short sparkline data), commands `hardware`, `channel`/`freq`, `gain`, `squelch/level`, `clear`, `get_burst`. HTTP `/ism/api/devices.json`, `/ism/api/events.json?format=csv`.
UI: a devices grid (cards: model, id, temperature/humidity big numbers, battery, last seen, sparkline of history), live event log, signal strength, spectrum/waterfall of the capture (small), the pulse analyzer panel as above, a pulse-width histogram, filter by model, unknown-signal list; English.
Demo: `demo_install` synthesizes OOK/FSK bursts at 433.92 for 5-6 fake sensors (temperature/humidity with slowly varying values, some FSK, a doorbell keyfob press now and then, one unknown protocol to show the analyzer), with repeats, deterministic from the sample index. Tests: encode->modulate->demod->decode for each decoder, checksum failure rejection, noise robustness, unknown-protocol clustering, chunk independence.

### Reports
Each agent: final report short (what works, measured performance, limits, what is untested with real hardware, API mismatches). Take a headless Chrome screenshot of the UI against `.venv/bin/websdr --demo --port <yours>` using `/tmp/claude-1000/s/415911687599/scratchpad/shot.py` if it exists (otherwise the same script exists in /tmp/claude-1000/s/528979580274/scratchpad/shot.py; args: url out wait_seconds) and fix visible problems. Ports: chirp 8801, adsb 8802, aprs 8803, ism 8804. Keep `tests` green for files you own and do not break others.

---------------------------------------------------------------------------------------------------------

## 5. Round 4: several receivers at once

Same rules as the top of this file. Read `websdr/device.py` (`Slot`, `Lease`, `DeviceManager` pool, `list_rtl_devices`) — the lead already wrote it and it is the contract:
slots (`rtl0`, `rtl1`… or `demo0`…), `acquire(app, device=None, elastic=False, on_revoke=None)`, `acquire_extra(app, max_count, on_revoke)`, `release(app, slot=None)`, `new_device(slot=None)`, `holds(app)`, `free_slots()`, `info()["devices"]`,
`DeviceManager.demo(n, install)` / `DeviceManager.rtl(indices)`; the manager reads `app.device_pref` (slot id or "auto"/None) when the app calls `acquire(app)`, and `new_device()` right after `await acquire(...)` returns the device of that slot, so existing apps keep working unchanged.
Preemption order when nothing is free: elastic leases first (their `on_revoke(slot)` is awaited: stop using the slot and release it), then the oldest primary lease of another app (`await app.deactivate()`).
Rtl dongles often share the same serial `00000001` and enumeration order can change after replugging: show index + serial + name and warn when serials are duplicated; never kill processes you did not start.
There is one real dongle on this machine and it is often busy with the user's own session: test everything with `DeviceManager.demo(n)`; do NOT try to open the real dongle.

### 5.1 platform (owner: platform agent) files: `websdr/server.py`, `websdr/cli.py`, `websdr/apps/base.py`, `websdr/apps/tetra/app.py`, `websdr/static/*` (shell), `websdr/device.py` (only bug fixes/additions to the pool, keep its API), `tests/test_websdr_platform.py`, new `tests/test_pool.py`
* CLI: `--demo-devices N` (default 1; implies `--demo`), `--devices 0,1` (rtl indices to manage, default: all found), use `DeviceManager.demo/rtl`; demo signals installed per device via `app.demo_install(dev)` as today (all apps' demo installs on every demo device; give each demo device a different noise seed, already done).
  Remove the old `-d/--device` semantic or keep as alias of `--devices`. `--no-scan` to skip enumeration.
* API: `GET /api/device` (compat keys + `devices`), `GET /api/devices` (slots with owner/role/serial warnings, `duplicate_serial`), `POST /api/devices/rescan`, `POST /api/apps/<id>/device` {"device": "rtl1"|"auto"} sets `app.device_pref` and, if the app is running, restarts it on the new slot (`deactivate` then `activate`), `/api/apps` entries gain `device` (slot ids it holds) and `device_pref`; `active` = holds at least one slot. A server-sent event or fast poll is fine for UI refresh.
* Multiple apps may now run at the same time on different dongles. `TetraApp` must use the leased slot's `index` for `rtl_sdr -d` (it spawns its own process and must not use rtl_tcp; make sure no `rtl_tcp` is running on that index: the lease guarantees it).
* Instances: allow several instances of the same app on different receivers. `--instances N` is not needed: the shell offers a **"＋ Receiver"** button on an app tab menu ("Radio FM #2") that creates a clone at runtime. aiohttp cannot add sub-apps after startup, so pre-mount up to 3 extra instances per app lazily as *dormant* `id#2` slots at startup only for apps whose class can be instantiated cheaply (all of them): ids `fm-2`, `fm-3`, `adsb-2`…, title "<title> #2", hidden in the menu until the user creates them (state kept in localStorage + `POST /api/apps/<id>/instance`), each gets `device_pref="auto"` so it takes a different free slot. Everything inside apps uses relative URLs already. Check every app works when its id is not the class default (grep for hardcoded ids/paths in app code and UI and fix minimal issues in files you don't own by reporting to the lead instead of editing them, unless it's a one-line fix, then do it and list it in your report).
* Shell UI: device panel (click on the device chip opens it): one card per receiver (kind, name, index, serial, state free/busy, who uses it and whether elastic), "Reescanear", duplicate serial warning; per-app **device selector** in the app's tab context menu / toolbar ("Auto, rtl0, rtl1…"); apps running show a coloured dot; **keep alive**: iframes of visited apps are kept (hidden) instead of reloaded when switching, with a per-app "mantener en segundo plano" toggle so e.g. the FM audio keeps playing while looking at ADS-B (default: keep alive for apps that are running and have audio, i.e. fm, aprs; others reloaded). Make the top bar scale to ~12 tabs (scroll/overflow menu).
* Tests: pool semantics (free slot preferred, pref slot preempts, elastic revoked before primary, acquire_extra never preempts, release one/all, idempotent), API endpoints, two fake apps running concurrently on 2 demo devices, instances.

### 5.2 sweep (owner: sweep agent) files: `websdr/apps/sweep/*`, `tests/test_sweep*.py`
Make the spectrum analyzer exploit several receivers — "semi-intelligently":
1. **Elastic parallel sweep.** Primary lease on one slot as today; additionally `acquire_extra(self, max_count=…, on_revoke=self._on_revoke)` for all free slots (option `max_devices`, default all; UI toggle "Use all free receivers"). Split the step list across the receivers (contiguous chunks preferred to limit tuner-response differences; balance by step count; handle different sample rates per device if you must, default same). Each receiver has its own reader thread + StreamTap; the sweep completes when all shards are done; progress/partials per shard. Speed-up ≈ N×; report it. When another app needs a receiver the manager calls `on_revoke(slot)`: stop that shard cleanly, release, **re-partition on the fly without losing the sweep** (the next sweep uses the remaining receivers). When receivers become free again, pick them up at the next sweep boundary (poll `manager.free_slots()` every few seconds). Never leave a half-open device.
2. **Inter-device calibration.** Different dongles/gains/ppm: estimate and apply per-receiver level offset (dB) and report ppm difference by measuring a shared overlap region (each shard also covers a few extra bins of its neighbour's range, or briefly sweeps a common reference span) so stitched spectra have no steps at shard boundaries. Show the offsets in the UI (small table), allow manual override.
3. **Live wide mode ("continuous").** If the selected range fits in the combined span of the available receivers (e.g. 2 receivers × ~1.8 MHz usable = 3.6 MHz), do not sweep at all: tune each receiver once to adjacent sub-spans and stream a continuous (≥15 lines/s) spectrum/waterfall with 100 % duty cycle, so short bursts are never missed. Planner decides sweep vs live automatically (`mode: "auto"|"sweep"|"live"` option) and the UI tells which one is in use and why ("2 receptores · modo continuo 3,6 MHz"). Same activity detection/heat strip/signal list as before (reuse the tracker; heat/duty in live mode counts per line).
4. **Follow-listen companion.** With ≥1 *extra* free receiver: a "Listen" toggle / auto-follow option: when an active signal is selected (click in the table/spectrum) or auto-follow picks the strongest new signal, an elastic lease on a free receiver tunes to it and demodulates audio while the sweeper keeps sweeping at full speed. Mode guess: WFM for bandwidth ≥ 100 kHz, AM for 118-137 MHz, NFM otherwise (UI can override). Reuse `websdr/apps/fm/dsp.py` `Demodulator` by import (don't edit it); audio to the browser as `'A'` frames identical to the FM app (48 kHz int16, same WebAudio client logic: copy the scheduling code into sweep.js), with squelch, and a small "now listening" card (freq, mode, level) with stop button. If the companion's receiver is revoked, stop it gracefully. If no extra receiver is free, say so (and offer "pause sweep to listen" on the single receiver? optional).
5. UI: receivers strip showing each receiver's state/range/assignments (colour-coded ranges on the frequency axis), speedup readout (sweeps/s vs single-receiver estimate), mode badge, calibration table, the follow card. Keep the existing behaviour intact when only one receiver exists. Update the help text.
Tests with `DeviceManager.demo(3)`: 2 and 3 receivers partition correctly, stitched output identical in shape to single-receiver sweep, offset calibration recovers an injected 5 dB gain difference, revoke mid-sweep keeps running with fewer receivers, live mode produces continuous lines with no gaps for a 3 MHz range with 2 receivers, follow companion produces audio frames at the tuned frequency, no leaked devices/threads after deactivate.
Measure and report sweep time for 24-1766 MHz (and e.g. 430-450 and 87.5-108 MHz) with 1, 2 and 3 demo receivers.

### Reports
Short: what works, numbers, limits, untested-with-real-hardware list. Demo for checks: `.venv/bin/websdr --demo --demo-devices 3 --port <port>` (platform agent writes the flag; sweep agent may use `DeviceManager.demo(3)` in tests/a small script until the flag exists). Ports: platform 8811, sweep 8812. Screenshots with `/tmp/claude-1000/s/415911687599/scratchpad/shot.py url out wait_seconds`.
