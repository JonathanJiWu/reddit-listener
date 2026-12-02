"""The text-to-speech engine interface.

Every engine turns one piece of text into mono float32 samples in [-1, 1] at its own
`sample_rate`. Engines are free and local: Kokoro (neural, best quality), espeak-ng
(robotic but tiny) and a tone generator for tests. `listener.tts.get_engine()` picks one.
"""

from __future__ import annotations

import importlib.metadata
from abc import ABC, abstractmethod
from collections.abc import Mapping

import numpy as np

SPEED_RANGE = (0.5, 2.0)


class TTSError(RuntimeError):
    """An engine could not be loaded, was misconfigured, or failed to synthesize."""


class TTSEngine(ABC):
    """Base class for speech engines.

    Subclasses set `name` and `sample_rate` and implement `voices()`, `default_voices()`
    and `synthesize()`. They must be safe to call from several threads.
    """

    name: str = "base"
    sample_rate: int = 24000

    @abstractmethod
    def voices(self) -> list[str]:
        """Voice names accepted by `synthesize()`."""

    @abstractmethod
    def default_voices(self) -> dict[str, str]:
        """The default voice for each speaker role: keys narrator, host_a and host_b."""

    @abstractmethod
    def synthesize(self, text: str, voice: str | None = None, speed: float = 1.0) -> np.ndarray:
        """Speak `text` and return mono float32 samples in [-1, 1] at `sample_rate`.

        Blank text gives an empty array. `voice=None` means the narrator's default voice.
        `speed` is a rate multiplier between 0.5 and 2.0.
        """

    def fingerprint(self) -> str:
        """Everything about the engine that changes its output, for cache keys."""
        return f"{self.name}|sr={self.sample_rate}"

    # Helpers shared by the engines -------------------------------------------------

    def voice_for(self, speaker: str, overrides: Mapping[str, str] | None = None) -> str:
        """The voice to use for a speaker role: an override, else the engine's default."""
        if overrides and overrides.get(speaker):
            return overrides[speaker]
        defaults = self.default_voices()
        return defaults.get(speaker) or defaults["narrator"]

    def check_voice(self, voice: str | None) -> str:
        """Return a valid voice name (the narrator default for None), or raise TTSError."""
        if voice is None or voice == "":
            return self.default_voices()["narrator"]
        available = self.voices()
        if voice not in available:
            shown = ", ".join(available[:30]) + (", …" if len(available) > 30 else "")
            raise TTSError(f"Unknown {self.name} voice {voice!r}. Available voices: {shown}")
        return voice

    @staticmethod
    def check_speed(speed: float) -> float:
        try:
            value = float(speed)
        except (TypeError, ValueError):
            raise TTSError(f"Speed must be a number, got {speed!r}") from None
        low, high = SPEED_RANGE
        if not low <= value <= high:
            raise TTSError(f"Speed must be between {low} and {high}, got {value}")
        return value

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self.name} {self.sample_rate} Hz>"


def as_mono_float32(samples: object) -> np.ndarray:
    """Coerce engine output to a 1-D float32 array in [-1, 1] with no NaN or inf."""
    audio = np.asarray(samples, dtype=np.float32)
    if audio.ndim > 1:
        # (frames, channels) or (channels, frames): average the shorter axis away.
        axis = 1 if audio.shape[0] >= audio.shape[-1] else 0
        audio = audio.mean(axis=axis)
    audio = np.nan_to_num(audio.reshape(-1), nan=0.0, posinf=0.0, neginf=0.0)
    return np.clip(audio, -1.0, 1.0).astype(np.float32, copy=False)


def package_version(name: str) -> str:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return "none"
