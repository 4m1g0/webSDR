# AI assistant (MCP server)

WebSDR is also an [MCP](https://modelcontextprotocol.io) server: an assistant such as Claude Code can tune a receiver, wait for a LoRa
frame or a 433 MHz transmission and measure the spectrum. The purpose is **end-to-end testing of devices**: while the assistant writes
the firmware of a node or a sensor, it can flash it and check over the air what the device really transmits.

It works on the same applications you see in the browser. Open the LoRa tab and you watch what the assistant tunes and receives.

## Setting it up

1. Start WebSDR as usual (`websdr`, or `websdr --demo` to try it without a radio).
2. Press **🤖** in the top bar, copy the command and run it once:

```bash
claude mcp add --scope user websdr -- /path/to/web-sdr/.venv/bin/websdr mcp
```

Without the `claude` command (for example when you only have the VS Code extension), put this in the `.mcp.json` of the project where you
want to use it:

```json
{"mcpServers": {"websdr": {"command": "/path/to/web-sdr/.venv/bin/websdr", "args": ["mcp"]}}}
```

`websdr mcp` speaks MCP over stdin/stdout and passes each call to the WebSDR that is running. The assistant may be started first: the
tools are listed anyway, and a call says so if WebSDR is not running.

| Case | What to add |
|---|---|
| Another port or computer | `--url http://192.168.1.20:8080`, or the variable `WEBSDR_URL` |
| WebSDR started with a token (any `--host` other than loopback) | the variable `WEBSDR_TOKEN` (`claude mcp add --env WEBSDR_TOKEN=... --scope user websdr -- ...`) |
| A client that prefers HTTP | the address `http://127.0.0.1:8080/mcp`; the token goes in the header `Authorization: Bearer ...` |

## How a test goes

The device is made to transmit *between* two calls, so a tool that only listened while it is being called would miss the frame.
Reception therefore goes on in the background and every "wait" tool takes a **cursor**:

1. `lora_listen {"freq_hz": 868100000, "sf": 7}` → `{"cursor": 41, ...}`: tuned and receiving.
2. The assistant flashes or resets the device.
3. `lora_frames {"since": 41, "timeout_s": 60, "match": {"payload_contains_hex": "cafe"}}` → the frame, even if it arrived before this call.
4. `stop`.

`match` says what is expected (exact bytes, a text, CRC, or any field of the answer, with ranges). What does not match is returned under
`others` with the reason in `why_not`. When nothing comes, `hint` says what was seen on the air instead: nothing at all, a signal beside the
channel, or a signal in the channel that is not a frame with those settings.

You can ask for it in plain words: *"Flash the node and check with WebSDR that it sends an uplink on 868.1 SF7 every 10 s with the right FCnt"*.

## Tools

| Tool | What it does |
|---|---|
| `status` | Receivers, who uses each one, what is being listened to |
| `lora_listen`, `lora_frames` | One LoRa channel, or with `channel_plan` (`EU868`, `EU868-RX2`, `US915-2`…) all the 125 kHz channels of a LoRaWAN plan and every SF at once: frequency, bandwidth, SF, sync word, inverted IQ, implicit header; frames with payload, CRC, SNR, frequency error, airtime and the LoRaWAN / Meshtastic contents |
| `lora_inspect` | One frame in depth: decoding steps, picture of the chirps, search for the settings that decode it, IQ file |
| `lora_keys` | LoRaWAN / Meshtastic keys, to check the MIC and decrypt |
| `lora_record` | Raw IQ of the capture, up to 20 s |
| `sensors_listen`, `sensors_frames` | OOK / FSK transmissions on 433 MHz or any other band: 395 rtl_433 protocols; unknown ones with timing and bits |
| `sensors_inspect` | Pulses, guessed coding, every protocol that accepts it, picture of the envelope, IQ file |
| `spectrum` | Signals in a range: frequency, width, level, share of the time on the air, and a picture |
| `decoder_listen`, `decoder_messages` | APRS, AIS, ADS-B, DMR and radiosondes |
| `stop` | Frees the receiver |

`instance: 2` opens a second copy, for example to listen to the uplink and, with `iq_inverted`, to the downlink at the same time (two receivers,
or one when both channels fit in its capture).

## Limits and safety

- **It cannot transmit.** The Transmit application has confirmations that a person has to give, so it is not among the tools.
- **It does not take a receiver from another application** unless it is called with `take_over`, which the assistant is told to use only with your
  agreement. A protected or reserved receiver is never taken. If you already have the LoRa or 433 tab open, it does change that tab's settings.
- A receiver is freed when nobody has asked about it for 15 minutes (`hold_minutes`).
- The 🤖 panel shows what is being listened to and the last calls, stops any of them, and switches the whole thing off.
- Pages of other sites cannot use it: the origin of the request is checked, and without a token only this computer may connect.
- Any program on this computer can use a WebSDR without a token, as was already the case with its page.
- Received content comes from anybody who transmits nearby. The assistant is told to treat it as data; do not let it act on received text by itself.
- Keys given with `lora_keys` stay in the memory of the server and are never returned, but they do pass through the conversation with the assistant: use
  test keys. They replace the ones entered in the LoRa tab.
- Levels are relative to full scale (dBFS), not dBm: compare them with each other, do not use them as a calibrated power measurement.
- A frame that arrives while a setting is being changed is lost, and LoRa detects one bandwidth at a time (125 kHz with `channel_plan`).
- Kept in memory: the last 500 LoRa frames (IQ of the last 20) and the last 200 transmissions of the 433 application.

Protocol revisions: 2026-07-28 (without sessions), 2025-11-25 and 2025-06-18. Code in `websdr/mcp/`, tests in `tests/test_mcp.py`.
