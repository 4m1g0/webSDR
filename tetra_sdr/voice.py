"""Voice path: collect traffic bursts per talk-spurt, decode them with the ETSI codec, play and/or save them."""
from __future__ import annotations

import os
import queue
import shutil
import subprocess
import tempfile
import threading
import time
import wave
from pathlib import Path

import numpy as np

from . import codec

SPEECH_RATE = 8000
GAP_SECONDS = 0.8        # silence on a traffic channel that ends a talk-spurt


def write_wav(path: str | Path, pcm: np.ndarray, rate: int = SPEECH_RATE) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.astype("<i2").tobytes())


def normalise(pcm: np.ndarray) -> np.ndarray:
    peak = int(np.abs(pcm).max()) if len(pcm) else 0
    if 0 < peak < 12000:
        pcm = (pcm.astype(np.float32) * (24000 / peak)).astype(np.int16)
    return pcm


class Player:
    """Plays 8 kHz mono PCM. Uses `sounddevice` if installed, else the OS player; None if nothing is available."""

    def __init__(self):
        self.backend = None
        self._q: queue.Queue = queue.Queue()
        try:
            import sounddevice as sd  # optional dependency (pip install sounddevice)
            sd.query_devices()
            self._sd = sd
            self.backend = "sounddevice"
        except Exception:
            self._sd = None
            for name, cmd in (("paplay", ["paplay"]), ("aplay", ["aplay", "-q"]),
                              ("ffplay", ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet"]),
                              ("afplay", ["afplay"])):
                if shutil.which(name):
                    self.backend, self._cmd = name, cmd
                    break
            else:
                if os.name == "nt":
                    self.backend = "powershell"
        if self.backend:
            threading.Thread(target=self._worker, daemon=True).start()

    def play(self, pcm: np.ndarray) -> None:
        if self.backend and len(pcm):
            self._q.put(pcm)

    def drain(self) -> None:
        self._q.join()

    def _worker(self):
        while True:
            pcm = self._q.get()
            try:
                if self.backend == "sounddevice":
                    self._sd.play(pcm, SPEECH_RATE)
                    self._sd.wait()
                else:
                    with tempfile.TemporaryDirectory() as td:
                        f = Path(td) / "v.wav"
                        write_wav(f, pcm)
                        if self.backend == "powershell":
                            cmd = ["powershell", "-NoProfile", "-c",
                                   f"(New-Object Media.SoundPlayer '{f}').PlaySync()"]
                        else:
                            cmd = self._cmd + [str(f)]
                        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
            except Exception:
                pass
            finally:
                self._q.task_done()


class VoiceSink:
    """Receives type-4 traffic bursts from the decoder, groups them in talk-spurts and decodes them."""

    def __init__(self, play: bool = True, save_dir: str | None = None, on_message=print):
        self.speech = codec.SpeechDecoder()
        self.player = Player() if play else None
        self.save_dir = Path(save_dir) if save_dir else None
        if self.save_dir:
            self.save_dir.mkdir(parents=True, exist_ok=True)
        self.say = on_message
        self._open: dict = {}   # (timeslot, usage marker) -> [frames, last stream time, first stream time]
        self._jobs: queue.Queue = queue.Queue()
        self._n = 0
        threading.Thread(target=self._worker, daemon=True).start()
        if play and not self.player.backend and not save_dir:
            self.say("No audio backend found (install pulseaudio-utils/alsa-utils, or `pip install sounddevice`); "
                     "use --save-audio DIR to keep the calls as WAV files.")

    def frame(self, key, type4: np.ndarray, t: float) -> None:
        self.tick(t)
        slot = self._open.setdefault(key, [[], t, t])
        slot[0].append(type4)
        slot[1] = t

    def tick(self, t: float) -> None:
        for key in [k for k, v in self._open.items() if t - v[1] > GAP_SECONDS]:
            self._close(key)

    def finish(self) -> None:
        for key in list(self._open):
            self._close(key)
        self._jobs.join()
        if self.player:
            self.player.drain()

    def _close(self, key) -> None:
        frames, _, first = self._open.pop(key)
        if len(frames) >= 4:  # ignore blips shorter than ~0.2 s
            self._jobs.put((key, frames, first))

    def _worker(self):
        while True:
            key, frames, first = self._jobs.get()
            try:
                pcm, bad = self.speech.decode(frames)
                secs = len(pcm) / SPEECH_RATE
                if bad > 0.5:
                    self.say(f"voice TN{key[0]} usage {key[1]}: {secs:.1f} s, {bad:.0%} bad frames "
                             f"- encrypted or too weak to decode")
                else:
                    self._n += 1
                    note = f"voice TN{key[0]} usage {key[1]}: {secs:.1f} s ({bad:.0%} bad frames)"
                    if self.save_dir:
                        f = self.save_dir / f"{time.strftime('%Y%m%d-%H%M%S')}_{self._n:03d}_ts{key[0]}.wav"
                        write_wav(f, normalise(pcm))
                        note += f" -> {f.name}"
                    self.say(note)
                    if self.player:
                        self.player.play(normalise(pcm))
            except Exception as e:  # keep the radio running whatever happens to one call
                self.say(f"voice decoding failed: {e}")
            finally:
                self._jobs.task_done()
