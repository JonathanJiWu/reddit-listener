"""Convert Reddit markdown into clean text with recorded spans.

The cleaned text is what prompts see and what quotes are verified against. It keeps lists
and quotes, turns links into ``[link: domain]``, marks spoilers, and replaces code blocks
and tables with short descriptions. Character spans of ``>`` quotes (usually the parent's
words), spoilers and ``EDIT:``/``UPDATE:`` sections are recorded so later stages never
attribute quoted text to the quoting author.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

_FENCE_RE = re.compile(r"^\s{0,3}(```|~~~)")
_QUOTE_RE = re.compile(r"^\s{0,3}>(?!!)\s?")
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s*")
_BULLET_RE = re.compile(r"^(\s*)([*+-]|\d{1,3}[.)])\s+")
_HR_RE = re.compile(r"^\s{0,3}([-*_])(\s*\1){2,}\s*$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$")
_LINK_RE = re.compile(r"(?<!!)\[([^\]\n]*)\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
_IMAGE_RE = re.compile(r"!\[([^\]\n]*)\]\(\s*([^)\s]+)\s*\)")
_BARE_URL_RE = re.compile(r"(?<![\w/(\[])(https?://[^\s<>()\[\]]+[^\s<>()\[\].,;:!?'\"])", re.I)
_SPOILER_RE = re.compile(r">!(.+?)!<", re.S)
_UPDATE_RE = re.compile(
    r"^\s*(?:\*\*|__)?\s*(?:edit|update|eta|edited to add|final update|mini update|small update)"
    r"(?:\s*(?:\d+|#\d+|again|[ivx]+))?(?:\s*\([^)\n]{0,40}\))?\s*(?:\*\*|__)?\s*[:\-–—]",
    re.I,
)
_ZERO_WIDTH = dict.fromkeys(map(ord, "​‌‍﻿"), None)


@dataclass
class LinkRef:
    url: str
    domain: str
    text: str | None = None


@dataclass
class CleanText:
    text: str
    quote_spans: list[tuple[int, int]] = field(default_factory=list)
    spoiler_spans: list[tuple[int, int]] = field(default_factory=list)
    update_spans: list[tuple[int, int]] = field(default_factory=list)
    links: list[LinkRef] = field(default_factory=list)
    has_code: bool = False
    has_table: bool = False


def domain_of(url: str) -> str:
    try:
        host = (urlsplit(url if "://" in url else "https://" + url).hostname or "").lower()
    except ValueError:
        return "link"
    return host[4:] if host.startswith("www.") else (host or "link")


class _Builder:
    def __init__(self) -> None:
        self.parts: list[str] = []
        self.length = 0
        self.spoilers: list[tuple[int, int]] = []

    def add(self, text: str) -> tuple[int, int]:
        start = self.length
        self.parts.append(text)
        self.length += len(text)
        return start, self.length

    def text(self) -> str:
        return "".join(self.parts)


def _inline(text: str, links: list[LinkRef], spoilers: list[tuple[int, int]], base: int) -> str:
    """Clean inline markdown. Spoiler spans are recorded relative to `base` (the output offset)."""
    text = text.replace("\\*", "\x01").replace("\\_", "\x02").replace("\\~", "\x03").replace("\\^", "\x04")
    text = text.replace("\\>", ">").replace("\\#", "#").replace("\\[", "[").replace("\\]", "]")

    def image(m: re.Match[str]) -> str:
        alt, target = m.group(1).strip(), m.group(2)
        if target.startswith("emote|"):
            return ""
        if target.startswith("giphy|") or alt.lower() == "gif":
            return "[gif]"
        return "[image]"

    text = _IMAGE_RE.sub(image, text)

    def link(m: re.Match[str]) -> str:
        label, url = m.group(1).strip(), m.group(2).strip()
        if url.startswith("/r/") or url.startswith("/u/"):
            return label or url.lstrip("/")
        domain = domain_of(url)
        links.append(LinkRef(url=url, domain=domain, text=label or None))
        if not label or label.rstrip("/") == url.rstrip("/") or label.startswith("http"):
            return f"[link: {domain}]"
        return f"{label} [link: {domain}]"

    text = _LINK_RE.sub(link, text)

    def bare(m: re.Match[str]) -> str:
        url = m.group(1)
        domain = domain_of(url)
        links.append(LinkRef(url=url, domain=domain))
        return f"[link: {domain}]"

    text = _BARE_URL_RE.sub(bare, text)
    text = re.sub(r"`([^`\n]+)`", r"\1", text)
    text = re.sub(r"(\*\*|__)(?=\S)(.+?)(?<=\S)\1", r"\2", text)
    text = re.sub(r"(?<![\w*])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![\w*])", r"\1", text)
    text = re.sub(r"(?<![\w_])_(?=\S)([^_\n]+?)(?<=\S)_(?![\w_])", r"\1", text)
    text = re.sub(r"~~(?=\S)(.+?)(?<=\S)~~", r"[struck out: \1]", text)
    text = re.sub(r"\^\(([^)]*)\)", r"\1", text)
    text = re.sub(r"\^(\S)", r"\1", text)
    text = text.replace("\x01", "*").replace("\x02", "_").replace("\x03", "~").replace("\x04", "^")

    # Spoilers last, so offsets are final.
    out: list[str] = []
    pos = 0
    length = 0
    for m in _SPOILER_RE.finditer(text):
        before = text[pos:m.start()]
        out.append(before)
        length += len(before)
        inner = m.group(1).strip()
        spoilers.append((base + length, base + length + len(inner)))
        out.append(inner)
        length += len(inner)
        pos = m.end()
    out.append(text[pos:])
    return "".join(out)


def clean_markdown(source: str | None) -> CleanText:
    if not source:
        return CleanText(text="")
    raw = html.unescape(source).translate(_ZERO_WIDTH).replace("\r\n", "\n").replace("\r", "\n")
    raw = raw.replace("&#x200B;", "").replace(" ", " ")
    lines = raw.split("\n")

    builder = _Builder()
    links: list[LinkRef] = []
    quotes: list[tuple[int, int]] = []
    updates: list[int] = []
    has_code = has_table = False

    def emit_block(block_lines: list[str], *, quote: bool) -> None:
        if builder.length:
            builder.add("\n\n")
        start = builder.length
        rendered: list[str] = []
        for ln in block_lines:
            bullet = _BULLET_RE.match(ln)
            if bullet and not _HR_RE.match(ln):
                marker = bullet.group(2)
                indent = "  " * min(len(bullet.group(1).replace("\t", "    ")) // 2, 3)
                prefix = f"{indent}- " if marker in "*+-" else f"{indent}{marker.rstrip(').')}. "
                ln = prefix + ln[bullet.end():]
            else:
                ln = _HEADING_RE.sub("", ln).strip()
            rendered.append(ln.rstrip())
        joined = _join_lines(rendered)
        cleaned = _inline(joined, links, builder.spoilers, start)
        builder.add(cleaned)
        if quote and cleaned.strip():
            quotes.append((start, builder.length))

    i = 0
    paragraph: list[str] = []

    def flush_paragraph() -> None:
        nonlocal paragraph
        if any(p.strip() for p in paragraph):
            for idx, ln in enumerate(paragraph):
                if _UPDATE_RE.match(ln):
                    # split so the update marker starts its own paragraph
                    if idx:
                        emit_block(paragraph[:idx], quote=False)
                    updates.append(builder.length + (2 if builder.length else 0))
                    emit_block(paragraph[idx:], quote=False)
                    break
            else:
                emit_block(paragraph, quote=False)
        paragraph = []

    while i < len(lines):
        line = lines[i]
        if _FENCE_RE.match(line):
            flush_paragraph()
            fence = _FENCE_RE.match(line).group(1)  # type: ignore[union-attr]
            body: list[str] = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith(fence):
                body.append(lines[i])
                i += 1
            i += 1
            has_code = True
            if builder.length:
                builder.add("\n\n")
            builder.add(_describe_code(body))
            continue
        if (line.startswith("    ") or line.startswith("\t")) and not paragraph and line.strip() \
                and not _BULLET_RE.match(line):
            body = []
            while i < len(lines) and (lines[i].startswith("    ") or lines[i].startswith("\t") or not lines[i].strip()):
                body.append(lines[i][4:] if lines[i].startswith("    ") else lines[i].lstrip("\t"))
                i += 1
            while body and not body[-1].strip():
                body.pop()
            has_code = True
            if builder.length:
                builder.add("\n\n")
            builder.add(_describe_code(body))
            continue
        if "|" in line and i + 1 < len(lines) and _TABLE_SEP_RE.match(lines[i + 1]):
            flush_paragraph()
            header = [c.strip() for c in line.strip().strip("|").split("|")]
            rows = 0
            i += 2
            while i < len(lines) and "|" in lines[i] and lines[i].strip():
                rows += 1
                i += 1
            has_table = True
            if builder.length:
                builder.add("\n\n")
            cols = ", ".join(_inline(h, links, [], 0) for h in header if h)
            builder.add(f"[table with {rows} rows; columns: {cols}]" if cols else f"[table with {rows} rows]")
            continue
        if _QUOTE_RE.match(line):
            flush_paragraph()
            block: list[str] = []
            while i < len(lines) and _QUOTE_RE.match(lines[i]):
                stripped = lines[i]
                while _QUOTE_RE.match(stripped):
                    stripped = _QUOTE_RE.sub("", stripped, count=1)
                block.append(stripped)
                i += 1
            # A quote split by "> " blank lines stays one quote.
            emit_block(block, quote=True)
            continue
        if _HR_RE.match(line):
            flush_paragraph()
            i += 1
            continue
        if not line.strip():
            flush_paragraph()
            i += 1
            continue
        paragraph.append(line)
        i += 1
    flush_paragraph()

    text = builder.text()
    # Strip trailing whitespace, keeping offsets valid (only trailing chars removed).
    trimmed = text.rstrip()
    limit = len(trimmed)
    clamp = lambda spans: [(s, min(e, limit)) for s, e in spans if s < limit]  # noqa: E731
    update_spans = []
    for n, start in enumerate(sorted(updates)):
        end = sorted(updates)[n + 1] if n + 1 < len(updates) else limit
        if start < limit:
            update_spans.append((start, end))
    return CleanText(
        text=trimmed,
        quote_spans=clamp(quotes),
        spoiler_spans=clamp(builder.spoilers),
        update_spans=_trim_spans(trimmed, update_spans),
        links=links,
        has_code=has_code,
        has_table=has_table,
    )


def _trim_spans(text: str, spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    out = []
    for s, e in spans:
        while s < e and text[s].isspace():
            s += 1
        while e > s and text[e - 1].isspace():
            e -= 1
        if e > s:
            out.append((s, e))
    return out


def _join_lines(lines: list[str]) -> str:
    out: list[str] = []
    for ln in lines:
        if not ln.strip():
            if out and out[-1] != "\n":
                out.append("\n")
            continue
        if not out or out[-1] == "\n":
            out.append(ln.strip() if not ln.startswith(" ") or not _BULLET_RE.match(ln.strip()) else ln)
        elif _BULLET_RE.match(ln.strip()) or ln.lstrip().startswith("- "):
            out.append("\n" + ln)
        else:
            out.append(" " + ln.strip())
    return "".join(out).strip()


def _describe_code(body: list[str]) -> str:
    nonblank = [ln for ln in body if ln.strip()]
    if not nonblank:
        return "[code block]"
    first = nonblank[0].strip()
    if len(first) > 80:
        first = first[:77] + "..."
    if len(nonblank) == 1:
        return f"[code: {first}]"
    return f"[code block, {len(nonblank)} lines, starting: {first}]"


def strip_spans(text: str, spans: list[tuple[int, int]]) -> str:
    """Return `text` with the given spans removed (used to get an author's own words)."""
    if not spans:
        return text
    out, pos = [], 0
    for s, e in sorted(spans):
        if s > pos:
            out.append(text[pos:s])
        pos = max(pos, e)
    out.append(text[pos:])
    return "".join(out)
