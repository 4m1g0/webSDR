# Antennas

A tab to design an antenna, work out the cable and the amplifier, and keep a list of the antennas you own. It never uses a receiver.
`/antennas/?freq=<Hz>` opens the designer at that frequency (`&type=yagi` and `&tab=design|station|mine` also work).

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

An antenna: `name`, `lo_mhz`, `hi_mhz` (required), `type`, `gain_dbi`, `polarisation` (`vertical`, `horizontal`, `RHCP`, `LHCP`, `other`), `cable`,
`cable_m`, `cable_loss_db`, `lna_gain_db`, `lna_nf_db`, `notes`, `design: {type, freq_hz, params}`. At most 100.
