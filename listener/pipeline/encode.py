"""Compact, injection-resistant prompt encoding of posts, comments and contributions.

Authors appear only as pseudonymous keys (``OP``, ``A7K2Q``). Text quoted from someone else
is wrapped in ``<quoting_parent>`` so it is never mistaken for the quoting author's view.
Angle brackets inside user text are replaced by look-alike characters so comments can't
close or open tags. Scores are left out so cached extractions survive vote changes.
"""

from __future__ import annotations

from datetime import datetime, timezone
from html import escape as _attr_escape

from listener.schemas import Contribution
from listener.snapshot import Comment, ThreadSnapshot

_BRACKETS = str.maketrans({"<": "‹", ">": "›"})
UNBRACKET = str.maketrans({"‹": "<", "›": ">"})


def safe_text(text: str) -> str:
    return text.translate(_BRACKETS)


def attr(value: object) -> str:
    return _attr_escape(str(value), quote=True)


def estimate_tokens(text: str) -> int:
    return max(1, int(len(text) / 3.6))


def _date(ts: float | None) -> str:
    if not ts:
        return "unknown"
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")


def _with_spans(text: str, quote_spans: list[tuple[int, int]], update_spans: list[tuple[int, int]]) -> str:
    """Render text with <quoting_parent> and <update> tags at the recorded spans."""
    marks: list[tuple[int, int, str]] = []
    for s, e in quote_spans:
        marks.append((s, e, "quoting_parent"))
    for s, e in update_spans:
        marks.append((s, e, "update"))
    if not marks:
        return safe_text(text)
    marks.sort()
    out: list[str] = []
    pos = 0
    for s, e, tag in marks:
        if s < pos:
            continue  # overlapping spans: keep the first
        out.append(safe_text(text[pos:s]))
        out.append(f"<{tag}>{safe_text(text[s:e])}</{tag}>")
        pos = e
    out.append(safe_text(text[pos:]))
    return "".join(out)


def encode_post(snapshot: ThreadSnapshot) -> str:
    post = snapshot.post
    attrs = [f'subreddit="{attr(post.subreddit)}"', 'author="OP"', f'posted="{_date(post.created_utc)}"']
    if post.flair:
        attrs.append(f'flair="{attr(post.flair)}"')
    if not post.is_self:
        attrs.append(f'link_domain="{attr(post.domain or "")}"')
    if post.media:
        attrs.append(f'media="{attr(post.media)}"')
    if post.edited:
        attrs.append('edited="yes"')
    body = _with_spans(post.text, post.quote_spans, post.update_spans) if post.text else ""
    parts = [f"<post id=\"post\" {' '.join(attrs)}>", f"<title>{safe_text(post.title)}</title>"]
    if post.link_summary:
        parts.append(f"<linked_page_summary>{safe_text(post.link_summary)}</linked_page_summary>")
    parts.append(f"<body>{body or '(no text)'}</body>")
    parts.append("</post>")
    return "\n".join(parts)


def encode_comment(snapshot: ThreadSnapshot, comment: Comment, *, context: bool = False,
                   max_chars: int | None = None) -> str:
    parent = comment.parent_id or "post"
    attrs = [f'id="{attr(comment.id)}"', f'parent="{attr(parent)}"', f'depth="{comment.depth}"',
             f'author="{attr(comment.author_key)}"']
    flags = []
    if comment.edited:
        flags.append("edited")
    if comment.distinguished:
        flags.append(comment.distinguished)
    if comment.stickied:
        flags.append("sticky")
    if comment.collapsed:
        flags.append("collapsed")
    if comment.is_bot:
        flags.append("bot")
    if comment.orphan:
        flags.append("parent_missing")
    if flags:
        attrs.append(f'flags="{",".join(flags)}"')
    if context:
        attrs.append('context_only="yes"')
    if comment.state != "ok":
        return f"<comment {' '.join(attrs)} state=\"{comment.state}\"/>"
    text = comment.text
    quote_spans, update_spans = comment.quote_spans, comment.update_spans
    if max_chars and len(text) > max_chars:
        text = text[:max_chars].rstrip() + " …"
        quote_spans = [(s, min(e, max_chars)) for s, e in quote_spans if s < max_chars]
        update_spans = [(s, min(e, max_chars)) for s, e in update_spans if s < max_chars]
    body = _with_spans(text, quote_spans, update_spans)
    return f"<comment {' '.join(attrs)}>\n{body}\n</comment>"


def encode_comments(snapshot: ThreadSnapshot, comment_ids: list[str], context_ids: list[str]) -> str:
    parts = []
    if context_ids:
        parts.append("<context note=\"Earlier comments in this branch, for context only. Do not extract from them.\">")
        for cid in context_ids:
            comment = snapshot.comments.get(cid)
            if comment is not None:
                parts.append(encode_comment(snapshot, comment, context=True, max_chars=700))
        parts.append("</context>")
    for cid in comment_ids:
        comment = snapshot.comments.get(cid)
        if comment is not None:
            parts.append(encode_comment(snapshot, comment))
    return "\n".join(parts)


def encode_contribution(c: Contribution) -> str:
    bits = [f'id="{attr(c.id)}"', f'author="{attr(c.author_key)}"', f'kind="{c.kind}"', f'relation="{c.relation}"',
            f'target="{attr(c.target)}"']
    if c.tone != "sincere":
        bits.append(f'tone="{c.tone}"')
    if c.evidence_type != "none":
        bits.append(f'evidence="{c.evidence_type}"')
    if c.stance:
        bits.append(f'stance="{attr(c.stance)}"')
    if c.expertise:
        bits.append(f'expertise="{attr(c.expertise)}"')
    if c.is_update:
        bits.append('update="yes"')
    if c.depth == 0 and c.comment_id != "post":
        bits.append('top_level="yes"')
    return f"<c {' '.join(bits)}>{safe_text(c.summary)}</c>"
