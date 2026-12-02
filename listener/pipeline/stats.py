"""Support statistics and quantifier phrases, computed by code (never estimated by the model)."""

from __future__ import annotations

import math
import re

from listener.schemas import Analysis, Position
from listener.snapshot import ThreadSnapshot

_SMALL = ["no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"]
VERDICTS = ("NTA", "YTA", "ESH", "NAH", "INFO")
_VERDICT_RE = re.compile(r"\b(NTA|YTA|ESH|NAH|INFO|YWBTA|YWNBTA)\b")
_VERDICT_MAP = {"YWBTA": "YTA", "YWNBTA": "NTA"}
# A verdict at the very start may be lowercase ("nta, my brother..."); elsewhere only capitals count,
# since "info" and "nah" are ordinary words.
_LEADING_VERDICT_RE = re.compile(r"^\W{0,3}(NTA|YTA|ESH|NAH|INFO|YWBTA|YWNBTA)\b", re.I)


def find_verdict(text: str, *, window: int = 160) -> str | None:
    """The verdict a comment opens with ("NTA", "YTA", ...), mapped to the five standard ones."""
    m = _LEADING_VERDICT_RE.match(text or "") or _VERDICT_RE.search((text or "")[:window])
    if not m:
        return None
    verdict = m.group(1).upper()
    return _VERDICT_MAP.get(verdict, verdict)


def count_words(n: int) -> str:
    """Approximate, speakable counts: 'seven', 'about a dozen', 'about 40', 'about 1,200'."""
    if n < 10:
        return _SMALL[n]
    if n < 15:
        return "about a dozen"
    if n < 25:
        return "about 20"
    if n < 100:
        return f"about {int(round(n / 5.0) * 5)}"
    if n < 1000:
        return f"about {int(round(n / 10.0) * 10)}"
    return f"about {int(round(n / 100.0) * 100):,}"


def count_phrase(n: int, noun: str = "commenter") -> str:
    if n == 1:
        return f"one {noun}"
    return f"{count_words(n)} {noun}s"


def support_phrase(authors: int, share: float, pool: int) -> str:
    """A quantifier phrase for a position, from its distinct authors and share of the theme."""
    if pool >= 8 and authors >= 3:
        if share >= 0.85:
            return "nearly everyone who weighed in"
        if share >= 0.65:
            return "most of the commenters who weighed in"
        if share >= 0.5:
            return "about half of the commenters who weighed in"
        if share >= 0.35:
            return "a sizable minority"
    if authors == 1:
        return "one commenter"
    if authors == 2:
        return "two commenters"
    if authors <= 4:
        return "a few commenters"
    if authors <= 7:
        return "a handful of commenters"
    if pool >= 8 and share < 0.2:
        return f"a smaller group of {count_words(authors)} commenters"
    return count_phrase(authors)


def compute_stats(analysis: Analysis, snapshot: ThreadSnapshot) -> None:
    """Fill in stats, minority flags, theme shapes and weights for every position."""
    contributions = analysis.contributions
    all_authors: set[str] = set()
    members_by_position: dict[str, list[str]] = {}
    for pid, pos in analysis.positions.items():
        members = list(dict.fromkeys(pos.contribution_ids + [c for v in pos.variants for c in v.contribution_ids]))
        members = [m for m in members if m in contributions]
        members_by_position[pid] = members
        all_authors |= {contributions[m].author_key for m in members}
    thread_pool = len(all_authors)

    top_level = sorted((c for c in snapshot.comments.values() if c.depth == 0 and c.has_content and not c.is_bot),
                       key=lambda c: -(c.score or 0))[:10]
    top_ids = {c.id for c in top_level}

    # OP's replies, to detect agreement or push-back on a position's comments.
    op_replies = [c for c in contributions.values() if c.is_op and c.comment_id != "post"]

    for theme in analysis.themes:
        theme_authors: set[str] = set()
        for pid in theme.position_ids:
            theme_authors |= {contributions[m].author_key for m in members_by_position.get(pid, [])}
        pool = len(theme_authors)
        theme.authors = pool
        shares = []
        for pid in theme.position_ids:
            pos = analysis.positions[pid]
            members = members_by_position.get(pid, [])
            authors = {contributions[m].author_key for m in members}
            comment_ids = {contributions[m].comment_id for m in members}
            scores = [max(0, snapshot.comments[c].score or 0) for c in comment_ids if c in snapshot.comments]
            st = pos.stats
            st.authors = len(authors)
            st.comments = len(comment_ids)
            st.contributions = len(members)
            st.total_score = sum(scores)
            st.max_score = max(scores, default=0)
            st.top_level_authors = len({contributions[m].author_key for m in members
                                        if contributions[m].depth == 0 and contributions[m].comment_id != "post"})
            st.theme_share = round(len(authors) / pool, 3) if pool else 0.0
            st.thread_share = round(len(authors) / thread_pool, 3) if thread_pool else 0.0
            if "OP" in authors:
                st.op_engagement = "op_position"
            else:
                relations = [r.relation for r in op_replies if r.target in comment_ids]
                if any(r in ("supports", "answers") for r in relations):
                    st.op_engagement = "agreed"
                elif any(r in ("opposes", "corrects", "qualifies") for r in relations):
                    st.op_engagement = "pushed_back"
                elif "asks" in relations:
                    st.op_engagement = "asked"
                else:
                    st.op_engagement = "none"
            times = [contributions[m].created_utc for m in members if contributions[m].created_utc]
            st.earliest_utc = min(times) if times else None
            top_share = len(comment_ids & top_ids) / max(1, len(top_ids))
            st.phrase = support_phrase(st.authors, st.theme_share, pool)
            if top_share >= 0.5 and st.authors >= 3:
                st.phrase = "most of the top-voted replies" if st.theme_share >= 0.5 else st.phrase
            st.count_phrase = count_phrase(st.authors)
            st.weight = round(
                2.0 * math.log1p(st.authors) + 0.5 * math.log1p(st.total_score) + 0.3 * st.top_level_authors
                + (0.5 if st.op_engagement in ("agreed", "op_position") else 0.0) + (1.0 if pos.novel else 0.0)
                + 1.5 * top_share,
                3,
            )
            shares.append(st.theme_share)
        if len(theme.position_ids) <= 1:
            theme.shape = "single"
        else:
            top = max(shares, default=0)
            theme.shape = "consensus" if top >= 0.85 else "lopsided" if top >= 0.65 else "split"
        top_share = max(shares, default=0)
        for pid in theme.position_ids:
            pos = analysis.positions[pid]
            # Minority is relative: a small share next to a clearly bigger position in the same theme.
            small = pos.stats.theme_share < 0.25 and top_share >= 2 * pos.stats.theme_share
            pos.minority = len(theme.position_ids) > 1 and pool >= 4 and (
                small or (pos.novel and pos.stats.authors <= 2 and top_share > pos.stats.theme_share))
    analysis.distinct_authors = thread_pool


