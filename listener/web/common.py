"""Helpers shared by the HTML pages (app.py) and the JSON API for the apps (api.py).

Both front ends render digests, estimates, jobs and transcripts through these functions, so
the web app and the Android app always show the same text, numbers and citations.
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any

from fastapi import HTTPException, Request
from fastapi.responses import StreamingResponse
from markupsafe import Markup
from pydantic import ValidationError

from listener.config import Settings
from listener.pipeline.options import DigestOptions
from listener.pipeline.render import SpeechState, render_tally, render_text
from listener.schemas import DigestDoc, Sentence
from listener.store import FINISHED_JOB_STATES, Store
from listener.util import fold_text

DEFAULT_PUBLIC_URL = "http://localhost:8000"
KIND_LABELS = {"fact_claim": "Fact", "opinion": "View", "experience": "Experience", "advice": "Advice",
               "question": "Question", "correction": "Correction", "summary": "Summary", "verdict": "Verdict",
               "answer": "Answer"}
RELATION_LABELS = {"variant": "A variation", "dispute": "Pushback", "support": "Support", "correction": "Correction",
                   "answer": "Answer", "main": ""}
SEVERITY_ORDER = {"error": 0, "warning": 1, "info": 2}
VOICE_LANGS = {"a": "American English", "b": "British English", "e": "Spanish", "f": "French", "h": "Hindi",
               "i": "Italian", "j": "Japanese", "p": "Brazilian Portuguese", "z": "Mandarin Chinese"}
# Recording time per minute of audio: Kokoro on a CPU speaks at roughly 3 times real time, plus encoding.
AUDIO_MINUTES_PER_MINUTE = {"kokoro": 0.45, "espeak": 0.05, "tone": 0.02}


def kind_label(kind: str | None) -> str:
    return KIND_LABELS.get(kind or "", (kind or "").replace("_", " ").capitalize())


def relation_label(relation: str | None) -> str:
    return RELATION_LABELS.get(relation or "", (relation or "").capitalize())


def voice_label(name: str) -> str:
    m = re.match(r"^([a-z])([fm])_([a-z0-9]+)$", name or "")
    if not m:
        return name
    lang = VOICE_LANGS.get(m.group(1), m.group(1))
    gender = "female" if m.group(2) == "f" else "male"
    return f"{m.group(3).capitalize()} ({lang}, {gender})"


LOCAL_NAMES = ("localhost", "127.0.0.1", "::1", "0.0.0.0", "[::1]")


def public_base(request: Request) -> str:
    """The address other devices should use for this server (feed links, pairing codes)."""
    configured = request.app.state.ctx.base_settings.public_url.rstrip("/")
    if configured and configured != DEFAULT_PUBLIC_URL:
        return configured
    return str(request.base_url).rstrip("/")


# ============================================================ digest views
class DigestView:
    """Renders a digest's sentences and numbers its citations, for templates and the API."""

    def __init__(self, doc: DigestDoc):
        self.doc = doc
        self.numbers: dict[str, int] = {}
        for _, s in doc.all_sentences(include_script=False):
            for cid in s.cites:
                if cid in doc.sources and cid not in self.numbers:
                    self.numbers[cid] = len(self.numbers) + 1
        for _, s in doc.all_sentences():  # script-only citations go last
            for cid in s.cites:
                if cid in doc.sources and cid not in self.numbers:
                    self.numbers[cid] = len(self.numbers) + 1
        self._speech = SpeechState()

    def html(self, s: Sentence) -> Markup:
        return Markup(render_text(s, self.doc, "html"))

    def spoken(self, s: Sentence) -> str:
        return render_text(s, self.doc, "speech", self._speech)

    def plain(self, s: Sentence | str) -> str:
        return render_text(s, self.doc, "plain")

    def cites(self, s: Sentence) -> list[tuple[str, int]]:
        return [(cid, self.numbers[cid]) for cid in s.cites if cid in self.numbers]

    def worst(self, s: Sentence) -> str | None:
        severities = sorted((f.severity for f in s.flags), key=lambda v: SEVERITY_ORDER.get(v, 9))
        return severities[0] if severities else None

    def point_quote(self, point) -> Any | None:
        """The verbatim quote to show under a point, unless its sentences already quote it."""
        src = self.doc.sources.get(point.quote_from) if point.quote_from else None
        if src is None or not src.quote:
            return None
        said = fold_text(" ".join(self.plain(s) for s in point.sentences))
        head = fold_text(src.quote)[:60]
        return None if head and head in said else src

    def who(self, author_key: str) -> str:
        if author_key == "OP":
            return "OP"
        author = self.doc.authors.get(author_key)
        if author is None or author.username in ("", "[deleted]"):
            return "a deleted account"
        return f"u/{author.username}"

    @property
    def sources(self) -> list[tuple[int, Any]]:
        return [(n, self.doc.sources[cid]) for cid, n in sorted(self.numbers.items(), key=lambda kv: kv[1])]

    @property
    def flagged(self) -> list[tuple[str, Sentence]]:
        out = [(loc, s) for loc, s in self.doc.all_sentences() if any(f.severity != "info" for f in s.flags)]
        out.sort(key=lambda item: SEVERITY_ORDER.get(self.worst(item[1]) or "info", 9))
        return out

    @property
    def tally(self) -> str:
        return render_tally(self.doc.verdict_tally) if self.doc.verdict_tally else ""

    def location_label(self, location: str) -> str:
        if location == "tldr":
            return "Summary"
        if location.startswith("script:"):
            chapter = location.split(":", 1)[1]
            for c in (self.doc.script.chapters if self.doc.script else []):
                if c.id == chapter:
                    return f"Script · {c.title}"
            return "Script"
        for section in self.doc.sections:
            if section.id == location:
                return section.title
        return location


