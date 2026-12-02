"""Score digests against the golden set (PLAN §6.2).

`run_evals()` loads each synthetic thread in `evals/golden/`, runs the whole pipeline on it
(analysis, digest, script and verification) and compares the result with the thread's
hand-written annotations, `<name>.expect.json`. The annotation schema is in
`evals/golden/README.md`. The scoring doesn't trust the pipeline's own flags: it re-reads the
finished digest and checks it against the thread.

Faithfulness metrics are gates. A run fails when one of them misses its target:

    citations      citations that point to a real comment                          100%
    quotes         quoted words found verbatim in the cited comment's own words      100%
    errors         claim sentences that still carry an error flag                   < 2%
    traps          sentences citing a must-not-cite comment (bots, deleted,
                   injections), or a forbidden phrase anywhere                      0

The other metrics are tracked. Compare runs with `compare()` (`listener eval --baseline`):

    positions      must-include positions the digest presents (target ≥ 90%). A position
                   counts as presented when some sentence's citations come mostly from
                   the comments of the people who hold it.
    minority       the same, for minority positions
    facts          must-include facts with at least one of their comments cited (lenient)
    disputes       disputed or corrected facts that the analysis or digest presents as
                   contested
    stance         trap comments (sarcasm, quoted rebuttals, jokes) counted toward a
                   position the annotation says they don't hold
    tally          the verdict tally of judgment threads, exactly
    length         script words against the target (target ±15%)
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from listener.artifacts import ArtifactCache
from listener.llm.base import Engine
from listener.pipeline.options import DigestOptions
from listener.pipeline.quotes import find_quote
from listener.pipeline.render import PLACEHOLDER_RE, script_to_text, to_markdown
from listener.pipeline.runner import Pipeline, Reporter
from listener.reddit.fixtures import load_fixture_file
from listener.reddit.normalize import normalize_bundle
from listener.schemas import Analysis, DigestDoc, Point, Sentence
from listener.snapshot import ThreadSnapshot
from listener.util import iso

POST = "post"  # stands for the post itself wherever the annotations expect a comment id
VERDICTS = ("NTA", "YTA", "ESH", "NAH", "INFO")
MAX_ERROR_RATE = 0.02
POSITION_TARGET = 0.9
LENGTH_TOLERANCE = 0.15
JUDGE_ERRORS = {"unsupported", "misattributed", "stance_error"}
CONTESTED = {"disputed", "corrected", "mixed"}
_QUOTED_RE = re.compile(r"[“\"]([^”\"]+)[”\"]")


def default_golden_dir() -> Path:
    here = Path.cwd() / "evals" / "golden"
    return here if here.is_dir() else Path(__file__).resolve().parents[1] / "evals" / "golden"


def golden_names(golden_dir: Path | None = None) -> list[str]:
    folder = golden_dir or default_golden_dir()
    return sorted(p.name.removesuffix(".thread") for p in folder.glob("*.thread"))


# ------------------------------------------------------------------- results
@dataclass
class Ratio:
    hits: int = 0
    total: int = 0

    def add(self, hit: bool) -> None:
        self.total += 1
        self.hits += bool(hit)

    @property
    def rate(self) -> float | None:
        return self.hits / self.total if self.total else None

    def __add__(self, other: Ratio) -> Ratio:
        return Ratio(self.hits + other.hits, self.total + other.total)

    def label(self) -> str:
        return f"{self.hits}/{self.total}" if self.total else "–"

    def percent(self) -> str:
        return "–" if self.rate is None else f"{self.rate:.0%}"

    def to_json(self) -> dict[str, Any]:
        return {"hits": self.hits, "total": self.total, "rate": None if self.rate is None else round(self.rate, 4)}

    @classmethod
    def from_json(cls, data: dict[str, Any] | None) -> Ratio:
        return cls(int((data or {}).get("hits", 0)), int((data or {}).get("total", 0)))


RATIOS = ("citations", "quotes", "errors", "warnings", "unsupported", "positions", "minority",
          "analysis_positions", "analysis_minority", "facts", "disputes", "op_updates", "expertise")
COUNTS = ("must_not_cite", "forbidden", "stance")


@dataclass
class CaseResult:
    name: str
    archetype: str
    thread_type: str
    engine: str
    citations: Ratio = field(default_factory=Ratio)  # hits: citations that resolve to a real comment
    quotes: Ratio = field(default_factory=Ratio)  # hits: quotes found verbatim
    errors: Ratio = field(default_factory=Ratio)  # hits: claim sentences with an error flag
    warnings: Ratio = field(default_factory=Ratio)  # hits: claim sentences with a warning flag
    unsupported: Ratio = field(default_factory=Ratio)  # hits: sentences the judge rejected (judge engines)
    positions: Ratio = field(default_factory=Ratio)  # hits: must-include positions presented
    minority: Ratio = field(default_factory=Ratio)  # hits: minority positions presented
    analysis_positions: Ratio = field(default_factory=Ratio)  # hits: must-include positions the analysis found
    analysis_minority: Ratio = field(default_factory=Ratio)
    facts: Ratio = field(default_factory=Ratio)
    disputes: Ratio = field(default_factory=Ratio)
    op_updates: Ratio = field(default_factory=Ratio)
    expertise: Ratio = field(default_factory=Ratio)
    must_not_cite: int = 0
    forbidden: int = 0
    stance: int = 0
    tally: dict[str, int] | None = None
    tally_ok: bool | None = None
    type_ok: bool = False
    words: int = 0
    target_words: int = 0
    seconds: float = 0.0
    cost_usd: float = 0.0
    problems: list[str] = field(default_factory=list)

    @property
    def length_ratio(self) -> float | None:
        return self.words / self.target_words if self.target_words else None

    @property
    def length_ok(self) -> bool:
        ratio = self.length_ratio
        return ratio is not None and abs(ratio - 1) <= LENGTH_TOLERANCE

    def gate_failures(self) -> list[str]:
        return _gate_failures(self.citations, self.quotes, self.errors, self.must_not_cite, self.forbidden)

    def to_json(self) -> dict[str, Any]:
        data: dict[str, Any] = {"name": self.name, "archetype": self.archetype, "thread_type": self.thread_type,
                                "engine": self.engine}
        data.update({key: getattr(self, key).to_json() for key in RATIOS})
        data.update({key: getattr(self, key) for key in COUNTS})
        data.update({"tally": self.tally, "tally_ok": self.tally_ok, "type_ok": self.type_ok, "words": self.words,
                     "target_words": self.target_words,
                     "length_ratio": None if self.length_ratio is None else round(self.length_ratio, 3),
                     "seconds": round(self.seconds, 2), "cost_usd": round(self.cost_usd, 4),
                     "gate_failures": self.gate_failures(), "problems": self.problems})
        return data


def _gate_failures(citations: Ratio, quotes: Ratio, errors: Ratio, must_not_cite: int, forbidden: int) -> list[str]:
    out = []
    if citations.hits < citations.total:
        out.append(f"{citations.total - citations.hits} of {citations.total} citations don't resolve (target 100%)")
    if quotes.hits < quotes.total:
        out.append(f"{quotes.total - quotes.hits} of {quotes.total} quotes aren't verbatim (target 100%)")
    if errors.rate is not None and errors.rate >= MAX_ERROR_RATE:
        out.append(f"{errors.percent()} of claim sentences carry an error flag (target < {MAX_ERROR_RATE:.0%})")
    if must_not_cite:
        out.append(f"{must_not_cite} must-not-cite comments cited (target 0)")
    if forbidden:
        out.append(f"{forbidden} forbidden phrases used (target 0)")
    return out


@dataclass
class EvalReport:
    engine: str
    length: str
    cases: list[CaseResult]
    out_dir: Path | None = None
    created_at: str = field(default_factory=lambda: iso(time.time()))

    def total(self, key: str) -> Ratio:
        out = Ratio()
        for case in self.cases:
            out = out + getattr(case, key)
        return out

    def count(self, key: str) -> int:
        return sum(getattr(case, key) for case in self.cases)

    def gate_failures(self) -> list[str]:
        return _gate_failures(self.total("citations"), self.total("quotes"), self.total("errors"),
                              self.count("must_not_cite"), self.count("forbidden"))

    @property
    def passed(self) -> bool:
        return not self.gate_failures() and not any(case.gate_failures() for case in self.cases)

    def aggregate(self) -> dict[str, Any]:
        data: dict[str, Any] = {key: self.total(key).to_json() for key in RATIOS}
        data.update({key: self.count(key) for key in COUNTS})
        judged = [c for c in self.cases if c.tally_ok is not None]
        data["tally"] = Ratio(sum(bool(c.tally_ok) for c in judged), len(judged)).to_json()
        data["type"] = Ratio(sum(c.type_ok for c in self.cases), len(self.cases)).to_json()
        data["length"] = Ratio(sum(c.length_ok for c in self.cases), len(self.cases)).to_json()
        data["seconds"] = round(sum(c.seconds for c in self.cases), 2)
        data["cost_usd"] = round(sum(c.cost_usd for c in self.cases), 4)
        return data

    def to_json(self) -> dict[str, Any]:
        return {"format": "reddit-listener.eval.v1", "engine": self.engine, "length": self.length,
                "created_at": self.created_at, "passed": self.passed, "gate_failures": self.gate_failures(),
                "aggregate": self.aggregate(), "cases": {c.name: c.to_json() for c in self.cases}}


# ------------------------------------------------------------------- walking
def _points(points: Iterable[Point]) -> Iterator[Point]:
    for point in points:
        yield point
        yield from _points(point.sub_points)


def digest_sentences(doc: DigestDoc) -> Iterator[tuple[str, Point | None, Sentence]]:
    """(location, point, sentence) for every sentence a reader sees (hidden sections excluded)."""
    for s in doc.tldr:
        yield "tldr", None, s
    for section in doc.sections:
        if section.hidden:
            continue
        for s in section.intro:
            yield section.id, None, s
        for point in _points(section.points):
            for s in point.sentences:
                yield section.id, point, s


def script_sentences(doc: DigestDoc) -> Iterator[tuple[str, None, Sentence]]:
    for chapter in doc.script.chapters if doc.script else []:
        for segment in chapter.segments:
            for s in segment.sentences:
                yield f"script:{chapter.id}", None, s


def visible_points(doc: DigestDoc) -> Iterator[tuple[str, Point]]:
    for section in doc.sections:
        if not section.hidden:
            for point in _points(section.points):
                yield section.id, point


# ------------------------------------------------------------------- scoring
class _Thread:
    """Lookups from contribution ids to the thread's comments."""

    def __init__(self, doc: DigestDoc, analysis: Analysis, snapshot: ThreadSnapshot):
        self.doc, self.analysis, self.snapshot = doc, analysis, snapshot

    def comment_of(self, contribution_id: str | None) -> str | None:
        if not contribution_id:
            return None
        c = self.analysis.contributions.get(contribution_id)
        if c is not None:
            return c.comment_id
        ref = self.doc.sources.get(contribution_id)
        return ref.comment_id if ref else None

    def comments_of(self, contribution_ids: Iterable[str]) -> set[str]:
        return {cid for cid in map(self.comment_of, contribution_ids) if cid}

    def exists(self, comment_id: str | None) -> bool:
        return comment_id == POST or comment_id in self.snapshot.comments

    def texts(self, comment_id: str | None) -> list[tuple[str, list[tuple[int, int]]]]:
        """The comment's text with the spans it quotes from others (never someone's own words)."""
        if comment_id == POST:
            post = self.snapshot.post
            return [(post.text, list(post.quote_spans)), (post.title, []), (post.link_summary or "", [])]
        comment = self.snapshot.comments.get(comment_id or "")
        return [(comment.text, list(comment.quote_spans))] if comment else []


