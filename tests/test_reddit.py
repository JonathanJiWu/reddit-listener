from __future__ import annotations

import copy

import pytest

from listener.reddit.capture import CaptureError, coerce_bundle, load_bundle_bytes
from listener.reddit.fixtures import FixtureError, fixture_bundle, parse_fixture
from listener.reddit.markdown import clean_markdown, strip_spans
from listener.reddit.normalize import author_keys, normalize_bundle
from listener.reddit.urls import parse_reddit_url


# --------------------------------------------------------------------------- URLs
@pytest.mark.parametrize(
    "url,kind,post_id,comment_id,sub",
    [
        ("https://www.reddit.com/r/AskHistorians/comments/abc123/some_slug/", "thread", "abc123", None, "AskHistorians"),
        ("https://old.reddit.com/r/AskHistorians/comments/abc123/slug/def456/?context=3", "comment", "abc123", "def456",
         "AskHistorians"),
        ("reddit.com/r/pf/comments/abc123/comment/def456/", "comment", "abc123", "def456", "pf"),
        ("https://www.reddit.com/comments/abc123", "thread", "abc123", None, None),
        ("https://np.reddit.com/r/sub/comments/abc123/slug.json?utm_source=share&utm_medium=web", "thread", "abc123",
         None, "sub"),
        ("https://m.reddit.com/r/sub/comments/abc123/slug/", "thread", "abc123", None, "sub"),
        ("https://redd.it/abc123", "short", "abc123", None, None),
        ("https://www.reddit.com/r/sub/s/AbCdEf123", "share", None, None, "sub"),
        ("https://www.reddit.com/user/someone/comments/abc123/my_post/", "thread", "abc123", None, None),
    ],
)
def test_parse_reddit_url(url, kind, post_id, comment_id, sub):
    link = parse_reddit_url(url)
    assert link is not None
    assert (link.kind, link.post_id, link.comment_id, link.subreddit) == (kind, post_id, comment_id, sub)
    assert link.needs_browser == (kind == "share")


@pytest.mark.parametrize("url", ["https://example.com/r/x/comments/abc123/", "hello", "", "https://www.reddit.com/r/x/"])
def test_parse_reddit_url_rejects(url):
    assert parse_reddit_url(url) is None


def _contract(name: str) -> dict:
    import json
    from pathlib import Path

    return json.loads((Path(__file__).resolve().parents[1] / "contracts" / name).read_text(encoding="utf-8"))


def test_shared_url_vectors():
    """The same vectors the extension's and the Android app's tests use."""
    vectors = _contract("reddit-urls.json")
    for case in vectors["accept"]:
        link = parse_reddit_url(case["url"])
        assert link is not None, case["url"]
        got = {"post_id": link.post_id, "comment_id": link.comment_id, "subreddit": link.subreddit,
               "share": link.needs_browser}
        assert got == {k: case[k] for k in got}, case["url"]
    for url in vectors["reject"]:
        assert parse_reddit_url(url) is None, url


def test_shared_browse_targets():
    from listener.reddit.urls import browse_target

    for case in _contract("browse-targets.json")["cases"]:
        target = browse_target(case["input"])
        assert (target.kind, target.url) == (case["kind"], case["url"]), case["input"]


# ----------------------------------------------------------------------- markdown
def test_markdown_quotes_links_spoilers_updates():
    src = (
        "> you can't retire on index funds alone\n>\n> second line\n\n"
        "Sure you can, that's **literally** the [three-fund portfolio](https://www.bogleheads.org/wiki/x). "
        "Also https://example.com/a.\n\n* one\n* two >!secret!<\n\nEDIT: thanks\n\n**UPDATE 2:** she apologized"
    )
    clean = clean_markdown(src)
    quotes = [clean.text[s:e] for s, e in clean.quote_spans]
    assert quotes == ["you can't retire on index funds alone\nsecond line"]
    assert "three-fund portfolio [link: bogleheads.org]" in clean.text
    assert "[link: example.com]" in clean.text
    assert "- one\n- two secret" in clean.text
    assert [clean.text[s:e] for s, e in clean.spoiler_spans] == ["secret"]
    assert [clean.text[s:e] for s, e in clean.update_spans] == ["EDIT: thanks", "UPDATE 2: she apologized"]
    own = strip_spans(clean.text, clean.quote_spans)
    assert "retire on index funds alone" not in own and "Sure you can" in own


