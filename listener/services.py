"""Operations shared by the web app, the background worker and the command line.

Importing a capture, loading snapshots and digests, starting jobs, and the small edits
the review page makes (each edit is saved as a new digest version, so nothing is lost).
"""

from __future__ import annotations

import dataclasses
import gzip
import hmac
import json
import re
import secrets
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from listener.artifacts import ArtifactCache
from listener.config import Settings
from listener.pipeline.options import DigestOptions
from listener.reddit.capture import MAX_BUNDLE_BYTES, CaptureError, coerce_bundle, load_bundle_bytes, parse_bytes
from listener.reddit.normalize import normalize_bundle
from listener.schemas import Analysis, DigestDoc, Sentence
from listener.snapshot import ThreadSnapshot
from listener.store import Store
from listener.util import atomic_write_bytes, atomic_write_text, iso, new_token, normalize_ws, parse_iso, sha256_hex

DEVICE_TOKEN = "device_token"  # the capture extension's upload token
FEED_TOKEN = "feed_token"  # the secret part of the private podcast feed URL
CSRF_SECRET = "csrf_secret"
# Preferences the Settings page can change, stored in the database and laid over the environment.
PREFERENCES: dict[str, type] = {"llm": str, "tts": str, "voice": str, "voice_b": str, "speed": float,
                                "max_cost_usd": float}
NEW_JOB = threading.Event()  # set whenever a job is queued, so the worker wakes up at once


class EditError(ValueError):
    """An edit that can't be applied (unknown sentence, empty text, ...)."""


# ------------------------------------------------------------------ settings
def open_store(settings: Settings) -> Store:
    settings.ensure_dirs()
    return Store(settings.db_path, settings.data_dir)


def effective_settings(base: Settings, store: Store) -> Settings:
    """The environment's settings with the Settings page's choices laid over them."""
    changes: dict[str, Any] = {}
    for key, kind in PREFERENCES.items():
        raw = store.get_setting(f"pref.{key}")
        if raw is None or raw == "":
            continue
        try:
            changes[key] = kind(raw)
        except ValueError:
            continue
    return dataclasses.replace(base, **changes) if changes else base


def save_preferences(store: Store, values: dict[str, Any]) -> None:
    for key, value in values.items():
        if key not in PREFERENCES:
            raise KeyError(key)
        store.set_setting(f"pref.{key}", "" if value is None else str(value))


# ------------------------------------------------------------------ captures
@dataclass
class ImportResult:
    snapshot_id: str
    thread_id: str
    title: str
    subreddit: str
    comment_count: int
    reported_count: int | None = None
    duplicate: bool = False
    warnings: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


def import_capture(store: Store, settings: Settings, data: bytes | dict | list, *,
                   source: str = "file_import") -> ImportResult:
    """Validate and normalize a capture bundle (or a saved thread JSON) and store it.

    Raises CaptureError with a message for the user if the data isn't a usable thread.
    Importing the same capture twice is harmless: the snapshot id is a content hash.
    """
    if isinstance(data, (bytes, bytearray)):
        if len(data) > MAX_BUNDLE_BYTES:
            raise CaptureError("The file is larger than 64 MB.")
        bundle = load_bundle_bytes(bytes(data), source=source)
    else:
        bundle = coerce_bundle(data, source=source)
    try:
        snapshot = normalize_bundle(bundle)
    except CaptureError:
        raise
    except (KeyError, TypeError, ValueError, StopIteration) as exc:
        raise CaptureError(f"The capture could not be read ({exc.__class__.__name__}: {exc}).") from exc
    settings.ensure_dirs()
    bundle_path = settings.captures_dir / f"{snapshot.id}.json.gz"
    snapshot_path = settings.snapshots_dir / f"{snapshot.id}.json"
    existing = store.get_snapshot(snapshot.id)
    if not bundle_path.is_file():
        raw = json.dumps(bundle, ensure_ascii=False).encode("utf-8")
        atomic_write_bytes(bundle_path, gzip.compress(raw, mtime=0))
    atomic_write_text(snapshot_path, snapshot.model_dump_json())
    post = snapshot.post
    store.upsert_thread(id=post.id, subreddit=post.subreddit, title=post.title, url=snapshot.url,
                        author=post.author, created_utc=post.created_utc)
    cov = snapshot.coverage
    if existing is None:
        store.add_snapshot(id=snapshot.id, thread_id=post.id, captured_at=snapshot.captured_at,
                           source=snapshot.source, mode=cov.mode, sort=snapshot.sort, comment_count=cov.captured,
                           reported_count=cov.reported, unexpanded_count=cov.unexpanded_comments,
                           partial=cov.partial, focus_comment_id=cov.focus_comment_id, bundle_path=bundle_path,
                           snapshot_path=snapshot_path)
    _remember(snapshot_path, snapshot)
    return ImportResult(snapshot_id=snapshot.id, thread_id=post.id, title=post.title, subreddit=post.subreddit,
                        comment_count=cov.captured, reported_count=cov.reported, duplicate=existing is not None,
                        warnings=list(snapshot.warnings))


