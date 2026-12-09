"""Download the Kokoro model files (`listener tts setup`) and report what is installed.

Files are streamed to `<name>.part` and renamed when complete, an interrupted download
resumes where it stopped, and files that are already complete are skipped. Each file's
SHA-256 is checked before it's put in place or reused, so a damaged download is caught.
"""

from __future__ import annotations

import hashlib
import http.client
import os
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

from listener.tts.base import TTSError
from listener.tts.kokoro import KNOWN_SHA256, KNOWN_SIZES, MODEL_FILES, VOICES_FILE, file_is_complete, find_model

BASE_URL = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
QUALITIES = {
    "small": "kokoro-v1.0.int8.onnx",      # ~88 MB, 8-bit quantized
    "standard": "kokoro-v1.0.fp16.onnx",   # ~170 MB, half precision
    "high": "kokoro-v1.0.onnx",            # ~310 MB, full precision
}
QUALITY_OF = {file: quality for quality, file in QUALITIES.items()}
USER_AGENT = "reddit-listener-tts-setup/1"
_CHUNK = 1 << 20

Progress = Callable[[int, int, str], None]  # (bytes done, bytes total or 0, file name)


def download_models(models_dir: str | os.PathLike[str], quality: str = "standard",
                    progress: Progress | None = None, *, base_url: str = BASE_URL,
                    timeout: float = 60.0, checksums: dict[str, str] | None = None) -> list[Path]:
    """Download the model for `quality` ("small", "standard" or "high") plus the voice pack.

    Returns the paths of both files. Raises TTSError if a download fails; run it again to
    resume. `progress(done_bytes, total_bytes, file_name)` is called as data arrives.
    `checksums` maps file names to SHA-256 (default: the published files' when `base_url`
    is the official one). A file that doesn't match is deleted, so the next run starts over.
    """
    if quality not in QUALITIES:
        raise TTSError(f"Unknown quality {quality!r}; choose one of {', '.join(QUALITIES)}")
    models_dir = Path(models_dir).expanduser()
    models_dir.mkdir(parents=True, exist_ok=True)
    if not base_url.endswith("/"):
        base_url += "/"
    official = base_url == BASE_URL
    known_sizes = KNOWN_SIZES if official else {}
    if checksums is None:
        checksums = KNOWN_SHA256 if official else {}
    paths = []
    for name in (QUALITIES[quality], VOICES_FILE):
        paths.append(_download(base_url + name, models_dir / name, known_sizes.get(name),
                               checksums.get(name), progress, timeout))
    return paths


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(_CHUNK), b""):
            digest.update(block)
    return digest.hexdigest()


def _finish(part: Path, dest: Path, sha256: str | None) -> Path:
    """Put a complete download in place, once its checksum matches (when it's known)."""
    if sha256 is not None and _sha256(part) != sha256:
        part.unlink()
        raise TTSError(f"The download of {dest.name} is damaged: it doesn't match the published file. "
                       "It was deleted, so run setup again to download it afresh.")
    os.replace(part, dest)
    return dest


def _request(url: str, *, method: str = "GET", start: int = 0) -> urllib.request.Request:
    headers = {"User-Agent": USER_AGENT}
    if start:
        headers["Range"] = f"bytes={start}-"
    return urllib.request.Request(url, headers=headers, method=method)


def _remote_size(url: str, timeout: float) -> int | None:
    try:
        with urllib.request.urlopen(_request(url, method="HEAD"), timeout=timeout) as resp:
            length = resp.headers.get("Content-Length")
            return int(length) if length and length.isdigit() else None
    except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException):
        return None


def _download(url: str, dest: Path, expected: int | None, sha256: str | None,
              progress: Progress | None, timeout: float) -> Path:
    name = dest.name
    if expected is None and dest.is_file():
        expected = _remote_size(url, timeout)
    if dest.is_file() and (dest.stat().st_size == expected if expected is not None
                           else dest.stat().st_size > 0):
        if sha256 is None or _sha256(dest) == sha256:
            if progress:
                progress(dest.stat().st_size, dest.stat().st_size, name)
            return dest
        dest.unlink()  # the right size but damaged: download it again

    part = dest.with_name(dest.name + ".part")
    have = part.stat().st_size if part.is_file() else 0
    if expected is not None and have > expected:
        part.unlink()
        have = 0
    if expected is not None and have == expected:
        return _finish(part, dest, sha256)  # finished earlier but was never renamed

    try:
        resp = urllib.request.urlopen(_request(url, start=have), timeout=timeout)
    except urllib.error.HTTPError as exc:
        if exc.code == 416 and have:  # the range starts past the end: start over
            part.unlink()
            return _download(url, dest, expected, sha256, progress, timeout)
        raise TTSError(f"Downloading {name} failed: HTTP {exc.code} {exc.reason} ({url})") from exc
    except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
        reason = getattr(exc, "reason", exc)
        raise TTSError(f"Downloading {name} failed: {reason} ({url})") from exc

    with resp:
        resumed = have > 0 and resp.status == 206
        if not resumed:
            have = 0
        length = resp.headers.get("Content-Length")
        total = (have + int(length)) if length and length.isdigit() else (expected or 0)
        if expected is not None and total and total != expected:
            raise TTSError(f"Downloading {name} failed: the server sent {total} bytes, "
                           f"expected {expected}")
        try:
            with open(part, "ab" if resumed else "wb") as fh:
                if progress:
                    progress(have, total, name)
                while True:
                    chunk = resp.read(_CHUNK)
                    if not chunk:
                        break
                    fh.write(chunk)
                    have += len(chunk)
                    if progress:
                        progress(have, total, name)
        except (OSError, http.client.HTTPException) as exc:
            raise TTSError(f"Downloading {name} was interrupted after {have} bytes: {exc!r}. "
                           "Run setup again to resume.") from exc

    if (total and have != total) or (expected is not None and have != expected):
        raise TTSError(f"Downloading {name} stopped after {have} of {total or expected} bytes. "
                       "Run setup again to resume.")
    return _finish(part, dest, sha256)


def model_status(models_dir: str | os.PathLike[str]) -> dict:
    """What is installed in `models_dir`, for `listener doctor` and the settings page.

    Keys: models_dir, ready (a complete model and voice pack), model (the file Kokoro
    would load, or None), quality, voices (voice pack complete), and files: one entry per
    known file with present, size, expected_size, complete and partial_bytes.
    """
    models_dir = Path(models_dir).expanduser()
    files = []
    for name in (*MODEL_FILES, VOICES_FILE):
        path = models_dir / name
        part = path.with_name(name + ".part")
        size = path.stat().st_size if path.is_file() else 0
        files.append({
            "name": name,
            "kind": "voices" if name == VOICES_FILE else "model",
            "quality": QUALITY_OF.get(name),
            "present": path.is_file(),
            "size": size,
            "expected_size": KNOWN_SIZES.get(name),
            "complete": file_is_complete(path),
            "partial_bytes": part.stat().st_size if part.is_file() else 0,
        })
    model = find_model(models_dir)
    voices = file_is_complete(models_dir / VOICES_FILE)
    return {
        "models_dir": str(models_dir),
        "ready": model is not None and voices,
        "model": model.name if model else None,
        "quality": QUALITY_OF.get(model.name) if model else None,
        "voices": voices,
        "files": files,
    }
