"""Glue between a digest and audio: script → `EpisodeSpec` → MP3 with chapters and transcript."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from listener.audio.types import EpisodeResult, EpisodeSpec, SpokenChapter, SpokenSegment, SpokenSentence
from listener.config import Settings
from listener.pipeline.render import SpeechState, render_text
from listener.schemas import DigestDoc

AudioProgress = Callable[[int, int, str], None]  # (done, total, message)


def episode_title(doc: DigestDoc) -> str:
    return doc.thread.title.strip() or f"r/{doc.thread.subreddit} discussion"


def episode_description(doc: DigestDoc) -> str:
    kind = "An automatic" if doc.engine == "heuristic" else "An AI-generated"
    parts = [f"{kind} digest of a discussion on r/{doc.thread.subreddit}.", doc.coverage_note]
    if doc.tldr:
        parts.append(" ".join(render_text(s, doc, "plain") for s in doc.tldr))
    parts.append(f"Original thread: {doc.thread.url}")
    return " ".join(p for p in parts if p)


def episode_spec(doc: DigestDoc, *, voices: dict[str, str] | None = None, speed: float = 1.0,
                 chime: bool = True) -> EpisodeSpec:
    """Render the script's placeholders: plain text for the transcript, speech for synthesis."""
    if doc.script is None:
        raise ValueError("This digest has no listening script yet.")
    state = SpeechState()  # one state for the whole episode, so "a commenter mentioned earlier" works
    chapters = []
    for chapter in doc.script.chapters:
        segments = []
        for segment in chapter.segments:
            sentences = [SpokenSentence(id=s.id, text=render_text(s, doc, "plain"),
                                        speak=render_text(s, doc, "speech", state)) for s in segment.sentences]
            if sentences:
                segments.append(SpokenSegment(id=segment.id, speaker=segment.speaker, sentences=sentences))
        if segments:
            chapters.append(SpokenChapter(id=chapter.id, title=chapter.title, segments=segments))
    return EpisodeSpec(title=episode_title(doc), description=episode_description(doc), chapters=chapters,
                       voices=dict(voices or {}), speed=speed, chime=chime, comment=doc.thread.url)


def render_digest_audio(doc: DigestDoc, out_dir: Path, settings: Settings, *,
                        progress: AudioProgress | None = None, engine=None) -> EpisodeResult:
    from listener.audio.assemble import render_episode
    from listener.tts import get_engine

    engine = engine or get_engine(settings.tts, settings.models_dir)
    available = set(engine.voices())
    wanted = {"narrator": settings.voice, "host_a": settings.voice, "host_b": settings.voice_b}
    voices = {speaker: voice for speaker, voice in wanted.items() if voice in available}
    spec = episode_spec(doc, voices=voices, speed=settings.speed)
    return render_episode(spec, out_dir, engine=engine, cache_dir=settings.tts_cache_dir, progress=progress)
