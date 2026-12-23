# AIS app (`websdr/apps/ais/`)

Ships, base stations, buoys, SAR aircraft and emergency beacons on the two AIS channels, A 161.975 and B 162.025 MHz, decoded at the same
time from one 1.024 MS/s capture centred on 162.0 MHz (any centre and rate that contain both channels work).

## Receiver
`modem.AisReceiver(center_hz, fs).process(iq)` returns the messages with a good CRC. The input is regrouped in blocks of 50 ms, so the
result does not depend on the size of the calls; a message comes out about 0.2 s after it was sent (it waits for the longest possible burst).

1. Decimation to 128 kS/s, then mixing and resampling of each channel to 48 kS/s (5 samples per symbol, ±7.8 kHz flat).
2. Burst detection: the product of the signal with itself one symbol before is correlated with that of the end of the training sequence plus
   the start flag, for both polarities. A carrier error only rotates the correlation, so there is no frequency search, and its angle is the error.
3. Demodulation of each candidate: matched filter (main Laurent pulse of GMSK, BT 0.4), timing (steps of 0.1 symbol) and frequency from the
   spectrum of the squared symbols, phase tracking, hard decisions. If the CRC fails, a one-symbol differential decision on the same samples.
4. NRZI, flags, bit unstuffing, CRC-16. The message is also rebuilt as a GMSK signal and must explain at least 45 % of the power of the burst, and
   its length must be possible for its type: noise with a lucky CRC does not get through.

Measured with synthetic bursts of 168 bits in white noise (Eb/N0; 200 messages per point):

| Eb/N0 | 10 dB | 9 dB | 8 dB | 7 dB | 6 dB | 5 dB |
|---|---|---|---|---|---|---|
| Messages decoded | 99 - 100 % | 97 - 100 % | 93 % | 74 - 82 % | 50 % | 20 % |

The same within the statistics with 0, 1.5, 3 and 4 kHz of carrier error (4 kHz is 25 ppm). CPU: about 6 % of a core with noise only, 9 % with
25 messages per second, 18 % with every slot of both channels in use. No message in 90 minutes of simulated noise on one channel.

**Not verified:** nothing has been tried with a real antenna or a recording. Fading, simultaneous transmissions in one slot (only
the stronger one can be decoded, if any) and the behaviour of real transmitters are untested.

## Messages
Types 1, 2, 3, 4, 5, 9, 11, 14, 18, 19, 21, 24 (A, B) and 27 are parsed; the others only count and appear in the log. Every message is
written as `!AIVDM`, in several sentences when it is longer than 60 characters. "Not available" values are `null`.
Course, speed and position of type 27 are coarse (1°, 1 kn, 1/10 minute) and never replace a precise position younger than 3 minutes.

## Tracker
Up to 3000 vessels, 200 trail points each (one every 30 m at most), 1000 messages of log; everything in memory. A vessel is dropped 30 min after its
last message (60 min for base stations, aids to navigation and beacons). The receiver position is kept by the server until it stops; the browser remembers it and
sends it again if the server has none.

Beacons (MMSI 970 AIS-SART, 972 man overboard, 974 EPIRB) raise a banner until 10 min after their last message. They say themselves whether it is a test (status 15 or a text
with TEST): then the banner is amber and silent. **This is not a safety device.**

## Interface
| | |
|---|---|
| `GET api/vessels` | `{now, home, vessels:[{mmsi, kind, class, name, lat, lon, speed, course, trail:[[t, lat, lon]], ...}]}` |
| `GET api/vessels.csv` | the same as a table, without trails |
| `GET api/nmea` | the last 1000 messages as NMEA text |
| `GET ws` | see the header of `app.py` |

`level_db` is the mean power of the burst in dBFS, `snr_db` its ratio to the quiet moments of the channel (about 20 kHz wide), `freq_hz` its carrier error. The median
of the carrier errors is shown as *freq. error*: ships are within a few hundred Hz, so a large value is the error of the receiver; correct it with *ppm*.

`--demo` / `--demo-devices` transmit fictional vessels in the Strait of Gibraltar with real GMSK bursts.