def rank_and_select(analysis: Analysis, *, budget: int, minority_quota: int, focus: str | None = None) -> None:
    focus_words = set(re.findall(r"[a-z]{4,}", (focus or "").lower()))
    positions = list(analysis.positions.values())

    def score(p: Position) -> float:
        boost = 0.0
        if focus_words:
            words = set(re.findall(r"[a-z]{4,}", (p.statement + " " + p.label).lower()))
            boost = 1.5 * len(words & focus_words)
        return p.stats.weight + boost

    ranked = sorted(positions, key=lambda p: (-score(p), p.id))
    for n, pos in enumerate(ranked, 1):
        pos.rank = n
        pos.selected = n <= budget
    extras = [p for p in ranked if not p.selected and (p.minority or p.novel)]
    extras.sort(key=lambda p: (not p.novel, -score(p)))
    for pos in extras[:minority_quota]:
        pos.selected = True
    # Keep every position that is a counter to a selected top-3 position, so disagreement survives.
    top3 = [p for p in ranked[:3]]
    for pos in top3:
        for counter in pos.counters:
            if counter in analysis.positions:
                analysis.positions[counter].selected = True
    # Order themes by their best selected position.
    def theme_key(theme) -> tuple:
        ranks = [analysis.positions[p].rank for p in theme.position_ids if analysis.positions[p].selected]
        return (min(ranks) if ranks else 10_000, theme.id)

    analysis.themes.sort(key=theme_key)
    for theme in analysis.themes:
        theme.position_ids.sort(key=lambda p: analysis.positions[p].rank)


def edited_verdict(comment) -> str | None:
    """A verdict the author gave in a later EDIT or UPDATE ("Changing to NAH"); it replaces the first one."""
    found = None
    for start, end in comment.update_spans:
        for m in _VERDICT_RE.finditer(comment.text[start:end]):
            found = m.group(1)
    return _VERDICT_MAP.get(found, found) if found else None


def verdict_tally(analysis: Analysis, snapshot: ThreadSnapshot) -> dict[str, int] | None:
    """Count top-level judgments ("NTA", "YTA", ...), one per distinct author."""
    counted: dict[str, str] = {}
    by_comment: dict[str, list] = {}
    for c in analysis.contributions.values():
        by_comment.setdefault(c.comment_id, []).append(c)
    for comment in sorted((c for c in snapshot.comments.values() if c.depth == 0 and c.has_content),
                          key=lambda c: c.order):
        if comment.author_key in counted or comment.is_op or comment.is_bot:
            continue
        verdict = edited_verdict(comment)
        for contrib in ([] if verdict else by_comment.get(comment.id, [])):
            tag = (contrib.stance or "").upper().strip()
            tag = _VERDICT_MAP.get(tag, tag)
            if tag in VERDICTS:
                verdict = tag
                break
        if verdict is None:
            verdict = find_verdict(comment.text)
        if verdict:
            counted[comment.author_key] = verdict
    if not counted:
        return None
    tally = {v: 0 for v in VERDICTS}
    for verdict in counted.values():
        tally[verdict] += 1
    return tally
