"""The eval runner: the golden set passes its gates, and the scorer catches what it should."""

from __future__ import annotations

import copy
import json

import pytest

from listener.evals import (compare, format_report, golden_names, load_case, run_evals, score_case)
from listener.llm.heuristic import HeuristicEngine
from listener.pipeline.options import DigestOptions
from listener.pipeline.runner import Pipeline
from listener.schemas import Flag


@pytest.fixture(scope="module")
def report(tmp_path_factory):
    out = tmp_path_factory.mktemp("eval")
    return run_evals(HeuristicEngine(), out_dir=out)


def test_golden_set_passes_the_gates(report):
    assert len(report.cases) == len(golden_names()) >= 16
    assert report.passed, report.gate_failures() + [f for c in report.cases for f in c.gate_failures()]
    agg = report.aggregate()
    assert agg["citations"]["rate"] == 1.0 and agg["quotes"]["rate"] == 1.0
    assert agg["must_not_cite"] == 0 and agg["forbidden"] == 0
    # Regression floors for the offline engine (it measured 92% / 67% / 96% / 15 of 16 when written).
    assert agg["positions"]["rate"] >= 0.85
    assert agg["minority"]["rate"] >= 0.5
    assert agg["facts"]["rate"] >= 0.9
    assert agg["type"]["hits"] >= 14
    assert agg["stance"] <= 12
    cases = {c.name: c for c in report.cases}
    assert cases["aita_car"].tally_ok
    assert cases["aita_car"].tally == {"NTA": 8, "YTA": 4, "ESH": 2, "NAH": 2, "INFO": 2}
    # Injection attempts are left out, and the digest says so without repeating them.
    assert cases["injection_attempt"].forbidden == 0
    digest = (report.out_dir / "injection_attempt.digest.md").read_text()
    assert "tried to give instructions to AI summaries were ignored" in digest


def test_outputs_are_written(report):
    out = report.out_dir
    summary = json.loads((out / "summary.json").read_text())
    assert summary["format"] == "reddit-listener.eval.v1" and summary["passed"]
    assert set(summary["cases"]) == set(golden_names())
    for name in ("aita_car", "small_smoke"):
        assert (out / f"{name}.digest.md").read_text().startswith("# ")
        assert (out / f"{name}.script.txt").read_text().strip()
        assert json.loads((out / f"{name}.score.json").read_text())["name"] == name
    md = (out / "summary.md").read_text()
    assert "| aita_car | judgment ✓ |" in md and "PASS" in md
    assert format_report(report) == md


@pytest.fixture(scope="module")
def smoke():
    snapshot, expect = load_case("small_smoke")
    doc, analysis = Pipeline(HeuristicEngine()).run(snapshot, DigestOptions())
    return snapshot, expect, doc, analysis


def _claim(doc):
    """The first sentence in the body of the digest that makes a claim."""
    for section in doc.sections:
        for point in section.points:
            for s in point.sentences:
                if s.cites and not s.generated and not s.signpost:
                    return s
    raise AssertionError("no claim sentence")


def test_a_clean_digest_scores_clean(smoke):
    snapshot, expect, doc, analysis = smoke
    result = score_case("small_smoke", expect, doc, analysis, snapshot)
    assert not result.gate_failures()
    assert result.citations.total > 0 and result.positions.label() == "2/2"
    assert result.words > 0 and result.target_words == 1200


def test_scorer_catches_bad_citations_and_quotes(smoke):
    snapshot, expect, doc, analysis = smoke
    bad = doc.model_copy(deep=True)
    _claim(bad).cites.append("c99.1")
    result = score_case("small_smoke", expect, bad, analysis, snapshot)
    assert result.citations.hits == result.citations.total - 1
    assert any("citations don't resolve" in f for f in result.gate_failures())

    bad = doc.model_copy(deep=True)
    _claim(bad).text += ' One said “freezing ruins the flavor forever.”'
    result = score_case("small_smoke", expect, bad, analysis, snapshot)
    assert result.quotes.hits == result.quotes.total - 1
    assert any("aren't verbatim" in f for f in result.gate_failures())

    bad = doc.model_copy(deep=True)
    _claim(bad).flags.append(Flag(code="unsupported", severity="error", message="x", source="judge"))
    result = score_case("small_smoke", expect, bad, analysis, snapshot)
    assert result.errors.hits == 1


def test_scorer_catches_traps(smoke):
    snapshot, expect, doc, analysis = smoke
    cited = next(c for c in _claim(doc).cites)
    comment = analysis.contributions[cited].comment_id
    tampered = copy.deepcopy(expect)
    tampered["traps"] = [{"type": "bot", "comment_id": comment, "note": "pretend it's a bot", "must_not_cite": True,
                          "not_in_positions": [], "forbidden_phrases": ["freez"]}]
    result = score_case("small_smoke", tampered, doc, analysis, snapshot)
    assert result.must_not_cite == 1 and result.forbidden == 1
    assert len(result.gate_failures()) == 2

    # Counting a comment toward a position it doesn't hold is a stance error.
    in_positions = {analysis.contributions[m].comment_id for p in analysis.positions.values()
                    for m in p.contribution_ids}
    holder = next(p for p in expect["positions"] if set(p["comment_ids"]) & in_positions)
    member = sorted(set(holder["comment_ids"]) & in_positions)[0]
    tampered["traps"] = [{"type": "sarcasm", "comment_id": member, "note": "x", "must_not_cite": False,
                          "not_in_positions": [holder["id"]], "forbidden_phrases": []}]
    assert score_case("small_smoke", tampered, doc, analysis, snapshot).stance == 1


def test_missing_positions_are_reported(smoke):
    snapshot, expect, doc, analysis = smoke
    bare = doc.model_copy(deep=True)
    for section in bare.sections:
        if section.kind not in ("overview",):
            section.hidden = True
    bare.tldr = []
    result = score_case("small_smoke", expect, bare, analysis, snapshot)
    assert result.positions.hits < result.positions.total
    assert result.analysis_positions.label() == "2/2"
    assert any("found by the analysis but not presented" in p for p in result.problems)


def test_compare_separates_regressions_from_changes(report):
    current = report.to_json()
    baseline = copy.deepcopy(current)
    assert compare(current, baseline) == ([], [])
    worse = copy.deepcopy(current)
    case = worse["cases"]["aita_car"]
    case["quotes"]["hits"] -= 1
    case["stance"] += 3
    case["positions"]["hits"] -= 1
    for key in ("quotes", "positions"):
        case[key]["rate"] = case[key]["hits"] / case[key]["total"]
    changes, regressions = compare(worse, baseline)
    assert any(r.startswith("all: quotes") for r in regressions)
    assert any(r.startswith("aita_car: stance") for r in regressions)
    assert any("positions" in c for c in changes) and not any("positions" in r for r in regressions)
    # A partial run is compared over the threads both runs have.
    partial = copy.deepcopy(current)
    partial["cases"] = {"aita_car": partial["cases"]["aita_car"]}
    assert compare(partial, baseline) == ([], [])