# ======================================================= options, estimates
def tts_name(settings: Settings) -> str:
    """The voice engine digests will use (resolving "auto")."""
    if settings.tts != "auto":
        return settings.tts
    from listener.tts import available_engines

    return next((e["name"] for e in available_engines(settings.models_dir) if e.get("auto")), "tone")


PREVIEW_TEXT = "Here's what the thread said, who said it, and where people disagreed."


def voice_preview_wav(settings: Settings, voice: str = "", speed: float = 1.0, engine: str = "") -> bytes:
    """A short sample of a voice, as WAV, for the settings pages. Raises TTSError with a message."""
    from listener.audio.wav import wav_bytes
    from listener.tts import get_engine

    tts = get_engine(engine or settings.tts, settings.models_dir)
    samples = tts.synthesize(PREVIEW_TEXT, tts.check_voice(voice or None), tts.check_speed(speed))
    return wav_bytes(samples, tts.sample_rate)


def estimate(snapshot, options: DigestOptions, settings: Settings) -> dict[str, Any]:
    """Time and cost estimate for a digest of this snapshot with these options."""
    from listener.pipeline.runner import estimate_cost

    engine = "heuristic" if settings.engine_name() == "heuristic" else "claude"
    est = estimate_cost(snapshot, options, model=settings.model_for("extract"), engine_name=engine)
    est["engine"] = engine
    est["over_limit"] = engine != "heuristic" and settings.max_cost_usd > 0 and est["high_usd"] > settings.max_cost_usd
    audio = 0.0
    if options.make_audio:
        audio = options.target_minutes * AUDIO_MINUTES_PER_MINUTE.get(tts_name(settings), 0.45)
    total = est["minutes"] + audio
    est["audio_minutes"] = round(audio, 1)
    est["total_label"] = "under a minute" if total < 1 else f"about {round(total)} min"
    return est


def last_options(store: Store) -> DigestOptions:
    """The options used for the previous digest (without its focus), as the next defaults."""
    raw = store.get_setting("last_options")
    if raw:
        try:
            data = json.loads(raw)
            data.pop("focus", None)  # a focus is specific to one thread
            return DigestOptions.model_validate(data)
        except (ValueError, ValidationError):
            pass
    return DigestOptions()


def remember_options(store: Store, options: DigestOptions) -> None:
    remembered = options.model_dump(mode="json")
    remembered.pop("focus", None)
    store.set_setting("last_options", json.dumps(remembered))


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").lower() in ("on", "true", "1", "yes")


def options_from(values: dict[str, Any]) -> DigestOptions:
    """Digest options from a posted form or JSON object (missing fields get the defaults)."""
    def get(key: str, default: str) -> str:
        value = values.get(key)
        return str(value) if value not in (None, "") else default

    data: dict[str, Any] = {
        "length": get("length", "standard"), "style": get("style", "narrator"), "names": get("names", "main"),
        "coverage": get("coverage", "top"), "focus": get("focus", "") or None,
        "review_gate": get("review_gate", "auto_hold"),
        "economy": _truthy(values.get("economy")),
        "make_audio": _truthy(values.get("make_audio")),
    }
    try:
        data["max_comments"] = int(get("max_comments", "2000"))
    except ValueError:
        data["max_comments"] = 2000
    return DigestOptions.model_validate(data)


