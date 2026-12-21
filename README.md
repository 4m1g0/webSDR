# web-sdr

Multi-application web SDR for an RTL-SDR dongle. A Python server and a browser (which can be on another machine):
the top menu switches between applications and only one of them uses the dongle at a time. Besides FM and TETRA it
includes LoRa, a spectrum analyzer, ADS-B, APRS and 433 MHz sensor decoding.

* **FM**: listen to stations (WFM, NFM and AM) with a spectrum and waterfall like SDR#/SDR++, click or wheel tuning,
  markers and audio streamed to the browser over the network.
* **TETRA**: TETRA decoder (TMO/DMO) with call audio, per-channel buffers and rewind (see below).
* **LoRa**: development tool for LoRa/LoRaWAN: detects chirps and packets, estimates SF and bandwidth, shows the
  demodulated symbols, lists packets with metrics and can record IQ (see the LoRa section).
* More applications in the future: each one implements `websdr.apps.base.SdrApp` (contract in `docs/websdr-spec.md`).

```bash
python3 -m venv .venv && .venv/bin/pip install -e .      # installs numpy, scipy and aiohttp
.venv/bin/websdr                       # with the dongle connected (needs rtl_tcp): http://localhost:8080/
.venv/bin/websdr --demo                # synthetic signals: try it without a radio
.venv/bin/websdr --host 0.0.0.0        # remote access: generates a token and prints it in the URL
# options: --port 8080  --token T  -d N (dongle index)  --open-app fm|tetra|lora|sweep|adsb|aprs|ism
```

It needs `rtl_tcp` and `rtl_sdr` (package `rtl-sdr`). FM uses `rtl_tcp` (with seamless tuning); TETRA starts its
own `rtl_sdr`; when you switch application the previous one releases the dongle. With a `--host` other than loopback,
access requires a token (`?token=...`, which is then kept in a cookie).

---

## FM radio: RDS (`/fm/`)
In WFM (channel width ≥ ~125 kHz) RDS is decoded automatically: station name (PS), Radio Text, PI, programme type, TP/TA and time. It is shown on the station card and used to name favourites.

## Spectrum analyzer (`/sweep/`)
Sweeps the chosen range (up to 24–1766 MHz) by retuning the dongle as fast as possible. It shows the spectrum, a waterfall of sweeps and an activity map, and lists the detected signals (with CSV export and a "Listen in FM" button). Indicative performance: ~4 sweeps/s over 20 MHz, ~20 s per sweep over the full range.

## Several receivers at once
With several dongles, `websdr` manages a *pool*: each app requests a receiver and the platform allocates them (`--devices 0,1` to choose, `--demo-devices 3` to test without hardware).
- Several apps can run at the same time, each on its own dongle; the device chip opens the receivers panel, and the ⋮ menu on each tab lets you choose a receiver, create a replica ("＋ Receiver") or keep it running in the background.
- **Analyzer:** splits the sweep across the free receivers (≈N× faster) and releases them if another app needs them; if the range fits within the receivers combined it switches to continuous mode (no sweeping); a free receiver can listen to a signal of your choice while the sweep continues.
- Many dongles share the serial number `00000001`: the order may change when you replug them (the panel warns about this).

## ADS-B (`/adsb/`), APRS (`/aprs/`) and 433 sensors (`/ism/`)
- **ADS-B** (1090 MHz, 2 MS/s): aircraft on a map with trails, range rings and a polar range plot; squawk 7500/7600/7700 alert. Set your position to decode with a single frame (local CPR).
- **APRS** (144.800 MHz in Europe): AFSK 1200 modem, stations on the map, TNC2 log, messages and weather; you can listen to the modem audio.
- **433 sensors**: `rtl_433` style (Nexus, Prologue, LaCrosse, Fine Offset, Oregon, Acurite, Hideki, EV1527…) and a pulse analyzer for unknown signals.
- **LoRa → Chirps**: high-resolution spectrogram of the packet (preamble, sync, header, payload) with the ideal chirp overlaid and a dechirp mode.
The map uses OpenStreetMap tiles when there is internet access (they can be disabled); offline a grid is shown.

## LoRa (`/lora/`)

A single LoRa channel (125, 250 or 500 kHz) within the captured spectrum (RTL-SDR: max. 2.4 MS/s, 8 bits). It is mixed,
filtered and decimated to 2×BW, and a detector tries SF7..SF12 by demodulating with an inverse chirp; only the correct SF
gives a stable peak (peak/mean ratio). All clients share the chosen channel.

* Controls: presets (EU868, EU433, US915 sub-band 2, Meshtastic LongFast), frequency, BW, automatic or fixed SF,
  sync word and gain. Clicking or dragging on the spectrum moves the channel.
* Views: spectrum and waterfall of the capture, channel waterfall (chirps appear as diagonals), live symbols
  (per-window demodulation, not aligned to the symbol), score bars per SF, CFO and noise, and "Try bandwidths".
* Packets: table with SNR/RSSI/CFO/airtime/CRC and a LoRaWAN summary (no MIC or decryption); the detail view shows
  header, payload, symbols and per-symbol spectra. API: `GET /lora/api/packets[?format=csv]`,
  `/lora/api/packets/<id>/symbols.json`, `/lora/api/status`.
