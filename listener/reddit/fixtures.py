"""A compact, human-readable format for synthetic Reddit threads.

Used for tests and the evaluation "golden set". `parse_fixture()` turns the text into the
exact raw JSON shape Reddit returns for `/comments/{id}.json` (a two-element array of
listings), so fixtures exercise the same normalizer as real captures.

Format
------
    # Lines starting with "#" are ignored.
    title: AITA for refusing to lend my car to my sister?
    subreddit: AmItheAsshole
    author: car_owner_22
    score: 4821
    created: 2026-11-20T14:03:00Z
    post_id: g1aita            (optional; derived from the title when omitted)
    flair: Not the A-hole      (optional)
    link: https://example.com  (optional: makes it a link post)
    num_comments: 57           (optional: defaults to the number of comments)

    The post body starts after the first blank line and runs until a line that is
    exactly "---". It is Reddit markdown.
    ---
    c1 nta_voice 2400 | NTA. Your car, your rules.
      c2 car_owner_22 900 | Exactly. She already crashed one car.
      c3 devils_adv 120 | YTA honestly, family helps family.
        c4 nta_voice 300 | > family helps family
                         |
                         | Not when it's illegal to drive.
    c5 [deleted] 15 {deleted} | [deleted]
    c7 AutoModerator 1 {sticky,mod} | Please remember to be civil.

Comment lines: ``<indent><id> <author> <score> [{flags}] | <markdown text>``.
Two spaces of indentation per reply level. Lines whose first non-space character is
"|" continue the previous comment's text. Score may be "?" (hidden score).
Flags: sticky, mod, admin, edited, hidden, collapsed, deleted, removed, +Nm / +Nh
(posted N minutes/hours after the post; default: 3 minutes after the previous comment).
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

__all__ = ["FixtureError", "parse_fixture", "fixture_bundle", "load_fixture_file"]


class FixtureError(ValueError):
    """Raised with a line number when a fixture cannot be parsed."""


_COMMENT_RE = re.compile(
    r"^(?P<indent> *)(?P<id>[A-Za-z0-9_]+)\s+(?P<author>\S+)\s+(?P<score>-?\d+|\?)"
    r"(?:\s+\{(?P<flags>[^}]*)\})?\s*\|(?P<text>.*)$"
)
_OFFSET_RE = re.compile(r"^\+(\d+)([mh])$")
_KNOWN_FLAGS = {"sticky", "mod", "admin", "edited", "hidden", "collapsed", "deleted", "removed"}


@dataclass
class _Comment:
    id: str
    author: str
    score: int | None
    flags: set[str]
    depth: int
    lines: list[str]
    line_no: int
    offset_s: int | None
    parent: "_Comment | None" = None
    children: list["_Comment"] = field(default_factory=list)


def _parse_time(value: str, line_no: int) -> float:
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:  # pragma: no cover - message path
        raise FixtureError(f"line {line_no}: bad timestamp {value!r}") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _slug(title: str) -> str:
    words = re.findall(r"[a-z0-9]+", title.lower())
    return "_".join(words[:8]) or "thread"


def parse_fixture(text: str, *, default_post_id: str | None = None) -> list[dict[str, Any]]:
    """Parse fixture text into Reddit's raw ``[post_listing, comment_listing]`` JSON."""
    lines = text.splitlines()
    header: dict[str, str] = {}
    i = 0
    # Header: "key: value" lines until the first blank line.
    while i < len(lines):
        raw = lines[i]
        if raw.strip() == "":
            i += 1
            break
        if raw.lstrip().startswith("#"):
            i += 1
            continue
        if raw.strip() == "---":
            break
        if ":" not in raw:
            raise FixtureError(f"line {i + 1}: expected 'key: value' in header, got {raw!r}")
        key, value = raw.split(":", 1)
        header[key.strip().lower()] = value.strip()
        i += 1
    for required in ("title", "subreddit", "author"):
        if required not in header:
            raise FixtureError(f"header is missing '{required}:'")

    body_lines: list[str] = []
    while i < len(lines) and lines[i].strip() != "---":
        body_lines.append(lines[i])
        i += 1
    if i >= len(lines):
        raise FixtureError("missing '---' line between the post body and the comments")
    i += 1  # skip ---

    created = _parse_time(header.get("created", "2026-11-20T12:00:00Z"), 0)
    post_id = header.get("post_id") or default_post_id
    if not post_id:
        post_id = "f" + hashlib.sha1(header["title"].encode()).hexdigest()[:6]
    subreddit = header["subreddit"]
    post_author = header["author"]

    # Comments
    roots: list[_Comment] = []
    stack: list[_Comment] = []
    seen: set[str] = set()
    last: _Comment | None = None
    for idx in range(i, len(lines)):
        raw = lines[idx]
        line_no = idx + 1
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        stripped = raw.lstrip()
        if stripped.startswith("|"):
            if last is None:
                raise FixtureError(f"line {line_no}: continuation line before any comment")
            cont = stripped[1:]
            last.lines.append(cont[1:] if cont.startswith(" ") else cont)
            continue
        m = _COMMENT_RE.match(raw)
        if not m:
            raise FixtureError(
                f"line {line_no}: expected '<id> <author> <score> [{{flags}}] | text', got {raw!r}"
            )
        indent = len(m.group("indent"))
        if indent % 2:
            raise FixtureError(f"line {line_no}: indentation must be a multiple of 2 spaces")
        depth = indent // 2
        cid = m.group("id")
        if cid in seen:
            raise FixtureError(f"line {line_no}: duplicate comment id {cid!r}")
        seen.add(cid)
        flags: set[str] = set()
        offset_s: int | None = None
        for flag in filter(None, (f.strip() for f in (m.group("flags") or "").split(","))):
            om = _OFFSET_RE.match(flag)
            if om:
                offset_s = int(om.group(1)) * (60 if om.group(2) == "m" else 3600)
            elif flag in _KNOWN_FLAGS:
                flags.add(flag)
            else:
                raise FixtureError(f"line {line_no}: unknown flag {flag!r}")
        score_txt = m.group("score")
        score = None if score_txt == "?" else int(score_txt)
        if score is None:
            flags.add("hidden")
        text0 = m.group("text")
        comment = _Comment(
            id=cid,
            author=m.group("author"),
            score=score,
            flags=flags,
            depth=depth,
            lines=[text0[1:] if text0.startswith(" ") else text0],
            line_no=line_no,
            offset_s=offset_s,
        )
        if depth > len(stack):
            raise FixtureError(f"line {line_no}: reply is indented more than one level below its parent")
        del stack[depth:]
        if depth == 0:
            roots.append(comment)
        else:
            comment.parent = stack[depth - 1]
            stack[depth - 1].children.append(comment)
        stack.append(comment)
        last = comment

    # Timestamps: explicit offsets win; otherwise 3 minutes after the previous comment.
    order: list[_Comment] = []

    def walk(nodes: list[_Comment]) -> None:
        for node in nodes:
            order.append(node)
            walk(node.children)

    walk(roots)
    clock = created
    times: dict[str, float] = {}
    for node in order:
        if node.offset_s is not None:
            times[node.id] = created + node.offset_s
        else:
            clock = max(clock, created) + 180
            times[node.id] = clock
        clock = max(clock, times[node.id])

    slug = _slug(header["title"])
    permalink = f"/r/{subreddit}/comments/{post_id}/{slug}/"

    def thing(node: _Comment) -> dict[str, Any]:
        body = "\n".join(node.lines).strip("\n")
        author = node.author
        if "deleted" in node.flags:
            author, body = "[deleted]", "[deleted]"
        elif "removed" in node.flags:
            author, body = "[deleted]", "[removed]"
        distinguished = "moderator" if "mod" in node.flags else ("admin" if "admin" in node.flags else None)
        replies: Any = ""
        if node.children:
            replies = {
                "kind": "Listing",
                "data": {"after": None, "before": None, "dist": None, "modhash": "",
                         "children": [thing(c) for c in node.children]},
            }
        created_utc = times[node.id]
        return {
            "kind": "t1",
            "data": {
                "id": node.id,
                "name": f"t1_{node.id}",
                "parent_id": f"t1_{node.parent.id}" if node.parent else f"t3_{post_id}",
                "link_id": f"t3_{post_id}",
                "subreddit": subreddit,
                "author": author,
                "body": body,
                "score": node.score if node.score is not None else 1,
                "score_hidden": "hidden" in node.flags,
                "created_utc": created_utc,
                "edited": (created_utc + 600) if "edited" in node.flags else False,
                "depth": node.depth,
                "is_submitter": author == post_author,
                "distinguished": distinguished,
                "stickied": "sticky" in node.flags,
                "collapsed": "collapsed" in node.flags,
                "collapsed_reason": "comment score below threshold" if "collapsed" in node.flags else None,
                "controversiality": 0,
                "permalink": f"{permalink}{node.id}/",
                "replies": replies,
            },
        }

    body = "\n".join(body_lines).strip("\n")
    link = header.get("link")
    post = {
        "kind": "t3",
        "data": {
            "id": post_id,
            "name": f"t3_{post_id}",
            "subreddit": subreddit,
            "subreddit_name_prefixed": f"r/{subreddit}",
            "title": header["title"],
            "author": post_author,
            "selftext": "" if link else body,
            "is_self": not link,
            "url": link or f"https://www.reddit.com{permalink}",
            "domain": re.sub(r"^https?://(www\.)?", "", link).split("/")[0] if link else f"self.{subreddit}",
            "score": int(header.get("score", "100")),
            "upvote_ratio": float(header.get("upvote_ratio", "0.9")),
            "num_comments": int(header.get("num_comments", str(len(order)))),
            "created_utc": created,
            "edited": False,
            "over_18": header.get("nsfw", "false").lower() == "true",
            "spoiler": False,
            "locked": header.get("locked", "false").lower() == "true",
            "archived": False,
            "stickied": False,
            "link_flair_text": header.get("flair"),
            "permalink": permalink,
        },
    }
    if link and body:
        # Link posts have no selftext; keep the body as the "linked page" description for tests.
        post["data"]["fixture_link_summary"] = body

    listing = lambda children: {  # noqa: E731 - tiny local helper
        "kind": "Listing",
        "data": {"after": None, "before": None, "dist": None, "modhash": "", "children": children},
    }
    return [listing([post]), listing([thing(r) for r in roots])]


