"""Run the digest pipeline (PLAN §4).

triage → extract (map, in parallel) → consolidate (reduce) → stats and ranking → outline →
write → script → verify (checks, judge, one revise round).

Every engine call goes through the artifact cache, keyed by everything that affects its
output, so a resumed job skips finished work and a refreshed thread only re-reads the
chunks that changed. Costs are tracked per stage and a job stops at the cost limit.
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict
from typing import Any, Callable, TypeVar

from pydantic import BaseModel, ValidationError

from listener.artifacts import ArtifactCache
from listener.llm import pricing
from listener.llm.base import (BudgetExceeded, ConsolidateRequest, Engine, EngineError, ExtractRequest,
                               JudgeRequest, MergeRequest, ReviseRequest, ScriptRequest, SectionRequest, Usage,
                               WriteRequest)
from listener.pipeline import consolidate as cons
from listener.pipeline.encode import encode_comments, encode_post, estimate_tokens
from listener.pipeline.extract import ChunkResult, needs_retry, validate_extraction
from listener.pipeline.options import DigestOptions
from listener.pipeline.outline import build_outline
from listener.pipeline.render import intro_sentences
from listener.pipeline.stats import compute_stats, rank_and_select, verdict_tally
from listener.pipeline.triage import Chunk, TriageResult, looks_like_injection, triage
from listener.pipeline.verify import (apply_judge, find_sentence, needs_revision, remove_sentence, run_checks,
                                      section_confidence, summarize, whole_digest_checks)
from listener.pipeline.write import assemble_digest, assemble_script, doc_skeleton, replace_section
from listener.schemas import (Analysis, AnalysisCoverage, ConsolidationOutput, Contribution, CostInfo, DigestDoc,
                              DigestOutput, Exchange, ExtractionOutput, JudgeOutput, ReviseOutput, ScriptOutput,
                              Sentence)
from listener.snapshot import ThreadSnapshot
from listener.util import hash_obj, human_int, short_date

PIPELINE_VERSION = "2"
JUDGE_BATCH = 60
# Share of the progress bar for each stage.
STAGES = (("triage", 0.02), ("extract", 0.53), ("consolidate", 0.13), ("write", 0.14), ("script", 0.10),
          ("verify", 0.08))
T = TypeVar("T", bound=BaseModel)
ProgressFn = Callable[[str, float, str], None]  # (stage, overall fraction 0..1, message)
LogFn = Callable[[str, str, "str | None"], None]  # (level, message, stage)
RecordFn = Callable[[str, Usage, bool], None]  # (stage, usage, cached)


class Cancelled(Exception):
    """The user cancelled the job."""


class Reporter:
    """Progress, log lines, cost accounting and the cost limit for one job."""

    def __init__(self, *, progress: ProgressFn | None = None, log: LogFn | None = None,
                 record: RecordFn | None = None, max_cost_usd: float | None = None,
                 cancelled: Callable[[], bool] | None = None):
        self._progress, self._log, self._record = progress, log, record
        self.max_cost_usd = max_cost_usd
        self._cancelled = cancelled
        self.cost = CostInfo()
        self._lock = threading.Lock()

    def check(self) -> None:
        if self._cancelled is not None and self._cancelled():
            raise Cancelled("Cancelled.")

    def stage(self, stage: str, fraction: float = 0.0, message: str = "") -> None:
        self.check()
        done, overall = 0.0, None
        for name, weight in STAGES:
            if name == stage:
                overall = done + weight * max(0.0, min(1.0, fraction))
                break
            done += weight
        if self._progress:
            self._progress(stage, round(overall if overall is not None else done, 4), message)

    def log(self, message: str, *, level: str = "info", stage: str | None = None) -> None:
        if self._log:
            self._log(level, message, stage)

    def usage(self, stage: str, usage: Usage, *, cached: bool) -> None:
        with self._lock:
            info = self.cost
            if cached:
                info.cached_calls += 1
            else:
                info.calls += 1
                info.usd = round(info.usd + usage.cost_usd, 6)
                info.input_tokens += usage.input_tokens + usage.cache_read_tokens + usage.cache_write_tokens
                info.output_tokens += usage.output_tokens
                info.by_stage[stage] = round(info.by_stage.get(stage, 0.0) + usage.cost_usd, 6)
            over = self.max_cost_usd is not None and self.max_cost_usd > 0 and info.usd > self.max_cost_usd
            spent = info.usd
        if self._record:
            self._record(stage, usage, cached)
        if over:
            raise BudgetExceeded(f"This digest has cost ${spent:.2f} so far, over the ${self.max_cost_usd:.2f} "
                                 "limit. Raise the limit in Settings, or choose fewer comments.")


# ---------------------------------------------------------------- helpers
def coverage_dict(snapshot: ThreadSnapshot, analysis: Analysis) -> dict[str, Any]:
    cov, acov = snapshot.coverage, analysis.coverage
    return {
        "captured": cov.captured, "reported": cov.reported, "with_content": cov.with_content,
        "analyzed": acov.comments_selected, "skipped_budget": acov.comments_skipped_budget,
        "noise": acov.comments_noise, "failed": acov.comments_failed, "contributions": acov.contributions,
        "deleted": cov.deleted, "removed": cov.removed, "bots": cov.bots,
        "unexpanded_comments": cov.unexpanded_comments, "continue_threads": cov.continue_threads,
        "partial": cov.partial, "mode": cov.mode, "distinct_authors": analysis.distinct_authors,
        "injections": sum(1 for c in snapshot.comments.values() if c.state == "ok" and looks_like_injection(c.text)),
    }


def whats_new_ids(snapshot: ThreadSnapshot, previous: ThreadSnapshot, analysis: Analysis) -> list[str]:
    """Contributions from comments that weren't in the previous capture, OP's first, then by score."""
    old = set(previous.comments)
    new = [c for c in analysis.contributions.values()
           if not c.generated and c.comment_id != "post" and c.comment_id not in old and c.quote]
    new.sort(key=lambda c: (not c.is_op, -(c.score or 0), c.id))
    return [c.id for c in new]


def _material_hash(analysis: Analysis) -> str:
    return hash_obj(analysis.model_dump(mode="json"))


def _sentence_material(sentences: list[Sentence]) -> list:
    return [(s.id, s.text, s.cites, sorted((f.code, f.message) for f in s.flags if f.source == "check"))
            for s in sentences]


# ---------------------------------------------------------------- pipeline
class Pipeline:
    def __init__(self, engine: Engine, cache: ArtifactCache | None = None, reporter: Reporter | None = None, *,
                 concurrency: int = 4):
        self.engine = engine
        self.cache = cache or ArtifactCache(None)
        self.reporter = reporter or Reporter()
        self.concurrency = max(1, concurrency)

    # ------------------------------------------------------------ caching
    def _key(self, stage: str, material: Any) -> str:
        return ArtifactCache.key(stage, PIPELINE_VERSION, self.engine.identity(stage), material)

    def _cached(self, stage: str, material: Any, model_cls: type[T],
                call: Callable[[], tuple[T | None, Usage]]) -> T | None:
        key = self._key(stage, material)
        hit = self.cache.get_json(stage, key)
        if hit is not None:
            try:
                value = model_cls.model_validate(hit)
            except ValidationError:
                value = None
            if value is not None:
                self.reporter.usage(stage, Usage(note="cached"), cached=True)
                return value
        self.reporter.check()
        value, usage = call()
        self.reporter.usage(stage, usage, cached=False)
        if value is not None:
            self.cache.put_json(stage, key, value.model_dump(mode="json"))
        return value

    def analysis_key(self, snapshot: ThreadSnapshot, options: DigestOptions) -> str:
        return ArtifactCache.key("analysis", PIPELINE_VERSION, snapshot.id, options.analysis_key(), options.focus,
                                 self.engine.identity("extract"), self.engine.identity("consolidate"))

    def load_analysis(self, key: str) -> Analysis | None:
        raw = self.cache.get_json("analysis", key) if key else None
        if raw is None:
            return None
        try:
            return Analysis.model_validate(raw)
        except ValidationError:
            return None

    # ------------------------------------------------------------ analyze
    def analyze(self, snapshot: ThreadSnapshot, options: DigestOptions) -> Analysis:
        key = self.analysis_key(snapshot, options)
        cached = self.load_analysis(key)
        if cached is not None:
            self.reporter.stage("consolidate", 1.0, "Reusing the earlier analysis of this capture")
            return cached
        rep = self.reporter
        rep.stage("triage", 0.0, "Sorting comments")
        tri = triage(snapshot, comment_budget=options.comment_budget)
        rep.log(f"{human_int(len(tri.selected))} comments selected in {len(tri.chunks)} chunk(s); "
                f"{human_int(len(tri.noise))} set aside as noise or agreement; "
                f"{human_int(len(tri.skipped_budget))} left out by the comment budget.", stage="triage")
        results = self._extract_all(snapshot, tri, options)

        contributions: dict[str, Contribution] = {}
        exchanges: list[Exchange] = []
        failed: list[str] = []
        for result in results:
            for c in result.contributions:
                contributions[c.id] = c
            exchanges += result.exchanges
            failed += result.missing
        rep.stage("consolidate", 0.0, "Grouping similar points")
        output = self._consolidate(snapshot, list(contributions.values()), exchanges, tri, options)
        analysis = cons.build_analysis(snapshot, self.engine.name, output, contributions, exchanges, tri.agreements)
        cons.assign_roles(analysis, snapshot)
        compute_stats(analysis, snapshot)
        rank_and_select(analysis, budget=options.position_budget, minority_quota=options.minority_quota,
                        focus=options.focus)
        if analysis.thread_type == "judgment":
            analysis.verdict_tally = verdict_tally(analysis, snapshot)
        noise = set(tri.noise) | {cid for r in results for cid in r.noise}
        analysis.coverage = AnalysisCoverage(
            comments_total=len(snapshot.comments), comments_selected=len(tri.selected),
            comments_skipped_budget=len(tri.skipped_budget), comments_noise=len(noise),
            comments_extracted=len({c.comment_id for c in contributions.values() if c.comment_id != "post"}),
            comments_failed=len(failed), chunks=len(tri.chunks),
            contributions=len(contributions) + len(tri.agreements))
        if failed:
            analysis.warnings.append(f"{len(failed)} comments couldn't be analyzed and are missing from the digest.")
        if analysis.unassigned_ids:
            rep.log(f"{len(analysis.unassigned_ids)} contributions weren't placed in any position.", stage="consolidate",
                    level="warning" if len(analysis.unassigned_ids) > 10 else "info")
        self.cache.put_json("analysis", key, analysis.model_dump(mode="json"))
        rep.stage("consolidate", 1.0, f"Found {len(analysis.positions)} positions in {len(analysis.themes)} themes")
        return analysis

    def _chunk_material(self, snapshot: ThreadSnapshot, chunk: Chunk, hint: str) -> str:
        parts: list[Any] = [hint, chunk.includes_post]
        if chunk.includes_post:
            parts.append(encode_post(snapshot))
        parts.append(encode_comments(snapshot, chunk.comment_ids, chunk.context_ids))
        return hash_obj(parts)

    def _extract_all(self, snapshot: ThreadSnapshot, tri: TriageResult, options: DigestOptions) -> list[ChunkResult]:
        rep, engine, hint = self.reporter, self.engine, tri.thread_type_hint
        chunks = tri.chunks
        total = max(1, len(chunks))
        results: dict[str, ChunkResult] = {}
        pending: list[tuple[Chunk, str]] = []
        for chunk in chunks:
            key = self._key("extract", self._chunk_material(snapshot, chunk, hint))
            hit = self.cache.get_json("extract", key)
            if hit is not None:
                try:
                    results[chunk.id] = validate_extraction(snapshot, chunk, ExtractionOutput.model_validate(hit))
                    rep.usage("extract", Usage(note="cached"), cached=True)
                    continue
                except ValidationError:
                    pass
            pending.append((chunk, key))
        done = len(results)
        rep.stage("extract", done / total, f"Reading comments: {done} of {len(chunks)} parts done")
        if done:
            rep.log(f"Reused {done} of {len(chunks)} parts from an earlier run.", stage="extract")

        def finish(chunk: Chunk, key: str, output: ExtractionOutput, usage: Usage) -> ChunkResult:
            rep.usage("extract", usage, cached=False)
            result = validate_extraction(snapshot, chunk, output)
            many_missing = len(result.missing) > max(2, 0.1 * len(chunk.comment_ids))
            if not engine.deterministic and (needs_retry(result, chunk) or many_missing):
                feedback = list(result.errors[:20])
                if result.missing:
                    feedback.append("These comments have no contribution and aren't listed as noise: "
                                    + ", ".join(result.missing[:60]))
                rep.log(f"Part {chunk.id} had {len(result.errors)} problems; retrying once.", stage="extract")
                rep.check()
                retry_output, retry_usage = engine.extract(ExtractRequest(snapshot, chunk, hint, feedback))
                rep.usage("extract", retry_usage, cached=False)
                retry = validate_extraction(snapshot, chunk, retry_output)
                if len(retry.errors) + len(retry.missing) <= len(result.errors) + len(result.missing):
                    result, output = retry, retry_output
            if result.errors:
                rep.log(f"Part {chunk.id}: {len(result.errors)} items failed validation and were dropped.",
                        stage="extract", level="warning")
            self.cache.put_json("extract", key, output.model_dump(mode="json"))
            return result

        if not pending:
            return [results[c.id] for c in chunks]
        if options.economy and engine.supports_batch and len(pending) > 1:
            rep.log(f"Economy mode: sending {len(pending)} parts as one batch (slower, about half the price).",
                    stage="extract")
            reqs = [ExtractRequest(snapshot, chunk, hint) for chunk, _ in pending]
            outputs = engine.extract_batch(
                reqs, progress=lambda d, t, m: rep.stage("extract", (done + d) / total, f"{m} ({d} of {t})"))
            for (chunk, key), (output, usage) in zip(pending, outputs):
                results[chunk.id] = finish(chunk, key, output, usage)
            return [results[c.id] for c in chunks]

        lock = threading.Lock()
        stop = threading.Event()
        counter = [done]

        def work(item: tuple[Chunk, str]) -> tuple[str, ChunkResult]:
            if stop.is_set():
                raise Cancelled("Stopped.")
            rep.check()
            chunk, key = item
            output, usage = engine.extract(ExtractRequest(snapshot, chunk, hint))
            result = finish(chunk, key, output, usage)
            with lock:
                counter[0] += 1
                n = counter[0]
            rep.stage("extract", n / total, f"Reading comments: {n} of {len(chunks)} parts done")
            return chunk.id, result

        workers = 1 if engine.deterministic else min(self.concurrency, len(pending))
        if workers == 1:
            for item in pending:
                cid, result = work(item)
                results[cid] = result
        else:
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="extract") as pool:
                futures = [pool.submit(work, item) for item in pending]
                try:
                    for future in as_completed(futures):
                        cid, result = future.result()
                        results[cid] = result
                except BaseException:
                    stop.set()
                    for future in futures:
                        future.cancel()
                    raise
        return [results[c.id] for c in chunks]

    def _consolidate(self, snapshot: ThreadSnapshot, items: list[Contribution], exchanges: list[Exchange],
                     tri: TriageResult, options: DigestOptions) -> ConsolidationOutput:
        hint = tri.thread_type_hint
        limit = self.engine.consolidation_group_limit
        groups = cons.groups_for(items, limit) if limit else [items]
        if len(groups) <= 1:
            return self._consolidate_group(snapshot, items, exchanges, hint, options, None)
        partials = []
        for n, group in enumerate(groups, 1):
            self.reporter.stage("consolidate", 0.8 * (n - 1) / len(groups),
                                f"Grouping similar points: part {n} of {len(groups)}")
            comment_ids = {c.comment_id for c in group}
            group_exchanges = [e for e in exchanges if set(e.comment_ids) & comment_ids]
            partials.append(self._consolidate_group(snapshot, group, group_exchanges, hint, options,
                                                    f"{n}/{len(groups)}"))
        positions, facts = cons.merge_inputs(partials)
        self.reporter.stage("consolidate", 0.85, "Merging the groups")
        material = {"positions": positions, "facts": facts, "hint": hint, "focus": options.focus,
                    "partials": [p.model_dump(mode="json") for p in partials]}
        merged = self._cached("merge", material, ConsolidationOutput, lambda: self.engine.merge(
            MergeRequest(snapshot, positions, facts, partials, hint, options.focus)))
        return cons.expand_merge(merged, positions, facts, partials)

    def _consolidate_group(self, snapshot: ThreadSnapshot, group: list[Contribution], exchanges: list[Exchange],
                           hint: str, options: DigestOptions, label: str | None) -> ConsolidationOutput:
        material = {"contributions": [c.model_dump(mode="json") for c in group],
                    "exchanges": [e.model_dump(mode="json") for e in exchanges], "hint": hint,
                    "focus": options.focus, "group": label}
        req = ConsolidateRequest(snapshot, group, exchanges, hint, options.focus, [], label)
        output = self._cached("consolidate", material, ConsolidationOutput, lambda: self.engine.consolidate(req))
        if self.engine.deterministic:
            return output
        by_id = {c.id: c for c in group}
        issues = cons.check_consolidation(output, by_id, snapshot, allowed_ids=set(by_id))
        if not issues.errors and not issues.missing_required:
            return output
        feedback = list(issues.errors[:20])
        if issues.missing_required:
            ids = [c.id for c in group if c.comment_id in set(issues.missing_required)]
            feedback.append("Place these contributions in a position, a fact, or the noise list: " + ", ".join(ids[:60]))
        self.reporter.log(f"Consolidation had {len(issues.errors) + len(issues.missing_required)} problems; "
                          "retrying once.", stage="consolidate")
        retry_req = ConsolidateRequest(snapshot, group, exchanges, hint, options.focus, feedback, label)
        retry = self._cached("consolidate", {**material, "feedback": feedback}, ConsolidationOutput,
                             lambda: self.engine.consolidate(retry_req))
        retry_issues = cons.check_consolidation(retry, by_id, snapshot, allowed_ids=set(by_id))
        before = len(issues.errors) + len(issues.missing_required)
        after = len(retry_issues.errors) + len(retry_issues.missing_required)
        return retry if after <= before else output

    # -------------------------------------------------------------- write
    def write(self, snapshot: ThreadSnapshot, analysis: Analysis, options: DigestOptions, *,
              previous: ThreadSnapshot | None = None, analysis_key: str = "") -> DigestDoc:
        rep = self.reporter
        rep.stage("write", 0.0, "Writing the digest")
        new_ids = whats_new_ids(snapshot, previous, analysis) if previous is not None else []
        outline = build_outline(analysis, options, new_contribution_ids=new_ids)
        doc = doc_skeleton(snapshot, analysis, options, self.engine.name, coverage=coverage_dict(snapshot, analysis))
        doc.analysis_key = analysis_key
        doc.new_contribution_ids = new_ids[:12]
        if previous is not None:
            doc.previous_snapshot_id = previous.id
        material = {"analysis": _material_hash(analysis), "outline": [asdict(s) for s in outline],
                    "options": options.writing_key(), "snapshot": snapshot.id,
                    "authors": {k: (a.main, a.descriptor) for k, a in doc.authors.items()}}
        output = self._cached("write", material, DigestOutput, lambda: self.engine.write_digest(
            WriteRequest(snapshot, analysis, outline, options, doc)))
        assemble_digest(doc, output, outline, analysis, snapshot)
        if previous is not None:
            added = len(set(snapshot.comments) - set(previous.comments))
            for section in doc.sections:
                if section.kind == "whats_new":
                    section.stats_line = (f"{human_int(added)} new comments since "
                                          f"{short_date(previous.captured_at)}")
        rep.stage("script", 0.0, "Writing the listening script")
        self.build_script(doc, analysis, snapshot, options)
        rep.stage("verify", 0.0, "Checking every sentence against its sources")
        self.verify(doc, analysis, snapshot, options)
        doc.cost = self.reporter.cost.model_copy(deep=True)
        rep.stage("verify", 1.0, doc.verification.summary if doc.verification else "Checked")
        return doc

    def run(self, snapshot: ThreadSnapshot, options: DigestOptions, *,
            previous: ThreadSnapshot | None = None) -> tuple[DigestDoc, Analysis]:
        analysis = self.analyze(snapshot, options)
        doc = self.write(snapshot, analysis, options, previous=previous,
                         analysis_key=self.analysis_key(snapshot, options))
        return doc, analysis

    def build_script(self, doc: DigestDoc, analysis: Analysis, snapshot: ThreadSnapshot,
                     options: DigestOptions) -> None:
        intro = intro_sentences(doc)
        material = {"digest": [(loc, s.id, s.text, s.cites, s.signpost)
                               for loc, s in doc.all_sentences(include_script=False)],
                    "sections": [(s.id, s.kind, s.title, s.hidden) for s in doc.sections],
                    "options": options.writing_key(), "intro": intro,
                    "authors": {k: (a.main, a.descriptor) for k, a in doc.authors.items()}}
        output = self._cached("script", material, ScriptOutput, lambda: self.engine.write_script(
            ScriptRequest(doc, analysis, options, intro)))
        assemble_script(doc, output, options, analysis, snapshot)

    # ------------------------------------------------------------- verify
    def verify(self, doc: DigestDoc, analysis: Analysis, snapshot: ThreadSnapshot, options: DigestOptions, *,
               judge: bool = True) -> None:
        run_checks(doc, analysis, snapshot)
        judge_note = "skipped (offline mode)" if self.engine.deterministic else "skipped"
        revised = dropped = 0
        if judge and self.engine.supports_judge:
            targets = [s for _, s in doc.all_sentences() if not s.generated and not s.signpost and not s.edited]
            flagged = self._judge(doc, analysis, snapshot, targets)
            judge_note = f"{len(targets)} sentences reviewed, {flagged} flagged"
        to_fix = [s for _, s in doc.all_sentences() if needs_revision(s)]
        if to_fix and self.engine.deterministic:
            # Rules can't rewrite a sentence, so drop the ones that failed a hard check.
            for s in to_fix:
                if any(f.severity == "error" for f in s.flags) and remove_sentence(doc, s.id):
                    dropped += 1
        elif to_fix:
            revised, dropped, rewritten = self._revise(doc, analysis, snapshot, to_fix)
            run_checks(doc, analysis, snapshot)
            if rewritten and judge and self.engine.supports_judge:
                self._judge(doc, analysis, snapshot, rewritten)
        self.finish_verification(doc, analysis, options, judge_note=judge_note, revised=revised, dropped=dropped)

    def finish_verification(self, doc: DigestDoc, analysis: Analysis, options: DigestOptions, *,
                            judge_note: str | None = None, revised: int | None = None,
                            dropped: int | None = None) -> None:
        previous = doc.verification
        whole = whole_digest_checks(doc, analysis)
        section_confidence(doc)
        doc.verification = summarize(
            doc, judge=judge_note or (previous.judge if previous else "skipped"),
            checked=sum(1 for _ in doc.all_sentences()),
            revised=revised if revised is not None else (previous.revised if previous else 0),
            dropped=dropped if dropped is not None else (previous.dropped if previous else 0),
            whole=whole, review_gate=options.review_gate)

    def _judge(self, doc: DigestDoc, analysis: Analysis, snapshot: ThreadSnapshot, sentences: list[Sentence]) -> int:
        verdicts: dict[str, tuple[str, str]] = {}
        analysis_hash = _material_hash(analysis)
        for start in range(0, len(sentences), JUDGE_BATCH):
            batch = sentences[start:start + JUDGE_BATCH]
            material = {"sentences": _sentence_material(batch), "snapshot": snapshot.id, "analysis": analysis_hash,
                        "authors": sorted(doc.authors)}
            output = self._cached("judge", material, JudgeOutput, lambda: self.engine.judge(
                JudgeRequest(doc, analysis, snapshot, batch)))
            if output is None:
                continue
            ids = {s.id for s in batch}
            for verdict in output.verdicts:
                if verdict.sentence_id in ids:
                    verdicts[verdict.sentence_id] = (verdict.label, verdict.reason)
        return apply_judge(doc, verdicts)

    def _revise(self, doc: DigestDoc, analysis: Analysis, snapshot: ThreadSnapshot,
                sentences: list[Sentence]) -> tuple[int, int, list[Sentence]]:
        material = {"sentences": [(s.id, s.text, s.cites, sorted((f.code, f.message) for f in s.flags))
                                  for s in sentences],
                    "snapshot": snapshot.id, "analysis": _material_hash(analysis)}
        output = self._cached("revise", material, ReviseOutput, lambda: self.engine.revise(
            ReviseRequest(doc, analysis, snapshot, sentences)))
        if output is None:
            return 0, 0, []
        known = set(analysis.contributions)
        wanted = {s.id for s in sentences}
        revised = dropped = 0
        rewritten: list[Sentence] = []
        for item in output.sentences:
            if item.sentence_id not in wanted:
                continue
            target = find_sentence(doc, item.sentence_id)
            if target is None:
                continue
            text = " ".join((item.text or "").split())
            if item.action == "drop" or not text:
                if remove_sentence(doc, item.sentence_id):
                    dropped += 1
                continue
            target.text = text
            cites = [c for c in dict.fromkeys(item.cites) if c in known]
            target.cites = cites or target.cites
            target.flags = [f for f in target.flags if f.source == "user"]
            target.verdict = None
            revised += 1
            rewritten.append(target)
        return revised, dropped, rewritten

    # ------------------------------------------------------- editing helpers
    def recheck(self, doc: DigestDoc, analysis: Analysis, snapshot: ThreadSnapshot, options: DigestOptions, *,
                judge_ids: list[str] | None = None) -> None:
        """Re-run the code checks after an edit; optionally have the judge look at specific sentences."""
        run_checks(doc, analysis, snapshot)
        note = None
        if judge_ids and self.engine.supports_judge:
            targets = [s for _, s in doc.all_sentences() if s.id in set(judge_ids) and not s.generated]
            flagged = self._judge(doc, analysis, snapshot, targets)
            note = f"re-checked {len(targets)} edited sentences, {flagged} flagged"
        self.finish_verification(doc, analysis, options, judge_note=note)

    def regenerate_section(self, doc: DigestDoc, analysis: Analysis, snapshot: ThreadSnapshot,
                           options: DigestOptions, section_id: str, instruction: str = "") -> DigestDoc:
        outline = build_outline(analysis, options, new_contribution_ids=doc.new_contribution_ids)
        plan = next((s for s in outline if s.id == section_id), None)
        if plan is None:
            raise KeyError(section_id)
        self.reporter.stage("write", 0.0, f"Rewriting “{plan.title_hint}”")
        ws, usage = self.engine.regenerate_section(SectionRequest(doc, analysis, snapshot, plan, options,
                                                                  instruction.strip()))
        self.reporter.usage("section", usage, cached=False)
        section = replace_section(doc, ws, plan, analysis, snapshot)
        if section is None:
            raise EngineError("The rewrite came back empty; the section was left as it was.")
        new_ids = [s.id for s in section.intro] + [s.id for p in section.points for s in _walk(p)]
        self.recheck(doc, analysis, snapshot, options, judge_ids=new_ids)
        doc.cost = _add_cost(doc.cost, self.reporter.cost)
        return doc

    def rebuild_script(self, doc: DigestDoc, analysis: Analysis, snapshot: ThreadSnapshot,
                       options: DigestOptions) -> DigestDoc:
        self.reporter.stage("script", 0.0, "Rewriting the listening script")
        self.build_script(doc, analysis, snapshot, options)
        self.reporter.stage("verify", 0.0, "Checking the new script")
        self.verify(doc, analysis, snapshot, options)
        doc.cost = _add_cost(doc.cost, self.reporter.cost)
        return doc


def _walk(point):
    yield from point.sentences
    for sub in point.sub_points:
        yield from _walk(sub)


def _add_cost(base: CostInfo, extra: CostInfo) -> CostInfo:
    out = base.model_copy(deep=True)
    out.usd = round(out.usd + extra.usd, 6)
    out.input_tokens += extra.input_tokens
    out.output_tokens += extra.output_tokens
    out.calls += extra.calls
    out.cached_calls += extra.cached_calls
    for stage, usd in extra.by_stage.items():
        out.by_stage[stage] = round(out.by_stage.get(stage, 0.0) + usd, 6)
    return out


# ---------------------------------------------------------------- estimates
def estimate_cost(snapshot: ThreadSnapshot, options: DigestOptions, *, model: str | None = None,
                  engine_name: str = "claude") -> dict[str, Any]:
    """A rough preflight estimate of tokens, cost and time for a digest."""
    tri = triage(snapshot, comment_budget=options.comment_budget)
    post_tokens = estimate_tokens(encode_post(snapshot))
    system = 2500  # system prompt + instructions per call
    extract_in = sum(c.tokens + system + (post_tokens if c.includes_post else 0) for c in tri.chunks)
    extract_out = 90 * len(tri.selected) + 400 * len(tri.chunks)
    contributions = int(1.3 * len(tri.selected))
    consolidate_in = system + 75 * contributions + post_tokens
    consolidate_out = 30 * contributions + 2500
    groups = max(1, -(-contributions // cons.GROUP_LIMIT))
    if groups > 1:
        consolidate_in += 150 * contributions // 5
        consolidate_out += 4000
    words = options.target_words
    write_in = system + 12_000 + 40 * min(contributions, 400)
    write_out = int(words * 2.4) + 6000
    script_in = system + int(words * 3.2) + 4000
    script_out = int(words * 2.0) + 3000
    judge_in = system + int(words * 4) + 15_000
    judge_out = 3500
    revise_in, revise_out = 12_000, 2500
    inp = extract_in + consolidate_in + write_in + script_in + judge_in + revise_in
    out = extract_out + consolidate_out + write_out + script_out + judge_out + revise_out
    if engine_name == "heuristic":
        usd = 0.0
    else:
        extract_usd = pricing.estimate(model, input_tokens=extract_in, output_tokens=extract_out,
                                       cached_fraction=0.1)
        if options.economy:
            extract_usd *= pricing.BATCH_FACTOR
        rest = pricing.estimate(model, input_tokens=inp - extract_in, output_tokens=out - extract_out,
                                cached_fraction=0.15)
        usd = round(extract_usd + rest, 2)
    minutes = 1 + len(tri.chunks) * 0.6 / 4 + 2.5 if engine_name != "heuristic" else 0.2
    if options.economy and engine_name != "heuristic":
        minutes = max(minutes, 15)
    return {"usd": usd, "input_tokens": inp, "output_tokens": out, "chunks": len(tri.chunks),
            "comments_selected": len(tri.selected), "comments_noise": len(tri.noise),
            "comments_skipped": len(tri.skipped_budget), "thread_type": tri.thread_type_hint,
            "minutes": round(minutes, 1), "low_usd": round(usd * 0.6, 2), "high_usd": round(usd * 1.6, 2)}
