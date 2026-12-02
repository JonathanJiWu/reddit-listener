"""The Claude engine: structured-output calls through the Anthropic API.

- The model is looked up at runtime with the Models API (the newest Opus-tier model),
  unless LISTENER_MODEL or LISTENER_MODEL_<STAGE> is set. No model ids are hard-coded.
- Every call uses structured outputs (`output_config.format` with a JSON schema generated
  from the Pydantic models), adaptive thinking, a per-stage effort level, prompt caching
  on the stable prefix, and server-side fallbacks. No sampling parameters, no prefill,
  no forced tool use.
- Refusals are surfaced as `RefusalError`; truncated outputs are retried once with a
  larger token budget.
"""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from listener.config import Settings
from listener.llm import pricing
from listener.llm.base import (ConsolidateRequest, Engine, EngineError, ExtractRequest, JudgeRequest, MergeRequest,
                               RefusalError, ReviseRequest, ScriptRequest, SectionRequest, Usage, WriteRequest)
from listener.llm.prompts import (consolidate_content, extract_content, judge_content, merge_content, prompt_version,
                                  render_section_text, revise_content, script_content, section_content,
                                  system_prompt, write_content)
from listener.pipeline.consolidate import required_comment_ids
from listener.schemas import (ConsolidationOutput, DigestOutput, ExtractionOutput, JudgeOutput, ReviseOutput,
                              ScriptOutput)

T = TypeVar("T", bound=BaseModel)

FALLBACK_BETA = "server-side-fallback-2026-07-01"
EFFORT = {"extract": "low", "consolidate": "medium", "merge": "medium", "write": "high", "section": "high",
          "script": "medium", "judge": "medium", "revise": "medium"}
MAX_TOKENS = {"extract": 16_000, "consolidate": 32_000, "merge": 32_000, "write": 32_000, "section": 16_000,
              "script": 32_000, "judge": 16_000, "revise": 16_000}
STAGE_SETTING = {"extract": "EXTRACT", "consolidate": "CONSOLIDATE", "merge": "CONSOLIDATE", "write": "WRITE",
                 "section": "WRITE", "script": "WRITE", "judge": "JUDGE", "revise": "WRITE"}
TOKEN_CEILING = 64_000
BATCH_POLL_SECONDS = 20


def output_format(model_cls: type[BaseModel]) -> dict[str, Any]:
    from anthropic import transform_schema

    return {"type": "json_schema", "schema": transform_schema(model_cls.model_json_schema())}


def resolve_default_model(client: Any) -> str:
    """The newest Opus-tier model this key can use (falls back to the newest model)."""
    try:
        models = list(client.models.list(limit=100))
    except Exception as exc:  # pragma: no cover - network errors
        raise EngineError(f"Couldn't list models with this API key: {exc}") from exc
    if not models:
        raise EngineError("No models are available for this API key.")

    def created(m: Any) -> datetime:
        value = getattr(m, "created_at", None)
        if isinstance(value, datetime):
            return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return datetime.min.replace(tzinfo=timezone.utc)

    opus = [m for m in models if "opus" in f"{m.id} {getattr(m, 'display_name', '')}".lower()]
    return max(opus or models, key=created).id


