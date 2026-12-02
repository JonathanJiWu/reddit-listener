"""End-to-end pipeline tests with the offline engine, plus request-shape tests for the Claude engine."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from listener.artifacts import ArtifactCache
from listener.llm.base import EngineError, ExtractRequest, RefusalError, Usage
from listener.llm.heuristic import HeuristicEngine
from listener.pipeline.options import DigestOptions
from listener.pipeline.quotes import find_quote
from listener.pipeline.render import PLACEHOLDER_RE, render_text, script_to_text, to_markdown
from listener.pipeline.runner import Pipeline, Reporter, estimate_cost
from listener.pipeline.triage import triage
from listener.pipeline.verify import check_sentence
from listener.reddit.fixtures import fixture_bundle
from listener.reddit.normalize import normalize_bundle
from listener.schemas import ExtractionOutput, JudgeOutput, JVerdict, ReviseOutput, RSentence, Sentence

AITA_THREAD = """\
title: AITA for refusing to lend my car to my brother?
subreddit: AmItheAsshole
author: car_owner_22
score: 2400
created: 2026-11-28T10:00:00Z

My brother crashed my last car and never paid for the repairs. Now he wants to borrow my new one for a road trip.
I said no and my parents say I'm being petty.
---
v1 judge_jo 3000 | NTA. He crashed your last car and never paid, so he lost the privilege.
v2 fair_fran 1800 | NTA, actions have consequences and your parents are enabling him.
v3 mild_mo 900 | NTA but maybe offer to help him rent a car instead.
v4 contrarian_cal 300 | YTA. Family helps family, and the crash was years ago.
  v5 judge_jo 250 | No, he never paid for the repairs. That isn't "years ago" behavior, that's a pattern.