_SNAPSHOTS: OrderedDict[str, tuple[float, ThreadSnapshot]] = OrderedDict()
_SNAPSHOTS_LOCK = threading.Lock()
_SNAPSHOTS_KEEP = 4


def _remember(path: Path, snapshot: ThreadSnapshot) -> None:
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return
    with _SNAPSHOTS_LOCK:
        _SNAPSHOTS[str(path)] = (mtime, snapshot)
        _SNAPSHOTS.move_to_end(str(path))
        while len(_SNAPSHOTS) > _SNAPSHOTS_KEEP:
            _SNAPSHOTS.popitem(last=False)


def load_snapshot(store: Store, snapshot_id: str) -> ThreadSnapshot:
    """The normalized snapshot, from a small in-memory cache, its JSON file, or its raw bundle."""
    meta = store.get_snapshot(snapshot_id)
    if meta is None:
        raise KeyError(snapshot_id)
    path = Path(meta["snapshot_path"])
    try:
        mtime = path.stat().st_mtime
    except OSError:
        mtime = None
    if mtime is not None:
        with _SNAPSHOTS_LOCK:
            hit = _SNAPSHOTS.get(str(path))
            if hit and hit[0] == mtime:
                _SNAPSHOTS.move_to_end(str(path))
                return hit[1]
        snapshot = ThreadSnapshot.model_validate_json(path.read_bytes())
    else:
        # The normalized file is gone (or was cleaned up): rebuild it from the raw capture.
        bundle = parse_bytes(Path(meta["bundle_path"]).read_bytes())
        snapshot = normalize_bundle(bundle)
        snapshot = snapshot.model_copy(update={"id": snapshot_id})
        atomic_write_text(path, snapshot.model_dump_json())
    _remember(path, snapshot)
    return snapshot


def previous_snapshot(store: Store, snapshot_id: str) -> ThreadSnapshot | None:
    meta = store.previous_snapshot(snapshot_id)
    if meta is None:
        return None
    try:
        return load_snapshot(store, meta["id"])
    except (KeyError, OSError, ValueError):
        return None


# ------------------------------------------------------------------- digests
def load_digest(store: Store, digest_id: str, version: int | None = None) -> tuple[dict[str, Any], DigestDoc]:
    found = store.get_digest(digest_id, version)
    if found is None:
        raise KeyError(digest_id)
    meta, raw = found
    return meta, DigestDoc.model_validate(raw)


def save_digest(store: Store, digest_id: str, doc: DigestDoc, *, edited_by: str = "user", note: str | None = None,
                status: str | None = None) -> int:
    return store.save_digest_version(digest_id, doc.model_dump(mode="json"), edited_by=edited_by, note=note,
                                     status=status)


def load_analysis(settings: Settings, doc: DigestDoc) -> Analysis | None:
    """The cached analysis behind a digest, or None if the cache no longer has it."""
    if not doc.analysis_key:
        return None
    raw = ArtifactCache(settings.artifacts_dir).get_json("analysis", doc.analysis_key)
    if raw is None:
        return None
    try:
        return Analysis.model_validate(raw)
    except ValueError:
        return None


def digest_status_after_run(doc: DigestDoc, options: DigestOptions) -> str:
    """"review" when the review gate holds the digest (errors, or always review), else "ready"."""
    held = options.review_gate == "always_review" or bool(doc.verification and doc.verification.hold_audio)
    return "review" if held else "ready"


# --------------------------------------------------------------------- jobs
def start_job(store: Store, kind: str, *, snapshot_id: str | None = None, digest_id: str | None = None,
              options: dict[str, Any] | None = None) -> str:
    """Queue a job, or return the matching one that is already queued or running."""
    options = options or {}
    existing = store.find_active_job(kind=kind, snapshot_id=snapshot_id, digest_id=digest_id)
    if existing is not None and (existing.get("options") or {}) == options and existing["status"] != "cancelling":
        return existing["id"]
    job_id = store.create_job(kind, snapshot_id=snapshot_id, options=options, digest_id=digest_id)
    NEW_JOB.set()
    return job_id