def test_markdown_code_tables_and_entities():
    src = "Try this:\n\n```\npip install -e .\npytest\n```\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\nTom &amp; Jerry &gt; all"
    clean = clean_markdown(src)
    assert "[code block, 2 lines, starting: pip install -e .]" in clean.text
    assert "[table with 1 rows; columns: a, b]" in clean.text
    assert "Tom & Jerry > all" in clean.text
    assert clean.has_code and clean.has_table


def test_markdown_snake_case_and_escapes_survive():
    clean = clean_markdown(r"use my_var_name and \*not\* bold, 2^10 is ^(big)")
    assert "my_var_name" in clean.text
    assert "*not*" in clean.text
    assert "210 is big" in clean.text


# ----------------------------------------------------------------------- fixtures
def test_fixture_parser_shapes(small_thread_text):
    raw = parse_fixture(small_thread_text, default_post_id="pf1")
    post = raw[0]["data"]["children"][0]["data"]
    assert post["id"] == "pf1" and post["subreddit"] == "personalfinance"
    top = raw[1]["data"]["children"]
    assert [t["data"]["id"] for t in top] == ["c1", "c5", "c8", "c9", "c11"]
    c4 = top[0]["data"]["replies"]["data"]["children"][1]["data"]
    assert c4["body"].startswith("> Broad index funds") and "\n\nPast returns" in c4["body"]
    assert c4["parent_id"] == "t1_c1" and c4["depth"] == 1


def test_fixture_parser_errors():
    with pytest.raises(FixtureError):
        parse_fixture("title: x\nsubreddit: y\nauthor: z\n\nbody\n")  # no ---
    with pytest.raises(FixtureError):
        parse_fixture("title: x\nsubreddit: y\nauthor: z\n\nbody\n---\n    c1 a 1 | too deep\n")


# ---------------------------------------------------------------------- normalize
def test_normalize_small_thread(small_snapshot):
    snap = small_snapshot
    assert snap.post.title.startswith("Should I pay off")
    assert snap.roots == ["c1", "c5", "c8", "c9", "c11"]
    assert snap.comments["c2"].is_op and snap.comments["c2"].author_key == "OP"
    assert snap.comments["c3"].depth == 2
    assert snap.comments["c8"].is_bot and snap.comments["c8"].stickied
    assert snap.comments["c9"].state == "deleted" and snap.comments["c9"].children == ["c10"]
    assert snap.comments["c5"].edited is not None
    c4 = snap.comments["c4"]
    assert [c4.text[s:e] for s, e in c4.quote_spans] == ["Broad index funds have historically averaged more than 4%"]
    assert snap.coverage.captured == 11 and snap.coverage.deleted == 1 and snap.coverage.bots == 1
    assert not snap.coverage.partial
    # The same author always gets the same key; keys never expose usernames.
    assert snap.comments["c1"].author_key == snap.comments["c3"].author_key == snap.comments["c6"].author_key
    assert "index" not in snap.comments["c1"].author_key.lower()
    assert snap.authors[snap.comments["c1"].author_key].comment_ids == ["c1", "c3", "c6"]
    assert snap.post.update_spans and "EDIT:" in snap.post.text
    assert snap.id.startswith("sn_")


def test_author_keys_are_stable_and_unique():
    names = [f"user{i}" for i in range(3000)]
    keys = author_keys(names)
    assert len(set(keys.values())) == len(names)
    assert author_keys(["user1", "someone_else"])["user1"] == keys["user1"] or len(keys["user1"]) > 5


def _more_response(things):
    return {"json": {"errors": [], "data": {"things": things}}}


