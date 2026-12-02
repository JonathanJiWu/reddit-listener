"""Verbatim-quote verification shared by extraction and verification."""

from __future__ import annotations

import difflib
import re

from listener.pipeline.encode import UNBRACKET

_FOLD = str.maketrans({
    "‘": "'", "’": "'", "‚": "'", "‛": "'", "′": "'", "`": "'",
    "“": '"', "”": '"', "„": '"', "″": '"',
    "–": "-", "—": "-", "−": "-", " ": " ",
})
_ELLIPSIS_RE = re.compile(r"\s*(?:\.\.\.|…)\s*")
_SENTENCE_RE = re.compile(r"[^.!?\n]+[.!?]*")
MAX_QUOTE_WORDS = 25
BLOCK = "\x00"


def _fold_with_map(text: str) -> tuple[str, list[int]]:
    out: list[str] = []
    index: list[int] = []
    prev_space = True
    for i, ch in enumerate(text):
        ch = ch.translate(_FOLD)
        if ch.isspace():
            if prev_space:
                continue
            out.append(" ")
            index.append(i)
            prev_space = True
            continue
        out.append(ch.lower())
        index.append(i)
        prev_space = False
    while out and out[-1] == " ":
        out.pop()
        index.pop()
    return "".join(out), index


def own_words(text: str, exclude: list[tuple[int, int]]) -> str:
    """The text with excluded spans (quotes of others) blocked out, same length as the input."""
    if not exclude:
        return text
    chars = list(text)
    for s, e in exclude:
        for i in range(max(0, s), min(len(chars), e)):
            chars[i] = BLOCK
    return "".join(chars)


def find_quote(quote: str | None, text: str, exclude: list[tuple[int, int]] | None = None,
               *, fuzzy: bool = True) -> str | None:
    """Return the exact substring of `text` (outside `exclude`) that matches `quote`, or None.

    Matching ignores case, whitespace and quote/dash styles. With `fuzzy`, a near-identical
    sentence (≥ 92% similar) is accepted and the original wording returned instead.
    """
    if not quote or not text:
        return None
    quote = quote.translate(UNBRACKET).strip().strip('"“”').strip()
    if not quote:
        return None
    parts = [p for p in _ELLIPSIS_RE.split(quote) if p.strip()]
    if len(parts) > 1:
        quote = max(parts, key=len)
        if len(quote.split()) < 5:
            return None
    elif parts:
        quote = parts[0]  # a leading or trailing ellipsis only marks a truncated quote
    haystack = own_words(text, exclude or [])
    folded, index = _fold_with_map(haystack)
    needle, _ = _fold_with_map(quote)
    if not needle:
        return None
    pos = folded.find(needle)
    if pos >= 0:
        start = index[pos]
        end = index[pos + len(needle) - 1] + 1
        found = text[start:end]
        return None if BLOCK in haystack[start:end] else _limit_words(found)
    if not fuzzy:
        return None
    best, best_ratio = None, 0.0
    for m in _SENTENCE_RE.finditer(haystack):
        candidate = m.group(0).strip()
        if not candidate or BLOCK in candidate:
            continue
        folded_candidate, _ = _fold_with_map(candidate)
        ratio = difflib.SequenceMatcher(None, needle, folded_candidate).ratio()
        if ratio > best_ratio:
            best, best_ratio = candidate, ratio
    if best is not None and best_ratio >= 0.92:
        return _limit_words(best)
    return None


def _limit_words(text: str) -> str:
    words = text.split()
    if len(words) <= MAX_QUOTE_WORDS:
        return text.strip()
    # Keep a verbatim prefix of at most MAX_QUOTE_WORDS words.
    count, cut = 0, len(text)
    for m in re.finditer(r"\S+", text):
        count += 1
        if count == MAX_QUOTE_WORDS:
            cut = m.end()
            break
    return text[:cut].rstrip(",;:—- ")


def quote_in_text(quote: str, text: str, exclude: list[tuple[int, int]] | None = None) -> bool:
    return find_quote(quote, text, exclude, fuzzy=False) is not None
