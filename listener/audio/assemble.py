"""Render an EpisodeSpec into a loudness-normalized MP3 with chapters and a synced transcript.

    result = render_episode(spec, out_dir, engine=get_engine(), cache_dir=settings.tts_cache_dir)

Each sentence is normalized for speech, synthesized (or read from the cache) and placed
on a timeline with pauses: about 250 ms between sentences, 600 ms between segments and
1.2 s at chapter breaks, with a chime there and at both ends when `spec.chime` is set.
Sentence and chapter times come from exact sample offsets, so the transcript stays in
sync. The timeline is written as a WAV, normalized to -16 LUFS / -1.5 dBTP with
two-pass loudnorm and encoded as a mono 44.1 kHz MP3 with ID3 chapter frames, next to
`<basename>.vtt` and `<basename>.chapters.json`.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from listener.audio.chime import chime
from listener.audio.ffmpeg import measure_loudness, normalize_and_encode
from listener.audio.tags import write_id3
from listener.audio.transcript import build_chapters_json, build_vtt
from listener.audio.types import ChapterMark, EpisodeResult, EpisodeSpec, SentenceTiming
from listener.audio.wav import quantize, read_wav, wav_bytes, write_wav
from listener.tts.base import TTSEngine, as_mono_float32
from listener.tts.speech import normalize_for_speech, split_for_synthesis

log = logging.getLogger(__name__)

Progress = Callable[[int, int, str], None]

CACHE_VERSION = "1"        # bump when the cached audio format or its meaning changes
LEAD_IN_S = 0.30
LEAD_OUT_S = 0.60
AFTER_INTRO_CHIME_S = 0.50
BEFORE_OUTRO_CHIME_S = 0.80
SENTENCE_PAUSE_S = 0.25
SEGMENT_PAUSE_S = 0.60
CHAPTER_PAUSE_S = 1.20      # split around the chapter chime
MAX_CHUNK_CHARS = 400       # longer sentences are synthesized in pieces
SPEECH_RMS_DBFS = -20.0     # speech level before loudnorm, so the chimes sit below it
MP3_SAMPLE_RATE = 44100


# --- Synthesis cache --------------------------------------------------------------------------

class SynthesisCache:
    """Synthesized audio on disk, keyed by sha256(fingerprint, voice, speed, text).

    Entries are 16-bit WAVs at the engine's sample rate. Fresh audio is rounded to 16 bits
    before use, so a render from the cache is identical to the first one.
    """

    def __init__(self, root: Path, engine: TTSEngine):
        self.root = Path(root)
        self.engine = engine
        self.fingerprint = engine.fingerprint()
        self.hits = 0
        self.misses = 0

    def key(self, text: str, voice: str, speed: float) -> str:
        h = hashlib.sha256()
        for part in (CACHE_VERSION, self.fingerprint, voice, f"{speed:.4f}", text):
            h.update(part.encode("utf-8"))
            h.update(b"\x00")
        return h.hexdigest()

    def path(self, key: str) -> Path:
        return self.root / key[:2] / f"{key}.wav"

    def get(self, text: str, voice: str, speed: float) -> np.ndarray:
        path = self.path(self.key(text, voice, speed))
        if path.is_file():
            try:
                samples, rate = read_wav(path)
                if rate == self.engine.sample_rate:
                    self.hits += 1
                    return samples
            except (OSError, ValueError):
                pass  # unreadable entry: synthesize again and overwrite it
        self.misses += 1
        audio = quantize(as_mono_float32(self.engine.synthesize(text, voice, speed)))
        _atomic_write(path, wav_bytes(audio, self.engine.sample_rate))
        return audio


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(tmp, 0o644)  # mkstemp makes 0600 files; outputs are served by the web app
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _atomic_write_text(path: Path, text: str) -> None:
    _atomic_write(path, text.encode("utf-8"))


# --- Audio helpers ------------------------------------------------------------------------------

def trim_silence(audio: np.ndarray, sample_rate: int, *, rel_db: float = -45.0,
                 floor: float = 3e-4, pad_s: float = 0.015) -> np.ndarray:
    """Cut leading and trailing near-silence, keeping a short pad."""
    if len(audio) == 0:
        return audio
    peak = float(np.max(np.abs(audio)))
    if peak <= floor:
        return audio[:0]
    loud = np.flatnonzero(np.abs(audio) > max(floor, peak * 10 ** (rel_db / 20)))
    pad = int(pad_s * sample_rate)
    return audio[max(0, loud[0] - pad):min(len(audio), loud[-1] + pad + 1)]


def fade_edges(audio: np.ndarray, sample_rate: int, fade_s: float = 0.004) -> np.ndarray:
    n = min(len(audio) // 2, int(fade_s * sample_rate))
    if n <= 0:
        return audio
    audio = audio.copy()
    ramp = (0.5 - 0.5 * np.cos(np.pi * np.arange(n) / n)).astype(np.float32)
    audio[:n] *= ramp
    audio[-n:] *= ramp[::-1]
    return audio


def _active_rms(pieces: list[np.ndarray], sample_rate: int) -> float:
    """RMS of the speech over 20 ms frames that are not near silence."""
    frame = max(1, int(0.02 * sample_rate))
    powers = []
    for piece in pieces:
        usable = len(piece) // frame * frame
        if usable:
            powers.append((piece[:usable].astype(np.float64) ** 2).reshape(-1, frame).mean(axis=1))
    if not powers:
        return 0.0
    power = np.concatenate(powers)
    gate = power.max() * 10 ** (-45 / 10)
    active = power[power > gate]
    return float(np.sqrt(active.mean())) if len(active) else 0.0


@dataclass
class _Timeline:
    sample_rate: int
    items: list[tuple[str, int | np.ndarray]] = field(default_factory=list)
    length: int = 0

    def silence(self, seconds: float) -> None:
        n = int(round(max(0.0, seconds) * self.sample_rate))
        if n:
            self.items.append(("silence", n))
            self.length += n

    def add(self, kind: str, audio: np.ndarray) -> tuple[int, int]:
        start = self.length
        if len(audio):
            self.items.append((kind, audio))
            self.length += len(audio)
        return start, self.length

    def render(self, speech_gain: float) -> np.ndarray:
        out = np.zeros(self.length, dtype=np.float32)
        pos = 0
        for kind, item in self.items:
            if isinstance(item, int):
                pos += item
                continue
            out[pos:pos + len(item)] = item * speech_gain if kind == "speech" else item
            pos += len(item)
        return out


# --- Rendering ----------------------------------------------------------------------------------

@dataclass
class _Line:
    chapter_id: str
    segment_id: str
    speaker: str
    sentence_id: str
    text: str
    spoken: str


def _validate_basename(basename: str) -> str:
    if not basename or basename in (".", "..") or re.search(r"[/\\\x00]", basename):
        raise ValueError(f"basename must be a plain file name, got {basename!r}")
    return basename


def _resolve_voices(spec: EpisodeSpec, engine: TTSEngine) -> dict[str, str]:
    voices: dict[str, str] = {}
    for chapter in spec.chapters:
        for segment in chapter.segments:
            if segment.speaker not in voices:
                voices[segment.speaker] = engine.check_voice(engine.voice_for(segment.speaker, spec.voices))
    return voices


def render_episode(spec: EpisodeSpec, out_dir: Path, *, engine: TTSEngine, cache_dir: Path,
                   progress: Progress | None = None, bitrate: str = "96k",
                   basename: str = "episode") -> EpisodeResult:
    """Synthesize, assemble, normalize and encode an episode. See the module docstring.

    Raises ValueError for an episode with nothing to say, TTSError if the engine fails
    and AudioError if ffmpeg is missing or fails. Outputs are written atomically.
    """
    out_dir = Path(out_dir)
    basename = _validate_basename(basename)
    out_dir.mkdir(parents=True, exist_ok=True)
    speed = engine.check_speed(spec.speed)
    voices = _resolve_voices(spec, engine)
    sr = engine.sample_rate
    cache = SynthesisCache(Path(cache_dir), engine)

    lines = [
        _Line(chapter.id, segment.id, segment.speaker, sentence.id, sentence.text,
              normalize_for_speech(sentence.speak if (sentence.speak or "").strip() else sentence.text,
                                   spec.lexicon))
        for chapter in spec.chapters for segment in chapter.segments for sentence in segment.sentences
    ]
    if not any(line.spoken for line in lines):
        raise ValueError("The episode has nothing to say: no sentence has speakable text")
    chapter_has_speech = []
    index = 0
    for chapter in spec.chapters:
        count = sum(len(segment.sentences) for segment in chapter.segments)
        chapter_has_speech.append(any(line.spoken for line in lines[index:index + count]))
        index += count

    total = len(lines)
    timeline = _Timeline(sr)
    timings: list[SentenceTiming] = []
    marks: list[list] = []  # [id, title, start sample]
    speech: list[np.ndarray] = []
    pause_scale = 1.0 / speed

    timeline.silence(LEAD_IN_S)
    pending = 0.0
    if spec.chime:
        timeline.add("chime", chime(sr, "intro"))
        pending = AFTER_INTRO_CHIME_S

    done = 0
    for chapter, has_speech in zip(spec.chapters, chapter_has_speech):
        if has_speech:
            if marks:
                timeline.silence(CHAPTER_PAUSE_S / 2)
                start = timeline.length
                if spec.chime:
                    timeline.add("chime", chime(sr, "chapter"))
                pending = CHAPTER_PAUSE_S / 2
            else:
                start = 0
            marks.append([chapter.id, chapter.title, start])
        spoken_in_chapter = False
        for segment in chapter.segments:
            if spoken_in_chapter:
                pending = max(pending, SEGMENT_PAUSE_S * pause_scale)
            voice = voices[segment.speaker]
            for sentence in segment.sentences:
                line = lines[done]
                audio = _synthesize_line(line.spoken, voice, speed, cache, sr) if line.spoken else None
                if audio is not None and len(audio):
                    timeline.silence(pending)
                    pending = 0.0
                    start, end = timeline.add("speech", audio)
                    speech.append(audio)
                    spoken_in_chapter = True
                    pending = SENTENCE_PAUSE_S * pause_scale
                else:
                    start = end = timeline.length
                timings.append(SentenceTiming(sentence.id, chapter.id, segment.id, segment.speaker,
                                              start / sr, end / sr, sentence.text))
                done += 1
                if progress:
                    label = (line.spoken or line.text)[:60]
                    progress(done, total, f"Voicing sentence {done} of {total}: {label}")

    if spec.chime:
        timeline.silence(BEFORE_OUTRO_CHIME_S)
        timeline.add("chime", chime(sr, "outro"))
    timeline.silence(LEAD_OUT_S)

    duration = timeline.length / sr
    chapters = [
        ChapterMark(mark[0], mark[1], mark[2] / sr,
                    (marks[i + 1][2] if i + 1 < len(marks) else timeline.length) / sr)
        for i, mark in enumerate(marks)
    ]

    rms = _active_rms(speech, sr)
    gain = 10 ** (SPEECH_RMS_DBFS / 20) / rms if rms > 0 else 1.0
    peak = max((float(np.max(np.abs(a))) for a in speech), default=0.0)
    if peak * gain > 0.97:
        gain = 0.97 / peak
    mix = timeline.render(gain)

    mp3_path = out_dir / f"{basename}.mp3"
    vtt_path = out_dir / f"{basename}.vtt"
    chapters_path = out_dir / f"{basename}.chapters.json"
    tmp_wav = out_dir / f".{basename}.render.wav"
    tmp_mp3 = out_dir / f".{basename}.render.mp3"
    try:
        write_wav(tmp_wav, mix, sr)
        del mix
        if progress:
            progress(total, total, "Normalizing loudness and encoding MP3")
        report = normalize_and_encode(tmp_wav, tmp_mp3, bitrate=bitrate, sample_rate=MP3_SAMPLE_RATE)
        log.debug("loudnorm report: %s", report)
        loudness = report.get("final") or measure_loudness(tmp_mp3)  # measured on the encoded MP3
        if report.get("mode") == "volume":
            log.warning("loudnorm would not run in linear mode; applied a plain gain instead")
        write_id3(tmp_mp3, title=spec.title, artist=spec.artist, album=spec.album,
                  comment=spec.comment or spec.description, chapters=chapters, duration_s=duration,
                  encoder=f"Reddit Listener ({engine.name})")
        os.replace(tmp_mp3, mp3_path)
    finally:
        for tmp in (tmp_wav, tmp_mp3):
            try:
                tmp.unlink()
            except FileNotFoundError:
                pass

    _atomic_write_text(vtt_path, build_vtt(timings))
    chapters_doc = build_chapters_json(chapters, title=spec.title, author=spec.artist,
                                       podcast_name=spec.album, file_name=mp3_path.name)
    _atomic_write_text(chapters_path, json.dumps(chapters_doc, ensure_ascii=False, indent=2) + "\n")

    return EpisodeResult(
        audio_path=mp3_path,
        duration_s=duration,
        size_bytes=mp3_path.stat().st_size,
        mime="audio/mpeg",
        chapters=chapters,
        sentences=timings,
        vtt_path=vtt_path,
        chapters_json_path=chapters_path,
        engine=engine.name,
        voices=voices,
        loudness_lufs=loudness.integrated,
        true_peak_db=loudness.true_peak,
        cache_hits=cache.hits,
        cache_misses=cache.misses,
    )


def _synthesize_line(text: str, voice: str, speed: float, cache: SynthesisCache,
                     sample_rate: int) -> np.ndarray:
    """One sentence: long ones are synthesized in pieces and joined with short pauses."""
    parts: list[np.ndarray] = []
    for piece, pause in split_for_synthesis(text, MAX_CHUNK_CHARS):
        audio = trim_silence(cache.get(piece, voice, speed), sample_rate)
        if len(audio):
            parts.append(fade_edges(audio, sample_rate))
            if pause:
                parts.append(np.zeros(int(round(pause / speed * sample_rate)), dtype=np.float32))
    while parts and not np.any(parts[-1]):
        parts.pop()  # no pause after the last piece
    return np.concatenate(parts) if parts else np.zeros(0, dtype=np.float32)
