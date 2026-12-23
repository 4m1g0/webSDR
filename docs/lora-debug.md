# LoRa debug tools: LoRaWAN and Meshtastic

Added to the LoRa app (`/lora/`, panel **Debug**). Code: `websdr/apps/lora/{crypto,lorawan,meshtastic,debug}.py`
(pure modules, no aiohttp), glue in `app.py`, UI in `static/debug.{js,css}`. Tests: `tests/test_lora_crypto.py`,
`test_lora_lorawan.py`, `test_lora_meshtastic.py`, `test_lora_debug_app.py`.

## Validation status (read first)

**No real over-the-air packet was ever decoded with this code.** What was checked:

| Item | Against | Real data? |
|---|---|---|
| AES-128/192/256, CMAC, CTR | FIPS-197 App. B/C, RFC 4493 §4, NIST SP 800-38A F.5.1 | published vectors |
| LoRaWAN 1.0.x data MIC + FRMPayload decrypt | frame `40F17DBE4900020001954378762B11FF0D` with its keys, from the *lora-packet* README (MIC OK, payload `test`, FCnt 2) | published example (recalled by the author, result matches) |
| Join request / accept, key derivation, FCnt tracking, MAC commands | self-made encoders in the tests (same author, same reading of the spec) | self-consistency only |
| LoRaWAN 1.1 MIC / key derivation | written from the spec, only reachable through the API | **not tested at all** |
| Meshtastic default key, channel hash of "LongFast" (= 8), default slots US 906.875 / EU_868 869.525 / EU_433 433.875 MHz | values stated in the Meshtastic docs | published values |
| Meshtastic header, nonce, AES-CTR, protobuf schemas | field numbers read from github.com/meshtastic/protobufs (2026); encoder in the tests | self-consistency; nonce layout and header flags from the firmware's documented behaviour, unverified on air |
| PHY chain (SF7-12, CR, LDRO, implicit, inverted IQ) | the LoRa synthesiser (`synth.py`) | synthetic only (see the caveats at the top of `phy.py`) |

Known gaps: SF5/SF6 and 62.5 kHz bandwidth (Meshtastic VeryLongSlow) are not supported by the receiver chain;
Meshtastic PKI direct messages (channel hash 0, X25519) cannot be decrypted; LoRaWAN 1.1 FOpts encryption is not
undone; Rejoin requests are not parsed; the BW sweep of auto-try is not done (the channel IQ is already filtered to one
BW; use "Probe bandwidths"). The Meshtastic header fields `next_hop`/`relay_node` exist only in newer firmware.

## Using it

* **Packets tab**: list with filters (network, DevAddr, node id, CRC OK only, "parse despite CRC"). Selecting a packet
  (here or in the main table) shows: PHY (SNR, RSSI, CFO in Hz/ppm, timing offset STO in bins/µs, sampling-clock offset in
  ppm, preamble up-chirps, sync word -> network guess with its two symbol values (8·nibble), header checksum, CRC,
  Hamming corrections, symbol-error hints from weak peaks / uncorrectable codewords), the MAC layer, the payload, the hex
  view coloured by field (MAC / address / counter / encrypted / payload / MIC) and the raw symbols. The button *show
  Gray / Hamming / whitening stages* lists, per symbol block, raw → Gray → deinterleaved codeword → nibble.
* **Decode with other settings**: explicit/implicit header (+ length, CR, CRC), LDRO, and SF / inverted IQ (these two
  re-run the detector on the retained channel IQ of the packet; only the last 20 packets keep their IQ).
* **Auto-try**: sweeps explicit header × LDRO and implicit header × CR 4/5-4/8 × CRC × LDRO (the length is derived from
  the symbol count); with *also SF and inverted IQ* it additionally sweeps SF7-12 × normal/inverted on the stored IQ.
  Combinations with a valid CRC come first.
* **Keys tab**: LoRaWAN `DevAddr → NwkSKey/AppSKey`, `AppKey` (join request MIC; a join-accept that verifies with it
  decrypts and **derives NwkSKey/AppSKey automatically**, provided the matching join request was seen), Meshtastic
  channels `name + PSK` (base64 such as `AQ==`, or hex). The public default channels (every preset name with the default
  key) are always tried. Keys are stored only in the browser's localStorage and sent over the websocket to this server,
  which holds them in memory; they are never logged or written to disk, and never appear in packet exports or state
  messages (the state only lists the DevAddrs). Changing keys replays all stored packets (FCnt tracker and mesh view too).
