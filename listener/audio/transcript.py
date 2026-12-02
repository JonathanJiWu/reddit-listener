"""Transcript and chapter files: WebVTT (one cue per sentence) and Podcasting 2.0 JSON chapters."""

from __future__ import annotations

import re

from listener.audio.types import ChapterMark, SentenceTiming

CHAPTERS_VERSION = "1.2.0"
SPEAKER_LABELS = {"narrator": "Narrator", "host_a": "Host A", "host_b": "Host B"}


def vtt_timestamp(seconds: float) -> str:
    ms = max(0, int(round(seconds * 1000)))
    hours, rem = divmod(ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{millis:03d}"


def _cue_text(text: str) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _cue_id(raw: str, used: set[str]) -> str:
    base = re.sub(r"\s+", " ", raw).replace("-->", "→").strip() or "cue"
    cue_id, n = base, 2
    while cue_id in used:
        cue_id = f"{base}-{n}"
        n += 1
    used.add(cue_id)
    return cue_id


def build_vtt(sentences: list[SentenceTiming], *, voice_tags: bool | None = None) -> str:
    """WebVTT with one cue per spoken sentence; the cue id is the sentence id.

    Sentences that produced no audio (start == end) get no cue. With several speakers
    (or voice_tags=True), cues carry a voice span such as <v Host A>.
    """
    if voice_tags is None:
        voice_tags = len({s.speaker for s in sentences}) > 1
    lines = ["WEBVTT", ""]
    used: set[str] = set()
    for s in sentences:
        start_ms, end_ms = int(round(s.start * 1000)), int(round(s.end * 1000))
        text = _cue_text(s.text)
        if end_ms <= start_ms or not text:
            continue
        if voice_tags:
            label = SPEAKER_LABELS.get(s.speaker, s.speaker.replace("_", " ").title())
            text = f"<v {_cue_text(label)}>{text}"
        lines += [_cue_id(s.id, used), f"{vtt_timestamp(s.start)} --> {vtt_timestamp(s.end)}", text, ""]
    return "\n".join(lines)


def build_chapters_json(chapters: list[ChapterMark], *, title: str | None = None,
                        author: str | None = None, podcast_name: str | None = None,
                        file_name: str | None = None) -> dict:
    """Podcasting 2.0 JSON chapters (version 1.2.0)."""
    doc: dict = {"version": CHAPTERS_VERSION}
    if author:
        doc["author"] = author
    if title:
        doc["title"] = title
    if podcast_name:
        doc["podcastName"] = podcast_name
    if file_name:
        doc["fileName"] = file_name
    doc["chapters"] = [
        {"startTime": round(c.start, 3), "endTime": round(c.end, 3), "title": c.title}
        for c in chapters
    ]
    return doc
