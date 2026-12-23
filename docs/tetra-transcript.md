# TETRA transcript (`/tetra/`, Transcript tab)

The TETRA tab keeps a log of **what was said**: every finished, non-encrypted call (talk-spurt) is saved, transcribed with the same
OpenAI Whisper engine as the Scanner (`docs/scanner.md`, *Transcription*: nothing to install, the model downloads itself) and listed
with the time, timeslot / channel, **talkgroup (GSSI)**, **talker (ISSI)**, carrier, duration and the text.

![TETRA transcript](img/tetra-transcript.png)

## Using it
* The **Monitor** view of the TETRA tab has a **Transcript** section under *Recent calls* / *Activity* with the latest 12 calls and their text (live; click a row to play it). *Full log* opens the **Transcript** sub-tab with search, filters and export.
* Switch to the **Transcript** tab in the TETRA header (`#transcript` opens it directly). New calls appear by themselves when they end
  (live updates over a websocket); the badge on the tab counts the ones you have not seen.
* **Transcribe calls** switch (default **on**, remembered in `tetra.json` next to the log). Off = calls are neither saved nor transcribed.
* The state chip shows the model and what it is doing: ready, loading, **downloading with a progress bar on first use**, installing the
  speech engine, **offline** (the setup retries every 60 s; calls recorded meanwhile wait as *waiting for model* and are transcribed
  when it is ready, or press *Transcribe pending*). The model and prompt are those of the Scanner (Scanner -> Settings -> Advanced).
* Search words (case and accent insensitive), filter by talkgroup, **click a row to play** its audio, export **CSV** / **JSON** (the
  current filters apply). **Encrypted** calls are listed as *encrypted* with no audio and no text (they are never recorded).
* Needs the TETRA voice codec for audio to exist at all (`tetra-sdr setup-codec`); signalling-only setups produce no rows.

## How it works
* `websdr/apps/tetra/transcript.py` (`TetraTranscript`) polls the TETRA hub through its public API only (`channel_ids`,
  `buffer(ch).timeline`, `segment_audio`; nothing in the hub changes). A segment counts as finished when it is final or 3 s after its last
  audio, and must last at least 1 s. It is written as an 8 kHz WAV and as a row of the **scanner's log store** (`source=tetra`,
  `extra`: channel, group, talker, encrypted), then queued with `always=True` on the **shared `SttService`**.
* **One service**: the scanner app creates the single `SttService` (one model instance, one bounded queue, drop-oldest); the TETRA app
  receives it through `attach_transcription` (called by `ScannerApp.attach_tetra` from `cli.make_apps`) and registers itself as a
  listener and as a reason to keep the model warm. A TETRA call is submitted once, by the TETRA tab; the scanner no longer has a hook, and it
  shows TETRA rows only by reading the same store. TETRA keeps its own on / off switch: its jobs run even when the scanner's *transcribe*
  switch is off.
* HTTP, under `/tetra/`: `GET api/transcript` (`q group channel since limit offset`; also returns the talkgroups and the state),
  `GET api/transcript/state`, `POST api/transcript/enable {enabled}`, `POST api/transcript/retry`, `GET api/transcript/audio/<id>.wav`,
  `GET api/transcript/export.csv|json`, `GET api/transcript/ws` (`row` and `state` messages). Without the scanner app (a bare `tetra-sdr`
  server) these answer 503 and the tab shows *transcription not available*.
* The log lives in `~/.local/share/websdr/scanner/` (`$WEBSDR_SCANNER_DIR`; `demo/` in demo mode) together with the scanner's, so the
  retention limits of the Scanner apply to both.

## Demo and what is verified
`websdr --demo` and start the TETRA tab in demo mode: the demo calls produce rows through the fake transcriber (English radio phrases), so the
whole panel can be seen without a radio. Unit tests cover the hook on the real `Hub`, the store queries, the panel API, the single
transcription per call across both apps, and the demo source. A real Whisper run on TETRA-style audio (8 kHz speech) is in `docs/scanner.md`
(*Limits*). Never tried with a real TETRA signal: real calls have the codec's artefacts, short spurts and encrypted ones, and
Whisper's accuracy on them is likely worse than on clean speech. Recording and transcribing TETRA traffic may be illegal where you are.