def start_digest(store: Store, snapshot_id: str, options: DigestOptions) -> str:
    if store.get_snapshot(snapshot_id) is None:
        raise KeyError(snapshot_id)
    return start_job(store, "digest", snapshot_id=snapshot_id, options=options.model_dump(mode="json"))


def start_audio(store: Store, digest_id: str) -> str:
    meta = store.get_digest(digest_id)
    if meta is None:
        raise KeyError(digest_id)
    return start_job(store, "audio", snapshot_id=meta[0]["snapshot_id"], digest_id=digest_id)


def start_section_rewrite(store: Store, digest_id: str, section_id: str, instruction: str = "") -> str:
    meta = store.get_digest(digest_id)
    if meta is None:
        raise KeyError(digest_id)
    return start_job(store, "section", snapshot_id=meta[0]["snapshot_id"], digest_id=digest_id,
                     options={"section_id": section_id, "instruction": (instruction or "").strip()[:500]})


def start_script_rebuild(store: Store, digest_id: str) -> str:
    meta = store.get_digest(digest_id)
    if meta is None:
        raise KeyError(digest_id)
    return start_job(store, "script", snapshot_id=meta[0]["snapshot_id"], digest_id=digest_id)


def start_tts_setup(store: Store, quality: str = "standard") -> str:
    return start_job(store, "tts_setup", options={"quality": quality})


def retry_job(store: Store, job_id: str) -> str:
    job = store.get_job(job_id)
    if job is None:
        raise KeyError(job_id)
    return start_job(store, job["kind"], snapshot_id=job["snapshot_id"], digest_id=job["digest_id"],
                     options=job.get("options") or {})


# -------------------------------------------------------------------- edits
def sentence_location(doc: DigestDoc, sentence_id: str) -> str | None:
    """"tldr", a section id, or "script:<chapter id>" for the sentence; None if it doesn't exist."""
    for location, sentence in doc.all_sentences():
        if sentence.id == sentence_id:
            return location
    return None


def _find(doc: DigestDoc, sentence_id: str) -> tuple[str, Sentence]:
    for location, sentence in doc.all_sentences():
        if sentence.id == sentence_id:
            return location, sentence
    raise EditError("That sentence is no longer in the digest; reload the page.")


def _mark_script_stale(doc: DigestDoc, location: str) -> None:
    if doc.script is not None and not location.startswith("script:"):
        doc.script.stale = True


def edit_sentence(doc: DigestDoc, sentence_id: str, text: str) -> str:
    """Replace a sentence's text. Placeholders like {{who:u3}} keep working if they're kept."""
    location, sentence = _find(doc, sentence_id)
    text = normalize_ws(text or "")
    if not text:
        raise EditError("A sentence can't be empty; delete it instead.")
    if len(text) > 2000:
        raise EditError("That sentence is too long (over 2,000 characters).")
    if text != sentence.text:
        sentence.text = text
        sentence.edited = True
        sentence.flags = [f for f in sentence.flags if f.source == "user"]
        sentence.verdict = None
        _mark_script_stale(doc, location)
    return location


def delete_sentence(doc: DigestDoc, sentence_id: str) -> str:
    from listener.pipeline.verify import remove_sentence

    location, _ = _find(doc, sentence_id)
    if not remove_sentence(doc, sentence_id):
        raise EditError("That sentence could not be removed.")
    _mark_script_stale(doc, location)
    return location


def set_section_hidden(doc: DigestDoc, section_id: str, hidden: bool) -> None:
    section = next((s for s in doc.sections if s.id == section_id), None)
    if section is None:
        raise EditError("That section is no longer in the digest; reload the page.")
    if section.hidden != hidden:
        section.hidden = hidden
        _mark_script_stale(doc, section_id)


def move_section(doc: DigestDoc, section_id: str, direction: int) -> None:
    index = next((i for i, s in enumerate(doc.sections) if s.id == section_id), None)
    if index is None:
        raise EditError("That section is no longer in the digest; reload the page.")
    target = index + (1 if direction > 0 else -1)
    if 0 <= target < len(doc.sections):
        doc.sections[index], doc.sections[target] = doc.sections[target], doc.sections[index]
        _mark_script_stale(doc, section_id)


def recheck(store: Store, settings: Settings, doc: DigestDoc) -> bool:
    """Re-run the code checks (quotes, citations, names, numbers) after an edit.

    Uses no model calls. Returns False if the analysis behind the digest is no longer
    cached, in which case the checks are skipped.
    """
    from listener.llm.heuristic import HeuristicEngine
    from listener.pipeline.runner import Pipeline

    analysis = load_analysis(settings, doc)
    if analysis is None:
        return False
    try:
        snapshot = load_snapshot(store, doc.snapshot_id)
    except (KeyError, OSError, ValueError):
        return False
    options = DigestOptions.model_validate(doc.options or {})
    Pipeline(HeuristicEngine()).recheck(doc, analysis, snapshot, options)
    return True


