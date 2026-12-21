# tetra-sdr web: contract between modules

Goal: backend + browser UI. Per-channel audio buffers on the server, rewind, per-client per-channel listening
cursors, auto-switch on silence, audio streamed over WebSocket (browser may be on another machine).

All times are float seconds on the **server wall clock** (`time.time()` scale). The audio timeline of a channel is
expressed in that scale (segment start = wall time of its first sample). Audio is int16 mono **8000 Hz**.

## Ownership (do not edit files you do not own)
| Owner | Files |
|---|---|
| core | `tetra_sdr/web/store.py`, `tetra_sdr/web/hub.py`, `tests/test_web_core.py` |
| ui | `tetra_sdr/web/static/index.html`, `app.js`, `style.css` |
| server | `tetra_sdr/web/live.py`, `tetra_sdr/web/server.py`, `tetra_sdr/cli.py` (new `web` command only), `pyproject.toml`, `README.md` (new web section), `tests/test_web_server.py` |

## core API

```python
# store.py
SAMPLE_RATE = 8000
class ChannelBuffer:
    def __init__(self, retention: float = 1800.0): ...
    def publish(self, sid: str, start: float, pcm: np.ndarray | None, *, duration: float | None = None,
                ok: bool = True, final: bool = False, call: dict | None = None) -> None
        # Upsert segment `sid`. First call creates it (start is fixed afterwards). `pcm` = NEW int16 samples,
        # appended to the segment. ok=False + pcm=None + duration => undecodable segment (encrypted/weak) that
        # occupies `duration` seconds on the timeline but has no audio. `call` replaces the segment's call dict.
    def read(self, cursor: float, max_seconds: float) -> tuple[np.ndarray | None, float]
        # Audio at/after `cursor`, at most max_seconds. If cursor is in a gap (or on an undecodable segment) it
        # jumps to the start of the next audible segment (silence is skipped). Returns (pcm, new_cursor) or
        # (None, cursor) if nothing is available. A non-final last segment is read up to what exists so far.
    def live_end(self) -> float            # end time of the last audible audio, 0.0 if none
    def unheard(self, cursor: float) -> float   # seconds of audible audio at/after cursor
    def first_unheard_start(self, cursor: float) -> float | None
    def prune(self, now: float) -> None    # drop segments that ended before now - retention
    def timeline(self, since: float) -> list[dict]
        # [{"sid","start","end","ok","final","talker","group","encrypted"}] for segments ending after `since`

# hub.py
class Hub:
    def __init__(self, carrier: str = "", retention: float = 1800.0, clock=time.time): ...
    # --- producer side (called from the radio / decoder threads; thread-safe)
    def publish_audio(self, tn: int, sid: str, start: float, pcm, **kw) -> None   # kw as ChannelBuffer.publish
    def on_event(self, ev) -> None          # tetra_sdr.decoder.Event; updates call table + feed
    def set_net(self, net: dict) -> None    # network snapshot, see `state` below
    # --- consumer side (asyncio thread)
    def channel_ids(self) -> list[str]      # sorted, created lazily on first publish: "TS1".."TS4"
    def new_listener(self) -> "Listener"
    def remove_listener(self, l) -> None
    def snapshot(self, l: "Listener") -> dict          # the `state` message below
    def events_since(self, idx: int) -> tuple[list[dict], int]   # `event` messages, new index
    def wall(self) -> float                 # hub clock

class Listener:     # one per browser client; owns that client's cursors
    gen: int                               # bumped on every playback discontinuity (select/seek/back/live/pause/stop)
    current: str | None; auto: bool; auto_silence: float; paused: bool
    def select(self, ch: str | None, from_: str = "backlog") -> None  # "backlog": resume at this channel's cursor;
                                                                     # "live": jump to its live edge; None: stop
    def seek(self, ch: str, t: float) -> None
    def back(self, seconds: float) -> None   # move current channel's cursor back
    def live(self) -> None                   # current channel -> live edge
    def set_auto(self, enabled: bool, silence: float | None = None) -> None
    def set_paused(self, paused: bool) -> None
    def mark_heard(self, ch: str | None) -> None   # cursor(s) -> live edge without playing
    def poll(self, now: float) -> list[tuple[str, float, np.ndarray]]   # [(channel, cursor_before, pcm)] ~100 ms chunks,
                                                                        # paced to real time with ~0.4 s lead; handles auto-switch
    # default cursor of a channel the listener never played = listener.join (hears everything since joining)
```
Call table in Hub (from `Event.data` of kind `call`): D-SETUP -> call_id, group=`ssi`, caller=`calling_party_ssi`,
encrypted=`encryption_flag`, timeslots from bitmask `timeslot_assigned` (value 8=TS1, 4=TS2, 2=TS3, 1=TS4);
D-TX-GRANTED -> talker=`transmitting_party_ssi`; D-RELEASE -> ended. A segment published on `tn` gets
`call={"call_id","group","talker","encrypted"}` of the call currently mapped to that tn (or `{}` if unknown).

