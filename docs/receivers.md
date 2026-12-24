# Working with several receivers

Every radio found is a **receiver** of a pool and every running application uses one (the analyzer, the scanner and FM can use
more; several applications can share one). Try all of this without hardware: `websdr --demo-devices 3`.

## On screen
* **Split view**: the four buttons next to the receivers chip (or Alt+Shift+1..4) show one application, two side by side, two
  stacked, or four. A tab opens in the highlighted pane; Ctrl+click, middle click or *Open beside* in its ⋮ menu puts it next to
  what you have. Alt+1..9 switches tabs. Changing the layout never reloads an application. Phones show one at a time.
* **Header of each pane**: its receiver (click to change it), mute 🔊, solo **S**, ear (**L+R** / **L** / **R**, to follow two channels
  at once), hide the controls, protect 🔒, show only this one, close. Transmit has no "hide the controls": STOP is among them.
* **Second receiver** in the ⋮ menu opens another copy of the application (up to 3 extra).
* The analyzer's "open in ..." buttons open the application beside the sweep without reloading the page.

## Who gets which receiver
With *Automatic*, an application gets the first of these:

1. a free receiver that can tune its frequency and whose antenna suits it (simplest radio first: RTL-SDR, Pluto, HackRF);
2. one in use whose bandwidth has room for both (see below);
3. one lent to the analyzer or the scanner (they carry on with the rest);
4. one held by an application whose last browser has left;
5. a free one whose antenna range does not include the frequency;
6. the one that has been in use the longest. That application stops, and a notice offers **Back to ...**.

A receiver that cannot tune the frequency at all is only used when there is nothing else. The tuning ranges assumed are 24-1766 MHz
(RTL-SDR), 325 MHz-3.8 GHz (Pluto, stock firmware) and 1 MHz-6 GHz (HackRF).
**Protected** applications never lose their receiver to another. Choosing by hand a receiver that another application uses **shares** it
when both fit and otherwise **swaps** them; if there is nothing to give the other one, it stops.

## Several applications on one receiver
FM, TETRA, LoRa, 433 sensors, APRS, ADS-B, satellites, AIS, DMR and radiosondes can share a receiver when one tuning covers what each needs:
an RTL-SDR gives about 2.1 MHz (2.4 MS/s without the edges), a HackRF about 7 MHz. For example, APRS (144.800) while listening to a
2 m repeater, AIS while listening to marine VHF near channel 87, two FM copies in the same part of the band, or DMR and the
433 sensors.

* The radio is only retuned or widened when that keeps everybody's signal. A change that would take it from another application is
  refused with a message that names it: stop that one or give one of them another receiver. Nothing else changes.
* Gain and ppm belong to the radio, so changing them in one application changes them for all.
* Each application gets its slice through one FFT filter bank; an application that cannot keep up loses its own samples only.
* The analyzer, the scanner, Transmit and FM with joined receivers need the whole radio.
* TETRA on an RTL-SDR goes through `rtl_tcp` like the others when sharing is on (before, its own `rtl_sdr` process).
* `--no-share` goes back to one application per receiver.
* `--max-rate 1.024M` limits the sample rate of the apps, also when they share a receiver, for small computers (`docs/small-computers.md`).

## A wider band with several receivers
In FM, *Sample rate* offers 4, 6 and 8 MHz: 2, 3 or 4 receivers tuned 2 MHz apart and shown as one band (a HackRF does it alone).
It takes free receivers only. If another application needs one, FM goes back to one receiver around what you are listening to.
The receivers have independent clocks, so a signal lying exactly on a join (every 2 MHz, about 60 kHz wide) is damaged: move the
centre a little. Give each dongle its ppm correction, or the pieces will be slightly displaced. The levels are matched by the noise floor.
Rewind keeps the same amount of data, so it covers less time.

## Receivers on other computers
* **rtl_tcp**: on the computer with the dongle run `rtl_tcp -a 0.0.0.0`; here press **＋ Remote** in the receivers panel and type
  `host` or `host:port` (1234 by default), or start with `--remote host:port`. It then behaves like any other receiver and is remembered.
  2.4 MS/s are about 40 Mbit/s: use a cable. rtl_tcp has no password or encryption: only on a network you trust, or through a VPN
  or an SSH tunnel (`ssh -L 1234:localhost:1234 host`, then add `localhost`).