def apply_edit(store: Store, settings: Settings, digest_id: str, action: str, **params: Any) -> dict[str, Any]:
    """Apply one review-page edit and save it as a new version. Returns what the page needs."""
    meta, doc = load_digest(store, digest_id)
    note = None
    if action == "edit_sentence":
        location = edit_sentence(doc, params["sentence_id"], params.get("text", ""))
        note = "Edited a script sentence" if location.startswith("script:") else "Edited a sentence"
    elif action == "delete_sentence":
        location = delete_sentence(doc, params["sentence_id"])
        note = "Deleted a script sentence" if location.startswith("script:") else "Deleted a sentence"
    elif action in ("hide_section", "show_section"):
        set_section_hidden(doc, params["section_id"], action == "hide_section")
        note = ("Hid" if action == "hide_section" else "Showed") + " a section"
    elif action in ("move_up", "move_down"):
        move_section(doc, params["section_id"], -1 if action == "move_up" else 1)
        note = "Moved a section"
    else:
        raise EditError(f"Unknown edit {action!r}.")
    checked = recheck(store, settings, doc)
    version = save_digest(store, digest_id, doc, edited_by="user", note=note)
    return {"version": version, "checked": checked, "doc": doc, "meta": meta}


def restore_version(store: Store, digest_id: str, version: int) -> int:
    _, doc = load_digest(store, digest_id, version)
    return save_digest(store, digest_id, doc, edited_by="user", note=f"Restored version {version}")


def approve_digest(store: Store, digest_id: str) -> str:
    """Release a held digest and queue its audio."""
    store.set_digest_status(digest_id, "ready")
    return start_audio(store, digest_id)


# ------------------------------------------------------------------ devices
PAIRING_CODE = "pairing_code"  # settings key: JSON {hash, expires_at, failures}
PAIRING_TTL_S = 600
PAIRING_MAX_FAILURES = 5
PLATFORMS = ("android", "extension", "web", "other")
_TOUCH_EVERY_S = 60


class PairingError(ValueError):
    """A pairing code that is wrong, expired or used up (the message says which)."""


def _token_hash(token: str) -> str:
    # The label is fixed. It keeps the product's old name so that phones paired before the rename stay paired.
    return sha256_hex("reddit-listener-device-v1", token.strip())


def create_pairing_code(store: Store) -> dict[str, Any]:
    """A fresh 8-digit, single-use code that pairs one phone. Replaces any earlier code."""
    code = f"{secrets.randbelow(10 ** 8):08d}"
    expires = datetime.now(timezone.utc) + timedelta(seconds=PAIRING_TTL_S)
    store.set_setting(PAIRING_CODE, json.dumps({"hash": _token_hash(code), "expires_at": iso(expires),
                                                "failures": 0}))
    return {"code": code, "expires_at": iso(expires), "ttl_s": PAIRING_TTL_S}


def pairing_code_status(store: Store) -> dict[str, Any] | None:
    """The active code's expiry (never the code itself), or None."""
    raw = store.get_setting(PAIRING_CODE)
    if not raw:
        return None
    try:
        data = json.loads(raw)
        expires = parse_iso(data["expires_at"])
    except (ValueError, KeyError, TypeError):
        return None
    if expires is None or expires <= datetime.now(timezone.utc):
        return None
    return {"expires_at": data["expires_at"]}


def redeem_pairing_code(store: Store, code: str, *, name: str, platform: str) -> tuple[dict[str, Any], str]:
    """Trade a pairing code for a device token. Returns (device row, token); the token is shown once."""
    digits = "".join(ch for ch in str(code or "") if ch.isdigit())
    with store.lock:
        raw = store.get_setting(PAIRING_CODE)
        if not raw:
            raise PairingError("No pairing code is waiting. Open Settings → Phones on the computer and "
                               "make a new code.")
        try:
            data = json.loads(raw)
            expires = parse_iso(data["expires_at"])
        except (ValueError, KeyError, TypeError):
            store.delete_setting(PAIRING_CODE)
            raise PairingError("The pairing code is unreadable; make a new one.") from None
        if expires is None or expires <= datetime.now(timezone.utc):
            store.delete_setting(PAIRING_CODE)
            raise PairingError("That pairing code has expired. Make a new one in Settings → Phones.")
        if len(digits) != 8 or not hmac.compare_digest(_token_hash(digits), str(data.get("hash", ""))):
            failures = int(data.get("failures", 0)) + 1
            if failures >= PAIRING_MAX_FAILURES:
                store.delete_setting(PAIRING_CODE)
                raise PairingError("Too many wrong codes. Make a new code in Settings → Phones.")
            data["failures"] = failures
            store.set_setting(PAIRING_CODE, json.dumps(data))
            raise PairingError("That code isn't right. Check the 8 digits and try again.")
        store.delete_setting(PAIRING_CODE)  # single use
        token = new_token(32)
        device = store.add_device(name=normalize_ws(name or "")[:80] or "Phone",
                                  platform=platform if platform in PLATFORMS else "other",
                                  token_hash=_token_hash(token))
    return device, token


