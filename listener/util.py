"""Small helpers shared across the package."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_WS_RE = re.compile(r"\s+")
_QUOTE_FOLD = str.maketrans({
    "‘": "'", "’": "'", "‚": "'", "‛": "'", "′": "'",
    "“": '"', "”": '"', "„": '"', "″": '"',
    "–": "-", "—": "-", "−": "-", " ": " ", "…": "...",
})


def sha256_hex(*parts: str | bytes) -> str:
    h = hashlib.sha256()
    for part in parts:
        h.update(part.encode("utf-8") if isinstance(part, str) else part)
        h.update(b"\x00")
    return h.hexdigest()


def stable_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=_json_default)


def _json_default(obj: Any) -> Any:
    if hasattr(obj, "model_dump"):
        return obj.model_dump(mode="json")
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, (set, frozenset)):
        return sorted(obj)
    raise TypeError(f"not JSON serializable: {type(obj).__name__}")


def hash_obj(obj: Any) -> str:
    return sha256_hex(stable_json(obj))


def b32(data: bytes | str, length: int) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return base64.b32encode(hashlib.sha256(data).digest()).decode("ascii").rstrip("=")[:length]


def new_id(prefix: str, nbytes: int = 6) -> str:
    return prefix + base64.b32encode(secrets.token_bytes(nbytes)).decode("ascii").rstrip("=").lower()


def new_token(nbytes: int = 24) -> str:
    return secrets.token_urlsafe(nbytes)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso(value: datetime | float | int | None = None) -> str:
    if value is None:
        value = now_utc()
    if isinstance(value, (int, float)):
        value = datetime.fromtimestamp(value, timezone.utc)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def ordinal(n: int) -> str:
    if 10 <= n % 100 <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def spoken_date(value: datetime | float | str | None, *, with_year: bool = False) -> str:
    """"December 2nd" (optionally with the year) for intros."""
    if isinstance(value, str):
        value = parse_iso(value)
    elif isinstance(value, (int, float)):
        value = datetime.fromtimestamp(value, timezone.utc)
    if value is None:
        return "an unknown date"
    text = f"{value.strftime('%B')} {ordinal(value.day)}"
    return f"{text}, {value.year}" if with_year else text


def short_date(value: datetime | float | str | None) -> str:
    if isinstance(value, str):
        value = parse_iso(value)
    elif isinstance(value, (int, float)):
        value = datetime.fromtimestamp(value, timezone.utc)
    if value is None:
        return "?"
    return f"{value.strftime('%b')} {value.day}, {value.year}"


def normalize_ws(text: str) -> str:
    return _WS_RE.sub(" ", text).strip()


def fold_text(text: str) -> str:
    """Fold typographic quotes and dashes, collapse whitespace, lowercase (for fuzzy matching)."""
    return normalize_ws(text.translate(_QUOTE_FOLD)).lower()


def word_count(text: str) -> int:
    return len(re.findall(r"[\w'’-]+", text))


def truncate_words(text: str, limit: int) -> str:
    words = text.split()
    if len(words) <= limit:
        return text.strip()
    return " ".join(words[:limit]).rstrip(",;:") + "…"


def human_int(n: int | None) -> str:
    return "?" if n is None else f"{n:,}"


def format_duration(seconds: float | None) -> str:
    if seconds is None:
        return "–"
    total = int(round(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def atomic_write_text(path: Path, text: str) -> None:
    atomic_write_bytes(path, text.encode("utf-8"))


def write_json(path: Path, obj: Any, *, indent: int | None = None) -> None:
    atomic_write_text(path, json.dumps(obj, ensure_ascii=False, indent=indent, default=_json_default))


def read_json(path: Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))
