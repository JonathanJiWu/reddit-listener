"""espeak-ng (or classic espeak) through its command-line program.

Robotic, but tiny, fast and available from every package manager. Text goes in on stdin
and a WAV comes back on stdout.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import threading

import numpy as np

from listener.audio.wav import parse_wav_bytes, resample_linear
from listener.tts.base import TTSEngine, TTSError, as_mono_float32

BINARIES = ("espeak-ng", "espeak")
_VOICE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_./-]*(?:\+[A-Za-z0-9_-]+)?$")


def find_espeak() -> str | None:
    for name in BINARIES:
        path = shutil.which(name)
        if path:
            return path
    return None


class EspeakEngine(TTSEngine):
    name = "espeak"
    sample_rate = 22050  # what espeak-ng produces; other rates are resampled to this
    WORDS_PER_MINUTE = 165  # at speed 1.0 (espeak's own default of 175 is a little brisk)
    DEFAULT_VOICES = {"narrator": "en-us", "host_a": "en-us+f3", "host_b": "en-us+m3"}

    def __init__(self, binary: str | None = None, *, timeout: float = 120.0):
        self.binary = binary or find_espeak()
        if not self.binary:
            raise TTSError("espeak-ng is not installed (looked for `espeak-ng` and `espeak` on PATH). "
                           "Install it with your package manager, e.g. `apt install espeak-ng` or "
                           "`brew install espeak-ng`.")
        self.timeout = timeout
        self._lock = threading.Lock()
        self._voices: list[str] | None = None
        self._version: str | None = None

    @classmethod
    def available(cls) -> bool:
        return find_espeak() is not None

    def _run(self, args: list[str], data: bytes | None = None) -> subprocess.CompletedProcess:
        try:
            return subprocess.run([self.binary, *args], input=data, capture_output=True,
                                  timeout=self.timeout, check=False)
        except FileNotFoundError as exc:
            raise TTSError(f"espeak binary {self.binary!r} not found") from exc
        except subprocess.TimeoutExpired as exc:
            raise TTSError(f"espeak timed out after {self.timeout:.0f} s") from exc

    def version(self) -> str:
        with self._lock:
            if self._version is None:
                try:
                    out = self._run(["--version"]).stdout.decode("utf-8", "replace").strip()
                except TTSError:
                    out = ""
                self._version = out.splitlines()[0] if out else "unknown"
            return self._version

    def voices(self) -> list[str]:
        with self._lock:
            if self._voices is None:
                names: set[str] = set(self.DEFAULT_VOICES.values())
                try:
                    proc = self._run(["--voices"])
                    for line in proc.stdout.decode("utf-8", "replace").splitlines()[1:]:
                        parts = line.split()
                        # Pty Language Age/Gender VoiceName File [Other languages]
                        if len(parts) >= 2 and _VOICE_RE.match(parts[1]):
                            names.add(parts[1])
                except TTSError:
                    pass
                self._voices = sorted(names)
            return list(self._voices)

    def default_voices(self) -> dict[str, str]:
        return dict(self.DEFAULT_VOICES)

    def check_voice(self, voice: str | None) -> str:
        if not voice:
            return self.default_voices()["narrator"]
        if not _VOICE_RE.match(voice):
            raise TTSError(f"Invalid espeak voice name {voice!r}")
        base = voice.split("+", 1)[0]
        known = {v.split("+", 1)[0].lower() for v in self.voices()}
        if base.lower() not in known:
            raise TTSError(f"Unknown espeak voice {voice!r}. Available languages: {', '.join(sorted(known))}")
        return voice

    def synthesize(self, text: str, voice: str | None = None, speed: float = 1.0) -> np.ndarray:
        text = (text or "").strip()
        voice = self.check_voice(voice)
        speed = self.check_speed(speed)
        if not text:
            return np.zeros(0, dtype=np.float32)
        wpm = int(round(self.WORDS_PER_MINUTE * speed))
        # -b 1: UTF-8 input. --stdin keeps arbitrary text out of argv.
        proc = self._run(["-v", voice, "-s", str(wpm), "-b", "1", "--stdout", "--stdin"],
                         text.encode("utf-8"))
        if proc.returncode != 0 or not proc.stdout:
            err = proc.stderr.decode("utf-8", "replace").strip()[-300:]
            raise TTSError(f"espeak failed (exit {proc.returncode}): {err or 'no audio produced'}")
        try:
            samples, rate = parse_wav_bytes(proc.stdout)
        except ValueError as exc:
            raise TTSError(f"espeak produced an unreadable WAV: {exc}") from exc
        if rate != self.sample_rate:
            samples = resample_linear(samples, rate, self.sample_rate)
        return as_mono_float32(samples)

    def fingerprint(self) -> str:
        return f"espeak|{self.version()}|wpm={self.WORDS_PER_MINUTE}|sr={self.sample_rate}"
