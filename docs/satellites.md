# Satellites (`/sat/`)

Pass prediction, Doppler tracking and image decoding for weather and amateur satellites, from a ground station in
mid-latitude Europe (the target is Spain) with an RTL-SDR and a 137 / 145 MHz antenna.

![A pass in progress](images/satellites-pass.png)

![Gallery](images/satellites-gallery.png)

*(Both screenshots are `websdr --demo`: the satellites, their orbit and the signals are synthetic.)*

## What can be received (status checked December 2026)

| Satellite | Signal | Frequency | Decoder | Notes |
|---|---|---|---|---|
| Meteor-M2-3 (NORAD 57166), Meteor-M2-4 (59051) | LRPT, QPSK 72 ksym/s, colour/IR images | 137.1 or 137.9 MHz | `lrpt` (`websdr/apps/sat/lrpt/`, see `docs/lrpt.md`) | They have moved between the two frequencies: the app proposes one per satellite and **you can override it** in the *Satellites* panel. |
| ISS (25544) | Amateur **SSTV** (usually PD120 or PD180), NFM | 145.800 MHz | `sstv` | Only during special (ARISS) events; silent otherwise. |
| NOAA-15/18/19 (25338 / 28654 / 33591) | APT, 2 lines/s | 137.620 / 137.9125 / 137.100 MHz | `apt` | **Decommissioned in June-August 2025.** Their APT may still be radiated as "data of opportunity" but that is unreliable and unconfirmed. Listed, flagged "may be silent", **disabled by default**. |

*SSDTV/SSTV* (the thing people receive from the ISS) is **slow-scan television**, an amateur-radio mode that sends a
still picture as audio tones over FM. It is not weather imagery. The weather images come from Meteor (LRPT) and,
while it lasted, NOAA (APT).

Spain is at 36-44 °N: polar-orbiting satellites (98.7° inclination, ~830 km) pass several times a day; the app lists the
real passes for your position and marks the usable ones. The ISS (51.6°) is visible from there too.

## Using it

1. **Position.** Type latitude/longitude/altitude or press *Use my location* (the browser asks; this needs `localhost`
   or HTTPS). There is **no default**. The position is stored in the browser (`localStorage`) and sent only to this
   WebSDR server (kept in memory, never written to disk, never put in image metadata, never sent to CelesTrak).
2. **Orbital data.** The app downloads element sets from CelesTrak (see below); *Update* refreshes by hand, *Paste / file…*
   takes 2-line/3-line TLEs or CelesTrak JSON when you are offline.
3. **Passes.** The table lists the next 48 h: satellite, AOS/LOS (local time), duration, maximum elevation, frequency
   and decoder, and a hint per pass (hover) about the antenna. Click a row: the polar **sky plot** shows the path
   (green = AOS, red = LOS, blue dot = where the satellite is now), the **ground track** appears on the map and the
   **Doppler curve** of the pass below it. Passes under the *list from* elevation are hidden; under 20° they are greyed.
4. **Listen now** tunes the receiver to the selected satellite and follows the Doppler shift; the *Tune to* line shows the
   corrected frequency live. *Receive frequency* does the same for a fixed frequency without orbit tracking.
5. **Auto-record passes** (scheduler): every pass whose maximum elevation is above the chosen limit is received and decoded
   without touching anything. The receiver is acquired ~25 s before AOS and released after LOS. With one dongle this **takes
   the receiver from the app that has had it longest** (switch off *Take the receiver from other apps* to skip passes
   instead when none is free). Options: keep the audio WAV (on), keep baseband IQ (`.cs16`, ≈0.8 MB/s, off).
6. **Gallery.** Decoded images are saved as PNG + JSON under `~/.local/share/websdr/sat/` (override with `WEBSDR_SAT_DIR`),
   with recordings in `recordings/`. Click one to view, download the extra channels (APT: A, B, false colour; LRPT: one
   per APID), or delete it (the recordings go too).

The app holds **no receiver while idle**; it is leased only for a reception. The shell's tab for it can be closed: armed
scheduling is kept by the server (until it exits; the browser re-sends its settings on connect).

## How it works

* **`orbit.py`**: own SGP4 propagator (near-earth branch of the Hoots-Roehrich / Vallado algorithm, WGS-72 constants,
  pure Python), TLE and OMM-JSON parsing (6-digit catalogue numbers work through OMM), TEME→Earth-fixed→geodetic
  (WGS-84), look angles and range-rate, pass prediction (30 s scan + bisection of the horizon crossings + golden-section
  search of the culmination, any window, minimum elevation), ground track, Doppler.
* **`tle.py`**: CelesTrak client and cache (`~/.cache/websdr/tle/store.json`). **Usage policy**: data is refreshed at most once
  per 2 h (even failed attempts count), automatically after 12 h, one request per group (`GROUP=weather`,
  `GROUP=stations`, `FORMAT=json`) plus one `CATNR=` request (`FORMAT=tle`, JSON fallback) for what is missing;
  `User-Agent: websdr` and nothing else; timeout 15 s; in an executor. Offline, the cache is used and its age shown.
* **`session.py`**: one reception. The receiver is tuned 20 % of the sample rate below the target (away from the DC
  spike); the decoder's NCO follows the Doppler-corrected frequency continuously and the **hardware is retuned
  (`dev.retune`) whenever the target moves 2 kHz** from where it was tuned (≈3-4 times per pass); the NCO keeps the
  old centre until the samples acquired before the retune (`retune_latency_samples`, 131072 for rtl_tcp) have passed.