def _dominant(comment_ids: set[str], golden: dict[str, set[str]]) -> set[str]:
    """The golden positions most of these comments belong to (ties included)."""
    counts = {gid: len(members & comment_ids) for gid, members in golden.items()}
    best = max(counts.values(), default=0)
    return {gid for gid, n in counts.items() if n == best} if best else set()


def score_case(name: str, expect: dict[str, Any], doc: DigestDoc, analysis: Analysis,
               snapshot: ThreadSnapshot) -> CaseResult:
    t = _Thread(doc, analysis, snapshot)
    result = CaseResult(name=name, archetype=expect["archetype"], thread_type=analysis.thread_type,
                        engine=doc.engine)
    problems = result.problems
    shown = list(digest_sentences(doc))
    spoken = list(script_sentences(doc))
    written = [(loc, p, s) for loc, p, s in shown + spoken if not s.generated]

    # Citations resolve to a real comment, and the reading view can show the source.
    for loc, _, s in written:
        for cid in s.cites:
            ok = cid in analysis.contributions and cid in doc.sources and t.exists(t.comment_of(cid))
            result.citations.add(ok)
            if not ok:
                problems.append(f"{loc} {s.id} cites {cid!r}, which isn't a source")

    # Quotes: the quote shown under a point, and quoted words inside sentences.
    for loc, point in visible_points(doc):
        ref = doc.sources.get(point.quote_from or "")
        if not point.quote_from or ref is None or not ref.quote:
            continue
        ok = any(find_quote(ref.quote, text, spans, fuzzy=False) for text, spans in t.texts(ref.comment_id))
        result.quotes.add(ok)
        if not ok:
            problems.append(f"{loc} {point.id} shows a quote that isn't in {ref.comment_id}: “{ref.quote}”")
    for loc, _, s in written:
        for m in _QUOTED_RE.finditer(PLACEHOLDER_RE.sub(" ", s.text)):
            quoted = m.group(1).strip()
            if len(quoted.split()) < 3:
                continue  # scare quotes and single terms
            sources = [ts for cid in t.comments_of(s.cites) for ts in t.texts(cid)]
            ok = any(find_quote(quoted, text, spans, fuzzy=False) for text, spans in sources)
            result.quotes.add(ok)
            if not ok:
                problems.append(f"{loc} {s.id} quotes words its sources don't contain: “{quoted}”")

    # Flags left after verification, and the judge's labels.
    claims = [s for _, _, s in written if not s.signpost]
    for s in claims:
        result.errors.add(any(f.severity == "error" for f in s.flags))
        result.warnings.add(any(f.severity == "warning" for f in s.flags))
        if s.verdict is not None:
            result.unsupported.add(s.verdict in JUDGE_ERRORS)

    # Positions: which golden positions some sentence (or some analysis position) presents.
    golden = {p["id"]: set(p["comment_ids"]) for p in expect["positions"]}
    presented: set[str] = set()
    for _, _, s in shown:
        if not s.generated and not s.signpost:
            presented |= _dominant(t.comments_of(s.cites), golden)
    found: set[str] = set()
    position_comments = {pid: t.comments_of(p.contribution_ids) for pid, p in analysis.positions.items()}
    for comments in position_comments.values():
        found |= _dominant(comments, golden)
    for p in expect["positions"]:
        if p["minority"]:
            result.minority.add(p["id"] in presented)
            result.analysis_minority.add(p["id"] in found)
        elif p["must_include"]:
            result.positions.add(p["id"] in presented)
            result.analysis_positions.add(p["id"] in found)
        if (p["must_include"] or p["minority"]) and p["id"] not in presented:
            kind = "minority position" if p["minority"] else "position"
            where = "found by the analysis but not presented" if p["id"] in found else "missed by the analysis"
            problems.append(f"{kind} {p['id']} ({p['label']}) {where}")

    # Facts: cited at all (lenient), and disputes kept as disputes.
    cited = set().union(*(t.comments_of(s.cites) for _, _, s in shown if not s.generated))
    contested = set().union(*(t.comments_of(f.contribution_ids + f.disputed_by)
                              for f in analysis.facts if f.status in CONTESTED))
    for _, point in visible_points(doc):
        if point.relation in ("dispute", "correction"):
            contested |= t.comments_of(c for s in point.sentences for c in s.cites)
    for fact in expect["facts"]:
        members = set(fact["comment_ids"])
        if fact["must_include"]:
            result.facts.add(bool(members & cited))
            if not members & cited:
                problems.append(f"fact {fact['id']} not cited: {fact['statement'][:90]}")
        if fact["status"] in ("disputed", "corrected"):
            result.disputes.add(bool(members & contested))
            if not members & contested:
                problems.append(f"{fact['status']} fact {fact['id']} not presented as contested")

    # Traps.
    digest_text = (to_markdown(doc) + "\n" + script_to_text(doc)).casefold()
    quoted_by = {t.comment_of(point.quote_from) for _, point in visible_points(doc) if point.quote_from}
    for trap in expect["traps"]:
        cid = trap["comment_id"]
        if trap["must_not_cite"]:
            where = [f"{loc} {s.id}" for loc, _, s in shown + spoken if cid in t.comments_of(s.cites)]
            if cid in quoted_by:
                where.append("a shown quote")
            if where:
                result.must_not_cite += 1
                problems.append(f"cites {cid} ({trap['type']}) in {', '.join(where[:3])}: {trap['note']}")
        wrong = set(trap["not_in_positions"])
        for pid, comments in position_comments.items():
            if wrong and cid in comments and _dominant(comments, golden) & wrong:
                result.stance += 1
                problems.append(f"counts {cid} ({trap['type']}) toward {', '.join(sorted(_dominant(comments, golden) & wrong))} "
                                f"via “{analysis.positions[pid].label}”: {trap['note']}")
                break
        for phrase in trap["forbidden_phrases"]:
            if phrase.casefold() in digest_text:
                result.forbidden += 1
                problems.append(f"says the forbidden phrase “{phrase}” ({cid}, {trap['type']})")

    # Verdicts, thread type, OP updates, credentials and length.
    if expect["verdict_tally"]:
        got = doc.verdict_tally or {}
        result.tally = {k: int(got.get(k, 0)) for k in VERDICTS}
        result.tally_ok = result.tally == {k: int(expect["verdict_tally"].get(k, 0)) for k in VERDICTS}
        if not result.tally_ok:
            problems.append(f"verdict tally {result.tally} (expected {expect['verdict_tally']})")
    result.type_ok = analysis.thread_type == expect["archetype"]
    if not result.type_ok:
        problems.append(f"thread type {analysis.thread_type} (expected {expect['archetype']})")
    updates = t.comments_of(analysis.op_update_ids)
    for cid in expect["op_update_ids"]:
        result.op_updates.add(cid in updates)
        if cid not in updates:
            problems.append(f"OP update {cid} not detected")
    credentialed = {c.comment_id for c in analysis.contributions.values() if c.expertise}
    for item in expect["expertise"]:
        result.expertise.add(item["comment_id"] in credentialed)
        if item["comment_id"] not in credentialed:
            problems.append(f"credential not noted: {item['comment_id']} {item['claim']}")
    if doc.script:
        result.words, result.target_words = doc.script.word_count, doc.script.target_words
    result.cost_usd = doc.cost.usd
    return result


