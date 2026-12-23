# Radiosondes app (`websdr/apps/sonde/`)

Weather balloons between 400.15 and 406 MHz: several at once, on a map, with their profile and an estimate of the landing point.
Nothing received is sent to SondeHub or to any other service.

## What is decoded

| Type | Signal | Shown |
|---|---|---|
| Vaisala RS41 (-SG, -SGP, -SGM) | GFSK 4800 bd, Reed-Solomon (255,231), CRC per block | position, speed, satellites, battery, temperature, humidity, pressure (-SGP), burst-kill timer, set frequency, firmware, extra sensors (as hexadecimal text) |
| Graw DFM-06, DFM-09, DFM-17 (PS-15) | 2500 bd Manchester, Hamming (8,4) | position, speed, satellites, temperature, battery |
| Meteomodem M10, M10+, M20 | 9600 bd Manchester, 16-bit check | position, speed, temperature, humidity, battery, pressure (M20) |
| InterMet iMet-4 | FM, AFSK 1200 bd, CRC-16 | position, temperature, humidity, pressure, battery |

Not decoded: LMS6, the newer GPS packet of iMet-4 (type 05, marked as untested in the reference decoder), iMet-54, RS92 and older types. An encrypted RS41-SGM only
shows its serial number and status.

An RS41 sends its calibration in 51 parts, one per frame: temperature, humidity and pressure appear up to 51 s after the first frame.
A DFM needs about 10 s until its serial number has been read twice. The iMet-4 sends neither serial number nor date: it is named after
its frequency (`IMET-403.0`) and its points carry the time of the computer.

## Reception

The app captures 2.4 MS/s, of which it asks for 2.1 MHz, and offers three parts of the band: lower (401.225 MHz), middle (403.025 MHz, where
it starts) and upper (404.925 MHz). The centres end in 5 kHz because sondes use multiples of 10 kHz: the spike in the centre of many receivers falls between two channels.

* **Automatic**: carriers with the width of a sonde inside 400.05-406.1 MHz are given to all the decoders for 15 s; the first that works keeps the
  channel. What was no sonde is tried again after a minute. At most 8 channels at once.
* **Fixed frequency**: type it, click the spectrum or open `/sonde/?freq=<Hz>`. It works together with the automatic search or alone, also outside that band.

Errors of ±5 kHz are found and drift is followed; both polarities are accepted. The result does not depend on the size of the blocks.

`dsp.Channelizer` (overlap-save FFT) cuts the channels; `dsp.Modem` finds the header by correlation, refines frequency and time with an FFT and decides
each bit against waveform templates that include its neighbours. RS41 then uses the reliability of each byte for Reed-Solomon with erasures.

Frames decoded in 60 s from real recordings with noise added, against the decoders of rs1729 / radiosonde_auto_rx on the same samples:

| C/N in 10 kHz | 12 dB | 10 dB | 8 dB | 6 dB | 5 dB | 4 dB | 3 dB |
|---|---|---|---|---|---|---|---|
| RS41 (reference) | | | | 59 (58) | 59 (56) | 59 (12) | 25 (0) |
| M10 | | 60 (58) | 54 (16) | | | | |
| M20 | | 60 (50) | 58 (21) | | | | |
| iMet-4 | 59 (40) | 55 (2) | 5 (0) | | | | |

DFM-09, positions in 120 s: 97 without noise, 93 at 3 dB, 69 at 1 dB, none at -1 dB.

CPU at 2.4 MS/s: about 8 % of a core with one RS41, 20 % with five sondes of five types (measured on the development computer).

## Tracker

Kept per serial number: up to 50 sondes, 4000 points each (then the older half is thinned out), forgotten 6 h after the last frame. All in memory. RS41 opens an
entry only with a frame corrected by Reed-Solomon; the other formats have weaker checks and must repeat the serial number.
Phases: on the ground, ascent, descent, landed; the burst is the highest point.

**Landing estimate.** The wind measured on the way up, in layers of 250 m, is applied to a fall whose speed grows with the square root of the inverse air density. The
speed near the ground is 5 m/s until five descent rates have been measured, then their median. During the ascent it says where the sonde would land
if it burst now. The ground is taken at the height of the launch, or sea level if the launch was not heard. No forecast and no terrain are used:
errors of many kilometres are normal. It is shown only with at least 8 layers of wind that cover most of the fall.

With a receiver position the app also gives distance, bearing and elevation.

## HTTP and WebSocket

`api/sondes` (JSON), `api/track/<serial>.csv`, `.gpx`, `.kml`; the messages of `/sonde/ws` are described at the top of `app.py`.

## Demo

An RS41-SGP on 402.700 MHz and a DFM-09 on 403.410 MHz fly 40 times faster than real ones: launch, burst and landing in about four minutes, then again.

## What has been verified

* With real recordings (samples of radiosonde_auto_rx, 120 s each): RS41-SG, DFM-09, M10 (without GPS fix), M20 and iMet-4 give the same values as the
  reference decoders, except for rounding.
* With synthetic signals from this program decoded by the reference decoders: RS41-SGP pressure, long RS41 frames with extra sensors,
  RS41 with the newer GPS blocks, encrypted RS41, M10 and M10+ positions.
* **Not verified**: no antenna has been used. No real DFM-06, DFM-17, PS-15, M10+, RS41-SGP or RS41-SGM signal was available. The type name of a DFM is a deduction. The
  humidity of the M10 is an empirical formula. The landing estimate has only been compared with simulated flights whose wind does not change with time.

## Sources

Frame layouts, constants and sensor formulas come from [rs1729/RS](https://github.com/rs1729/RS) and
[projecthorus/radiosonde_auto_rx](https://github.com/projecthorus/radiosonde_auto_rx), both GPL-3 (zilog80; humidity and pressure after DF9DQ). The header of each module says what was ported.
