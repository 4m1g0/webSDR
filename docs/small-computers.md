# Small computers (Raspberry Pi and similar)

Two things lower the CPU use: the C version of the heaviest loops, which needs nothing but a compiler, and a limit for the sample rate.

## C version of the loops

With `gcc`, `clang` or `zig` installed (`sudo apt install gcc` on Raspberry Pi OS), `websdr` compiles `websdr/native/*.c` in the background the first
time an app needs them, for the processor of the computer, into `~/.cache/websdr/native`. Until they are ready, or without a compiler, the Python
code does the same work. `WEBSDR_NATIVE=0` turns them off.

One core of a desktop PC (Core Ultra 7 356H), demo signals:

| | Python | C |
|---|---|---|
| FM stereo, 2.4 MS/s, without RDS | 15.2 % | 4.5 % |
| Narrow FM, 2.4 MS/s | 4.9 % | 1.1 % |
| 433 MHz sensors, 250 kS/s, about one burst per second | 29 % | 14 % |
| TETRA, 1.8 MS/s | 34 % | 6 % |
| Meteor LRPT, 1.92 MS/s | 52 % | 10 % |
| ADS-B, 2 MS/s | 8 % | 2.6 % |
| LoRa, one channel, all spreading factors, 1.024 MS/s | 11 % | 6.4 % |

The sensors, TETRA and LRPT error correction loops give identical results in both versions; the filters agree to float32 rounding.
The figures are for the signal processing alone, without the server and the pages. AIS, DMR and radiosondes have no loops of their own in C, only
the shared filters. The CPU figures in `docs/ais.md`, `docs/dmr.md`, `docs/fm.md` and `docs/radiosondes.md` were measured before the C version.
In the sensors app, what remains is mostly the roughly 340 decoders themselves, which are Python: the more bursts, the more CPU.

**Not measured on a Raspberry Pi yet.**

## `--max-rate`

By default every app uses the rate that suits a PC. `websdr --max-rate 1.024M` (also `1024k` or `1024000`) sets the highest one that the apps
may use, and disables the higher ones in the pages. An app takes the highest of its rates within the limit, or its lowest one if none is:

| App | Default | Lower rates | What is lost |
|---|---|---|---|
| FM | 2.4 MS/s | 1.92, 1.024 | width of the band on screen |
| Spectrum analyzer | 2.4 MS/s | 2.048, 1.92, 1.024 | more steps per sweep: slower |
| Radiosondes | 2.4 MS/s | 1.92, 1.024 | each section shows less of the band: with 1.024 the three sections no longer cover all of it; use a manual frequency |
| TETRA | 1.8 MS/s | 1.008, 0.288 | nothing in the demo signal; an RTL-SDR has a little more noise with fewer samples |
| Meteor LRPT | 1.92 MS/s | 1.024 | 68 frames instead of 70 in the demo pass |
| ADS-B | 2 MS/s | none | it always uses 2 MS/s, whatever the limit |
| 433 MHz sensors | 250 kS/s | | |
| AIS, APRS, DMR, LoRa, scanner, antennas, APT, SSTV | 1.024 MS/s | | LoRa with 500 kHz channels is better at 1.92 |

Apps that share a receiver stay within the limit too: those that do not fit together in it need a receiver each.
The transmitter is not affected.
