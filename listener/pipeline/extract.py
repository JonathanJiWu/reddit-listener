"""Extract contributions from each chunk (map step) and validate them in code."""

from __future__ import annotations

import re

from dataclasses import dataclass, field

from listener.pipeline.quotes import find_quote
from listener.pipeline.triage import Chunk
from listener.schemas import Contribution, Exchange, ExtractionOutput
from listener.snapshot import ThreadSnapshot
from listener.util import word_count


@dataclass
class ChunkResult:
    chunk_id: str
    contributions: list[Contribution] = field(default_factory=list)
    exchanges: list[Exchange] = field(default_factory=list)
    noise: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)  # extractable comments with no contribution and not noise
    quote_repairs: int = 0
    dropped: int = 0


def max_contributions(words: int) -> int:
    if words < 80:
        return 1
    if words < 200:
        return 2
    if words < 400:
        return 3
    return 6


POST_MIN_CONTRIBUTIONS = 4  # the question, the situation and any updates


# An OP comment that reports back ("Update: ...", "Updated the post", a delta) updates the thread.
_OP_UPDATE_RE = re.compile(
    r"^\W*(?:(?:final|quick|small|mini|another|last)\s+)?(?:update[sd]?|edit|eta|actualiz(?:o|ación))\b"
    r"|^\W*i\s+updated\s+(?:the|my)\s+post\b|!delta\b|Δ",
    re.I,
)


def _source(snapshot: ThreadSnapshot, comment_id: str):
    if comment_id == "post":
        post = snapshot.post
        return post.text, post.quote_spans, post.update_spans, "OP", None, 0, True, post.created_utc
    c = snapshot.comments[comment_id]
    return c.text, c.quote_spans, c.update_spans, c.author_key, c.score, c.depth, c.is_op, c.created_utc


def post_quote(snapshot: ThreadSnapshot, quote: str) -> str | None:
    """Post quotes may come from the body, the title or the linked-page summary."""
    post = snapshot.post
    return (find_quote(quote, post.text, post.quote_spans) or find_quote(quote, post.title)
            or (find_quote(quote, post.link_summary) if post.link_summary else None))


def validate_extraction(snapshot: ThreadSnapshot, chunk: Chunk, output: ExtractionOutput) -> ChunkResult:
    result = ChunkResult(chunk_id=chunk.id)
    allowed = set(chunk.comment_ids)
    if chunk.includes_post:
        allowed.add("post")
    per_comment: dict[str, int] = {}
    for item in output.contributions:
        cid = (item.comment_id or "").strip()
        if cid not in allowed:
            if cid in chunk.context_ids:
                result.errors.append(f"Contribution for {cid} came from a context-only comment.")
            else:
                result.errors.append(f"Unknown comment id {cid!r}.")
            result.dropped += 1
            continue
        if cid != "post" and not snapshot.comments[cid].has_content:
            result.errors.append(f"Comment {cid} is {snapshot.comments[cid].state}; it has no text to extract.")
            result.dropped += 1
            continue
        text, quote_spans, update_spans, author_key, score, depth, is_op, created = _source(snapshot, cid)
        limit = max_contributions(word_count(text))
        if cid == "post":
            limit = max(limit, POST_MIN_CONTRIBUTIONS)
        if per_comment.get(cid, 0) >= limit:
            result.dropped += 1
            continue
        per_comment[cid] = per_comment.get(cid, 0) + 1
        quote = None
        if item.quote:
            quote = post_quote(snapshot, item.quote) if cid == "post" else find_quote(item.quote, text, quote_spans)
            if quote is None:
                result.errors.append(
                    f"Quote for {cid} is not an exact substring of that comment's own words: {item.quote[:80]!r}.")
            elif quote != item.quote.strip():
                result.quote_repairs += 1
        target = (item.target or "post").strip()
        if target != "post" and target not in snapshot.comments:
            target = snapshot.comments[cid].parent_id or "post" if cid != "post" else "post"
        is_update = False
        if update_spans and (cid == "post" or is_op):
            if quote:
                start = text.find(quote)
                is_update = any(s <= start < e for s, e in update_spans)
            elif cid != "post":
                is_update = True
        if not is_update and is_op and cid != "post" and _OP_UPDATE_RE.search(text):
            is_update = True
        summary = " ".join(item.summary.split())
        if not summary:
            result.dropped += 1
            continue
        result.contributions.append(Contribution(
            id=f"{cid}.{per_comment[cid]}",
            comment_id=cid,
            author_key=author_key,
            kind=item.kind,
            summary=summary,
            target=target,
            relation=item.relation,
            evidence_type=item.evidence.type,
            evidence_detail=item.evidence.detail,
            quote=quote,
            tone=item.tone,
            expertise=item.self_described_expertise,
            confidence=item.confidence,
            stance=(item.stance or "").strip() or None,
            score=score,
            depth=depth,
            is_op=is_op,
            is_update=is_update,
            created_utc=created,
            chunk=chunk.id,
        ))
    known_authors = {c.author_key for c in snapshot.comments.values()} | {"OP"}
    for n, ex in enumerate(output.exchanges, 1):
        ids = [i for i in ex.comment_ids if i in snapshot.comments]
        if len(ids) < 2:
            continue
        participants = [p for p in ex.participants if p in known_authors] or sorted(
            {snapshot.comments[i].author_key for i in ids})
        result.exchanges.append(Exchange(id=f"{chunk.id}x{n}", comment_ids=ids, participants=participants,
                                         crux=" ".join(ex.crux.split()), outcome=ex.outcome))
    result.noise = [i for i in output.noise_comment_ids if i in allowed and i not in per_comment]
    covered = set(per_comment) | set(result.noise)
    result.missing = [cid for cid in chunk.comment_ids if cid not in covered]
    return result


def needs_retry(result: ChunkResult, chunk: Chunk) -> bool:
    """Retry once when validation found real problems (not just quote repairs)."""
    if not result.errors:
        return False
    total = max(1, len(result.contributions) + result.dropped)
    return len(result.errors) >= 3 or len(result.errors) / total >= 0.2