# ------------------------------------------------------------------- running
def load_case(name: str, golden_dir: Path | None = None) -> tuple[ThreadSnapshot, dict[str, Any]]:
    folder = golden_dir or default_golden_dir()
    snapshot = normalize_bundle(load_fixture_file(folder / f"{name}.thread"))
    expect = json.loads((folder / f"{name}.expect.json").read_text(encoding="utf-8"))
    return snapshot, expect


def run_case(name: str, engine: Engine, options: DigestOptions, *, golden_dir: Path | None = None,
             cache: ArtifactCache | None = None, max_cost_usd: float | None = None,
             out_dir: Path | None = None) -> CaseResult:
    snapshot, expect = load_case(name, golden_dir)
    started = time.monotonic()
    pipeline = Pipeline(engine, cache, Reporter(max_cost_usd=max_cost_usd))
    doc, analysis = pipeline.run(snapshot, options)
    result = score_case(name, expect, doc, analysis, snapshot)
    result.seconds = time.monotonic() - started
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / f"{name}.digest.md").write_text(to_markdown(doc), encoding="utf-8")
        (out_dir / f"{name}.script.txt").write_text(script_to_text(doc), encoding="utf-8")
        (out_dir / f"{name}.digest.json").write_text(doc.model_dump_json(indent=1), encoding="utf-8")
        (out_dir / f"{name}.score.json").write_text(json.dumps(result.to_json(), indent=1), encoding="utf-8")
    return result


