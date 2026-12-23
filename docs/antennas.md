# Antennas

A tab to design an antenna, work out the cable and the amplifier, and measure real ones in the field and keep a list of the antennas you own. Only the field test uses a receiver.
`/antennas/?freq=<Hz>` opens the designer at that frequency (`&type=yagi` and `&tab=design|test|station|mine` also work).

## Designer
Choose a type and a band or a frequency; the cut lengths follow as you type. A blank field means "automatic" and shows the value used.
**Tune length for resonance** adjusts the length (and the tap of a J-pole) with the simulation. The green or amber tag says how the
numbers were obtained:

* **simulated**: dipole, V-dipole, ground plane, 5/8 wave, J-pole, slim jim, coaxial collinear, folded dipole, Yagi, Moxon, QFH,
  turnstile, axial helix, full-wave loop. A thin-wire method of moments (`mom.py`) gives impedance, SWR curve, gain and patterns.
* **estimate**: discone, patch, small magnetic loop. Closed formulas; measure what you build.

What the simulation does **not** include: real ground (only free space or a perfect plane), the mast, the coax (an ideal choke is assumed),
plastic parts (use the *insulation factor* for insulated wire) and the boom, which is a published length correction. The helix and the
"metal sheet" bases use an infinite plane. Expect 1-2 % in lengths; cut long and trim.

"Usable range" is where the SWR stays below 3 after an ideal match at the target frequency (about 1.2 dB of loss at the edges), which is
plenty for reception. Yagi: gain and front-to-back ratio may drop earlier than that.

### Design rules
| Type | Source |
|---|---|
| Yagi, 3 / 5 / 6 / 12 elements | NBS Technical Note 688 (P. Viezbicke, 1976), table 1; for 3 elements the director of figure 9 (0.442), because the 0.424 printed in the table does not give the gain it states |
| Yagi, other sizes | DL6WU spacings and lengths as given in Rothammel's *Antennenbuch* |
| Boom correction | DL6WU formula; half of it for insulated elements through the boom |
| Moxon | L. B. Cebik W4RNL, *Designing Moxon Rectangles by Equation and by Model* |
| QFH | J. Coppens ON6JC calculator (loops of 1.026 and 0.975) |
| Helix | J. D. Kraus; patch and small loop: C. A. Balanis, *Antenna Theory*; discone: ARRL proportions |

### Accuracy (checked in `tests/test_antennas.py`)
| Case | Computed | Reference |
|---|---|---|
| Half-wave dipole, very thin | 75.7 + j40.9 Ω, 2.16 dBi | 73.1 + j42.5 Ω, 2.15 dBi (sinusoidal current) |
| Quarter-wave monopole on perfect ground | half of the dipole, +3.01 dB | the same |
| Resonant length, radius 10⁻⁶ / 10⁻⁴ / 10⁻³ λ | 0.491 / 0.485 / 0.477 λ | shortens with thickness |
| Two dipoles λ/2 apart, mutual impedance | −14.6 − j30.5 Ω | −12.5 − j29.9 Ω (sinusoidal current) |
| NBS Yagi, 3 / 5 / 6 / 12 elements | 9.5 / 11.0 / 12.1 / 14.0 dBi | 9.25 / 11.35 / 12.35 / 14.4 dBi (measured) |
| Radiated + lost power against input | within 0.5 % for every type | 1 |

## Field test
Measures the horizontal pattern and the gain of real antennas with a small transmitter left at a fixed place, and compares several antennas.
The page says where to put the antenna, you press *Measure*, and so on around the circle. With *go on by itself* it beeps, measures and
gives you some seconds to turn to the next position, without touching the screen. Every position is saved at once.

1. **New test**: frequency of the transmitter, whether its signal is continuous or made of short messages (a LoRa node; it waits for 3 of
   them in each position), the distance and the number of positions (12, every 30°, is a good start; 1 only compares gains).
2. **Gain**: point the best antenna at the transmitter and press *Set it for me*. It cannot change after the first measurement.
3. **First antenna: one you know.** A half-wave dipole has 2.15 dBi. Mark it as the reference and the others get their gain in dBi.
4. **The other antennas**, with the same transmitter, place, height, cable and polarisation. One that came from the designer is drawn
   together with its simulated pattern. *Keep gain* writes the result in *My antennas*.

How it is computed: level of the channel with the noise of its sides subtracted (median of 5 ms blocks, so a short message of somebody else
does not change it). Gain = level − level of the reference + its gain, at the maximum of each pattern, or on average around when it varies less than 5 dB.
Transmitter power and receiver calibration cancel out. Angles are clockwise from the front, seen from above. Levels are relative to full scale.