* **SoapySDR** (Airspy, SDRplay, LimeSDR, USRP..., and SoapyRemote servers): the radios it finds are added by themselves if its Python
  module can be imported. It is not on PyPI: install the system package (`python3-soapysdr`) and create the virtual environment with
  `--system-site-packages`. A radio that discovery does not see is added with `--soapy "driver=remote,remote=tcp://host"`.
  RTL-SDR, HackRF and Pluto keep their own drivers. This part has only been tested against a simulated SoapySDR module.

## The receivers panel (chip at the top right)
For each receiver: who uses it, the frequency, and whether samples are being lost (USB bandwidth or CPU; measured over 3 s of
steady reception, not while scanning). *Use for...* gives it to an application. Under *Name, correction and antenna*:

| Setting | Effect |
|---|---|
| Name | Shown instead of `rtl0`. |
| Crystal correction (ppm) | Belongs to that unit; added to the ppm of the application, applied at once. |
| Antenna good for | Range used by the automatic choice and by the analyzer / scanner when they borrow receivers. |
| Antenna | Which one of the *Antennas* tab is connected (shown when there is any). |
| Only when I choose it | Never assigned automatically. |

### Bias tee: power for an LNA through the antenna cable
The ⚡ switch in the card of an RTL-SDR (also one served by `rtl_tcp` elsewhere) puts about 4.5 V on its antenna connector. It asks for
confirmation, works with the receiver idle or in use, and a ⚡ stays next to its name while it is on.

* Only for dongles that have a bias tee (RTL-SDR Blog V3 / V4 and similar). WebSDR cannot know whether yours has one: the chip moves a pin
  and nothing reports the result. Measure the voltage, or watch the noise floor rise when the LNA starts.
* **Do not turn it on** with an antenna that is a short circuit for DC (many loops, folded dipoles and QFH) or with equipment that does not
  expect voltage connected straight to the dongle.
* It belongs to the receiver: it stays on for every application, and closing WebSDR does not turn it off. Use the switch, or unplug the dongle.
* It is remembered for a dongle that its serial number identifies, and applied the next time an application opens it. Among dongles that
  share a serial number it starts off every time, so that the voltage never ends up on another one.
* `rtl_biast` before starting WebSDR has no effect: `rtl_tcp` sets the bias tee by itself when it starts, and turns it off unless told otherwise.
* On a remote receiver the `rtl_tcp` of that computer has to know the command (2.0 does); an older one ignores it without an error.
* MCP assistants see the state (`bias_tee` in `status`) but cannot change it. HackRF and Pluto are not covered.

These, the receiver and protection of each application and the open copies are stored in `~/.config/websdr/receivers.json`
(`$XDG_CONFIG_HOME`; not in demo mode), under the **serial number** of the radio, so they follow it when the USB order changes.
Dongles that share a serial number (many come as `00000001`) can only be told apart by index: give each one its own with
`rtl_eeprom -d N -s 00000002`.

## API
| Request | Body | |
|---|---|---|
| `GET /api/ws` | | WebSocket: `{"type":"state", apps, devices, events}` on connection and on every change |
| `POST /api/devices/remote` | `{"add": "host:port"}` or `{"remove": slot}` | rtl_tcp receivers |
| `POST /api/devices/{slot}` | `label`, `ppm`, `antenna`, `band: [lo_hz, hi_hz] \| null`, `reserved`, `bias: bool` (any subset) | settings of a receiver |
| `POST /api/apps/{id}/device` | `device: slot \| "auto"`, `swap: bool` | choose the receiver |
| `POST /api/apps/{id}/protect` | `protected: bool` | |
| `POST /api/apps/{id}/resume` | `device: slot` (optional) | start again after losing the receiver |

For application authors: `await manager.acquire(self, freq_hz=...)`, `acquire_extra(self, n, on_revoke, lo_hz, hi_hz)`; override
`share_need(slot)` to return `(centre, sample_rate, width_used)` if the application can share, and `restart_cfg()` if `activate()` needs parameters to go on as before.