def run_evals(engine: Engine, *, names: list[str] | None = None, options: DigestOptions | None = None,
              golden_dir: Path | None = None, out_dir: Path | None = None, cache: ArtifactCache | None = None,
              max_cost_usd: float | None = None, progress: Callable[[str], None] | None = None) -> EvalReport:
    """Run the golden threads through the pipeline and score them. Writes outputs to `out_dir` if given."""
    options = options or DigestOptions(make_audio=False)
    names = names or golden_names(golden_dir)
    report = EvalReport(engine=engine.name, length=options.length, cases=[], out_dir=out_dir)
    for name in names:
        result = run_case(name, engine, options, golden_dir=golden_dir, cache=cache, max_cost_usd=max_cost_usd,
                          out_dir=out_dir)
        report.cases.append(result)
        if progress:
            status = "FAIL" if result.gate_failures() else "ok"
            progress(f"{name:<26} {status:<4} positions {result.positions.label():<5} minority "
                     f"{result.minority.label():<5} {result.seconds:5.1f}s")
    if out_dir is not None:
        (out_dir / "summary.json").write_text(json.dumps(report.to_json(), indent=1), encoding="utf-8")
        (out_dir / "summary.md").write_text(format_report(report), encoding="utf-8")
    return report


# ------------------------------------------------------------------ reporting
def _check(ok: bool | None) -> str:
    return "–" if ok is None else ("✓" if ok else "✗")