## WebSocket protocol  (`GET /ws`, JSON text frames + binary audio frames)

Server -> client
```
{"type":"state","now":T,
 "net":{"synced":bool,"mode":"TMO|DMO|?","mcc":int|null,"mnc":..,"cc":..,"la":..,"freq_hz":int|null,
        "encryption":bool|null,"bursts_ok":int,"bursts_bad":int,"traffic_slots":int,"freq_error_hz":float,
        "source":"rtl|file|demo","carrier":"400.000 MHz"},
 "channels":[{"id":"TS2","label":"TS2","active":bool,"call":{"call_id":..,"group":..,"talker":..,"encrypted":bool}|null,
              "live_end":T,"unheard":sec,"cursor":T,"segments":[{"sid","start","end","ok","final","talker","group","encrypted"}]}],
 "player":{"channel":id|null,"cursor":T,"behind":sec,"playing":bool,"paused":bool,"auto":bool,"auto_silence":sec},
 "calls":[{"t":T,"call_id":int,"group":int|null,"caller":int|null,"talker":int|null,"encrypted":bool,"tn":int|null,"state":"active|ended"}]}
{"type":"event","t":T,"kind":"sync|sysinfo|call|sds|mac|info","text":"..."}
{"type":"flush","gen":N}          # stop/clear everything scheduled; chunks with gen < N are stale
binary: [u8 type=1][u32 LE gen][f64 LE cursor][u8 idlen][idlen bytes ascii channel id][int16 LE PCM 8 kHz mono]
```
`active` = audio published in the last ~1.5 s. `state` is sent on connect, then every 1 s and after each client command.
Segments sent per channel: those ending in the last 600 s. `now` lets the client compute `skew = now - Date.now()/1000`.

Client -> server (JSON)
```
{"type":"select","channel":"TS2","from":"backlog"|"live"}   {"type":"stop"}
{"type":"seek","channel":"TS2","t":T}      {"type":"back","seconds":10}      {"type":"live"}
{"type":"auto","enabled":true,"silence":5} {"type":"pause","paused":true}    {"type":"mark_heard","channel":"TS3"|null}
```

## HTTP
`GET /` -> index.html; `GET /static/<file>`; `GET /ws`; `GET /api/state` (state JSON); `GET /api/wav?channel=TS2&start=T&end=T`
(WAV of that range, silences removed). If a token is configured every route requires `?token=` or cookie `tetra_token`
(`/` with a valid `?token=` sets the cookie). Default bind 127.0.0.1; a non-loopback `--host` without `--token` is
refused (a token is generated and printed instead).

## Server pieces
* `live.py`: `LiveVoice(hub, codec_decoder=None)` with the same duck-type as `voice.VoiceSink` used by `Decoder.voice`:
  `frame(key, type4, t)`, `tick(t)`, `finish()`; key=(tn, usage_marker), `t` = stream seconds (add `hub_t0`).
  Decodes growing talk-spurts incrementally (re-decode from the spurt start every ~0.6 s of new frames, publish only
  the new samples; split spurts at 25 s). Spurt gap 0.8 s. >50% bad frames => publish `ok=False` with `duration`.
  One audio frame pair = 60 ms = 480 samples.
* `server.py`: `create_app(hub, token=None)`, `RadioWorker` (thread running `cli.run_stream` with a `Decoder` wired to
  hub/LiveVoice; supports rtl live and file replay paced in real time), `DemoSource` (fake overlapping calls on TS2/TS3
  with synthetic speech-like audio and fake events, no radio needed), `run(...)`.
* CLI: `tetra-sdr web -f 400.0 [--host --port --token --retention-min 30 --demo --file F --rate --offset -g -p]`.
