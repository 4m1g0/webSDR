# Transcribed messages to a Telegram channel

Every transmission that Whisper transcribes (scanner, TETRA calls, and DMR calls when their voice can be decoded) can be sent to a channel
of yours: the audio as a **voice message** and, under it, the frequency, the time and the **text**.

## Setting it up
1. In Telegram talk to **@BotFather**, `/newbot`, and copy the token it gives you.
2. Add the bot to your channel as an **administrator** allowed to post messages.
3. In WebSDR press **✈** (top right), paste the token and write the channel: `@name`, its `t.me/name` link or, for a private channel,
   its numeric id (`-100...`; forward a message of the channel to a bot such as @userinfobot to learn it). Invitation links do not work.
4. Save, *Send a test*, tick **Send to Telegram** and save.

Whisper has to be on in the scanner (it is by default) or in the TETRA tab; the scanner has to be running, or the TETRA/DMR tab receiving.

## What is sent
* Only new transcriptions with text: not what was discarded as noise, not recordings older than one hour, never encrypted calls, and each
  one once. You can choose the sources, a minimum confidence and words of which at least one must appear (accents and case do not matter).
* Texts that do not fit under a voice message (1024 characters) follow as an answer to it.
* `ffmpeg` makes the voice messages; without it, or if the chat does not admit them, the WAV is sent as a file.
* Telegram admits about 20 messages a minute per channel, so they go one every 3 s; up to 50 wait and then the oldest are dropped. Without a network each one
  is retried for about a minute. The ✈ button shows a red dot and the reason when something fails.

## Privacy
The token is stored in `~/.config/websdr/telegram.json`, readable only by you, and is never shown again by the interface. Audio and text
leave this computer for Telegram's servers only while this is on. In many countries disclosing communications that are not addressed
to you is an offence even if they are not encrypted: use a private channel and send only what you may.

API: `GET/POST /api/telegram`, `POST /api/telegram/test`. `WEBSDR_TELEGRAM_API` changes the server (self-hosted Bot API).
