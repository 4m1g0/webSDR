# FM Radio tab: USB / LSB, rewind and saving IQ (`/fm/`)

Besides WFM / NFM / AM with RDS (`docs/lora-rds-spec.md`) the FM tab can demodulate **USB / LSB**, **go back in time** on the
waterfall and **save IQ or audio** of a selected time range. All of it was developed and tested with synthetic signals
(`tests/test_fm_rewind.py`, `websdr --demo --open-app fm`); nothing here has been checked against a real dongle.
The rewind lives in this tab; there is no separate Time Machine app.

## USB / LSB
* Mode buttons `USB` and `LSB` next to WFM / NFM / AM. The VFO frequency is the **dial (suppressed carrier) frequency**: USB passes
  the band from the dial frequency up, LSB from it down. The red VFO line sits on the dial edge of the highlighted box.
* Phase (analytic signal) method: VFO mixer → decimation to ~96 kS/s → one-sided complex band-pass (300 Hz … bandwidth) → real
  part → 48 kHz. A block AGC (fast attack, ~1 s release, at most +66 dB) levels the audio. Default bandwidth 2.4 kHz (1.8 … 3.0 kHz).
  Measured on a synthetic tone: wanted sideband vs the opposite one > 40 dB (test `test_ssb_demodulates_the_wanted_sideband…`).
* In SSB the frequency readout is in **kHz with 1 Hz digits** (`0100123.456 kHz`; mouse wheel / click on any digit), the step
  list gains 10 Hz / 100 Hz / 1 kHz and selecting SSB sets 100 Hz; wheel on the spectrum moves by 10 Hz (Shift: 100 Hz). In the
  frequency box a bare number above 3000 is kHz (below: MHz).
* The S-meter measures the selected sideband only. Squelch works as in the other modes. RDS is WFM-only.
* An RTL-SDR tunes from ~24 MHz (no HF without direct sampling, which this app does not do).

## Rewind
While the receiver runs the app writes the whole captured span (up to 2.4 MS/s) into a **circular cu8 IQ buffer** (rtl_sdr format,
2 bytes per complex sample) plus a spectrogram history (one 1024-bin row per 50 ms), both addressed by an ever-growing sample
counter. Cost: ~2.5 ms of CPU per 66 ms block at 2.4 MS/s (measured on synthetic data).

* **Size**: *Hardware → Rewind buffer* (off, 1, 2, 5 (default), 10, 15 min; `WEBSDR_FM_REWIND_MINUTES` sets the default, `0` = off).
  5 min at 2.4 MS/s are 1.44 GB. Buffers ≤ 256 MB live in RAM, bigger ones in a **sparse memory-mapped file** in
  `~/.cache/websdr/fm/` (`WEBSDR_FM_DIR`, `WEBSDR_FM_REWIND_STORAGE=auto|ram|disk`), deleted on exit (and stale files of dead
  processes are removed). If there is not enough disk space or RAM the tab says so in the *Buffer* field and works without rewind.
  Disk writes are ~4.8 MB/s at 2.4 MS/s: use a lower sample rate or buffer on an SSD you care about.
* **One recording = one centre frequency and sample rate.** Changing either (Hardware panel, tuning outside the visible band, double
  click re-centre) starts a new recording and the old history is gone (the tab shows a notice). Tuning *inside* the band does not.
* **Going back**: scroll the wheel over the waterfall, drag it up/down, drag the time axis (right edge), click/drag the scrubber
  below, or press `⏪ 10 s`. The tab then stands at that moment ("rewind mode": red frame, red playhead line, **Go live** button
  pulsing); the live audio stops. The time axis shows `-mm:ss` (relative to now) and the wall-clock time; `−` / `+` zoom the time
  scale (20 s … 5 min per screen, Ctrl + wheel too). The spectrum plot shows the row at the playhead.
