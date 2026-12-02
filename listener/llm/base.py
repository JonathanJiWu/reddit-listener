"""The analysis-engine interface shared by the Claude engine and the offline heuristic engine."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from listener.pipeline.options import DigestOptions
from listener.pipeline.outline import OutlineSection
from listener.pipeline.triage import Chunk
from listener.schemas import (Analysis, ConsolidationOutput, Contribution, DigestDoc, DigestOutput, Exchange,
                              ExtractionOutput, JudgeOutput, ReviseOutput, ScriptOutput, Sentence, WSection)
from listener.snapshot import ThreadSnapshot


class EngineError(RuntimeError):
    """An analysis call failed in a way the user should see."""


class RefusalError(EngineError):
    def __init__(self, stage: str, category: str | None, explanation: str | None):
        self.stage, self.category, self.explanation = stage, category, explanation
        detail = f" ({category})" if category else ""
        super().__init__(
            f"The model declined the {stage} step{detail}. "
            + (explanation or "This can happen with threads about sensitive topics.")
        )


class BudgetExceeded(EngineError):
    pass


@dataclass
class Usage:
    model: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float = 0.0
    duration_ms: int = 0
    note: str | None = None


@dataclass
class ExtractRequest:
    snapshot: ThreadSnapshot
    chunk: Chunk
    thread_type_hint: str
    feedback: list[str] = field(default_factory=list)


@dataclass
class ConsolidateRequest:
    snapshot: ThreadSnapshot
    contributions: list[Contribution]
    exchanges: list[Exchange]
    thread_type_hint: str
    focus: str | None = None
    feedback: list[str] = field(default_factory=list)
    group: str | None = None  # "2/5" when consolidating one group of a large thread


@dataclass
class MergeRequest:
    snapshot: ThreadSnapshot
    positions: list[dict[str, Any]]
    facts: list[dict[str, Any]]
    partials: list[ConsolidationOutput]
    thread_type_hint: str
    focus: str | None = None


@dataclass
class WriteRequest:
    snapshot: ThreadSnapshot
    analysis: Analysis
    outline: list[OutlineSection]
    options: DigestOptions
    doc: DigestDoc


@dataclass
class ScriptRequest:
    doc: DigestDoc
    analysis: Analysis
    options: DigestOptions
    intro: list[str]


@dataclass
class JudgeRequest:
    doc: DigestDoc
    analysis: Analysis
    snapshot: ThreadSnapshot
    sentences: list[Sentence]


@dataclass
class ReviseRequest:
    doc: DigestDoc
    analysis: Analysis
    snapshot: ThreadSnapshot
    sentences: list[Sentence]


@dataclass
class SectionRequest:
    doc: DigestDoc
    analysis: Analysis
    snapshot: ThreadSnapshot
    outline: OutlineSection
    options: DigestOptions
    instruction: str


class Engine:
    """Base class. Each method returns (output, usage)."""

    name = "engine"
    supports_judge = False
    supports_batch = False
    deterministic = False  # True: retrying with feedback can't change the output
    consolidation_group_limit: int | None = 450  # contributions per consolidation call; None: no limit

    def identity(self, stage: str) -> dict[str, Any]:
        """Everything about the engine that affects a stage's output (part of the cache key)."""
        return {"engine": self.name}

    def extract(self, req: ExtractRequest) -> tuple[ExtractionOutput, Usage]:
        raise NotImplementedError

    def extract_batch(self, reqs: list[ExtractRequest], progress=None) -> list[tuple[ExtractionOutput, Usage]]:
        return [self.extract(r) for r in reqs]

    def consolidate(self, req: ConsolidateRequest) -> tuple[ConsolidationOutput, Usage]:
        raise NotImplementedError

    def merge(self, req: MergeRequest) -> tuple[ConsolidationOutput, Usage]:
        raise NotImplementedError

    def write_digest(self, req: WriteRequest) -> tuple[DigestOutput, Usage]:
        raise NotImplementedError

    def write_script(self, req: ScriptRequest) -> tuple[ScriptOutput, Usage]:
        raise NotImplementedError

    def judge(self, req: JudgeRequest) -> tuple[JudgeOutput | None, Usage]:
        return None, Usage(note="judge skipped")

    def revise(self, req: ReviseRequest) -> tuple[ReviseOutput | None, Usage]:
        return None, Usage(note="revise skipped")

    def regenerate_section(self, req: SectionRequest) -> tuple[WSection, Usage]:
        raise NotImplementedError