v6 info_ivy 120 | INFO: did he ever apologize or offer to pay anything back?
v7 joke_jim 40 | lol just give him a bicycle
"""


def _snapshot(text: str, post_id: str):
    return normalize_bundle(fixture_bundle(text, default_post_id=post_id))


class CountingEngine(HeuristicEngine):
    def __init__(self):
        self.calls: list[str] = []

    def extract(self, req):
        self.calls.append("extract")
        return super().extract(req)

    def consolidate(self, req):
        self.calls.append("consolidate")
        return super().consolidate(req)

    def write_digest(self, req):
        self.calls.append("write")
        return super().write_digest(req)

    def write_script(self, req):
        self.calls.append("script")
        return super().write_script(req)


# ------------------------------------------------------------------ offline engine
def test_heuristic_pipeline_end_to_end(small_snapshot):
    events = []
    reporter = Reporter(progress=lambda stage, fraction, message: events.append((stage, fraction, message)))
    doc, analysis = Pipeline(HeuristicEngine(), reporter=reporter).run(small_snapshot, DigestOptions())

    assert doc.engine == "heuristic"
    assert analysis.positions, "should find positions"
    kinds = [s.kind for s in doc.sections]
    assert kinds[0] == "overview" and kinds[-1] == "wrap_up"
    assert doc.script and doc.script.chapters[0].generated and doc.script.chapters[-1].generated
    assert doc.verification is not None
    assert doc.verification.errors == 0
    assert not doc.verification.hold_audio

    # Every claim cites a known source; every quotation is verbatim from a cited comment.
    for location, sentence in doc.all_sentences():
        if sentence.generated:
            continue
        assert sentence.signpost or sentence.cites, (location, sentence.text)
        assert all(c in analysis.contributions for c in sentence.cites)
        for quoted in [q for q in _quotes(sentence.text) if len(q.split()) >= 3]:
            texts = [_source_text(small_snapshot, analysis.contributions[c].comment_id) for c in sentence.cites]
            assert any(find_quote(quoted, t, fuzzy=False) for t in texts), (sentence.text, quoted)
        assert not [f for f in sentence.flags if f.severity == "error"], sentence

    # Noise is excluded: the bot, the deleted comment and the joke never appear as sources.
    cited_comments = {analysis.contributions[c].comment_id for _, s in doc.all_sentences() for c in s.cites}
    assert not cited_comments & {"c8", "c9", "c11"}
    # OP's question leads the digest and OP's update is reported.
    assert "Should I pay off my 4% car loan" in render_text(doc.sections[0].points[0].sentences[0], doc)
    assert any(s.kind == "op_updates" for s in doc.sections)
    # Progress is monotonic and ends at 100%.
    fractions = [f for _, f, _ in events]
    assert fractions == sorted(fractions) and fractions[-1] == 1.0

    markdown = to_markdown(doc)
    assert "u/index_ian" in markdown and "{{" not in markdown
    spoken = script_to_text(doc)
    assert "{{" not in spoken and "u/" not in spoken
    assert spoken.startswith("## Introduction")
    assert "automatically generated digest" in spoken


def _quotes(text: str) -> list[str]:
    import re

    return re.findall(r"“([^”]+)”", PLACEHOLDER_RE.sub(" ", text))


def _source_text(snapshot, comment_id: str) -> str:
    if comment_id == "post":
        return snapshot.post.title + "\n" + snapshot.post.text
    return snapshot.comments[comment_id].text


def test_pipeline_is_deterministic(small_snapshot):
    doc1, _ = Pipeline(HeuristicEngine()).run(small_snapshot, DigestOptions())
    doc2, _ = Pipeline(HeuristicEngine()).run(small_snapshot, DigestOptions())
    strip = lambda d: json.dumps(d.model_dump(exclude={"created_at", "verification"}), sort_keys=True)  # noqa: E731
    assert strip(doc1) == strip(doc2)


def test_stage_cache_skips_finished_work(small_snapshot, tmp_path):
    cache = ArtifactCache(tmp_path / "cache")
    first = CountingEngine()
    Pipeline(first, cache).run(small_snapshot, DigestOptions())
    assert {"extract", "consolidate", "write", "script"} <= set(first.calls)

    second = CountingEngine()
    reporter = Reporter()
    doc, _ = Pipeline(second, cache, reporter).run(small_snapshot, DigestOptions())
    assert second.calls == [], "everything should come from the cache"
    assert doc.sections

    # A different length re-writes but reuses the analysis.
    third = CountingEngine()
    Pipeline(third, cache).run(small_snapshot, DigestOptions(length="quick"))
    assert "extract" not in third.calls and "consolidate" not in third.calls
    assert "write" in third.calls


def test_judgment_thread_has_verdict_tally():
    snap = _snapshot(AITA_THREAD, "aita1")
    doc, analysis = Pipeline(HeuristicEngine()).run(snap, DigestOptions())
    assert analysis.thread_type == "judgment"
    assert analysis.verdict_tally == {"NTA": 3, "YTA": 1, "ESH": 0, "NAH": 0, "INFO": 1}
    verdicts = next(s for s in doc.sections if s.kind == "verdicts")
    assert verdicts.stats_line.startswith("NTA 3")
    text = " ".join(render_text(s, doc, "speech") for _, s in doc.all_sentences() if _ == verdicts.id)
    assert "3 said not the A-hole" in text
    nta = next(p for p in analysis.positions.values() if p.label.startswith("NTA"))
    yta = next(p for p in analysis.positions.values() if p.label.startswith("YTA"))
    assert nta.stats.authors == 3 and yta.stats.authors == 1
    assert doc.verification.errors == 0


def test_whats_new_section_after_refresh(small_thread_text):
    before = _snapshot(small_thread_text, "pf1")
    after_text = small_thread_text + (
        "c12 newcomer_nina 25 | Late to this, but I'd invest: the loan rate is low compared to long-term market "
        "returns, and you keep the cash flexible.\n")
    after = _snapshot(after_text, "pf1")
    assert after.id != before.id
    doc, _ = Pipeline(HeuristicEngine()).run(after, DigestOptions(), previous=before)
    assert doc.previous_snapshot_id == before.id
    section = next(s for s in doc.sections if s.kind == "whats_new")
    assert section.stats_line.startswith("1 new comments")
    assert any(analysis_cite.startswith("c12.") for p in section.points for s in p.sentences
               for analysis_cite in s.cites)


def test_regenerate_section_and_rebuild_script(small_snapshot):
    pipeline = Pipeline(HeuristicEngine())
    options = DigestOptions()
    doc, analysis = pipeline.run(small_snapshot, options)
    target = next(s for s in doc.sections if s.kind == "theme")
    before_ids = {s.id for _, s in doc.all_sentences(include_script=False)}
    pipeline.regenerate_section(doc, analysis, small_snapshot, options, target.id, "make it shorter")
    rewritten = next(s for s in doc.sections if s.id == target.id)
    new_ids = {s.id for p in rewritten.points for s in p.sentences}
    assert new_ids and not new_ids & before_ids, "regenerated sentences get fresh ids"
    assert not any(p.sub_points for p in rewritten.points), "shorter drops the extra quotes"
    assert doc.script.stale
    pipeline.rebuild_script(doc, analysis, small_snapshot, options)
    assert not doc.script.stale
    with pytest.raises(KeyError):
        pipeline.regenerate_section(doc, analysis, small_snapshot, options, "s99", "")


def test_two_host_script_alternates_speakers(small_snapshot):
    doc, _ = Pipeline(HeuristicEngine()).run(small_snapshot, DigestOptions(style="two_hosts"))
    speakers = {seg.speaker for ch in doc.script.chapters for seg in ch.segments}
    assert speakers == {"host_a", "host_b"}


def test_estimate_cost(small_snapshot):
    est = estimate_cost(small_snapshot, DigestOptions())
    assert est["usd"] > 0 and est["chunks"] == 1 and est["comments_selected"] == 9
    cheaper = estimate_cost(small_snapshot, DigestOptions(economy=True))
    assert cheaper["usd"] < est["usd"]
    assert estimate_cost(small_snapshot, DigestOptions(), engine_name="heuristic")["usd"] == 0.0


def test_checks_catch_fabrication(small_snapshot):
    doc, analysis = Pipeline(HeuristicEngine()).run(small_snapshot, DigestOptions())

    def flags(text, cites):
        return {f.code for f in check_sentence(Sentence(id="t", text=text, cites=cites), doc, analysis, small_snapshot)}

    cite = next(c for c in analysis.contributions if c.startswith("c1."))
    key = analysis.contributions[cite].author_key
    assert flags(f"{{{{who:{key}}}}} said: “index funds always beat every loan forever”", [cite]) == {"quote_mismatch"}
    assert "raw_name" in flags("u/index_ian thinks you should invest.", [cite])
    assert "no_citation" in flags("Investing is better.", [])
    assert "quantifier" in flags("Most people said to invest.", [cite])
    assert "number_not_in_source" in flags("Returns averaged 12% a year.", [cite])
    other = next(k for k in doc.authors if k not in (key, "OP"))
    assert "name_mismatch" in flags(f"{{{{who:{other}}}}} recommended investing.", [cite])
    assert "bad_placeholder" in flags("{{support:P99}} agreed.", [cite])
    assert flags(f"{{{{who:{key}}}}} said: “Broad index funds have historically averaged more than 4% a year”",
                 [cite]) == set()


class ReviewingEngine(HeuristicEngine):
    """Pretends to be a model engine with a judge that flags one sentence, then rewrites it."""

    deterministic = False
    supports_judge = True

    def __init__(self):
        self.revised: list[str] = []
        self.target: str | None = None

    def judge(self, req):
        if self.target is None:
            self.target = next(s.id for s in req.sentences if s.cites and s.id.startswith("d"))
        verdicts = [JVerdict(sentence_id=s.id, label="supported", reason="ok") for s in req.sentences]
        for v in verdicts:
            if v.sentence_id == self.target and not self.revised:
                v.label, v.reason = "overstated", "Stronger than the source."
        return JudgeOutput(verdicts=verdicts), Usage(note="test")

    def revise(self, req):
        self.revised = [s.id for s in req.sentences]
        s = next(s for s in req.sentences if s.id == self.target)
        return ReviseOutput(sentences=[RSentence(sentence_id=s.id, action="rewrite", text=s.text, cites=s.cites)]), \
            Usage(note="test")


def test_judge_and_revise_round(small_snapshot):
    engine = ReviewingEngine()
    doc, _ = Pipeline(engine).run(small_snapshot, DigestOptions())
    assert engine.target in engine.revised
    assert doc.verification.revised == 1
    assert "flagged" in doc.verification.judge
    assert doc.verification.errors == 0


def test_triage_budget_keeps_ancestors(small_snapshot):
    result = triage(small_snapshot, comment_budget=2)
    assert "c1" in result.selected
    assert set(result.selected) >= {"c1"}
    for cid in result.selected:
        for ancestor in small_snapshot.ancestors(cid):
            assert ancestor.id in result.selected or ancestor.id in result.noise


# ------------------------------------------------------------------ Claude engine (mocked client)
class _Stream:
    def __init__(self, message):
        self.message = message

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get_final_message(self):
        return self.message


class _FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[dict] = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=self._stream))
        self.models = SimpleNamespace(list=lambda limit=100: [
            SimpleNamespace(id="fake-sonnet-9", display_name="Sonnet", created_at=datetime(2026, 9, 1, tzinfo=timezone.utc)),
            SimpleNamespace(id="fake-opus-1", display_name="Opus", created_at=datetime(2026, 1, 1, tzinfo=timezone.utc)),
            SimpleNamespace(id="fake-opus-2", display_name="Opus", created_at=datetime(2026, 6, 1, tzinfo=timezone.utc)),
        ])

    def _stream(self, **kwargs):
        self.calls.append(kwargs)
        return _Stream(self.responses.pop(0))


def _message(text: str = "", stop: str = "end_turn", details=None, model: str = "fake-opus-2"):
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], stop_reason=stop, stop_details=details,
                           model=model, usage=SimpleNamespace(input_tokens=1000, output_tokens=200,
                                                              cache_read_input_tokens=500,
                                                              cache_creation_input_tokens=0))


def _extract_json(snapshot) -> str:
    return ExtractionOutput(contributions=[], exchanges=[], noise_comment_ids=["c11"]).model_dump_json()


@pytest.fixture
def claude_settings(settings):
    from dataclasses import replace

    return replace(settings, anthropic_api_key="test-key", llm="anthropic")


def test_claude_request_shape(claude_settings, small_snapshot):
    from listener.llm.claude import FALLBACK_BETA, ClaudeEngine

    client = _FakeClient([_message(_extract_json(small_snapshot))])
    engine = ClaudeEngine(claude_settings, client=client)
    chunk = triage(small_snapshot, comment_budget=None).chunks[0]
    output, usage = engine.extract(ExtractRequest(small_snapshot, chunk, "advice"))
    assert output.noise_comment_ids == ["c11"]
    call = client.calls[0]
    assert call["model"] == "fake-opus-2", "newest Opus-tier model"
    assert call["thinking"] == {"type": "adaptive"}
    assert call["output_config"]["effort"] == "low"
    fmt = call["output_config"]["format"]
    assert fmt["type"] == "json_schema" and fmt["schema"]["type"] == "object"
    assert call["betas"] == [FALLBACK_BETA] and call["fallbacks"] == "default"
    for banned in ("temperature", "top_p", "top_k", "tool_choice", "output_format"):
        assert banned not in call
    assert call["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert call["messages"][0]["content"][0]["cache_control"] == {"type": "ephemeral"}
    assert call["messages"][-1]["role"] == "user", "no assistant prefill"
    assert usage.input_tokens == 1000 and usage.cost_usd > 0


def test_claude_retries_truncated_output(claude_settings, small_snapshot):
    from listener.llm.claude import ClaudeEngine

    client = _FakeClient([_message("{", stop="max_tokens"), _message(_extract_json(small_snapshot))])
    engine = ClaudeEngine(claude_settings, client=client)
    chunk = triage(small_snapshot, comment_budget=None).chunks[0]
    engine.extract(ExtractRequest(small_snapshot, chunk, "advice"))
    assert client.calls[1]["max_tokens"] == 2 * client.calls[0]["max_tokens"]


def test_claude_refusal(claude_settings, small_snapshot):
    from listener.llm.claude import ClaudeEngine

    chunk = triage(small_snapshot, comment_budget=None).chunks[0]
    details = SimpleNamespace(category="cyber", explanation="Declined.", recommended_model="fake-sonnet-9")
    client = _FakeClient([_message(stop="refusal", details=details), _message(_extract_json(small_snapshot))])
    engine = ClaudeEngine(claude_settings, client=client)
    engine.extract(ExtractRequest(small_snapshot, chunk, "advice"))
    assert client.calls[1]["model"] == "fake-sonnet-9", "retries once on the recommended model"

    hard = SimpleNamespace(category="other", explanation="Not able to help.", recommended_model=None)
    engine = ClaudeEngine(claude_settings, client=_FakeClient([_message(stop="refusal", details=hard)]))
    with pytest.raises(RefusalError) as info:
        engine.extract(ExtractRequest(small_snapshot, chunk, "advice"))
    assert "Not able to help." in str(info.value)


def test_claude_invalid_output_is_an_error(claude_settings, small_snapshot):
    from listener.llm.claude import ClaudeEngine

    chunk = triage(small_snapshot, comment_budget=None).chunks[0]
    engine = ClaudeEngine(claude_settings, client=_FakeClient([_message("not json")] * 3))
    with pytest.raises(EngineError):
        engine.extract(ExtractRequest(small_snapshot, chunk, "advice"))


def test_explicit_model_setting_skips_lookup(claude_settings, small_snapshot):
    from dataclasses import replace

    from listener.llm.claude import ClaudeEngine

    settings = replace(claude_settings, model="my-pinned-model")
    client = _FakeClient([_message(_extract_json(small_snapshot))])
    client.models = SimpleNamespace(list=lambda limit=100: pytest.fail("should not list models"))
    engine = ClaudeEngine(settings, client=client)
    chunk = triage(small_snapshot, comment_budget=None).chunks[0]
    engine.extract(ExtractRequest(small_snapshot, chunk, "advice"))
    assert client.calls[0]["model"] == "my-pinned-model"


def test_all_engine_schemas_transform():
    from listener.llm.claude import output_format
    from listener.schemas import (ConsolidationOutput, DigestOutput, JudgeOutput, ReviseOutput, ScriptOutput,
                                  WSection)

    for model in (ExtractionOutput, ConsolidationOutput, DigestOutput, ScriptOutput, JudgeOutput, ReviseOutput,
                  WSection):
        fmt = output_format(model)
        assert fmt["schema"]["additionalProperties"] is False