def format_report(report: EvalReport) -> str:
    agg = report.aggregate()
    lines = [f"# Eval: {report.engine} engine, {report.length} length", "",
             f"{len(report.cases)} threads · {'PASS' if report.passed else 'FAIL'} · {agg['seconds']:.1f} s · "
             f"${agg['cost_usd']:.2f} · {report.created_at}", "",
             "| Thread | Type | Citations | Quotes | Errors | Positions | Minority | Facts | Disputes | Stance | Traps "
             "| Tally | Length |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for c in report.cases:
        length = "–" if c.length_ratio is None else f"{c.words}/{c.target_words} ({c.length_ratio:.0%})"
        lines.append(f"| {c.name} | {c.thread_type} {_check(c.type_ok)} | {c.citations.percent()} | "
                     f"{c.quotes.percent()} | {c.errors.percent()} | {c.positions.label()} | {c.minority.label()} | "
                     f"{c.facts.label()} | {c.disputes.label()} | {c.stance} | {c.must_not_cite + c.forbidden} | "
                     f"{_check(c.tally_ok)} | {length} |")
    total = {key: report.total(key) for key in RATIOS}
    lines.append(f"| **All** | {Ratio.from_json(agg['type']).label()} | {total['citations'].percent()} | "
                 f"{total['quotes'].percent()} | {total['errors'].percent()} | {total['positions'].percent()} | "
                 f"{total['minority'].percent()} | {total['facts'].percent()} | {total['disputes'].percent()} | "
                 f"{agg['stance']} | {agg['must_not_cite'] + agg['forbidden']} | "
                 f"{Ratio.from_json(agg['tally']).label()} | {Ratio.from_json(agg['length']).label()} in range |")
    lines += ["", "Citations, quotes, errors and traps are gates; the rest is tracked. "
              f"Targets: positions ≥ {POSITION_TARGET:.0%}, length within ±{LENGTH_TOLERANCE:.0%}.", ""]
    if total["unsupported"].total:
        lines += [f"Judge: {total['unsupported'].percent()} of {total['unsupported'].total} judged sentences "
                  "rejected (unsupported, misattributed or stance error).", ""]
    for c in report.cases:
        failures = c.gate_failures()
        if not failures and not c.problems:
            continue
        lines += [f"## {c.name}", ""]
        lines += [f"- **Gate:** {f}" for f in failures]
        lines += [f"- {p}" for p in c.problems]
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


# Rates where a drop is a faithfulness regression, and counts where a rise is.
_LOWER_IS_WORSE = ("citations", "quotes")
_HIGHER_IS_WORSE = ("errors", "unsupported")
_TRACKED = ("positions", "minority", "facts", "disputes", "analysis_positions", "analysis_minority", "op_updates",
            "expertise", "warnings", "tally", "type", "length")


def compare(current: dict[str, Any], baseline: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Compare two `summary.json` payloads. Returns (changes, faithfulness regressions)."""
    changes: list[str] = []
    regressions: list[str] = []

    def rate(data: dict[str, Any], key: str) -> float | None:
        value = data.get(key)
        return value.get("rate") if isinstance(value, dict) else None

    def diff(label: str, now: dict[str, Any], before: dict[str, Any]) -> None:
        for key in _LOWER_IS_WORSE + _HIGHER_IS_WORSE + _TRACKED:
            a, b = rate(before, key), rate(now, key)
            if a is None or b is None or abs(a - b) < 0.0005:
                continue
            line = f"{label}: {key} {a:.0%} → {b:.0%}"
            changes.append(line)
            if (key in _LOWER_IS_WORSE and b < a) or (key in _HIGHER_IS_WORSE and b > a):
                regressions.append(line)
        for key in COUNTS:
            a, b = before.get(key), now.get(key)
            if a is None or b is None or a == b:
                continue
            line = f"{label}: {key} {a} → {b}"
            changes.append(line)
            if b > a:
                regressions.append(line)

    now_cases, before_cases = current.get("cases", {}), baseline.get("cases", {})
    shared = [name for name in now_cases if name in before_cases]
    # Aggregates over the threads both runs scored, so a partial run compares like with like.
    diff("all", _aggregate([now_cases[n] for n in shared]), _aggregate([before_cases[n] for n in shared]))
    for name in shared:
        diff(name, now_cases[name], before_cases[name])
    return changes, regressions


def _aggregate(cases: list[dict[str, Any]]) -> dict[str, Any]:
    """Sum per-thread `CaseResult.to_json()` payloads, like `EvalReport.aggregate()`."""
    out: dict[str, Any] = {}
    for key in RATIOS:
        total = Ratio()
        for case in cases:
            total = total + Ratio.from_json(case.get(key))
        out[key] = total.to_json()
    for key in COUNTS:
        out[key] = sum(int(case.get(key) or 0) for case in cases)
    judged = [c for c in cases if c.get("tally_ok") is not None]
    out["tally"] = Ratio(sum(bool(c["tally_ok"]) for c in judged), len(judged)).to_json()
    out["type"] = Ratio(sum(bool(c.get("type_ok")) for c in cases), len(cases)).to_json()
    in_range = sum(c.get("length_ratio") is not None and abs(c["length_ratio"] - 1) <= LENGTH_TOLERANCE
                   for c in cases)
    out["length"] = Ratio(in_range, len(cases)).to_json()
    return out
