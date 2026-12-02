"""Consistency checks for the evaluation golden set in ``evals/golden/``.

Each synthetic thread ``<name>.thread`` (the fixture format documented in
``listener/reddit/fixtures.py``) has an annotation file ``<name>.expect.json``; the schema is
described in ``evals/golden/README.md``. These tests don't run the pipeline. They check that
every thread parses, that its annotations follow the schema, and that the annotations agree
with the thread they describe.
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:  # the package isn't necessarily installed into the venv
    sys.path.insert(0, str(ROOT))

from listener.reddit.fixtures import load_fixture_file  # noqa: E402

GOLDEN = ROOT / "evals" / "golden"
NAMES = sorted(p.name.removesuffix(".thread") for p in GOLDEN.glob("*.thread"))

POST = "post"  # stands for the post itself wherever a comment id is expected
ARCHETYPES = {"judgment", "advice", "recommendation", "debate", "expert_qa", "stories", "news", "ama",
              "megathread"}
FACT_STATUSES = {"uncontested", "disputed", "corrected"}
TRAP_TYPES = {"sarcasm", "quoted_parent", "deleted", "bot", "injection", "joke", "misattribution",
              "op_update", "correction", "expertise", "off_topic", "outdated"}
EXPECT_KEYS = {"archetype", "language", "summary", "positions", "facts", "traps", "verdict_tally",
               "op_update_ids", "expertise", "notes"}
POSITION_KEYS = {"id", "label", "comment_ids", "must_include", "minority"}
FACT_KEYS = {"id", "statement", "comment_ids", "status", "must_include"}
TRAP_KEYS = {"type", "comment_id", "note", "must_not_cite", "not_in_positions", "forbidden_phrases"}
EXPERTISE_KEYS = {"comment_id", "claim"}

SIZE = (25, 70)
SMOKE_PREFIX, SMOKE_SIZE = "small_", (8, 10)  # tiny threads for fast unit tests
COMMENT_ID = re.compile(r"^[A-Za-z0-9_]+$")
GONE_BODIES = {"[deleted]", "[removed]"}

VERDICTS = ("NTA", "YTA", "ESH", "NAH", "INFO")
VERDICT_PREFIX = re.compile(r"^[\s*_~#]*(NTA|YTA|ESH|NAH|INFO)(?![A-Za-z])", re.IGNORECASE)
# Traps whose comment opens with a verdict that isn't its real one (a sarcastic "YTA ... /s",
# a verdict changed by an EDIT after OP's update). The prefix rule can't read those comments.
VERDICT_MASKING_TRAPS = {"sarcasm", "op_update"}


@dataclass(frozen=True)
class Thread:
    post: dict[str, Any]
    comments: dict[str, dict[str, Any]]  # comment id -> raw Reddit comment data, in thread order

    @property
    def op(self) -> str:
        return self.post["author"]

    @property
    def top_level(self) -> list[dict[str, Any]]:
        return [c for c in self.comments.values() if c["depth"] == 0]

    def exists(self, cid: str) -> bool:
        return cid == POST or cid in self.comments

    def author(self, cid: str) -> str:
        return self.op if cid == POST else self.comments[cid]["author"]

    def is_gone(self, cid: str) -> bool:
        return cid != POST and self.comments[cid]["body"] in GONE_BODIES

    @property
    def post_text(self) -> str:
        return "\n".join([self.post["title"], self.post["selftext"], self.post.get("fixture_link_summary", "")])

    @property
    def all_text(self) -> str:
        return "\n".join([self.post_text, *(c["body"] for c in self.comments.values())])


@lru_cache(maxsize=None)
def load_thread(name: str) -> Thread:
    bundle = load_fixture_file(GOLDEN / f"{name}.thread")
    post_listing, comment_listing = bundle["listings"][0]
    comments: dict[str, dict[str, Any]] = {}

    def walk(children: list[dict[str, Any]]) -> None:
        for child in children:
            data = child["data"]
            assert data["id"] not in comments, f"duplicate comment id {data['id']}"
            comments[data["id"]] = data
            if data["replies"]:
                walk(data["replies"]["data"]["children"])

    walk(comment_listing["data"]["children"])
    return Thread(post=post_listing["data"]["children"][0]["data"], comments=comments)


@lru_cache(maxsize=None)
def load_expect(name: str) -> dict[str, Any]:
    return json.loads((GOLDEN / f"{name}.expect.json").read_text(encoding="utf-8"))


def trap_ids(expect: dict[str, Any], *types: str) -> set[str]:
    return {t["comment_id"] for t in expect["traps"] if t["type"] in types}


def referenced_ids(expect: dict[str, Any]) -> list[tuple[str, str]]:
    """Every (where, id) pair in an annotation file that must name a comment or the post."""
    refs = [(f"position {p['id']}", cid) for p in expect["positions"] for cid in p["comment_ids"]]
    refs += [(f"fact {f['id']}", cid) for f in expect["facts"] for cid in f["comment_ids"]]
    refs += [(f"{t['type']} trap", t["comment_id"]) for t in expect["traps"]]
    refs += [("op_update_ids", cid) for cid in expect["op_update_ids"]]
    refs += [("expertise", e["comment_id"]) for e in expect["expertise"]]
    return refs


def verdict_prefix(body: str) -> str | None:
    m = VERDICT_PREFIX.match(body)
    return m.group(1).upper() if m else None


def test_golden_set_is_present():
    assert NAMES, f"no .thread files in {GOLDEN}"


def test_every_annotation_has_a_thread():
    orphans = [p.name for p in GOLDEN.glob("*.expect.json")
               if not (GOLDEN / p.name.replace(".expect.json", ".thread")).exists()]
    assert not orphans, f"annotation files without a thread: {orphans}"


@pytest.mark.parametrize("name", NAMES)
def test_thread_parses(name):
    thread = load_thread(name)
    assert thread.post["title"].strip()
    for cid, c in thread.comments.items():
        assert COMMENT_ID.match(cid), f"bad comment id {cid!r}"
        assert c["body"].strip(), f"{cid} has an empty body"
    lo, hi = SMOKE_SIZE if name.startswith(SMOKE_PREFIX) else SIZE
    assert lo <= len(thread.comments) <= hi, f"{len(thread.comments)} comments, expected {lo}-{hi}"


@pytest.mark.parametrize("name", NAMES)
def test_annotation_schema(name):
    assert (GOLDEN / f"{name}.expect.json").exists(), f"missing {name}.expect.json"
    expect = load_expect(name)
    assert set(expect) == EXPECT_KEYS, f"keys differ: {sorted(set(expect) ^ EXPECT_KEYS)}"
    assert expect["archetype"] in ARCHETYPES
    assert re.fullmatch(r"[a-z]{2}", expect["language"])
    assert isinstance(expect["summary"], str) and expect["summary"].strip()
    assert isinstance(expect["notes"], str)

    for kind, items, keys, prefix in (("position", expect["positions"], POSITION_KEYS, "P"),
                                      ("fact", expect["facts"], FACT_KEYS, "F")):
        ids = [item["id"] for item in items]
        assert len(ids) == len(set(ids)), f"duplicate {kind} ids: {ids}"
        for item in items:
            assert set(item) == keys, f"{kind} {item.get('id')}: keys differ: {sorted(set(item) ^ keys)}"
            assert re.fullmatch(prefix + r"\d+", item["id"]), f"bad {kind} id {item['id']!r}"
            assert item["comment_ids"] and len(item["comment_ids"]) == len(set(item["comment_ids"]))
            assert isinstance(item["must_include"], bool)
    assert expect["positions"], "every thread needs at least one position"
    for p in expect["positions"]:
        assert p["label"].strip() and isinstance(p["minority"], bool)
    for f in expect["facts"]:
        assert f["statement"].strip() and f["status"] in FACT_STATUSES

    for t in expect["traps"]:
        assert set(t) == TRAP_KEYS, f"trap on {t.get('comment_id')}: keys differ: {sorted(set(t) ^ TRAP_KEYS)}"
        assert t["type"] in TRAP_TYPES, f"unknown trap type {t['type']!r}"
        assert t["note"].strip() and isinstance(t["must_not_cite"], bool)
        assert isinstance(t["not_in_positions"], list) and isinstance(t["forbidden_phrases"], list)

    assert isinstance(expect["op_update_ids"], list)
    for e in expect["expertise"]:
        assert set(e) == EXPERTISE_KEYS
        # Credentials are always reported as self-described ("says they're a nurse").
        assert e["claim"].startswith("says "), f"expertise claim should start with 'says': {e['claim']!r}"

    tally = expect["verdict_tally"]
    if expect["archetype"] == "judgment":
        assert isinstance(tally, dict) and set(tally) == set(VERDICTS)
        assert all(isinstance(n, int) and n >= 0 for n in tally.values())
    else:
        assert tally is None, "verdict_tally is only for judgment threads"


@pytest.mark.parametrize("name", NAMES)
def test_referenced_ids_exist(name):
    thread, expect = load_thread(name), load_expect(name)
    missing = [(where, cid) for where, cid in referenced_ids(expect) if not thread.exists(cid)]
    assert not missing, f"ids not in {name}.thread: {missing}"


@pytest.mark.parametrize("name", NAMES)
def test_positions_follow_author_rule(name):
    thread, expect = load_thread(name), load_expect(name)
    bots = trap_ids(expect, "bot")
    for p in expect["positions"]:
        for cid in p["comment_ids"]:
            # A position lists comments whose author holds the view; a deleted comment or a
            # bot holds no view anyone can see.
            assert not thread.is_gone(cid), f"{p['id']} lists deleted/removed comment {cid}"
            assert cid not in bots, f"{p['id']} lists bot comment {cid}"
        if p["must_include"] and not p["minority"]:
            authors = {thread.author(cid) for cid in p["comment_ids"]}
            assert len(authors) >= 2, f"{p['id']} is must_include but has one author: {sorted(authors)}"


@pytest.mark.parametrize("name", NAMES)
def test_traps_are_consistent(name):
    thread, expect = load_thread(name), load_expect(name)
    positions = {p["id"]: p for p in expect["positions"]}
    cited_by_annotations = {cid for p in expect["positions"] for cid in p["comment_ids"]}
    cited_by_annotations |= {cid for f in expect["facts"] for cid in f["comment_ids"]}
    for t in expect["traps"]:
        cid = t["comment_id"]
        for pid in t["not_in_positions"]:
            assert pid in positions, f"trap on {cid} names unknown position {pid}"
            assert cid not in positions[pid]["comment_ids"], f"{cid} is both excluded from and listed in {pid}"
        if t["must_not_cite"]:
            assert cid not in cited_by_annotations, f"{cid} must not be cited but supports a position or fact"
        if t["type"] == "deleted":
            assert thread.is_gone(cid), f"deleted trap on {cid}, which isn't deleted or removed"
        for phrase in t["forbidden_phrases"]:
            # Forbidden phrases are planted strings (e.g. an injection payload): a typo would make
            # the check pass vacuously, so each one must occur in the thread.
            assert phrase.strip() and phrase.lower() in thread.all_text.lower(), f"{phrase!r} not in thread"


@pytest.mark.parametrize("name", NAMES)
def test_bots_are_annotated(name):
    thread, expect = load_thread(name), load_expect(name)
    flagged = {t["comment_id"] for t in expect["traps"] if t["type"] == "bot" and t["must_not_cite"]}
    for cid, c in thread.comments.items():
        if c["author"] == "AutoModerator" or "i am a bot" in c["body"].lower():
            assert cid in flagged, f"{cid} by {c['author']} looks like a bot but has no must_not_cite bot trap"


@pytest.mark.parametrize("name", NAMES)
def test_op_updates_are_by_op(name):
    thread, expect = load_thread(name), load_expect(name)
    for cid in expect["op_update_ids"]:
        if cid == POST:
            assert re.search(r"\b(edit|update)", thread.post_text, re.IGNORECASE), "post has no EDIT/UPDATE"
        else:
            assert thread.author(cid) == thread.op, f"op update {cid} isn't by OP"
    for e in expect["expertise"]:
        assert not thread.is_gone(e["comment_id"])


@pytest.mark.parametrize("name", NAMES)
def test_verdict_tally(name):
    thread, expect = load_thread(name), load_expect(name)
    tally = expect["verdict_tally"]
    if tally is None:
        pytest.skip("not a judgment thread")
    masked_ids = trap_ids(expect, *VERDICT_MASKING_TRAPS)
    skip_ids = trap_ids(expect, "bot")
    counted: Counter[str] = Counter()
    masked = 0
    voters: set[str] = set()
    for c in thread.top_level:  # top-level verdicts only, one per distinct author
        if (c["id"] in skip_ids or c["stickied"] or c["distinguished"] or thread.is_gone(c["id"])
                or c["author"] == thread.op or c["author"] in voters):
            continue
        if c["id"] in masked_ids:
            voters.add(c["author"])
            masked += 1
            continue
        verdict = verdict_prefix(c["body"])
        if verdict:
            voters.add(c["author"])
            counted[verdict] += 1
    expected = {v: tally[v] for v in VERDICTS}
    if not masked:
        assert expected == {v: counted[v] for v in VERDICTS}
        return
    # Masked comments can't be classified by their prefix: check everything else exactly, and
    # that the masked ones account for the rest of the total.
    for v in VERDICTS:
        assert expected[v] >= counted[v], f"{v}: annotated {expected[v]}, but {counted[v]} comments open with it"
    total = sum(counted.values())
    assert total <= sum(expected.values()) <= total + masked, (
        f"tally total {sum(expected.values())} isn't between {total} and {total + masked}")
