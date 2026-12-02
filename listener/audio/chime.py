"""Short generated chimes for the start, chapter breaks and end of an episode.

Bell-like notes (a few sine partials with exponential decay) on a C major chord: a rising
arpeggio for the intro, a soft two-note figure between chapters and a falling one for the
outro. Royalty-free by construction, and deterministic.
"""

from __future__ import annotations

import numpy as np

CHIME_KINDS = ("intro", "chapter", "outro")
PEAK_DBFS = -18.0
MAX_SECONDS = 1.2

# (onset in seconds, frequency in Hz, relative level)
_NOTES = {
    "intro": ((0.00, 523.25, 0.85), (0.12, 659.25, 0.85), (0.24, 783.99, 1.0)),   # C5 E5 G5
    "chapter": ((0.00, 783.99, 0.8), (0.14, 1046.50, 1.0)),                     # G5 C6
    "outro": ((0.00, 783.99, 1.0), (0.13, 659.25, 0.9), (0.26, 523.25, 0.9)),    # G5 E5 C5
}
_LENGTHS = {"intro": 1.1, "chapter": 0.9, "outro": 1.2}
# (frequency multiple, amplitude, decay time constant in seconds): the slightly
# inharmonic upper partial gives a bell colour and dies away first.
_PARTIALS = ((1.0, 1.0, 0.32), (2.0, 0.30, 0.18), (3.0, 0.10, 0.10), (4.16, 0.05, 0.06))


def chime(sample_rate: int, kind: str = "intro") -> np.ndarray:
    """A mono float32 chime of at most 1.2 s with its peak at about -18 dBFS."""
    if kind not in _NOTES:
        raise ValueError(f"Unknown chime kind {kind!r}; choose one of {', '.join(CHIME_KINDS)}")
    sr = int(sample_rate)
    n = int(round(min(_LENGTHS[kind], MAX_SECONDS) * sr))
    t = np.arange(n, dtype=np.float64) / sr
    out = np.zeros(n, dtype=np.float64)
    nyquist = 0.45 * sr
    for onset, freq, level in _NOTES[kind]:
        tt = t - onset
        active = tt >= 0
        tt = np.where(active, tt, 0.0)
        attack = 1.0 - np.exp(-tt / 0.004)  # 4 ms soft attack, no click
        note = np.zeros(n, dtype=np.float64)
        for multiple, amp, tau in _PARTIALS:
            f = freq * multiple
            if f < nyquist:
                note += amp * np.sin(2 * np.pi * f * tt) * np.exp(-tt / tau)
        out += np.where(active, level * attack * note, 0.0)
    fade = min(n, int(0.08 * sr))  # make sure it ends exactly at silence
    if fade:
        out[-fade:] *= 0.5 + 0.5 * np.cos(np.pi * np.arange(fade) / fade)
    peak = float(np.max(np.abs(out))) if n else 0.0
    if peak > 0:
        out *= 10 ** (PEAK_DBFS / 20) / peak
    return out.astype(np.float32)