PREFERENCE_CHOICES = {"llm": ("auto", "anthropic", "heuristic"), "tts": ("auto", "kokoro", "espeak", "tone")}
PREFERENCE_RANGES = {"speed": (0.5, 2.0), "max_cost_usd": (0.0, 1000.0)}


def clean_preferences(values: dict[str, Any]) -> dict[str, Any]:
    """Settings-page values (a form or JSON) checked and typed. Raises ValueError with a message.

    Missing or empty values are left out, so they keep their current setting.
    """
    out: dict[str, Any] = {}
    for key, allowed in PREFERENCE_CHOICES.items():
        value = values.get(key)
        if value in (None, ""):
            continue
        if value not in allowed:
            raise ValueError(f"{key} must be one of: {', '.join(allowed)}.")
        out[key] = value
    for key in ("voice", "voice_b"):
        value = str(values.get(key) or "").strip()
        if value:
            if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", value):
                raise ValueError(f"{key.replace('_', ' ')} isn't a voice name.")
            out[key] = value
    for key, (low, high) in PREFERENCE_RANGES.items():
        raw = values.get(key)
        if raw is None or str(raw).strip() == "":
            continue
        try:
            number = float(raw)
        except (TypeError, ValueError):
            raise ValueError(f"{key.replace('_', ' ')} must be a number.") from None
        if not low <= number <= high:
            raise ValueError(f"{key.replace('_', ' ')} must be between {low:g} and {high:g}.")
        out[key] = number
    return out


def validation_message(exc: ValidationError) -> str:
    first = exc.errors()[0] if exc.errors() else {}
    field = ".".join(str(p) for p in first.get("loc", ()))
    return f"{field}: {first.get('msg', 'invalid value')}" if field else "Some options are invalid."


# ==================================================================== jobs
def job_title(store: Store, job: dict[str, Any]) -> str:
    if job.get("digest_id"):
        digest = store.get_digest(job["digest_id"])
        if digest:
            return digest[0]["title"]
    if job.get("snapshot_id"):
        snap = store.get_snapshot(job["snapshot_id"])
        if snap:
            thread = store.get_thread(snap["thread_id"])
            if thread:
                return thread["title"]
    if job["kind"] == "tts_setup":
        return "Voice model"
    return ""


def job_target(job: dict[str, Any]) -> dict[str, Any] | None:
    """What a finished job produced, as {"type", "id", ...} (each app turns it into a screen)."""
    if job["status"] != "done":
        return None
    result = job.get("result") or {}
    digest_id = job.get("digest_id") or result.get("digest_id")
    if job["kind"] == "audio" and digest_id:
        return {"type": "episode", "digest_id": digest_id, "episode_id": result.get("episode_id")}
    if job["kind"] == "digest" and digest_id:
        return {"type": "digest", "digest_id": digest_id, "episode_id": result.get("episode_id")}
    if job["kind"] == "section" and digest_id:
        return {"type": "section", "digest_id": digest_id, "section_id": (job.get("options") or {}).get("section_id")}
    if job["kind"] == "script" and digest_id:
        return {"type": "script", "digest_id": digest_id}
    if job["kind"] == "tts_setup":
        return {"type": "voices"}
    return None


def job_web_url(target: dict[str, Any] | None) -> str | None:
    if not target:
        return None
    kind = target["type"]
    if kind == "episode":
        return f"/digests/{target['digest_id']}/listen"
    if kind == "digest":
        return f"/digests/{target['digest_id']}"
    if kind == "section":
        section = target.get("section_id")
        return f"/digests/{target['digest_id']}" + (f"#sec-{section}" if section else "")
    if kind == "script":
        return f"/digests/{target['digest_id']}?view=script"
    if kind == "voices":
        return "/settings#voices"
    return None


def job_payload(store: Store, job: dict[str, Any]) -> dict[str, Any]:
    result = job.get("result") or {}
    digest_id = job.get("digest_id") or result.get("digest_id")
    target = job_target(job)
    return {"id": job["id"], "kind": job["kind"], "status": job["status"], "stage": job.get("stage"),
            "progress": job.get("progress") or 0.0, "message": job.get("message") or "", "error": job.get("error"),
            "cost_usd": job.get("cost_usd") or 0.0, "digest_id": digest_id, "result": result,
            "finished": job["status"] in FINISHED_JOB_STATES, "target": target, "redirect": job_web_url(target)}


