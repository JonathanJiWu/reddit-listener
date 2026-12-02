"""Turn a capture bundle into a `ThreadSnapshot`.

Comments from every listing and `morechildren` response are merged, deduplicated by id
and re-threaded from `parent_id`. Depth is recomputed from the rebuilt tree, because
"continue this thread" responses restart depth at 0.
"""

from __future__ import annotations

import re
from typing import Any, Iterable

from listener.reddit.capture import coerce_bundle
from listener.reddit.markdown import clean_markdown, domain_of
from listener.snapshot import (AuthorInfo, Comment, Coverage, Link, MoreStub, Post, ThreadSnapshot)
from listener.util import b32, hash_obj, iso

DELETED_AUTHORS = {"[deleted]", "[removed]", "", None}
DELETED_BODIES = {"[deleted]"}
REMOVED_BODIES = {"[removed]", "[ removed by reddit ]", "[removed by reddit]", "[ removed by moderator ]",
                  "[removed by moderator]", "[ deleted by user ]", "[unavailable]"}
KNOWN_BOTS = {"automoderator", "remindmebot", "wikisummarizerbot", "sneakpeekbot", "repostsleuthbot",
              "savevideo", "stabbot", "vredditdownloader", "haikusbot", "b0trank", "converter-bot",
              "same_post_bot", "metric_units", "nice-scores", "timezone_bot", "exclaim_bot"}
_BOT_FOOTER_RE = re.compile(r"\bi(?:'m| am) a bot\b|\bbeep,? boop\b|this action was performed automatically",
                            re.I)


def _things(listing: dict[str, Any]) -> Iterable[dict[str, Any]]:
    """All t1/more things in a listing, recursively through `replies`."""
    stack = list(reversed(listing.get("data", {}).get("children", []) or []))
    while stack:
        thing = stack.pop()
        if not isinstance(thing, dict):
            continue
        yield thing
        data = thing.get("data") or {}
        replies = data.get("replies")
        if isinstance(replies, dict):
            stack.extend(reversed(replies.get("data", {}).get("children", []) or []))


def _strip_prefix(fullname: str | None) -> tuple[str | None, str | None]:
    if not fullname:
        return None, None
    if "_" in fullname and fullname[:3] in ("t1_", "t3_"):
        return fullname[:2], fullname[3:]
    return None, fullname


def _is_bot(author: str, body: str, distinguished: str | None) -> bool:
    name = (author or "").lower()
    if name in KNOWN_BOTS or (name.endswith("bot") and len(name) > 4) or name.endswith("_bot"):
        return True
    return bool(_BOT_FOOTER_RE.search(body or "")) and name not in ("", "[deleted]")


