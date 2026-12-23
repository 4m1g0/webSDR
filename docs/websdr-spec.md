# WebSDR platform: contract between modules

Goal: a multi-app web SDR. One RTL-SDR dongle, one active app at a time, a top menu to switch apps.
Apps now: **FM** (WFM/NFM/AM listening with spectrum + waterfall) and **TETRA** (what exists in `tetra_sdr`).
More apps will be added later, so everything app-specific lives behind the `SdrApp` interface.

Package `websdr` (new). `tetra_sdr` stays as the TETRA decoding library and keeps its own CLI (`tetra-sdr`).
Python >= 3.10, deps: numpy, scipy, aiohttp. No other runtime deps. Code/comments/log strings in English, UI text in English.

## Ownership (do not edit files you do not own)
| Owner | Files |
|---|---|
| platform | `websdr/__init__.py`, `websdr/device.py`, `websdr/apps/__init__.py`, `websdr/apps/base.py`, `websdr/server.py`, `websdr/cli.py`, `websdr/apps/tetra/*.py`, minimal mount-friendliness edits in `tetra_sdr/web/server.py`, `pyproject.toml`, `README.md`, `tests/test_websdr_platform.py` |
| fm | `websdr/apps/fm/__init__.py`, `websdr/apps/fm/dsp.py`, `websdr/apps/fm/app.py`, `tests/test_fm.py` |
| ui | `websdr/static/*` (shell), `websdr/apps/fm/static/*`, `tetra_sdr/web/static/*` (relative URLs + start panel) |

## device.py (platform)
```python
class DeviceError(RuntimeError)
class SdrDevice:                       # abstract
    kind: str                          # "rtl" | "synthetic"
    name: str
    sample_rate: int; center_hz: float; gain: float | None; ppm: int      # gain None = automatic
    def open(self, center_hz, sample_rate, gain=None, ppm=0) -> None
    def read(self, n: int) -> np.ndarray      # blocking; exactly n complex64 samples, normalised to |x|<=~1; raises DeviceError
    def retune(self, center_hz: float) -> None            # no restart, no gap > ~100 ms
    def set_gain(self, gain: float | None) -> None
    def set_ppm(self, ppm: int) -> None
    def set_sample_rate(self, rate: int) -> None
    def close(self) -> None
class RtlTcpDevice(SdrDevice)          # spawns `rtl_tcp -a 127.0.0.1 -p <free port>`, connects, speaks the rtl_tcp protocol
                                       # (cmd bytes: 0x01 freq, 0x02 rate, 0x03 gain mode, 0x04 gain tenths dB, 0x05 ppm, 0x08 AGC)
class SyntheticDevice(SdrDevice)       # demo: real-time paced; FM stations (stereo-less, tone/chord "music" + syllabic "speech")
                                       # at 88.5, 91.3, 94.0, 97.7, 100.1, 101.6, 104.2, 107.0 MHz with different strengths, plus a
                                       # NFM voice carrier at 145.500 MHz, an AM carrier at 118.000 MHz, noise floor, 5 kHz LO drift;
                                       # only stations inside [center-rate/2, center+rate/2] appear; retune shifts them.
class DeviceManager:
    def __init__(self, factory)        # factory() -> SdrDevice (RtlTcpDevice or SyntheticDevice)
    owner: "SdrApp | None"
    async def acquire(self, app) -> None   # if another app owns the device: await other.deactivate(), then own. Idempotent.
    async def release(self, app) -> None
    def new_device(self) -> SdrDevice
    def info(self) -> dict             # {"kind","name","owner":id|None,"available":bool}
```
`available`: for rtl, `shutil.which("rtl_tcp")` and `rtl_test`-free heuristic (just the binary present); synthetic: True.