What limits it:
* **Reflections**, much more than the receiver. Use an open place without cars, fences or buildings nearby, and stand back while it measures. The
  *variation* of a vertical dipole, which should be 0, tells how good the place is. The ground adds or cancels too: keep both heights equal in all the test.
* **Distance**: at least 10 wavelengths (3.5 m at 868 MHz, 21 m at 145 MHz), and more than 2·D²/λ for an antenna of size D.
* **The coax** can work as part of the antenna; use a choke, and the same cable for all.
* The last step repeats the first position: a change above 1.5 dB means that something moved or the transmitter is not stable.
* A back lobe below the noise is given as a limit ("> 20 dB"). A test cannot show a beam narrower than its steps.
* Only the horizontal pattern, in one polarisation. It does not measure the matching (SWR): that needs a VNA.
* The receiver is not shared with other applications meanwhile, because they could change its gain.
* From the phone, the server must accept other computers (`--host 0.0.0.0 --token ...`). Transmit only where and with what is legal.

Checked with synthetic signals and with patterns whose answer is known (`tests/test_antenna_measure.py`), not with real antennas. In the demo the
patterns are invented. Tests are stored in `~/.config/websdr/antenna-tests.json` (at most 50 tests of 20 antennas); *CSV* exports one.

## Cable and noise
Loss of the cable and the connectors, system noise figure (Friis) without amplifier, with it at the antenna and with it at the receiver, and
the path: free space, radio horizon (4/3 earth) and flat-ground two-ray loss. Only reception is covered. External noise is the median of
ITU-R P.372, extrapolated above 250 MHz. LMR cables use the Times Microwave formulas; the others are fitted to published tables (named in
the page), and cables sold under the same RG number differ by 10-20 %. Connector losses are a rule of thumb.

## My antennas
Name, usable range, gain, polarisation, cable, amplifier, notes and, if it came from the designer, its parameters (*Open design*).
Stored in `~/.config/websdr/antennas.json` (`$XDG_CONFIG_HOME`; in memory with `--demo`). A file that cannot be read is copied to
`antennas.json.damaged-<time>` before anything is written. Import adds to the list and updates antennas with the same id.

Choosing the antenna of a **receiver** also sets its range, which steers the automatic choice of receiver (see [receivers.md](receivers.md)).
The page warns when no antenna covers the usual band of an application, or a receiver is tuned outside the range of its antenna.

## API (under `/antennas/`)
| Request | Body | |
|---|---|---|
| `GET api/info` | | types and their parameters, presets, cables, connectors |
| `POST api/design` | `type`, `freq_hz`, `params`, `tune`, `preset` | dimensions, impedance, sweep, patterns, drawing |
| `POST api/station` | `freq_hz`, `coax`, `length_m`, `connector`, `connectors`, `lna_gain_db`, `lna_nf_db`, `rx_nf_db`, `pre_loss_db`, `noise`, `bandwidth_hz`, `antenna_gain_dbi`, `distance_km`, `height_m`, `remote_height_m`, `remote_w`, `snr_db` (all optional) | losses, noise, path |
| `GET`, `POST api/antennas` | an antenna | list, add |
| `GET`, `PUT`, `DELETE api/antennas/{id}` | any subset | |
| `GET api/export`, `POST api/import[?replace=1]` | `{"antennas": [...]}` | |
| `GET`, `POST api/tests`; `GET`, `PUT`, `DELETE api/tests/{id}`; `GET api/tests/{id}/csv` | `name`, `freq_hz`, `bw_hz`, `mode` (`continuous`, `bursts`), `gain`, `distance_m`, `positions`, `method` (`turn`, `walk`) | field tests, with results |
| `POST api/tests/{id}/open`, `.../autogain`, `POST api/tests/close`, `POST api/tests/cancel` | | receiver of the test |
| `POST api/tests/{id}/runs`, `PUT`, `DELETE .../runs/{run}` | `name` or `antenna_id`, `reference_dbi` | an antenna in the test |
| `POST api/tests/{id}/runs/{run}/measure` | `position`: 0... or `"check"` | answers when it has measured |

An antenna: `name`, `lo_mhz`, `hi_mhz` (required), `type`, `gain_dbi`, `polarisation` (`vertical`, `horizontal`, `RHCP`, `LHCP`, `other`), `cable`,
`cable_m`, `cable_loss_db`, `lna_gain_db`, `lna_nf_db`, `notes`, `design: {type, freq_hz, params}`. At most 100.