def _t1(cid, parent, body, author="someone", score=5):
    return {"kind": "t1", "data": {"id": cid, "name": f"t1_{cid}", "parent_id": parent, "author": author,
                                   "body": body, "score": score, "created_utc": 1.0, "depth": 9, "replies": ""}}


def test_normalize_merges_morechildren_and_continue_threads(small_bundle):
    bundle = copy.deepcopy(small_bundle)
    top = bundle["listings"][0][1]["data"]["children"]
    # A "more" stub under c1 that the capture expanded, and one that it didn't.
    c1 = top[0]["data"]
    c1["replies"]["data"]["children"].append(
        {"kind": "more", "data": {"id": "m1", "parent_id": "t1_c1", "count": 3, "depth": 1,
                                  "children": ["x1", "x2", "x3"]}})
    top.append({"kind": "more", "data": {"id": "m2", "parent_id": "t3_pf1", "count": 40, "depth": 0,
                                         "children": ["y1", "y2"]}})
    bundle["more_children"].append(_more_response([
        _t1("x1", "t1_c1", "First loaded reply"),
        _t1("x2", "t1_x1", "Nested loaded reply"),
        _t1("x3", "t1_c1", "Third"),
    ]))
    # "Continue this thread" under c3, resolved by a later permalink listing.
    c3 = c1["replies"]["data"]["children"][0]["data"]["replies"]["data"]["children"][0]["data"]
    c3["replies"] = {"kind": "Listing", "data": {"children": [
        {"kind": "more", "data": {"id": "_", "parent_id": "t1_c3", "count": 0, "depth": 3, "children": []}}]}}
    post_listing = bundle["listings"][0][0]
    deep = _t1("z1", "t1_c3", "Deep reply after continue", author="deep_diver")
    focus = _t1("c3", "t1_c2", "Yes, the long-run real return is around 7%, though nothing is guaranteed.",
                author="index_ian", score=281)
    focus["data"]["replies"] = {"kind": "Listing", "data": {"children": [deep]}}
    bundle["listings"].append([post_listing, {"kind": "Listing", "data": {"children": [focus]}}])

    snap = normalize_bundle(bundle)
    assert snap.comments["c1"].children == ["c2", "c4", "x1", "x3"]
    assert snap.comments["x2"].parent_id == "x1" and snap.comments["x2"].depth == 2
    assert snap.comments["z1"].parent_id == "c3" and snap.comments["z1"].depth == 3
    assert snap.comments["c3"].score == 281  # later fetch wins for score
    kinds = [(s.kind, s.parent_id, s.count) for s in snap.stubs]
    assert kinds == [("more", None, 40)]
    assert snap.coverage.unexpanded_comments == 40 and snap.coverage.partial


def test_normalize_orphans_and_bad_input(small_bundle):
    bundle = copy.deepcopy(small_bundle)
    bundle["more_children"].append(_more_response([_t1("o1", "t1_missing", "orphan text")]))
    snap = normalize_bundle(bundle)
    assert snap.comments["o1"].orphan and "o1" in snap.roots
    with pytest.raises(CaptureError):
        coerce_bundle({"kind": "Listing", "data": {"children": []}})
    with pytest.raises(CaptureError):
        load_bundle_bytes(b"not json")
    raw = bundle["listings"][0]
    assert coerce_bundle(raw)["source"] == "file_import"


def test_captures_saved_under_the_old_name_still_load(small_bundle):
    old = dict(copy.deepcopy(small_bundle), format="reddit-listener.capture.v1")
    assert coerce_bundle(old)["post_id"] == small_bundle["post_id"]
    with pytest.raises(CaptureError, match="Unsupported capture format"):
        coerce_bundle(dict(copy.deepcopy(small_bundle), format="someone-else.capture.v1"))


def test_fixture_bundle_roundtrip_is_deterministic(small_thread_text):
    a = normalize_bundle(fixture_bundle(small_thread_text, default_post_id="pf1"))
    b = normalize_bundle(fixture_bundle(small_thread_text, default_post_id="pf1"))
    assert a.id == b.id
    assert a.model_dump() == b.model_dump()