* **Hearing the past**: `▶ Play` (or Space) plays at 1× from the playhead; pause, `±10 s`, click the scrubber or the waterfall to
  seek. The playhead keeps its distance from the top of the waterfall so the picture scrolls while it plays. **Clicking the past
  waterfall tunes that frequency and moves the playhead to that time**; the bandwidth, mode (also USB/LSB), squelch and
  de-emphasis controls apply to the recorded data exactly as to the live signal (it is the same demodulator, the audio of the
  past is bit-identical to what the live path produces from the same IQ). Only inside the recorded span: to leave it, press Go live.
  The past is demodulated only while it is playing and only if audio is enabled.
* **Loop**: select a range and press `⟲ Loop`; it plays it repeatedly.
* **Go live** (or Esc): back to the live signal. The S-meter follows the played position; RDS is live-only.
* **Preemption**: if another tab takes the receiver the recording stays (kept 15 min without clients) and can still be browsed,
  played and saved; when the receiver comes back with the same settings it continues and the missing time is marked as a gap.

## Saving IQ and audio
Select a range: `✂ Select` then drag vertically on the waterfall, or the shortcuts **Last 10 s / 30 s / 1 min** (the most recent
data, works live) and **Here → now** (from the playhead). Then `💾 Save…` (no selection = the last 30 s). The dialog shows the size of
each option and why one is not available:

| Option | File | Content |
|---|---|---|
| Raw wideband IQ | `fm_<date>_<MHz>_<kS>k_cu8.zip` | the cu8 bytes of the ring + `.cu8.json` sidecar |
| Channel IQ, complex float32 | `fm_…_cf32.zip` | tuned channel: shifted to 0 Hz, low-passed, decimated, little-endian float32 I/Q + `.cf32.json` |
| Channel IQ, int16 | `fm_…_cs16.zip` | same as int16, scaled to 90 % of full scale (`scale_applied` in the sidecar) + `.cs16.json` |
| Channel IQ, WAV | `SDRSharp_<date>_<time>Z_<Hz>Hz_IQ.wav` | 2-channel 16 bit PCM (I = left, Q = right), named like SDR# recordings |
| Demodulated audio | `fm_…_<mode>.wav` | 48 kHz 16 bit WAV, what you hear (stereo for WFM), peak-normalised |

* The channel is the **currently tuned VFO** (frequency, mode, bandwidth). Output rate: 48 kS/s (NFM, AM, SSB), 240 kS/s (WFM
  200 kHz) or 480 kS/s (wider). For SSB the file is centred on the dial frequency and the sidecar says which side is wanted.
* Sidecar (`.json`): `center_hz`, `sample_rate`, `start_time` (epoch s) and `start_time_iso` (UTC), `duration_s`, `n_samples`,
  mode, bandwidth, `scale_applied`, `gaps` (time not recorded inside the range), the wideband centre/rate and a note on how to open it.
  Open the cu8 with `rtl_433 -r f.cu8 -s <rate> -f <centre>`, inspectrum, GNU Radio, SDR++; the WAV with SDR#, SDR++, GQRX…
* **Size cap**: one export may not exceed **1 GiB** (`WEBSDR_FM_EXPORT_MAX_MB`); the dialog and the server answer (HTTP 413) with the
  size and "Select at most N s for this export type". The file is built in a temporary file first, then streamed to the browser
  download (for big selections there is a pause before the download starts).

## Protocol and API
See the docstring of `websdr/apps/fm/app.py` (`state.rewind`, `rw_seek`, `rw_play`, `rw_loop`, `rw_live`, `rw_config`, `resume`,
`GET api/rows`, `GET api/export`) and `docs/websdr-spec.md`.

## Limits / not verified
* Only synthetic signals and unit tests; not run against a real RTL-SDR, nor for hours (long-run disk wear, clock drift between the
  sample counter and wall clock: drift > 0.25 s re-anchors the time scale silently, > 1 s is recorded as a gap).
* After a retune rtl_tcp delivers a few 100 ms of old data; the first block of a new recording may therefore be stale.
* The first seconds of a recording have no older data: the waterfall is black above its start.
* Playback is 1× only; the time shown while playing is an estimate (±0.3 s) of what you hear.
* Several FM clients share one recording; each has its own playhead and demodulator.
* No automatic detection of bursts or carriers, no event markers and no hand-over to decoders: saving the IQ and opening it in
  another tool is the way to do that.