* **Mesh view**: nodes (last heard, hops away, packets, packets/min, SNR, position, battery, node info) and the text log.
* **Receiver & presets**: Meshtastic region + preset + slot, LoRaWAN plan + channel + data rate -> *Tune receiver*
  sets frequency, BW, SF and sync word; PHY options: sync word, inverted IQ (conjugates the channel IQ before the
  detector), LDRO override, implicit header (length/CR/CRC; end of packet by energy).
* **Export**: `GET /lora/api/packets/<id>/export.json` (packet, analysis incl. stages), `.../payload.hex`,
  `.../iq.cu8` (channel-rate IQ of the packet scaled to 8 bits, rate in the file name), `GET /lora/api/debug/export.json`
  (all), `GET /lora/api/debug/presets` (Meshtastic presets/regions/slots and LoRaWAN plans as JSON).
* Demo mode: **867.5 MHz SF7** carries LoRaWAN uplinks with a valid MIC and encrypted payload (public demo keys:
  DevAddr `26011BEF`, NwkSKey `000102…0f`, AppSKey `101112…1f`, button *Add demo keys*); **869.525 MHz SF11 250 kHz sync
  0x2B** carries Meshtastic LongFast frames (default key; text, node info, position, telemetry from three nodes).

## Protocol additions (`/lora/ws`)

Client → server: `phy_options {iq_inverted, ldro, implicit}`, `debug_keys {lorawan:[{devaddr,nwk_skey,app_skey,
f_nwk_s_int_key?,s_nwk_s_int_key?,nwk_s_enc_key?}], app_keys:[{label,key}], mesh:[{name,psk}]}`, `debug_list`,
`debug_get {id, ignore_crc}`, `debug_decode {id, explicit, length, cr, crc, ldro, sf, inverted}`, `debug_autotry {id, iq}`,
`mesh_get`, `mesh_reset`. Server → client: `debug_list`, `debug_detail`, `debug_update`, `debug_decode`, `debug_autotry`, `mesh`;
every `packet` message carries `debug` (network, phy, lorawan | meshtastic, fields, summary) and `tau_bins` / `timing_rate`.

## Sources

* LoRaWAN L2 1.0.4 / 1.1 and Regional Parameters RP002 (LoRa Alliance) - MIC (B0/B1 blocks), encryption blocks, join, MAC
  commands, DevAddr/NetID, channel plans. Reimplemented from the specification text; no code taken.
* Meshtastic: https://meshtastic.org/docs/overview/radio-settings/ (presets, regions, default slot),
  https://meshtastic.org/docs/overview/encryption/ (AES-CTR, default key), and
  https://github.com/meshtastic/protobufs : `meshtastic/mesh.proto` (Data 1-10, Position, User, Routing, RouteDiscovery,
  NeighborInfo/Neighbor, HardwareModel), `meshtastic/mqtt.proto` (MapReport), `meshtastic/telemetry.proto` (Telemetry,
  DeviceMetrics, EnvironmentMetrics), `meshtastic/portnums.proto` (PortNum). The slot hash is djb2 over the channel name
  (default: the preset's display name) modulo the number of slots; it reproduces the published slots.
* Test data: lora-packet (anthonykirby/lora-packet, MIT) README example; RFC 4493; FIPS-197; NIST SP 800-38A.

## Reusing the code from the rtl433 port (`websdr/apps/ism/rtl433/`, not edited here)

The unported `lorawan` (lorawan.c), `elsys_ers` and `cotech_36_9231` devices need exactly:

* `from websdr.apps.lora import lorawan, crypto`; `lorawan.parse(phy_bytes, keys=KeyStore, tracker=FCntTracker)` for the full
  decode; `lorawan.parse_frame(bytes)` for structure only; `lorawan.verify_mic_10(nwk_skey, phy, devaddr, fcnt32, uplink)`;
  `lorawan.decrypt_frm_payload(app_skey, frm, devaddr, fcnt32, uplink)` -> bytes for an Elsys/Cotech payload parser;
  `lorawan.devaddr_info(addr)`; `crypto.aes_cmac / aes_ecb / aes_ctr`. All pure Python, no aiohttp/numpy.
* The rtl433 core has no LoRa demodulator. To feed it, run `dsp.ChannelFilter` + `dsp.Detector` (see `LoraApp._analyse`) on
  the same IQ, and hand each event's `decoded["payload_hex"]` to `lorawan.parse`; the detector's `sync_word` (0x34) tells
  LoRaWAN from other traffic. A thin `rtl433` "device" wrapper around that is the missing glue.