def _score(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _edited(value: Any) -> float | None:
    if value in (None, False, 0):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _post_from(data: dict[str, Any]) -> Post:
    crosspost = (data.get("crosspost_parent_list") or [None])[0] if data.get("crosspost_parent_list") else None
    body_md = data.get("selftext") or ""
    if not body_md and isinstance(crosspost, dict):
        body_md = crosspost.get("selftext") or ""
    clean = clean_markdown(body_md)
    is_self = bool(data.get("is_self", not data.get("url")))
    url = data.get("url_overridden_by_dest") or data.get("url")
    media = None
    if data.get("is_gallery"):
        media = "gallery"
    elif data.get("is_video"):
        media = "video"
    elif data.get("post_hint") == "image":
        media = "image"
    elif data.get("poll_data"):
        media = "poll"
    permalink = data.get("permalink") or f"/comments/{data.get('id')}/"
    return Post(
        id=str(data.get("id")),
        subreddit=data.get("subreddit") or "unknown",
        title=(data.get("title") or "").strip() or "(untitled)",
        author=data.get("author") or "[deleted]",
        body_md=body_md,
        text=clean.text,
        quote_spans=clean.quote_spans,
        spoiler_spans=clean.spoiler_spans,
        update_spans=clean.update_spans,
        links=[Link(url=link.url, domain=link.domain, text=link.text) for link in clean.links],
        url=None if is_self else url,
        domain=None if is_self else (data.get("domain") or (domain_of(url) if url else None)),
        is_self=is_self,
        media=media,
        link_summary=data.get("fixture_link_summary"),
        permalink=permalink,
        flair=data.get("link_flair_text"),
        created_utc=data.get("created_utc"),
        edited=_edited(data.get("edited")),
        score=_score(data.get("score")),
        upvote_ratio=data.get("upvote_ratio"),
        num_comments=_score(data.get("num_comments")),
        nsfw=bool(data.get("over_18")),
        spoiler=bool(data.get("spoiler")),
        locked=bool(data.get("locked")),
        archived=bool(data.get("archived")),
    )


def author_keys(usernames: Iterable[str]) -> dict[str, str]:
    """Stable pseudonymous keys ("A" + base32 hash), lengthened only where they would collide."""
    names = sorted(set(usernames))
    keys: dict[str, str] = {}
    length = 4
    pending = names
    while pending and length <= 16:
        candidate = {name: "A" + b32(name.lower(), length) for name in pending}
        counts: dict[str, int] = {}
        for key in candidate.values():
            counts[key] = counts.get(key, 0) + 1
        next_pending = []
        for name, key in candidate.items():
            if counts[key] == 1 and key not in keys.values():
                keys[name] = key
            else:
                next_pending.append(name)
        pending = next_pending
        length += 1
    for name in pending:  # pragma: no cover - astronomically unlikely
        keys[name] = "A" + b32(name, 24)
    return keys


def normalize_bundle(raw: dict[str, Any] | list[Any]) -> ThreadSnapshot:
    bundle = coerce_bundle(raw)
    listings = bundle["listings"]
    warnings: list[str] = []

    post_data = next(c["data"] for c in listings[0][0]["data"]["children"] if c.get("kind") == "t3")
    post = _post_from(post_data)
    op = post.author if post.author not in DELETED_AUTHORS else None

    records: dict[str, dict[str, Any]] = {}
    order: dict[str, int] = {}
    stubs_raw: list[dict[str, Any]] = []
    permalink_roots: set[str] = set()

    def add_thing(thing: dict[str, Any]) -> None:
        kind = thing.get("kind")
        data = thing.get("data") or {}
        if kind == "t1":
            cid = str(data.get("id") or "")
            if not cid:
                return
            prev = records.get(cid)
            if prev is None:
                records[cid] = data
                order[cid] = len(order)
            else:
                prev_body = (prev.get("body") or "").strip()
                new_body = (data.get("body") or "").strip()
                if prev_body in DELETED_BODIES | REMOVED_BODIES and new_body not in DELETED_BODIES | REMOVED_BODIES:
                    merged = dict(data)
                else:
                    merged = dict(prev)
                    if data.get("score") is not None:
                        merged["score"] = data.get("score")
                records[cid] = merged
        elif kind == "more":
            stubs_raw.append(data)

    for n, pair in enumerate(listings):
        pair_post = next((c["data"] for c in pair[0]["data"]["children"] if c.get("kind") == "t3"), {})
        if str(pair_post.get("id")) != post.id:
            warnings.append(f"Ignored listing {n}: it belongs to a different post.")
            continue
        first = True
        for thing in _things(pair[1]):
            if n > 0 and first and thing.get("kind") == "t1":
                permalink_roots.add(str(thing["data"].get("id")))
            first = False
            add_thing(thing)
    for n, response in enumerate(bundle.get("more_children") or []):
        things = (((response or {}).get("json") or {}).get("data") or {}).get("things")
        if things is None:
            errors = ((response or {}).get("json") or {}).get("errors")
            warnings.append(f"morechildren response {n} had no data{': ' + str(errors) if errors else ''}.")
            continue
        for thing in things:
            add_thing(thing)

    # Authors
    usernames = [d.get("author") for d in records.values() if d.get("author") not in DELETED_AUTHORS]
    keys = author_keys(u for u in usernames if u != op)
    if op:
        keys[op] = "OP"

    comments: dict[str, Comment] = {}
    for cid, data in records.items():
        author = data.get("author") or "[deleted]"
        body_md = data.get("body") or ""
        body_flat = body_md.strip().lower()
        if body_flat in DELETED_BODIES:
            state = "deleted"
        elif body_flat in REMOVED_BODIES:
            state = "removed"
        else:
            state = "ok"
        deleted_author = author in DELETED_AUTHORS
        key = "D" + b32("deleted:" + cid, 4) if deleted_author else keys.get(author, "A" + b32(author.lower(), 6))
        clean = clean_markdown(body_md if state == "ok" else "")
        parent_kind, parent = _strip_prefix(data.get("parent_id"))
        comments[cid] = Comment(
            id=cid,
            parent_id=parent if parent_kind == "t1" else None,
            author=author,
            author_key=key,
            is_op=bool(op) and author == op,
            score=_score(data.get("score")),
            score_hidden=bool(data.get("score_hidden")),
            created_utc=data.get("created_utc"),
            edited=_edited(data.get("edited")),
            distinguished=data.get("distinguished"),
            stickied=bool(data.get("stickied")),
            collapsed=bool(data.get("collapsed")),
            state=state,
            is_bot=_is_bot(author, body_md, data.get("distinguished")),
            body_md=body_md,
            text=clean.text,
            quote_spans=clean.quote_spans,
            spoiler_spans=clean.spoiler_spans,
            update_spans=clean.update_spans,
            links=[Link(url=link.url, domain=link.domain, text=link.text) for link in clean.links],
            has_code=clean.has_code,
            permalink=data.get("permalink"),
            order=order[cid],
        )

    # Rebuild the tree.
    roots: list[str] = []
    orphans = 0
    for cid in sorted(comments, key=lambda c: comments[c].order):
        comment = comments[cid]
        if comment.parent_id and comment.parent_id in comments and comment.parent_id != cid:
            comments[comment.parent_id].children.append(cid)
        else:
            if comment.parent_id:
                comment.orphan = True
                orphans += 1
                comment.parent_id = None
            roots.append(cid)
    # Guard against cycles, then recompute depth.
    seen: set[str] = set()
    stack = [(cid, 0) for cid in reversed(roots)]
    while stack:
        cid, depth = stack.pop()
        if cid in seen:
            continue
        seen.add(cid)
        comments[cid].depth = depth
        stack.extend((child, depth + 1) for child in reversed(comments[cid].children))
    unreachable = [cid for cid in comments if cid not in seen]
    for cid in unreachable:  # cycle members: re-root them
        comments[cid].parent_id = None
        comments[cid].orphan = True
        comments[cid].depth = 0
        roots.append(cid)
        orphans += 1
    if orphans:
        warnings.append(f"{orphans} comment(s) arrived without their parent and were attached to the top level.")

    # Stubs that are still unexpanded.
    stubs: list[MoreStub] = []
    seen_stub: set[tuple[Any, ...]] = set()
    for data in stubs_raw:
        parent_kind, parent = _strip_prefix(data.get("parent_id"))
        parent_id = parent if parent_kind == "t1" else None
        children = [str(c) for c in (data.get("children") or [])]
        count = _score(data.get("count")) or 0
        if not children and count == 0:
            # "Continue this thread": resolved once the parent's own permalink was fetched.
            if parent_id is None or parent_id in permalink_roots or (
                    parent_id in comments and comments[parent_id].children):
                continue
            kind = "continue"
            missing = []
        else:
            kind = "more"
            missing = [c for c in children if c not in comments]
            if not missing:
                continue
            count = len(missing) if len(missing) < len(children) else max(count, len(missing))
        key = (parent_id, kind, tuple(missing))
        if key in seen_stub:
            continue
        seen_stub.add(key)
        depth = comments[parent_id].depth + 1 if parent_id in comments else 0
        stubs.append(MoreStub(parent_id=parent_id, kind=kind, count=count, children=missing, depth=depth))
    for item in bundle.get("unexpanded") or []:
        if not isinstance(item, dict):
            continue
        parent_kind, parent = _strip_prefix(item.get("parent_id"))
        children = [str(c) for c in item.get("children") or [] if str(c) not in comments]
        parent_id = parent if parent_kind == "t1" else None
        kind = "more" if children or item.get("count") else "continue"
        key = (parent_id, kind, tuple(children))
        if key in seen_stub or (kind == "more" and not children and not item.get("count")):
            continue
        seen_stub.add(key)
        stubs.append(MoreStub(parent_id=parent_id, kind=kind, count=_score(item.get("count")) or len(children),
                              children=children, depth=_score(item.get("depth")) or 0))

    # Authors table.
    authors: dict[str, AuthorInfo] = {}
    if op:
        authors["OP"] = AuthorInfo(key="OP", username=op, is_op=True)
    for comment in sorted(comments.values(), key=lambda c: c.order):
        info = authors.get(comment.author_key)
        if info is None:
            info = AuthorInfo(key=comment.author_key, username=comment.author, is_op=comment.is_op,
                              deleted=comment.author in DELETED_AUTHORS)
            authors[comment.author_key] = info
        info.comment_ids.append(comment.id)
        info.total_score += comment.score or 0
        info.is_bot = info.is_bot or comment.is_bot
        info.distinguished = info.distinguished or comment.distinguished

    stats = bundle.get("stats") or {}
    client = bundle.get("client") or {}
    mode = client.get("mode") or "full"
    unexpanded_comments = sum(s.count for s in stubs if s.kind == "more")
    continue_threads = sum(1 for s in stubs if s.kind == "continue")
    focus = bundle.get("focus_comment_id")
    coverage = Coverage(
        reported=post.num_comments,
        captured=len(comments),
        with_content=sum(1 for c in comments.values() if c.has_content),
        deleted=sum(1 for c in comments.values() if c.state == "deleted"),
        removed=sum(1 for c in comments.values() if c.state == "removed"),
        bots=sum(1 for c in comments.values() if c.is_bot),
        unexpanded_stubs=len(stubs),
        unexpanded_comments=unexpanded_comments,
        continue_threads=continue_threads,
        orphans=orphans,
        budget_hit=bool(stats.get("budget_hit")),
        mode=mode,
        partial=bool(mode == "visible" or stats.get("budget_hit") or unexpanded_comments or continue_threads
                     or focus),
        focus_comment_id=focus,
        requests=_score(stats.get("requests")),
        errors=[str(e) for e in stats.get("errors") or []],
    )
    if mode == "visible":
        warnings.append("Captured from the visible page only; deeper replies and collapsed comments may be missing.")

    content_hash = hash_obj({
        "post": post.model_dump(mode="json"),
        "comments": sorted((c.id, c.parent_id, c.body_md, c.score) for c in comments.values()),
        "stubs": [s.model_dump(mode="json") for s in stubs],
        "focus": focus,
    })
    captured_at = bundle.get("captured_at") or iso()
    return ThreadSnapshot(
        id="sn_" + content_hash[:16],
        post=post,
        comments=comments,
        roots=roots,
        stubs=stubs,
        authors=authors,
        captured_at=captured_at,
        source=bundle.get("source") or "file_import",
        sort=bundle.get("sort"),
        url=bundle.get("url") or f"https://www.reddit.com{post.permalink}",
        coverage=coverage,
        warnings=warnings,
    )
