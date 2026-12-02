"""Render placeholders and generated text for reading, speech and Markdown.

The writer never names people or invents quantities. It writes `{{who:KEY}}`,
`{{support:P3}}`, `{{count:P3}}` and `{{tally}}`, and code renders them: as a linked
username in the reading view, and as a speakable reference in audio (PLAN §5).
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field

from listener.schemas import AuthorRef, DigestDoc, Sentence
from listener.util import human_int, short_date, spoken_date

PLACEHOLDER_RE = re.compile(r"\{\{\s*(who|support|count|tally)\s*(?::\s*([A-Za-z0-9_.\-]+))?\s*\}\}")
_VERDICT_WORDS = {"NTA": "not the A-hole", "YTA": "you're the A-hole", "ESH": "everyone sucks here",
                  "NAH": "no A-holes here", "INFO": "not enough info"}


def speakable(name: str) -> str | None:
    try:
        from listener.tts.speech import speakable_username
    except ImportError:  # pragma: no cover - fallback while the speech module is unavailable
        speakable_username = _fallback_speakable
    try:
        return speakable_username(name)
    except Exception:  # pragma: no cover - never let naming break rendering
        return _fallback_speakable(name)


def _fallback_speakable(name: str) -> str | None:
    base = re.sub(r"[_\-.]+", " ", name)
    base = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", base)
    base = re.sub(r"\d{3,}$", "", base).strip()
    words = [w for w in base.split() if re.search(r"[aeiouy]", w.lower())]
    if not words or len(words) > 4:
        return None
    return " ".join(w.capitalize() if w.islower() else w for w in words)


def descriptor_for(expertise: str | None) -> str | None:
    if not expertise:
        return None
    text = " ".join(expertise.strip().rstrip(".").split())
    low = text.lower()
    if low.startswith("says "):
        return f"a commenter who {text[0].lower() + text[1:]}"
    if low.startswith(("claims ", "describes ")):
        return f"a commenter who {text[0].lower() + text[1:]}"
    if low.startswith(("a ", "an ")):
        return f"a commenter who says they're {text}"
    return f"a commenter who says they're {text}" if len(text.split()) <= 6 else None


def role_noun(descriptor: str | None) -> str | None:
    if not descriptor:
        return None
    # Only the person's own credential ("says they're a nurse"), never a relative's ("their cousin is a dentist").
    m = re.search(r"(?:they're|they are) (?:an? |the )?([a-z][a-z \-]{2,30})$", descriptor, re.I)
    if not m:
        return None
    noun = m.group(1).strip()
    return noun if len(noun.split()) <= 3 else None


@dataclass
class SpeechState:
    """Tracks who has been mentioned so references stay consistent within one script."""
    mentioned: set[str] = field(default_factory=set)
    last: str | None = None


def _render_who(key: str, doc: DigestDoc, mode: str, state: SpeechState | None, cites: list[str]) -> str:
    author = doc.authors.get(key)
    if author is None:
        return "a commenter"
    if mode in ("html", "markdown", "plain"):
        if key == "OP":
            label = "OP"
        elif author.username in ("[deleted]", ""):
            label = "a deleted account"
        else:
            label = f"u/{author.username}"
        if mode == "plain":
            return label
        url = None
        for cid in cites:
            src = doc.sources.get(cid)
            if src and src.author_key == key:
                url = src.url
                break
        url = url or author.url
        if mode == "markdown":
            return f"[{label}]({url})" if url else label
        title = f"u/{author.username}" if key == "OP" else ""
        attrs = f' title="{html.escape(title)}"' if title else ""
        return (f'<a class="who" href="{html.escape(url)}"{attrs} rel="noreferrer" target="_blank">'
                f"{html.escape(label)}</a>") if url else f'<span class="who">{html.escape(label)}</span>'
    # speech
    state = state or SpeechState()
    names = doc.options.get("names", "main")
    first = key not in state.mentioned
    previous_last = state.last
    state.mentioned.add(key)
    state.last = key
    if key == "OP":
        return "the original poster"
    if author.username in ("[deleted]", ""):
        return "a commenter whose account has since been deleted" if first else "that commenter"
    use_name = author.speakable and (names == "always" or (names == "main" and author.main))
    if use_name:
        return f"a commenter called {author.speakable}" if first else author.speakable
    if not first:
        if previous_last == key:
            return "the same commenter"
        noun = role_noun(author.descriptor)
        return f"the {noun} from earlier" if noun else "a commenter mentioned earlier"
    return author.descriptor or "one commenter"


def render_text(sentence: Sentence | str, doc: DigestDoc, mode: str = "plain",
                state: SpeechState | None = None) -> str:
    """mode: "html" (escaped, with links), "markdown", "plain" (u/name), or "speech"."""
    if isinstance(sentence, Sentence):
        text, cites = sentence.text, sentence.cites
    else:
        text, cites = sentence, []
    out: list[str] = []
    pos = 0
    for m in PLACEHOLDER_RE.finditer(text):
        before = text[pos:m.start()]
        out.append(html.escape(before) if mode == "html" else before)
        kind, arg = m.group(1), m.group(2)
        if kind == "who":
            rendered = _render_who(arg or "", doc, mode, state, cites)
            raw = rendered
        elif kind in ("support", "count"):
            ref = doc.positions.get(arg or "")
            raw = (ref.phrase if kind == "support" else ref.count_phrase) if ref else "some commenters"
            rendered = html.escape(raw) if mode == "html" else raw
        else:  # tally
            raw = render_tally(doc.verdict_tally, speech=(mode == "speech"))
            rendered = html.escape(raw) if mode == "html" else raw
        prefix = "".join(out).rstrip()
        at_start = not prefix or prefix.endswith((".", "!", "?", ":", "\n", ">"))
        if at_start and (kind != "who" or mode == "speech"):
            rendered = _capitalize(rendered)
        out.append(rendered)
        pos = m.end()
    tail = text[pos:]
    out.append(html.escape(tail) if mode == "html" else tail)
    result = "".join(out)
    return re.sub(r"[ \t]{2,}", " ", result).strip()


def _capitalize(text: str) -> str:
    if text.startswith("<"):
        return re.sub(r">([a-z])", lambda m: ">" + m.group(1).upper(), text, count=1)
    return text[:1].upper() + text[1:] if text else text


def render_tally(tally: dict[str, int] | None, *, speech: bool = False) -> str:
    if not tally:
        return "no clear verdicts"
    items = [(k, v) for k, v in sorted(tally.items(), key=lambda kv: -kv[1]) if v]
    if not speech:
        return ", ".join(f"{k} {v}" for k, v in items)
    parts = [f"{v} said {_VERDICT_WORDS.get(k, k)}" for k, v in items]
    if len(parts) == 1:
        return parts[0]
    return ", ".join(parts[:-1]) + ", and " + parts[-1]


# ---------------------------------------------------------------- generated text
def coverage_numbers(doc: DigestDoc) -> dict:
    cov = doc.coverage or {}
    return {
        "captured": cov.get("captured", 0),
        "reported": cov.get("reported"),
        "analyzed": cov.get("analyzed", cov.get("captured", 0)),
        "deleted": cov.get("deleted", 0) + cov.get("removed", 0),
        "unexpanded": cov.get("unexpanded_comments", 0),
        "skipped": cov.get("skipped_budget", 0),
        "partial": cov.get("partial", False),
        "mode": cov.get("mode", "full"),
        "injections": cov.get("injections", 0),
    }


def coverage_note(doc: DigestDoc) -> str:
    n = coverage_numbers(doc)
    parts = [f"Covers {human_int(n['captured'])} comments"]
    if n["reported"] and n["reported"] > n["captured"]:
        parts[0] += f" of about {human_int(n['reported'])} that Reddit reports"
    parts[0] += f", captured {short_date(doc.thread.captured_at)}."
    if n["skipped"]:
        parts.append(f"{human_int(n['skipped'])} lower-scored comments were left out by the comment budget.")
    if n["unexpanded"]:
        parts.append(f"About {human_int(n['unexpanded'])} replies were not loaded.")
    if n["deleted"]:
        parts.append(f"{human_int(n['deleted'])} {'was' if n['deleted'] == 1 else 'were'} deleted or removed.")
    if n["mode"] == "visible":
        parts.append("Captured from the visible page only.")
    if n["injections"]:
        one = n["injections"] == 1
        parts.append(f"{human_int(n['injections'])} {'comment' if one else 'comments'} that tried to give "
                     f"instructions to AI summaries {'was' if one else 'were'} ignored.")
    return " ".join(parts)


def intro_sentences(doc: DigestDoc) -> list[str]:
    t = doc.thread
    n = coverage_numbers(doc)
    kind = "an automatically generated" if doc.engine == "heuristic" else "an AI-generated"
    lines = [
        f"This is {kind} digest of a Reddit discussion on r/{t.subreddit}, captured on "
        f"{spoken_date(t.captured_at)}.",
    ]
    if t.created_utc:
        lines.append(f"The post, titled “{t.title.rstrip('.?! ')},” went up on {spoken_date(t.created_utc)}.")
    else:
        lines.append(f"The post is titled “{t.title.rstrip('.?! ')}.”")
    covered = f"It covers {n['captured']} comments"
    if n["reported"] and n["reported"] > n["captured"] * 1.1:
        covered += f" out of about {n['reported']}"
    covered += "."
    lines.append(covered)
    if n["partial"] or n["skipped"]:
        lines.append("Not every reply was included, so some parts of the discussion may be missing.")
    if doc.content_notes:
        notes = ", ".join(doc.content_notes[:3])
        lines.append(f"A content note: this discussion involves {notes}.")
    if t.locked:
        lines.append("The thread has been locked by its moderators.")
    return lines


def outro_sentences(doc: DigestDoc) -> list[str]:
    how = "put together automatically" if doc.engine == "heuristic" else "generated by AI"
    return [
        "That's the digest.",
        f"Remember that it was {how} from a snapshot taken on {spoken_date(doc.thread.captured_at)}, "
        "and that the most upvoted views are not necessarily correct.",
        "The full discussion, with every comment in context, is on Reddit.",
    ]


# --------------------------------------------------------------------- authors
def build_author_refs(doc: DigestDoc, snapshot, analysis, *, main_limit: int = 5) -> dict[str, AuthorRef]:
    refs: dict[str, AuthorRef] = {}
    expertise: dict[str, str] = {}
    for c in analysis.contributions.values():
        if c.expertise and c.author_key not in expertise:
            expertise[c.author_key] = c.expertise
    for key, info in snapshot.authors.items():
        refs[key] = AuthorRef(
            key=key, username=info.username, is_op=info.is_op,
            speakable=None if info.deleted else speakable(info.username),
            descriptor=descriptor_for(expertise.get(key)),
            url=f"https://www.reddit.com/user/{info.username}/" if not info.deleted else None,
        )
    ranked: list[str] = []
    for p in analysis.participants:
        if p.author_key != "OP" and ("most_active" in p.roles or "most_upvoted" in p.roles):
            ranked.append(p.author_key)
    for pos in sorted(analysis.positions.values(), key=lambda p: p.rank):
        if not pos.selected:
            continue
        best = max((analysis.contributions[c] for c in pos.contribution_ids if c in analysis.contributions),
                   key=lambda c: c.score or 0, default=None)
        if best is not None and best.author_key != "OP":
            ranked.append(best.author_key)
    count = 0
    for key in dict.fromkeys(ranked):
        if key in refs and refs[key].speakable and count < main_limit:
            refs[key].main = True
            count += 1
    return refs


# -------------------------------------------------------------------- markdown
def to_markdown(doc: DigestDoc) -> str:
    kind = "automatic digest (offline mode)" if doc.engine == "heuristic" else "AI-generated digest"
    lines = [f"# {doc.thread.title}", "",
             f"*r/{doc.thread.subreddit} · {doc.thread.url} · {kind} · {doc.coverage_note}*", ""]
    if doc.tldr:
        lines += ["## TL;DR", "", " ".join(render_text(s, doc, "markdown") for s in doc.tldr), ""]
    for section in doc.sections:
        if section.hidden:
            continue
        header = f"## {section.title}"
        if section.stats_line:
            header += f"  ·  {section.stats_line}"
        lines += [header, ""]
        if section.intro:
            lines += [" ".join(render_text(s, doc, "markdown") for s in section.intro), ""]
        for point in section.points:
            lines.append(f"- **[{point.kind.replace('_', ' ')}]** "
                         + " ".join(render_text(s, doc, "markdown") for s in point.sentences))
            if point.quote_from and point.quote_from in doc.sources and doc.sources[point.quote_from].quote:
                src = doc.sources[point.quote_from]
                lines.append(f"  > “{src.quote}” — u/{doc.authors[src.author_key].username if src.author_key in doc.authors else '?'}")
            for sub in point.sub_points:
                lines.append(f"  - ↳ *{sub.relation}* "
                             + " ".join(render_text(s, doc, "markdown") for s in sub.sentences))
        lines.append("")
    if doc.verification:
        lines += ["---", f"*Verification: {doc.verification.summary}*", ""]
    return "\n".join(lines).rstrip() + "\n"


def script_to_text(doc: DigestDoc) -> str:
    if not doc.script:
        return ""
    state = SpeechState()
    lines = []
    for chapter in doc.script.chapters:
        lines += [f"## {chapter.title}", ""]
        for segment in chapter.segments:
            speaker = "" if segment.speaker == "narrator" else f"[{segment.speaker}] "
            lines.append(speaker + " ".join(render_text(s, doc, "speech", state) for s in segment.sentences))
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"
