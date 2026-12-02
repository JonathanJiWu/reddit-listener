"""Content-addressed cache for stage outputs.

Each stage output is stored under a key derived from everything that affects it (stage
name, prompt version, model settings, inputs, options). Re-running with identical inputs
is free, a job resumes from the first missing output, and an edit only invalidates the
stages after it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from listener.util import atomic_write_bytes, atomic_write_text, hash_obj


class ArtifactCache:
    def __init__(self, root: Path | None, *, enabled: bool = True):
        self.root = root
        self.enabled = enabled and root is not None
        self.hits = 0
        self.misses = 0

    @staticmethod
    def key(stage: str, *parts: Any) -> str:
        return hash_obj([stage, *parts])

    def path(self, stage: str, key: str, ext: str = "json") -> Path:
        assert self.root is not None
        return self.root / stage / key[:2] / f"{key}.{ext}"

    def get_json(self, stage: str, key: str) -> Any | None:
        if not self.enabled:
            return None
        path = self.path(stage, key)
        if not path.is_file():
            self.misses += 1
            return None
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            self.misses += 1
            return None
        self.hits += 1
        return value

    def put_json(self, stage: str, key: str, value: Any) -> None:
        if not self.enabled:
            return
        atomic_write_text(self.path(stage, key), json.dumps(value, ensure_ascii=False))

    def get_bytes(self, stage: str, key: str, ext: str) -> bytes | None:
        if not self.enabled:
            return None
        path = self.path(stage, key, ext)
        return path.read_bytes() if path.is_file() else None

    def put_bytes(self, stage: str, key: str, ext: str, data: bytes) -> None:
        if self.enabled:
            atomic_write_bytes(self.path(stage, key, ext), data)