* **Decoders** (`decoders/`): a plug-in has `feed(iq) -> [Event]`, `set_offset(hz)`, `finish()` (interface in
  `decoders/base.py`); `decoders/__init__.py` registers `sstv`, `apt`, `lrpt`. Add a new one by dropping a module in
  `decoders/` and adding it to `REGISTRY`.
  * **SSTV** (`sstv.py`): FM demodulation, instantaneous frequency (analytic signal), VIS header, line-by-line decoding
    re-synchronised on every 1200 Hz sync pulse (period tracking follows clock errors), live rows over the websocket,
    optional final slant fit. Modes: Robot36, Robot72, Martin M1/M2, Scottie S1/S2, PD50/PD90/PD120/PD180; the mode
    comes from the VIS code or is forced with the *Mode* selector (a VIS header is still needed to know when the image starts).
  * **APT** (`apt.py`): AM envelope of the 2400 Hz subcarrier → 4160 px/s → sync-A correlation (acquisition over the line,
    ±8 px tracking) → channel A/B split, telemetry wedges (16 × 8 lines; wedges 8/9 give the white/black reference and wedge 16
    the channel id), contrast stretch and a simple rule-based false colour.
  * **LRPT**: `decoders/lrpt.py` mixes to baseband, decimates to ~150-200 kS/s and calls `LrptDecoder.feed(iq)`; `finish()`
    returns the RGB composite (APID 66/65/64) and every APID as an extra image. If the package cannot be imported the
    satellite is listed with "decoder not installed".

## Demo mode

`websdr --demo --open-app sat`, enter any position (e.g. 40.4, -3.7): two **synthetic satellites** appear with a pass
about 20 and 60 s later: *Demo ISS (SSTV)* sends a Robot36 test image on 145.800 MHz, *Demo NOAA (APT)* an APT test pass
on 137.620 MHz, both with a real SGP4 orbit, Doppler shift (±3 kHz), signal strength following the elevation and real
retunes of the synthetic receiver. The orbit clock runs ×30 (`WEBSDR_SAT_DEMO_SPEED`) and the signals are generated 3× too fast
(the decoders are told); network access is disabled. Tick *Auto-record passes* and the whole flow runs by itself.

## Limits and what is NOT verified

* **Nothing here has been received from a real satellite.** The decoders and the orbit code are verified with synthetic signals and
  published reference data only (below). No real RF, no real SSTV/APT recording was decoded.
* SGP4: the near-earth reference vectors of the SGP4 verification set (satellite 00005 at 0/360/720/1080 min) match to ~1e-6 km, but the low-perigee branches
  (`isimp`, perigee < 156 km) and deep-space (SDP4, period ≥ 225 min) are **not** covered: deep-space orbits are refused with an
  error (none of the supported satellites needs them). Positions are good to ~1 km at epoch and drift ~1-3 km/day: refresh
  the TLEs (the table flags sets older than 7 days). TEME→Earth-fixed ignores polar motion/nutation (tens of metres).
* The SSTV/APT timing tables are written from the published specifications from memory of the standards; a mismatch with
  real transmitters would show up as skewed or colour-shifted images. Scottie assumes no extra start sync pulse. The last
  pixel column of a scan can show an edge artefact (filter transitions). SSTV colour uses full-range YCbCr.
* APT: wedge/channel logic is best-effort and needs ≥ 136 lines (≈1 min); NOAA-15/18/19 may not transmit at all.
* LRPT: see `docs/lrpt.md`; the frequency (137.1/137.9 MHz) must be set by hand if the satellite moved.
* The receiver is retuned in steps and `retune_latency_samples` is a model (rtl_tcp ≈131072 samples): a retune may smear
  about 0.1 s of signal. Weak or low passes (< 20°) give noisy images.
* Auto-recording takes the receiver away from another app when no receiver is free (can be switched off).
* A 15-minute APT/LRPT pass needs ~50-700 MB of RAM in the decoder plus the recordings on disk.
* The map is the same one ADS-B and APRS use: OpenStreetMap tiles are on by default (checkbox *OSM tiles*, remembered in the browser); tile requests tell openstreetmap.org which area you look at. Offline, or with the box unticked, it shows a lat/lon graticule.

## Tests

`tests/test_sat_orbit.py` (SGP4 reference vectors, an independent two-body+J2 integration, frames, passes, Doppler),
`test_sat_tle.py` (fixtures, rate limiting, offline cache, paste, User-Agent against a local server),
`test_sat_sstv.py` (10 modes, noise, carrier offset and drift, clock error), `test_sat_apt.py`, `test_sat_plugins.py`
(registry, LRPT adapter) and `test_sat_app.py` (demo pass with scheduler, retunes, gallery, preemption, API). If the `sgp4`
pip package is installed it is used as an oracle **inside the tests only**.


### Demo mode
`websdr --demo` needs no setup on this tab: a neutral demo position is set, the scheduler is armed and two synthetic satellites (SSTV and APT) pass within a minute or so of opening the page (new ones are scheduled when they are over). A notice at the top counts down to the pass; the image builds up in the live preview and is saved to the gallery.