## apps/base.py (platform)
```python
class SdrApp:
    id: str; title: str; icon: str (emoji); description: str
    def __init__(self, manager: DeviceManager, **opts)
    def subapp(self) -> aiohttp.web.Application     # mounted by the shell at /<id>/ ; serves its own UI at its "/", plus its ws/api
    async def activate(self, **cfg) -> None          # take the device (manager.acquire) and start
    async def deactivate(self) -> None               # stop and free the device (idempotent)
    def status(self) -> dict                         # {"running": bool, ...app specific}
    async def shutdown(self) -> None                 # called at server exit
```

## server.py (platform): the shell
`create_shell(apps: list[SdrApp], manager, token=None) -> web.Application`
* `GET /` -> `websdr/static/index.html` (shell UI). `/static/<f>` shell assets.
* `GET /api/apps` -> `[{"id","title","icon","description","running":bool,"active":bool,"status":{...}}]` (`active` = owns the device)
* `POST /api/apps/<id>/activate` (JSON cfg) / `POST /api/apps/<id>/deactivate`
* `GET /api/device` -> `manager.info()`
* `POST /mcp` -> MCP server for AI assistants (`websdr/mcp/`, `docs/mcp.md`); `GET/POST /api/mcp` -> state and switch of its panel
* each app mounted with `app.add_subapp("/<id>/", app.subapp())`
* token auth as in tetra_sdr/web/server.py (query `?token=` or cookie `tetra_token`), enforced in ONE middleware on the shell;
  sub-apps must not do their own token check when mounted. Refuse non-loopback host without token (generate + print URL).
CLI (`websdr/cli.py`): `websdr [serve] [--host 127.0.0.1] [--port 8080] [--token T] [--demo] [-d DEVICE] [--open-app fm|tetra]`;
`--demo` => `SyntheticDevice` for FM and the TETRA `DemoSource`. Entry point `websdr = websdr.cli:main`.

## TETRA app (platform): `websdr/apps/tetra/app.py`
`TetraApp(SdrApp)`, id `tetra`, wraps `tetra_sdr.web` (Hub, RadioWorker, create_app). `subapp()` returns the existing tetra app
(token check disabled) plus:
* `POST /api/start` JSON `{"freq_mhz":400.0,"gain":null,"ppm":0,"demo":false}` -> activate (acquire manager, start RadioWorker or DemoSource), returns status
* `POST /api/stop`, `GET /api/status` -> `{"running":bool,"freq_mhz":float|null,"source":"rtl|demo|file"}`
* existing `/`, `/static/*`, `/ws`, `/api/state`, `/api/wav` unchanged. When not running, `/ws` still connects and just
  serves an empty hub. TETRA keeps spawning its own `rtl_sdr` process, so the manager must have stopped any `rtl_tcp` user first.
  Its UI must work both standalone (`tetra-sdr web`) and mounted at `/tetra/`: the UI uses **relative URLs** only.

