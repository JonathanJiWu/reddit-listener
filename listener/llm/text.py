"""Lightweight text utilities for the heuristic engine: sentences, keywords, TF-IDF similarity."""

from __future__ import annotations

import math
import re

import numpy as np

STOPWORDS = set("""
a about above after again against all also am an and any are aren't as at be because been before being below
between both but by can can't cannot could couldn't did didn't do does doesn't doing don't down during each few
for from further get got had hadn't has hasn't have haven't having he her here hers herself him himself his how
i i'd i'll i'm i've if in into is isn't it it's its itself just let's like me more most much my myself no nor not
now of off on once only or other ought our ours ourselves out over own really same she should shouldn't so some
such than that that's the their theirs them themselves then there there's these they they'd they'll they're
they've this those through to too under until up us very was wasn't way we we'd we'll we're we've were weren't
what what's when where which while who whom why will with won't would wouldn't yeah yes you you'd you'll you're
you've your yours yourself yourselves still even lot lots thing things think going go one ones also actually
pretty literally probably maybe something anything everything people person op post comment thread reddit
""".split())

_WORD_RE = re.compile(r"[a-z][a-z0-9'’-]+")
_ABBREVIATIONS = {"e.g", "i.e", "vs", "etc", "dr", "mr", "mrs", "ms", "st", "jr", "sr", "approx", "u.s", "u.k",
                  "fig", "inc", "ltd", "mt", "ft", "avg"}
_CLOSERS = "\"')]”’»"


def sentences(text: str) -> list[tuple[int, int]]:
    """Sentence spans (start, end) in `text`, trimmed of surrounding whitespace and list markers.

    A sentence ends at a newline, or at . ! ? followed by whitespace (so "example.com", "4.5"
    and "e.g. this" stay whole), never inside a "[link: …]" marker.
    """
    spans: list[tuple[int, int]] = []
    start, i, n, depth = 0, 0, len(text), 0

    def close(end: int) -> None:
        s, e = start, end
        while s < e and (text[s].isspace() or text[s] in "-*•>"):
            s += 1
        while e > s and text[e - 1].isspace():
            e -= 1
        if e - s >= 2:
            spans.append((s, e))

    while i < n:
        ch = text[i]
        if ch == "[":
            depth += 1
        elif ch == "]" and depth:
            depth -= 1
        if ch == "\n":
            close(i)
            start, depth = i + 1, 0
        elif ch in ".!?" and not depth:
            j = i
            while j + 1 < n and text[j + 1] in ".!?":
                j += 1
            while j + 1 < n and text[j + 1] in _CLOSERS:
                j += 1
            at_break = j + 1 >= n or text[j + 1].isspace()
            word = re.search(r"([A-Za-z.]+)$", text[start:i])
            abbreviation = ch == "." and word is not None and word.group(1).lower().rstrip(".") in _ABBREVIATIONS
            if at_break and not abbreviation:
                close(j + 1)
                start = j + 1
            i = j
        i += 1
    close(n)
    return spans


def stem(word: str) -> str:
    """A very small suffix stripper: 'splitting' and 'split', 'averaged' and 'average' match."""
    w = word[:-2] if word.endswith("'s") else word
    if w.endswith("ies") and len(w) > 4:
        w = w[:-3] + "y"
    elif w.endswith("sses"):
        w = w[:-2]
    elif w.endswith("s") and not w.endswith("ss") and len(w) > 3:
        w = w[:-1]
    for suffix, min_len in (("ing", 6), ("ed", 5)):
        if w.endswith(suffix) and len(w) >= min_len:
            w = w[:-len(suffix)]
            if len(w) > 2 and w[-1] == w[-2] and w[-1] not in "lsz":
                w = w[:-1]
            break
    if w.endswith("e") and len(w) > 4:
        w = w[:-1]
    return w


def tokens(text: str) -> list[str]:
    out = []
    for w in _WORD_RE.findall(text.lower().replace("’", "'")):
        if w in STOPWORDS or len(w) < 3 or "[link" in w:
            continue
        out.append(stem(w))
    return out


class TfIdf:
    def __init__(self, docs: list[str]):
        self.docs_tokens = [tokens(d) for d in docs]
        vocab: dict[str, int] = {}
        df: dict[str, int] = {}
        for toks in self.docs_tokens:
            for t in set(toks):
                df[t] = df.get(t, 0) + 1
                if t not in vocab:
                    vocab[t] = len(vocab)
        self.vocab = vocab
        n = max(1, len(docs))
        self.idf = np.zeros(len(vocab), dtype=np.float32)
        for t, i in vocab.items():
            self.idf[i] = math.log((n + 1) / (df[t] + 1)) + 1.0
        self.matrix = np.vstack([self.vector(toks) for toks in self.docs_tokens]) if docs else \
            np.zeros((0, len(vocab)), dtype=np.float32)

    def vector(self, toks: list[str]) -> np.ndarray:
        vec = np.zeros(len(self.vocab), dtype=np.float32)
        for t in toks:
            i = self.vocab.get(t)
            if i is not None:
                vec[i] += 1.0
        nz = vec > 0
        vec[nz] = (1.0 + np.log(vec[nz])) * self.idf[nz]
        norm = float(np.linalg.norm(vec))
        return vec / norm if norm else vec

    def top_terms(self, rows: list[int], k: int = 3) -> list[str]:
        if not rows or not len(self.vocab):
            return []
        centroid = self.matrix[rows].sum(axis=0)
        inv = {i: t for t, i in self.vocab.items()}
        order = np.argsort(-centroid)[:k]
        return [inv[int(i)] for i in order if centroid[int(i)] > 0]


def cosine(a: np.ndarray, b: np.ndarray) -> float:
    na, nb = float(np.linalg.norm(a)), float(np.linalg.norm(b))
    if not na or not nb:
        return 0.0
    return float(np.dot(a, b) / (na * nb))
