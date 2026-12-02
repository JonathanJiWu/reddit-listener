"""The contract between the writing pipeline and audio production.

The pipeline turns a listening script into an `EpisodeSpec` (placeholders already rendered
for speech), and `listener.audio.assemble.render_episode()` turns that into an MP3 with
chapters and a sentence-level transcript.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

SPEAKERS = ("narrator", "host_a", "host_b")


@dataclass
class SpokenSentence:
    id: str  # stable sentence id from the script, e.g. "s14"
    text: str  # what the transcript shows
    speak: str  # what to synthesize, before generic speech normalization


@dataclass
class SpokenSegment:
    id: str
    speaker: str  # one of SPEAKERS
    sentences: list[SpokenSentence]


@dataclass
class SpokenChapter:
    id: str
    title: str
    segments: list[SpokenSegment]


@dataclass
class EpisodeSpec:
    title: str
    description: str
    chapters: list[SpokenChapter]
    voices: dict[str, str] = field(default_factory=dict)  # speaker -> engine voice name
    speed: float = 1.0
    chime: bool = True  # short generated chime at the start, between chapters and at the end
    lexicon: dict[str, str] = field(default_factory=dict)  # extra pronunciations: term -> spoken form
    artist: str = "Reddit Listener"
    album: str = "Reddit Listener"
    comment: str = ""  # e.g. the thread URL; written to the ID3 COMM frame


@dataclass
class SentenceTiming:
    id: str
    chapter_id: str
    segment_id: str
    speaker: str
    start: float  # seconds
    end: float
    text: str


@dataclass
class ChapterMark:
    id: str
    title: str
    start: float
    end: float


@dataclass
class EpisodeResult:
    audio_path: Path
    duration_s: float
    size_bytes: int
    mime: str
    chapters: list[ChapterMark]
    sentences: list[SentenceTiming]
    vtt_path: Path
    chapters_json_path: Path
    engine: str
    voices: dict[str, str]
    loudness_lufs: float | None = None
    true_peak_db: float | None = None
    cache_hits: int = 0
    cache_misses: int = 0
