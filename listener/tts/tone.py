"""A deterministic stand-in for speech: one harmonic tone burst per word.

No model, no randomness and very fast, so tests can render whole episodes in a fraction
of a second. Duration is exactly proportional to the word count: 150 words per minute at
speed 1.0. The bursts have a voice-like pitch, syllable humps and sentence intonation,
which keeps loudness measurement meaningful.
"""

from __future__ import annotations

import re
import zlib

import numpy as np

from listener.tts.base import TTSEngine

_WORD_RE = re.compile(r"[^\W_]+(?:['’][^\W_]+)*")
_PARTIALS = ((1.0, 1.0), (2.0, 0.5), (3.0, 0.28), (4.0, 0.12), (5.0, 0.06))


class ToneEngine(TTSEngine):
    name = "tone"
    sample_rate = 24000
    WORDS_PER_MINUTE = 150.0
    VOICES = {"tone-low": 110.0, "tone-mid": 165.0, "tone-high": 220.0}  # base pitch in Hz
    DEFAULT_VOICES = {"narrator": "tone-mid", "host_a": "tone-high", "host_b": "tone-low"}

    def __init__(self, sample_rate: int = 24000):
        self.sample_rate = int(sample_rate)

    def voices(self) -> list[str]:
        return sorted(self.VOICES)

    def default_voices(self) -> dict[str, str]:
        return dict(self.DEFAULT_VOICES)

    @classmethod
    def word_count(cls, text: str) -> int:
        return len(_WORD_RE.findall(text or ""))

    def duration_for(self, text: str, speed: float = 1.0) -> float:
        """Seconds of audio `synthesize()` returns for this text."""
        return self.word_count(text) * 60.0 / (self.WORDS_PER_MINUTE * speed)

    def synthesize(self, text: str, voice: str | None = None, speed: float = 1.0) -> np.ndarray:
        voice = self.check_voice(voice)
        speed = self.check_speed(speed)
        words = _WORD_RE.findall(text or "")
        if not words:
            return np.zeros(0, dtype=np.float32)
        sr = self.sample_rate
        slot = int(round(sr * 60.0 / (self.WORDS_PER_MINUTE * speed)))
        out = np.zeros(slot * len(words), dtype=np.float32)
        base = self.VOICES[voice]
        question = text.rstrip().endswith("?")
        nyquist = 0.45 * sr
        for i, word in enumerate(words):
            h = zlib.crc32(word.lower().encode("utf-8")) / 0xFFFFFFFF  # stable across runs
            burst = int(slot * min(0.85, 0.5 + 0.04 * len(word)))
            t = np.arange(burst, dtype=np.float64) / sr
            frac = t / (burst / sr)
            # Pitch: per-word variation, a gentle fall across the sentence, a final fall
            # (or rise for a question), and a little vibrato.
            f0 = base * (0.94 + 0.12 * h) * (1.0 - 0.08 * i / max(1, len(words) - 1))
            if i == len(words) - 1:
                f0 = f0 * (1.0 + (0.18 if question else -0.12) * frac)
            f0 = f0 * (1.0 + 0.012 * np.sin(2 * np.pi * 5.0 * t))
            phase = 2 * np.pi * np.cumsum(f0) / sr
            wave = np.zeros(burst, dtype=np.float64)
            for k, amp in _PARTIALS:
                if np.max(f0) * k < nyquist:
                    wave += amp * np.sin(k * phase)
            syllables = max(1, round(len(word) / 3))
            env = 0.55 + 0.45 * np.sin(np.pi * syllables * frac) ** 2
            attack, release = int(0.012 * sr), int(0.03 * sr)
            env[:attack] *= 0.5 - 0.5 * np.cos(np.pi * np.arange(attack) / max(1, attack))
            env[-release:] *= 0.5 + 0.5 * np.cos(np.pi * np.arange(release) / max(1, release))
            out[i * slot:i * slot + burst] = (0.3 * env * wave).astype(np.float32)
        return np.clip(out, -1.0, 1.0)

    def fingerprint(self) -> str:
        return f"tone|v1|wpm={self.WORDS_PER_MINUTE:g}|sr={self.sample_rate}"