def authenticate_device(store: Store, token: str | None) -> dict[str, Any] | None:
    """The device a bearer token belongs to, or None.

    The extension's shared token (Settings → Browser extension) still works; it appears as the
    device "extension". Paired phones each have their own token, stored only as a hash.
    """
    token = (token or "").strip()
    if not token:
        return None
    legacy = store.get_setting(DEVICE_TOKEN)
    if legacy and hmac.compare_digest(token.encode(), legacy.encode()):
        return {"id": "extension", "name": "Browser extension", "platform": "extension", "legacy": True}
    device = store.device_by_token_hash(_token_hash(token))
    if device is None:
        return None
    seen = parse_iso(device.get("last_seen_at"))
    now = datetime.now(timezone.utc)
    if seen is None or (now - seen).total_seconds() > _TOUCH_EVERY_S:
        store.touch_device(device["id"], iso(now))
    return device


# ----------------------------------------------------------------- playback
def save_progress(store: Store, episode_id: str, *, position_s: float, finished: bool = False,
                  device: str | None = None) -> dict[str, Any]:
    """Remember how far into an episode the listener got (the last write wins)."""
    episode = store.get_episode(episode_id)
    if episode is None:
        raise KeyError(episode_id)
    duration = float(episode.get("duration_s") or 0.0)
    try:
        position = max(0.0, float(position_s))
    except (TypeError, ValueError):
        raise ValueError("position_s must be a number of seconds.") from None
    if duration > 0:
        position = min(position, duration)
        finished = bool(finished) or position >= duration - 1.0
    row = store.set_playback(episode_id, position_s=round(position, 2), duration_s=duration or None,
                             finished=bool(finished), device=(device or None))
    return progress_payload(row, episode_id)


def get_progress(store: Store, episode_id: str) -> dict[str, Any]:
    if store.get_episode(episode_id) is None:
        raise KeyError(episode_id)
    return progress_payload(store.get_playback(episode_id), episode_id)


def progress_payload(row: dict[str, Any] | None, episode_id: str) -> dict[str, Any]:
    if row is None:
        return {"episode_id": episode_id, "position_s": 0.0, "duration_s": None, "finished": False,
                "device": None, "updated_at": None}
    return {"episode_id": episode_id, "position_s": float(row["position_s"]), "duration_s": row["duration_s"],
            "finished": bool(row["finished"]), "device": row["device"], "updated_at": row["updated_at"]}


# ------------------------------------------------------------------- browse
BROWSE_FAVORITES = "browse_favorites"
BROWSE_SUGGESTIONS = ("AskHistorians", "explainlikeimfive", "personalfinance", "AskScience", "books", "NoStupidQuestions")
_SUBREDDIT_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_]{1,20}$")
MAX_FAVORITES = 40


def clean_subreddit(name: str) -> str | None:
    """"r/AskHistorians", "/r/AskHistorians/" or "AskHistorians" → "AskHistorians" (None if invalid)."""
    text = (name or "").strip().strip("/")
    if text.lower().startswith("r/"):
        text = text[2:]
    return text if _SUBREDDIT_NAME.match(text) else None


def get_favorites(store: Store) -> list[str]:
    try:
        names = json.loads(store.get_setting(BROWSE_FAVORITES) or "[]")
    except ValueError:
        return []
    return [n for n in names if isinstance(n, str) and clean_subreddit(n)]


def set_favorites(store: Store, names: list[str]) -> list[str]:
    """Save the Browse page's subreddit shortcuts (shared by the web app and the phone)."""
    out: list[str] = []
    for raw in names:
        name = clean_subreddit(str(raw))
        if name is None:
            raise ValueError(f"“{raw}” isn't a subreddit name.")
        if name.lower() not in (n.lower() for n in out):
            out.append(name)
    if len(out) > MAX_FAVORITES:
        raise ValueError(f"Keep it to {MAX_FAVORITES} subreddits.")
    store.set_setting(BROWSE_FAVORITES, json.dumps(out))
    return out