* Tools: IQ recording to `.cu8` (up to 20 s, download from `/lora/api/capture/<n>.cu8`; read it with `rtl_sdr`-compatible
  tools or GNU Radio), airtime calculator, duty cycle over the last minute and per-channel occupancy.
* Try it without a radio: `websdr --demo --open-app lora` (packets at 868.1 SF7, 868.3 SF9 and 868.5 SF12).

---

# TETRA (`tetra-sdr`)

A simple TETRA decoder for RTL-SDR (trunked mode **TMO** and direct mode **DMO**), intended for testing with your own
handheld radio. It is a Python port of the decoder in
[vgpastor/SDR-Tetra-Plugin](https://github.com/vgpastor/SDR-Tetra-Plugin) (MIT), which in turn is based on the
rtl-sdr.ru plugin, but without needing Windows or SDR#.

## Installation

All you need is Python 3.10+ and the `rtl_sdr` program (package `rtl-sdr`, which already includes the driver).
Everything else is installed with pip inside a virtual environment, without touching the system:

```bash
cd ~/Proyectos/web-sdr
python3 -m venv .venv && .venv/bin/pip install -e .      # installs numpy and scipy
.venv/bin/tetra-sdr selftest                             # must print PASS twice (no radio needed)
```

For **voice** (`--audio`) you also need the ETSI ACELP speech codec. It is not distributed with the program:
`tetra-sdr setup-codec` (or accepting the prompt the first time you use `--audio`) downloads it from etsi.org,
checks its MD5, adapts it to 64 bits in Python (no `patch` or `git` needed) and compiles it with whatever C compiler
is available (`gcc`, `clang` or `zig cc`), into `~/.cache/tetra-sdr`. This is the only step that needs a compiler, and only once.
To play the audio it uses `sounddevice` if installed (`pip install sounddevice`) or, otherwise, the system
player (`paplay`, `aplay`, `ffplay`, `afplay` or PowerShell). Without a player, `--save-audio DIR` saves WAV files.

## Usage

```bash
# 1. Decode a known frequency (MHz)
tetra-sdr live -f 392.1

# 2. Unknown frequency: look for narrow signals in a band and try to decode them
tetra-sdr scan 380 400 --decode

# 3. Decode an IQ recording (SDR#/SDR++ .wav, rtl_sdr .cu8, .cs16, .cf32)
tetra-sdr file capture.wav --offset 0
tetra-sdr file capture.cu8 --rate 2048000 --offset 250000

# 4. Listen to voice calls (and/or save them as WAV)
tetra-sdr live -f <MHz> --audio
tetra-sdr live -f <MHz> --audio --save-audio calls/

# Useful: --log file.txt  --json events.jsonl  -g 30 (gain in dB)  -p 12 (dongle ppm)
```

`--offset` is the distance in Hz between the centre of the recording and the TETRA channel. In `live` mode the tuner is set
250 kHz below the channel to avoid the RTL-SDR DC spike, and this is corrected automatically.

### What you will see

| Line | Meaning |
|---|---|
| `TMO sync MCC=.. MNC=.. CC=..` | A trunked TETRA network is present; gives country, network and colour code |
| `SYSINFO DL xxx MHz LA=..` | Cell data: main carrier, location area, encryption, services |
| `D-SETUP call=.. group/dest=.. from=..` | Call start (group / source ISSI, clear or encrypted) |
| `D-TX-GRANTED`, `D-RELEASE` | Who is talking and end of call |
| `SDS A -> B "text"` | Short text messages |
| `DMO sync ...` / `DM-SETUP from X to Y` | Handheld in direct mode: source/destination ISSI, network, encryption |
| `voice TN1 usage 5: 3.2 s` | A decoded voice call (with `--audio`); a high `% bad frames` means encrypted or weak signal |
| `traffic channel` | Voice/data slot (not decoded without `--audio`) |

On exit (Ctrl-C) a summary of the network and the addresses heard is printed.

## Testing your handheld radio

* **Direct mode (DMO)**: the handheld only transmits when you press PTT. Run `tetra-sdr live -f <its frequency>`, press PTT
  a couple of metres away and you will see `DMO sync` and `DM-SETUP from <your ISSI>`. A low `-g` (10-20 dB) avoids overloading the receiver.
* **Trunked mode (TMO)**: if the handheld is registered on a network, the base station's control channel is
  decoded with `live` or `scan --decode` (the base transmits continuously, it needs ~1 s to sync).

## Web interface

A web application (server + browser) to see what happens on each channel, listen to calls and rewind in time.
The browser can be on another machine: the audio travels over WebSocket as 8 kHz PCM and is played with WebAudio.

```bash
tetra-sdr web -f <MHz>                 # real radio, opens http://localhost:8080/
tetra-sdr web --demo                    # simulated calls: try the interface without a radio or codec
tetra-sdr web --file capture.cu8 --rate 1800000 --offset 250000   # plays back a recording in real time
# options: --port 8080  --retention-min 30  --speed 2 (--file/--demo only)  -g 30  -p 12
```

**What it does**

* **Channels**: each timeslot of the carrier (`TS1`..`TS4`) is a channel with its own audio history. If the decoder
  identifies the call (D-SETUP with an assigned channel), it shows the group (GSSI) and who is talking (ISSI), and whether it is encrypted.
* **Buffer**: the server keeps the last `--retention-min` minutes (30 by default) of decoded audio for each channel;
  silences take no memory. Encrypted or too weak calls appear on the timeline but without audio.
* **Rewind**: each browser has its own listening cursor on each channel. You can jump back, move the cursor on the
  timeline, return to live or pause without affecting other clients.
* **Channel switching without losing anything**: while you listen to channel A, B keeps being recorded. When you switch to B it plays
  from where you left it, skipping silences, until it reaches live.
* **Auto mode**: if the current channel has been silent for N seconds, it jumps by itself to another channel that has
  unheard audio (the oldest first).

**Remote access**

* By default it only listens on `127.0.0.1`. To open it to the network: `--host 0.0.0.0`. In that case a token is
  **mandatory**: if you do not pass `--token`, one is generated at startup and the full URL is printed (`http://<ip>:8080/?token=...`).
  With any `--token`, all routes (page, WebSocket, API) require it, either as a parameter or as a cookie.
* The token travels in clear text over HTTP. Outside a trusted network, put it behind a reverse proxy with TLS
  (nginx, Caddy, Traefik…) that also forwards the WebSocket (`/ws`), or use a tunnel (SSH `-L 8080:localhost:8080`,
  WireGuard, Tailscale). Use HTTPS for the browser when accessing through a public URL.
* Remember that listening to or relaying other people's communications may be illegal; expose the service only to those who should have access.

**API** (useful for scripts): `GET /api/state` (state as JSON) and `GET /api/wav?channel=TS2&start=T&end=T` (WAV of the
interval, without silences; `T` in Unix seconds). The full protocol is in `docs/web-spec.md`.

**Limits**

* One carrier per instance (the channels are the 4 timeslots); for several carriers you need to run several instances.
* Voice is decoded per transmission (PTT) incrementally: it arrives ~1 s behind the air, and transmissions
  longer than 25 s are split into chunks (a small gap may be audible).
* Audio and history live in memory: they are lost when the server restarts. There is a single audio stream per client.
* Without the ETSI codec (`tetra-sdr setup-codec`) the web interface only works with signalling.
* The call identification for each slot is an estimate based on the channel assigned in the D-SETUP; if the start
  of the call was not heard, the channel is shown without group or speaker.

## Verification done and limits

* The full chain (π/4-DQPSK demodulation, synchronisation by training sequences, descrambling, deinterleaving,
  RCPC Viterbi, CRC, AACH, MAC/LLC/MLE/CMCE, text SDS) was tested with a synthetic TMO and DMO signal
  (`tetra-sdr selftest`, `pytest`): it decodes down to ~9 dB SNR in the channel, with ±2.5 kHz frequency error
  and ±100 ppm clock drift.
* **It has not been tested with a real signal or with the dongle connected** on this machine; the DMO decoder
  in particular has only been validated against synthetic frames.
* **Voice**: with `--audio` it is decoded with the ETSI reference codec. The full chain is validated with
  audio encoded by the ETSI encoder and passed through the synthetic radio (correlation 0.92 with the original). **It has not been
  tested with a real call**. Audio is played at the end of each transmission (PTT), not live.
  Only full traffic slots are decoded (not those carrying stolen signalling).
* **Encrypted traffic**: it is detected and marked `ENCRYPTED`; it is not decrypted.
* Hard decision (no soft decision), so it needs somewhat more signal than a commercial decoder.

## Legal

Use it with your own equipment or on networks you have permission for. Listening to or decoding other people's
communications, especially encrypted ones, is illegal in many countries; check the local regulations.

## Structure

```
tetra_sdr/phy.py      IQ -> 72 kHz -> RRC filter -> burst detection (STS/NTS) -> dibits
tetra_sdr/coding.py   scrambler, interleaver, puncturing, Viterbi, CRC, RM(30,14)  (+ encoders for tests)
tetra_sdr/mac.py      table-driven MAC / LLC / MLE / CMCE / SDS parser
tetra_sdr/decoder.py  state machine: sync, AACH, logical channels, events
tetra_sdr/codec.py    downloads/compiles the ETSI voice codec and runs it
tetra_sdr/voice.py    groups traffic bursts into transmissions, decodes, plays / saves WAV
tetra_sdr/synth.py    synthetic TETRA signal generator (selftest)
tetra_sdr/cli.py      live | scan | file | web | selftest
tetra_sdr/web/        aiohttp server (hub, per-channel buffers, WebSocket) and static UI
websdr/device.py      dongle (rtl_tcp), synthetic demo device and DeviceManager (one owner at a time)
websdr/server.py      web shell: app menu, /api/apps, /api/device, single token
websdr/cli.py         `websdr` command
websdr/apps/          applications: base.py (SdrApp), fm/ (FM), tetra/ (wraps tetra_sdr.web), lora/, sweep/, adsb/, aprs/, ism/
```