def log_payload(row: dict[str, Any]) -> dict[str, Any]:
    return {"id": row["id"], "ts": row["ts"], "level": row["level"], "stage": row["stage"], "message": row["message"]}


def job_event_stream(request: Request, job_id: str) -> StreamingResponse:
    """Server-sent events for a job: `job` (state changes), `log` (new log lines) and `end`.

    The web page and the Android app both follow jobs through this stream.
    """
    ctx = request.app.state.ctx
    if ctx.store.get_job(job_id) is None:
        raise HTTPException(404, "Unknown job.")
    try:
        after = int(request.headers.get("last-event-id") or request.query_params.get("after") or 0)
    except ValueError:
        after = 0

    async def stream():
        last_log, last_state, ticks = after, None, 0
        yield "retry: 2000\n\n"
        while True:
            job = ctx.store.get_job(job_id)
            if job is None:
                yield "event: end\ndata: {}\n\n"
                return
            for row in ctx.store.job_logs(job_id, after_id=last_log):
                last_log = row["id"]
                yield f"id: {row['id']}\nevent: log\ndata: {json.dumps(log_payload(row))}\n\n"
            state = job_payload(ctx.store, job)
            if state != last_state:
                last_state = state
                yield f"event: job\ndata: {json.dumps(state)}\n\n"
            if state["finished"]:
                yield "event: end\ndata: {}\n\n"
                return
            if await request.is_disconnected():
                return
            ticks += 1
            if ticks % 30 == 0:
                yield ": keep-alive\n\n"
            await asyncio.sleep(0.5)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# =============================================================== episodes
def transcript(episode: dict[str, Any]) -> list[dict[str, Any]]:
    """Chapters with their paragraphs (one per script segment) of timed sentences."""
    timings = episode.get("timings") or {}
    chapters = [dict(c, paragraphs=[]) for c in timings.get("chapters", [])]
    by_id = {c["id"]: c for c in chapters}
    for sentence in timings.get("sentences", []):
        chapter = by_id.get(sentence.get("chapter_id"))
        if chapter is None:
            chapter = {"id": sentence.get("chapter_id"), "title": "", "start": sentence["start"],
                       "end": sentence["end"], "paragraphs": []}
            by_id[chapter["id"]] = chapter
            chapters.append(chapter)
        paragraphs = chapter["paragraphs"]
        if not paragraphs or paragraphs[-1]["segment_id"] != sentence.get("segment_id"):
            paragraphs.append({"segment_id": sentence.get("segment_id"), "speaker": sentence.get("speaker"),
                               "sentences": []})
        paragraphs[-1]["sentences"].append(sentence)
    return chapters


def episode_file(store: Store, episode_id: str, kind: str) -> tuple[Path, str]:
    ep = store.get_episode(episode_id)
    if ep is None:
        raise HTTPException(404, "That episode doesn't exist.")
    if kind == "audio":
        path, media_type = ep["audio_path"], ep["mime"] or "audio/mpeg"
    elif kind == "vtt":
        path, media_type = ep["vtt_path"], "text/vtt; charset=utf-8"
    else:
        path, media_type = ep["chapters_path"], "application/json+chapters"
    if not path or not Path(path).is_file():
        raise HTTPException(404, "That file is missing.")
    return Path(path), media_type


# ================================================================ pairing
def pairing_link(server: str, code: str) -> str:
    """What the pairing QR code holds; the Android app opens it (and so does its scanner)."""
    from urllib.parse import urlencode

    return "redditlistener://pair?" + urlencode({"server": server, "code": code})


def qr_svg(text: str, title: str) -> Markup:
    import segno

    svg = segno.make(text, error="m").svg_inline(scale=5, border=3, dark="#000", light="#fff", title=title)
    return Markup(svg)


def phone_cannot_reach(server: str) -> bool:
    from urllib.parse import urlsplit

    host = (urlsplit(server).hostname or "").lower()
    return host in LOCAL_NAMES or host.endswith(".localhost")


def lan_addresses() -> list[str]:
    """This computer's address on the local network, if it has one (no packets are sent)."""
    import socket

    found: list[str] = []
    for family, probe in ((socket.AF_INET, ("192.0.2.1", 9)),):  # TEST-NET-1: never routed anywhere
        try:
            with socket.socket(family, socket.SOCK_DGRAM) as sock:
                sock.connect(probe)
                address = sock.getsockname()[0]
        except OSError:
            continue
        if address and not address.startswith("127.") and address not in found:
            found.append(address)
    return found