class ClaudeEngine(Engine):
    supports_judge = True
    supports_batch = True

    def __init__(self, settings: Settings, client: Any | None = None):
        if client is None:
            if not settings.anthropic_api_key:
                raise EngineError("ANTHROPIC_API_KEY is not set.")
            import anthropic

            client = anthropic.Anthropic(api_key=settings.anthropic_api_key, max_retries=4)
        self.client = client
        self.settings = settings
        self._default_model: str | None = None
        self._lock = threading.Lock()
        self.name = "claude"

    # ---------------------------------------------------------------- models
    def model(self, stage: str) -> str:
        explicit = self.settings.model_for(STAGE_SETTING[stage])
        if explicit:
            return explicit
        with self._lock:
            if self._default_model is None:
                self._default_model = resolve_default_model(self.client)
            return self._default_model

    def identity(self, stage: str) -> dict[str, Any]:
        return {"engine": "claude", "model": self.model(stage), "effort": EFFORT[stage],
                "prompt": prompt_version(stage)}

    # ------------------------------------------------------------------ core
    def params(self, stage: str, stable: str, variable: str, model_cls: type[BaseModel], *,
               max_tokens: int | None = None, model: str | None = None) -> dict[str, Any]:
        return {
            "model": model or self.model(stage),
            "max_tokens": max_tokens or MAX_TOKENS[stage],
            "system": [{"type": "text", "text": system_prompt(stage), "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": [
                {"type": "text", "text": stable, "cache_control": {"type": "ephemeral"}},
                {"type": "text", "text": variable},
            ]}],
            "thinking": {"type": "adaptive"},
            "output_config": {"effort": EFFORT[stage], "format": output_format(model_cls)},
        }

    def call(self, stage: str, stable: str, variable: str, model_cls: type[T]) -> tuple[T, Usage]:
        max_tokens = MAX_TOKENS[stage]
        model = self.model(stage)
        last_error: Exception | None = None
        for attempt in range(3):
            params = self.params(stage, stable, variable, model_cls, max_tokens=max_tokens, model=model)
            started = time.monotonic()
            try:
                with self.client.beta.messages.stream(**params, betas=[FALLBACK_BETA], fallbacks="default") as stream:
                    message = stream.get_final_message()
            except EngineError:
                raise
            except Exception as exc:
                raise EngineError(f"The {stage} call failed: {exc}") from exc
            usage = self._usage(message, started)
            stop = getattr(message, "stop_reason", None)
            if stop == "refusal":
                details = getattr(message, "stop_details", None)
                recommended = getattr(details, "recommended_model", None) if details else None
                if recommended and recommended != model and attempt == 0:
                    model = recommended
                    continue
                raise RefusalError(stage, getattr(details, "category", None), getattr(details, "explanation", None))
            if stop == "max_tokens":
                if max_tokens >= TOKEN_CEILING:
                    raise EngineError(f"The {stage} output was too long even with {max_tokens} tokens.")
                max_tokens = min(TOKEN_CEILING, max_tokens * 2)
                continue
            try:
                return self.parse(message, model_cls), usage
            except (ValidationError, ValueError) as exc:
                last_error = exc
                continue
        raise EngineError(f"The {stage} step returned unusable output: {last_error}")

    @staticmethod
    def parse(message: Any, model_cls: type[T]) -> T:
        text = "".join(getattr(b, "text", "") for b in message.content if getattr(b, "type", None) == "text")
        if not text.strip():
            raise ValueError("empty response")
        return model_cls.model_validate_json(text)

    @staticmethod
    def _usage(message: Any, started: float, *, batch: bool = False) -> Usage:
        u = getattr(message, "usage", None)
        model = getattr(message, "model", None)
        inp = getattr(u, "input_tokens", 0) or 0
        out = getattr(u, "output_tokens", 0) or 0
        cache_read = getattr(u, "cache_read_input_tokens", 0) or 0
        cache_write = getattr(u, "cache_creation_input_tokens", 0) or 0
        return Usage(model=model, input_tokens=inp, output_tokens=out, cache_read_tokens=cache_read,
                     cache_write_tokens=cache_write,
                     cost_usd=pricing.cost(model, input_tokens=inp, output_tokens=out, cache_read=cache_read,
                                           cache_write=cache_write, batch=batch),
                     duration_ms=int((time.monotonic() - started) * 1000), note="batch" if batch else None)

    # ---------------------------------------------------------------- stages
    def extract(self, req: ExtractRequest):
        return self.call("extract", *extract_content(req), ExtractionOutput)

    def extract_batch(self, reqs: list[ExtractRequest], progress=None):
        """Economy mode: submit all extraction calls as one Message Batch (about half price)."""
        if not reqs:
            return []
        requests = [{"custom_id": f"x{n}", "params": self.params("extract", *extract_content(r), ExtractionOutput)}
                    for n, r in enumerate(reqs)]
        started = time.monotonic()
        try:
            batch = self.client.beta.messages.batches.create(requests=requests)
            while getattr(batch, "processing_status", "ended") != "ended":
                if progress:
                    counts = getattr(batch, "request_counts", None)
                    done = (getattr(counts, "succeeded", 0) or 0) + (getattr(counts, "errored", 0) or 0)
                    progress(done, len(reqs), "Waiting for batch results")
                time.sleep(BATCH_POLL_SECONDS)
                batch = self.client.beta.messages.batches.retrieve(batch.id)
            entries = {e.custom_id: e for e in self.client.beta.messages.batches.results(batch.id)}
        except Exception as exc:
            raise EngineError(f"The batch request failed: {exc}") from exc
        out = []
        for n, req in enumerate(reqs):
            entry = entries.get(f"x{n}")
            result = getattr(entry, "result", None)
            message = getattr(result, "message", None)
            if getattr(result, "type", None) == "succeeded" and getattr(message, "stop_reason", None) == "end_turn":
                try:
                    out.append((self.parse(message, ExtractionOutput), self._usage(message, started, batch=True)))
                    continue
                except (ValidationError, ValueError):
                    pass
            out.append(self.extract(req))  # fall back to a direct call for this chunk
        return out

    def consolidate(self, req: ConsolidateRequest):
        contributions = {c.id: c for c in req.contributions}
        required = sorted(required_comment_ids(req.snapshot, contributions))
        return self.call("consolidate", *consolidate_content(req, required), ConsolidationOutput)

    def merge(self, req: MergeRequest):
        return self.call("merge", *merge_content(req), ConsolidationOutput)

    def write_digest(self, req: WriteRequest):
        return self.call("write", *write_content(req), DigestOutput)

    def write_script(self, req: ScriptRequest):
        return self.call("script", *script_content(req), ScriptOutput)

    def judge(self, req: JudgeRequest):
        return self.call("judge", *judge_content(req), JudgeOutput)

    def revise(self, req: ReviseRequest):
        return self.call("revise", *revise_content(req), ReviseOutput)

    def regenerate_section(self, req: SectionRequest):
        section = next((s for s in req.doc.sections if s.id == req.outline.id), None)
        current = render_section_text(req.doc, section) if section else "(empty)"
        output, usage = self.call("section", *section_content(req, current), DigestOutput)
        for ws in output.sections:
            if ws.outline_id == req.outline.id:
                return ws, usage
        if output.sections:
            ws = output.sections[0]
            ws.outline_id = req.outline.id
            return ws, usage
        raise EngineError("The rewrite returned no section.")


def schema_preview(model_cls: type[BaseModel]) -> str:
    """For debugging: the transformed JSON schema sent to the API."""
    return json.dumps(output_format(model_cls), indent=2)
