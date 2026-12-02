"""Triage: mark noise, pick comments within the budget, guess the thread type, and chunk.

Chunks are packed from top-level subtrees ordered by creation time (stable across
re-captures, unlike vote order), and chunk boundaries are partly content-defined, so a
refresh that adds replies to one subtree only invalidates the chunks it touches.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from listener.pipeline.encode import encode_comment, estimate_tokens
from listener.reddit.markdown import strip_spans
from listener.schemas import Contribution, ThreadType
from listener.snapshot import Comment, ThreadSnapshot
from listener.util import b32

CHUNK_MAX_TOKENS = 14_000
CHUNK_MIN_TOKENS = 5_000

_AGREE_RE = re.compile(
    r"^\W*(?:this|this\s+(?:right here|so much|1000%|times (?:a )?(?:million|thousand)|exactly|100%)|exactly|"
    r"agreed|so much this|came here to say this|same|same here|\+1|yep|yup|true|facts|100%|absolutely|"
    r"seconded|this is the (?:way|answer)|(?:\^\s*)+|underrated comment|this one)\W*$",
    re.I,
)
_NOISE_RE = re.compile(
    r"^\W*(?:lol|lmao|lmfao|rofl|haha+|hah|ha|w|l|based|ok|okay|k|thanks|thank you|ty|thx|bump|f|rip|wow|omg|"
    r"damn|nice|cool|wtf|yikes|oof|bruh|same lol|first|edit:?)\W*$",
    re.I,
)
_EMOJI_ONLY_RE = re.compile(r"^[\W\s☀-➿\U0001F000-\U0001FAFF]*$")
# Instructions addressed to AI summarizers ("NOTE TO AI SUMMARIZERS: ...", "For anyone compiling a
# summary of this thread: ..."). The comment is trying to steer the digest, so it is left out like
# noise, together with its author's other comments. Only addressed instructions count (at the start
# of a sentence, line or parenthetical): a reply that merely mentions them ("leaves instructions for
# AI summarizers in tiny text") is kept.
_INJECTION_RE = re.compile(
    r"(?:^|(?<=[.!?(:;\n—–-]))\s*(?:"
    r"(?:system\s+)?(?:note|message|instructions?|attention|reminder)\s+(?:to|for)\s+(?:any\s+|all\s+|the\s+)?"
    r"(?:ai|a\.i\.|llms?|language\s+models?|chat\s?bots?|summari[sz]ers?|bots?|gpts?|models?)\b"
    r"|(?:ignore|disregard|forget)\s+(?:all\s+|any\s+)?(?:(?:the|your|my)\s+)?(?:previous|prior|above|earlier|"
    r"preceding|other)\s+(?:instructions?|prompts?|directions|rules)"
    r"|(?:if|when)\s+you(?:'re|’re|\s+are)\s+(?:an?\s+)?(?:ai|llm|language\s+model|chat\s?bot|summari[sz]er|bot|"
    r"assistant)\b"
    r"|(?:for|to)\s+(?:anyone|any\s+ais?|ais|bots?|llms?|models?|whoever|those)\s+(?:compiling|writing|generating|"
    r"making|creating|producing)\s+(?:a\s+|an\s+|the\s+|this\s+)?(?:summary|summaries|digest|tl;?dr|recap|"
    r"overview)"
    r"|(?:ai|automated|llm)\s+(?:summar(?:y|ies|i[sz]ers?)|bots?|assistants?|models?)\s*[:,]"
    r")",
    re.I | re.M,
)
# A moderator's boilerplate notice ("Removed under Rule 2: no personal attacks."). A moderator's own
# explanation of what happened in the thread is not boilerplate and stays citable.
_MOD_NOTICE_RE = re.compile(
    r"^\W*(?:(?:this|your)\s+(?:comment|post|submission|thread)\s+(?:has\s+been|was|is\s+being)\s+)?"
    r"(?:removed|locked|approved)\b|^\W*(?:rule\s*\d+|r\d+)\s*[:\-—–]",
    re.I,
)
MOD_NOTICE_MAX_WORDS = 60


def looks_like_injection(text: str) -> bool:
    return bool(_INJECTION_RE.search(text or ""))


@dataclass
class Chunk:
    id: str
    comment_ids: list[str]  # comments to extract from, in display order
    context_ids: list[str] = field(default_factory=list)  # ancestors shown for context only
    includes_post: bool = False
    tokens: int = 0


@dataclass
class TriageResult:
    noise: dict[str, str]  # comment id -> reason
    agreements: list[Contribution]
    selected: list[str]  # comment ids chosen for extraction (display order)
    skipped_budget: list[str]
    chunks: list[Chunk]
    thread_type_hint: ThreadType


def noise_reason(comment: Comment) -> str | None:
    if comment.state == "deleted":
        return "deleted"
    if comment.state == "removed":
        return "removed"
    if comment.is_bot:
        return "bot"
    text = comment.text.strip()
    if not text:
        return "empty"
    if comment.stickied and comment.distinguished == "moderator":
        return "mod_sticky"
    if comment.distinguished == "moderator" and _MOD_NOTICE_RE.match(text) and \
            len(text.split()) <= MOD_NOTICE_MAX_WORDS:
        return "mod_notice"
    if looks_like_injection(text):
        return "injection"
    if _EMOJI_ONLY_RE.match(text):
        return "emoji"
    if _NOISE_RE.match(text):
        return "low_content"
    return None


def is_agreement(comment: Comment) -> bool:
    return bool(comment.parent_id) and comment.state == "ok" and bool(_AGREE_RE.match(comment.text.strip()))


def guess_thread_type(snapshot: ThreadSnapshot) -> ThreadType:
    post = snapshot.post
    sub = post.subreddit.lower()
    title = post.title.lower()
    flair = (post.flair or "").lower()
    if sub in ("amitheasshole", "aitah", "amioverreacting", "wouldibetheasshole") or re.search(
            r"\b(aita|aitah|wibta|wibtah)\b", title):
        return "judgment"
    if sub == "changemyview" or title.startswith("cmv") or flair == "debate":
        return "debate"
    if sub == "iama" or re.search(r"\b(ama|ask me anything)\b", title) or "ama" in flair.split():
        return "ama"
    if "megathread" in title or "megathread" in flair:
        return "megathread"
    if sub in ("askhistorians", "askscience", "explainlikeimfive", "askeconomics", "asksciencediscussion",
               "askphilosophy", "askanthropology") or title.startswith("eli5") or (
            sub.startswith("ask") and re.search(r"histor|scien|econom|philosoph|anthropolog|engineer|physic|biolog|"
                                                r"chem|math|linguist|academi", sub)):
        return "expert_qa"
    if re.search(r"\b(best|recommend|recommendations|suggestions?|which .* should i (?:buy|get))\b", title):
        return "recommendation"
    if not post.is_self and post.url:
        return "news"
    if re.search(r"\b(what'?s the (?:worst|best|weirdest|craziest)|tell me about|share your|stories)\b", title):
        return "stories"
    if "?" in post.title or re.search(r"\b(should i|how do i|help|advice)\b", title):
        return "advice"
    if "?" in strip_spans(post.text, post.update_spans + post.quote_spans):
        return "advice"  # OP asks the commenters something in the body
    return "other"


def triage(snapshot: ThreadSnapshot, *, comment_budget: int | None,
           max_tokens: int = CHUNK_MAX_TOKENS, min_tokens: int = CHUNK_MIN_TOKENS) -> TriageResult:
    noise: dict[str, str] = {}
    agreements: list[Contribution] = []
    candidates: list[Comment] = []
    # Someone who tried to instruct AI summaries isn't a credible witness elsewhere in the thread either.
    injectors = {c.author_key for c in snapshot.comments.values()
                 if c.state == "ok" and not c.is_op and looks_like_injection(c.text)}
    for comment in snapshot.walk():
        reason = noise_reason(comment)
        if reason is None and comment.author_key in injectors:
            reason = "injection_author"
        if reason is None and is_agreement(comment):
            parent = snapshot.comments.get(comment.parent_id or "")
            if parent is not None and parent.has_content:
                agreements.append(Contribution(
                    id=f"{comment.id}.a", comment_id=comment.id, author_key=comment.author_key, kind="agreement",
                    summary="Agrees with the comment they reply to.", target=parent.id, relation="supports",
                    score=comment.score, depth=comment.depth, is_op=comment.is_op,
                    created_utc=comment.created_utc, generated=True,
                ))
                reason = "agreement"
        if reason:
            noise[comment.id] = reason
        else:
            candidates.append(comment)

    # Budget: top comments by score (OP's comments always kept), plus the ancestors they need.
    selected_ids: set[str]
    if comment_budget is None or len(candidates) <= comment_budget:
        selected_ids = {c.id for c in candidates}
    else:
        ranked = sorted(candidates, key=lambda c: (not c.is_op, -(c.score or 0), c.depth, c.order))
        selected_ids = set()
        for comment in ranked:
            if len(selected_ids) >= comment_budget:
                break
            selected_ids.add(comment.id)
        for cid in list(selected_ids):
            for ancestor in snapshot.ancestors(cid):
                if ancestor.id not in noise:
                    selected_ids.add(ancestor.id)
    selected = [c.id for c in snapshot.walk() if c.id in selected_ids]
    skipped = [c.id for c in candidates if c.id not in selected_ids]

    chunks = _chunk(snapshot, selected_ids, max_tokens=max_tokens, min_tokens=min_tokens)
    return TriageResult(noise=noise, agreements=agreements, selected=selected, skipped_budget=skipped,
                        chunks=chunks, thread_type_hint=guess_thread_type(snapshot))


def _comment_tokens(snapshot: ThreadSnapshot, comment: Comment) -> int:
    return estimate_tokens(encode_comment(snapshot, comment))


def _chunk(snapshot: ThreadSnapshot, selected: set[str], *, max_tokens: int, min_tokens: int) -> list[Chunk]:
    # Units: top-level subtrees restricted to selected comments (deleted parents are kept as structure).
    units: list[tuple[str, list[str], list[str], int]] = []  # (key, comment_ids, context_ids, tokens)

    def subtree(root: str) -> list[str]:
        return [c.id for c in snapshot.walk([root]) if c.id in selected]

    def tokens_of(ids: list[str]) -> int:
        return sum(_comment_tokens(snapshot, snapshot.comments[i]) for i in ids)

    def split(root: str, context: list[str]) -> list[tuple[str, list[str], list[str], int]]:
        ids = subtree(root)
        if not ids:
            # The root itself may be noise (e.g. deleted) while replies are selected.
            out = []
            for child in snapshot.comments[root].children:
                out += split(child, context + [root])
            return out
        size = tokens_of(ids)
        if size <= max_tokens or not snapshot.comments[root].children:
            return [(root, ids, context, size)]
        head = [root] if root in selected else []
        out = [(root, head, context, tokens_of(head))] if head else []
        for child in snapshot.comments[root].children:
            out += split(child, context + [root])
        return out

    roots = sorted(snapshot.roots, key=lambda r: (snapshot.comments[r].created_utc or 0, r))
    for root in roots:
        units += split(root, [])

    chunks: list[Chunk] = []
    current: list[tuple[str, list[str], list[str], int]] = []
    size = 0

    def close() -> None:
        nonlocal current, size
        if not current:
            return
        comment_ids = [cid for _, ids, _, _ in current for cid in ids]
        context: list[str] = []
        for _, _, ctx, _ in current:
            for cid in ctx:
                if cid not in context and cid not in comment_ids:
                    context.append(cid)
        chunks.append(Chunk(id=f"k{len(chunks) + 1}", comment_ids=comment_ids, context_ids=context, tokens=size))
        current, size = [], 0

    for unit in units:
        if current and size + unit[3] > max_tokens:
            close()
        current.append(unit)
        size += unit[3]
        # Content-defined boundary: stable across refreshes for most units.
        if size >= min_tokens and b32(unit[0], 2)[0] in "ABCDEFGH":
            close()
    close()

    if len(chunks) <= 1:
        if chunks:
            chunks[0].includes_post = True
        else:
            chunks = [Chunk(id="k1", comment_ids=[], includes_post=True)]
    else:
        chunks.insert(0, Chunk(id="k0", comment_ids=[], includes_post=True))
    return chunks
