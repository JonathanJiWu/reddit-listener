"""User-facing options for a digest (the preflight card)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

LENGTH_MINUTES = {"quick": 3, "standard": 8, "deep": 20}
WORDS_PER_MINUTE = 150
# How many positions the digest keeps, before the minority quota.
LENGTH_POSITIONS = {"quick": 4, "standard": 8, "deep": 16}
LENGTH_MINORITY_QUOTA = {"quick": 1, "standard": 2, "deep": 4}


class DigestOptions(BaseModel):
    length: Literal["quick", "standard", "deep"] = "standard"
    style: Literal["narrator", "two_hosts"] = "narrator"
    names: Literal["roles", "main", "always"] = "main"
    coverage: Literal["top", "all"] = "top"
    max_comments: int = Field(default=2000, ge=50, le=100_000)
    focus: str | None = Field(default=None, max_length=500)
    review_gate: Literal["auto_hold", "always_review"] = "auto_hold"
    economy: bool = False
    make_audio: bool = True

    @field_validator("focus")
    @classmethod
    def _clean_focus(cls, value: str | None) -> str | None:
        value = (value or "").strip()
        return value or None

    @property
    def target_minutes(self) -> int:
        return LENGTH_MINUTES[self.length]

    @property
    def target_words(self) -> int:
        return self.target_minutes * WORDS_PER_MINUTE

    @property
    def position_budget(self) -> int:
        return LENGTH_POSITIONS[self.length]

    @property
    def minority_quota(self) -> int:
        return LENGTH_MINORITY_QUOTA[self.length]

    @property
    def comment_budget(self) -> int | None:
        return None if self.coverage == "all" else self.max_comments

    def analysis_key(self) -> dict:
        """Options that affect extraction and consolidation (not writing)."""
        return {"coverage": self.coverage, "max_comments": self.comment_budget}

    def writing_key(self) -> dict:
        return {"length": self.length, "style": self.style, "names": self.names, "focus": self.focus}