def fixture_bundle(text: str, *, source: str = "fixture", default_post_id: str | None = None) -> dict[str, Any]:
    """Wrap a fixture as a capture bundle (see docs/capture-format.md)."""
    raw = parse_fixture(text, default_post_id=default_post_id)
    post = raw[0]["data"]["children"][0]["data"]
    return {
        "format": "reddit-listener.capture.v1",
        "source": source,
        "captured_at": "2026-12-01T12:00:00Z",
        "url": f"https://www.reddit.com{post['permalink']}",
        "requested_url": f"https://www.reddit.com{post['permalink']}",
        "post_id": post["id"],
        "focus_comment_id": None,
        "sort": "confidence",
        "listings": [raw],
        "more_children": [],
        "unexpanded": [],
        "stats": {"requests": 1, "budget_hit": False, "max_comments": 2000, "elapsed_ms": 0, "errors": []},
        "client": {"name": "fixture", "version": "0", "mode": "full"},
    }


def load_fixture_file(path: str | Path) -> dict[str, Any]:
    p = Path(path)
    return fixture_bundle(p.read_text(encoding="utf-8"), default_post_id=re.sub(r"[^a-z0-9]", "", p.stem.lower())[:10] or None)


def _main(argv: list[str]) -> int:
    if not argv:
        print("usage: python -m listener.reddit.fixtures FILE [FILE...] [--json]", file=sys.stderr)
        return 2
    as_json = "--json" in argv
    status = 0
    for name in (a for a in argv if a != "--json"):
        try:
            bundle = load_fixture_file(name)
        except FixtureError as exc:
            print(f"{name}: ERROR {exc}")
            status = 1
            continue
        if as_json:
            print(json.dumps(bundle, indent=2))
            continue
        post = bundle["listings"][0][0]["data"]["children"][0]["data"]
        count = 0
        depth = 0
        authors: set[str] = set()

        def walk(children: list[dict[str, Any]]) -> None:
            nonlocal count, depth
            for child in children:
                data = child["data"]
                count += 1
                depth = max(depth, data["depth"])
                authors.add(data["author"])
                if data["replies"]:
                    walk(data["replies"]["data"]["children"])

        walk(bundle["listings"][0][1]["data"]["children"])
        print(f"{name}: OK  r/{post['subreddit']}  {post['title'][:60]!r}  "
              f"comments={count} max_depth={depth} authors={len(authors)}")
    return status


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