## FM app (fm): protocol on `GET /fm/ws`
Server -> client JSON
```
{"type":"state",
 "hardware":{"center_hz":float,"sample_rate":int,"gain":float|null,"ppm":int,"kind":"rtl|synthetic","name":str},
 "vfo":{"freq_hz":float,"mode":"wfm|nfm|am|usb|lsb","bandwidth_hz":int,"squelch_db":float|null,"deemph_us":50|75|0},
 "signal":{"level_db":float,"stereo":bool},"clients":int,"error":str|null,"rewind":{...}}   # "rewind": see docs/fm.md
```
Binary (first byte = type)
```
'S' spectrum: [u8 'S'][f64 LE center_hz][f32 LE sample_rate][u16 LE nbins][nbins x u8]   dB = -130 + v*0.5  (v=0..255 -> -130..-2.5 dBFS)
              nbins = 1024, bin 0 = lowest frequency, FFT-shifted, Hann window, smoothed; ~15 frames/s
'A' audio:    [u8 'A'][u32 LE rate][u8 channels][int16 LE interleaved PCM]  rate 48000, ~50 ms per frame, mono or stereo
```
Client -> server JSON
```
{"type":"tune","freq_hz":F}                        # this client's VFO; if F is outside the captured span the hardware retunes
                                                   # (center = F + 25% of sample_rate, keeps F off the DC spike) -> affects everyone
{"type":"hardware","center_hz":F?,"sample_rate":R?,"gain":G|null?,"ppm":P?}   # shared hardware settings, any subset
{"type":"mode","mode":"wfm|nfm|am|usb|lsb","bandwidth_hz":int?}   # defaults wfm 200000, nfm 12500, am 10000, usb/lsb 2400
{"type":"squelch","db":float|null}   {"type":"deemph","us":50|75|0}   {"type":"audio","enabled":bool}
```
Allowed sample rates: 1024000, 1920000, 2400000 (default 2400000). Default center 100.0e6, VFO 100.0e6 wfm, gain auto.
Per-client state: VFO (freq, mode, bandwidth, squelch, de-emphasis, audio on/off). Shared: hardware. Each ws has its own demodulator
fed from the same IQ blocks (software tuning inside the captured band). Hardware changes are broadcast via `state` to all clients.
The FM app activates lazily on the first ws connection (`manager.acquire`), deactivates 60 s after the last client leaves.
`GET /fm/` serves `websdr/apps/fm/static/index.html`; `/fm/static/<f>`; also `GET /fm/api/status`.

DSP (fm): WFM = mix -> lowpass/decimate to ~240 kHz -> quadrature discriminator -> optional stereo (19 kHz pilot, 38 kHz DSB
L-R; fall back to mono if pilot weak) -> de-emphasis -> resample to 48 kHz (low-pass ~15 kHz). NFM = same with narrow channel
filter, 16 kHz-class audio resampled to 48 kHz, squelch from out-of-band noise or signal power. AM = envelope. USB/LSB =
phase method: one-sided complex band-pass (300 Hz .. bandwidth) at the dial frequency, real part, block AGC. All blocks are
stateful across calls (filter states, oscillator phase) so there are no clicks at block boundaries. Signal level = channel power dBFS.

## FM / shell UI (ui)
* Shell (`websdr/static`): top bar "WebSDR" + one button per app from `/api/apps` (icon + title, highlight active, "ocupada"
  marker for the app that owns the dongle), device chip (kind/name/owner) refreshed every 2 s, the selected app shown in an
  `<iframe src="/<id>/">` filling the rest of the page (keep iframes alive when switching only if cheap; otherwise reload).
  Remember last app in localStorage. Pass nothing about the token: the cookie is shared (same origin).
* FM UI (`/fm/`): big frequency readout (click digits / type to set, +/- step buttons, step selector 5k/12.5k/25k/100k/1M),
  mode buttons WFM/NFM/AM, bandwidth selector, volume, squelch slider, de-emphasis 50/75 µs, stereo indicator, S-meter bar from
  `signal.level_db`; hardware panel (centre freq, sample rate, gain auto/manual slider, ppm); spectrum canvas (line + filled, peak hold
  toggle, dB range sliders/auto, VFO marker with bandwidth shading, frequency axis ticks) above a scrolling waterfall canvas with a
  good colormap (turbo/viridis-like), click or drag on either to tune (snap to step), wheel = fine tune, double click = centre there;
  bookmarks (name+freq+mode, localStorage, click to tune, delete, "add current"); "Activar audio" button (autoplay policy);
  audio via WebAudio scheduling like tetra_sdr/web/static/app.js (nextTime = max(currentTime+0.12, nextTime), 48 kHz AudioBuffers,
  stereo supported); connection status with auto-reconnect. Dark theme consistent with the TETRA UI. English.
* TETRA UI tweaks: all URLs relative (`ws` relative to `location`, `api/wav?...`, `static/app.js` in index.html) so it works at `/` and `/tetra/`;
  when `GET api/status` says `running:false` show a start panel (frequency MHz input empty (no default frequency), gain, ppm, "Start" button -> POST api/start; no demo button)
  and a "Stop" button when running.
