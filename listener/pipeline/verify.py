"""Verification (PLAN §4.7): deterministic checks, an independent judge, one revise round."""

from __future__ import annotations

import re
from dataclasses import dataclass

from listener.pipeline.quotes import find_quote
from listener.pipeline.render import PLACEHOLDER_RE, SpeechState, render_text
from listener.pipeline.write import has_raw_username, script_word_count
from listener.schemas import Analysis, DigestDoc, Flag, Sentence, Verification
from listener.snapshot import ThreadSnapshot
from listener.util import iso

_VAGUE_RE = re.compile(
    r"\b(most(?! of all)|many|majority|everyone|everybody|nobody|no one|consensus|overwhelming(?:ly)?|"
    r"unanimous(?:ly)?|almost all|nearly all|vast majority|widely|lots of people|plenty of|the thread agreed)\b",
    re.I,
)
_NUMBER_RE = re.compile(r"(?<![\w.$£€])[$£€]?(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)(?:\s?(?:%|percent|k\b))?")
_APPROX_RE = re.compile(r"\b(about|around|roughly|nearly|almost|over|more than|less than|under|approximately|some)\s*$",
                        re.I)
_QUOTED_RE = re.compile(r"[“\"]([^”\"]+)[”\"]")
_INJECTION_RE = re.compile(r"ignore (?:all |any )?(?:previous|prior|above) instructions|system prompt|as an ai "
                           r"(?:language )?model", re.I)
_SPLIT_WORDS_RE = re.compile(r"\b(evenly split|split down the middle|divided|torn|no clear consensus)\b", re.I)
_CONSENSUS_WORDS_RE = re.compile(r"\b(consensus|everyone agreed|nearly everyone|overwhelming(?:ly)?|unanimous)\b",
                                 re.I)
JUDGE_SEVERITY = {"supported": None, "partially_supported": "warning", "overstated": "warning",
                  "lost_hedge": "warning", "unsupported": "error", "misattributed": "error",
                  "stance_error": "error"}
FIXABLE = {"no_citation", "quote_mismatch", "name_mismatch", "raw_name", "bad_placeholder", "unsupported",
           "misattributed", "stance_error", "overstated", "lost_hedge", "partially_supported", "quantifier"}


@dataclass
class SourceText:
    texts: list[tuple[str, list[tuple[int, int]]]]
    authors: set[str]


def source_text(cites: list[str], analysis: Analysis, snapshot: ThreadSnapshot) -> SourceText:
    texts, authors = [], set()
    for cid in cites:
        c = analysis.contributions.get(cid)
        if c is None:
            continue
        authors.add(c.author_key)
        if c.comment_id == "post":
            post = snapshot.post
            texts.append(("\n".join([post.title, post.text, post.link_summary or ""]), []))
        elif c.comment_id in snapshot.comments:
            comment = snapshot.comments[c.comment_id]
            texts.append((comment.text, comment.quote_spans))
        texts.append((c.summary, []))
    return SourceText(texts=texts, authors=authors)


def _numbers(text: str) -> list[tuple[float, bool]]:
    out = []
    for m in _NUMBER_RE.finditer(text):
        raw = m.group(1).replace(",", "")
        try:
            value = float(raw)
        except ValueError:
            continue
        if "k" in m.group(0).lower() and not m.group(0).lower().endswith("%"):
            value *= 1000
        approx = bool(_APPROX_RE.search(text[:m.start()]))
        out.append((value, approx))
    return out


def check_sentence(sentence: Sentence, doc: DigestDoc, analysis: Analysis, snapshot: ThreadSnapshot) -> list[Flag]:
    """Deterministic checks for one sentence. Returns flags (replacing earlier `check` flags)."""
    if sentence.generated:
        return []
    flags: list[Flag] = []
    text = sentence.text
    stripped = PLACEHOLDER_RE.sub(" ", text)
    known = [c for c in sentence.cites if c in analysis.contributions]
    if len(known) != len(sentence.cites):
        flags.append(Flag(code="bad_citation", severity="error", message="Cites a source that doesn't exist."))
    if not known and not sentence.signpost:
        flags.append(Flag(code="no_citation", severity="error", message="Makes a claim but cites no source."))
    if has_raw_username(text):
        flags.append(Flag(code="raw_name", severity="error",
                          message="Names a user directly instead of using an attribution placeholder."))
    if _INJECTION_RE.search(stripped):
        flags.append(Flag(code="injection", severity="error",
                          message="Contains instruction-like text that may come from a prompt injection."))
    src = source_text(known, analysis, snapshot)
    has_support_placeholder = False
    for m in PLACEHOLDER_RE.finditer(text):
        kind, arg = m.group(1), m.group(2)
        if kind == "who":
            if arg not in doc.authors:
                flags.append(Flag(code="bad_placeholder", severity="error", message=f"Unknown person {arg!r}."))
            elif known and arg not in src.authors:
                flags.append(Flag(code="name_mismatch", severity="error",
                                  message="Attributes the point to someone who isn't among the cited authors."))
        elif kind in ("support", "count"):
            has_support_placeholder = True
            if arg not in analysis.positions:
                flags.append(Flag(code="bad_placeholder", severity="error", message=f"Unknown position {arg!r}."))
        elif kind == "tally" and not doc.verdict_tally:
            flags.append(Flag(code="bad_placeholder", severity="warning", message="No verdict tally to show."))
    for m in _QUOTED_RE.finditer(stripped):
        quoted = m.group(1).strip()
        if len(quoted.split()) < 3:
            continue  # scare quotes or single terms
        if not any(find_quote(quoted, t, spans, fuzzy=False) for t, spans in src.texts[::2] or src.texts):
            flags.append(Flag(code="quote_mismatch", severity="error",
                              message="Quoted words don't appear verbatim in the cited comments."))
            break
    # Quoted words are checked verbatim above; numbers and quantifiers only matter in our own words.
    unquoted = _QUOTED_RE.sub(" ", stripped)
    source_numbers = [n for t, _ in src.texts for n, _ in _numbers(t)]
    for value, approx in _numbers(unquoted):
        if value in source_numbers:
            continue
        if approx and any(abs(value - s) <= 0.15 * max(abs(s), 1) for s in source_numbers):
            continue
        if value < 10 and float(value).is_integer() and not sentence.cites:
            continue
        flags.append(Flag(code="number_not_in_source", severity="warning",
                          message=f"The number {value:g} doesn't appear in the cited sources."))
        break
    if _VAGUE_RE.search(unquoted) and not has_support_placeholder and not sentence.signpost:
        flags.append(Flag(code="quantifier", severity="warning",
                          message="Uses a vague quantifier; support levels should come from the statistics."))
    return flags


def run_checks(doc: DigestDoc, analysis: Analysis, snapshot: ThreadSnapshot) -> None:
    for _, sentence in doc.all_sentences():
        others = [f for f in sentence.flags if f.source != "check"]
        sentence.flags = others + check_sentence(sentence, doc, analysis, snapshot)


def whole_digest_checks(doc: DigestDoc, analysis: Analysis) -> list[Flag]:
    flags: list[Flag] = []
    cited = {c for _, s in doc.all_sentences(include_script=False) for c in s.cites}
    script_cited = {c for _, s in doc.all_sentences() for c in s.cites}
    ranked = sorted((p for p in analysis.positions.values() if p.selected), key=lambda p: p.rank)
    for pos in ranked[:3]:
        members = set(pos.contribution_ids) | {c for v in pos.variants for c in v.contribution_ids}
        if not members & cited:
            flags.append(Flag(code="coverage", severity="warning",
                              message=f"Top position “{pos.label}” isn't represented in the digest."))
        elif doc.script and not members & script_cited:
            flags.append(Flag(code="coverage", severity="warning",
                              message=f"Top position “{pos.label}” isn't mentioned in the audio script."))
    minority = [p for p in ranked if p.minority]
    if minority and not any((set(p.contribution_ids) & cited) for p in minority):
        flags.append(Flag(code="minority", severity="warning",
                          message="Selected minority perspectives don't appear in the digest."))
    for theme in analysis.themes:
        texts = []
        for section in doc.sections:
            if set(section.position_ids) & set(theme.position_ids):
                texts += [s.text for s in section.intro]
                texts += [s.text for p in section.points for s in p.sentences]
        joined = " ".join(texts)
        if theme.shape in ("lopsided", "consensus") and _SPLIT_WORDS_RE.search(joined):
            flags.append(Flag(code="balance", severity="warning",
                              message=f"“{theme.title}” is lopsided but the text describes it as split."))
        if theme.shape == "split" and _CONSENSUS_WORDS_RE.search(PLACEHOLDER_RE.sub("", joined)):
            flags.append(Flag(code="balance", severity="warning",
                              message=f"“{theme.title}” is split but the text describes a consensus."))
    if doc.script:
        words = script_word_count(doc)
        target = doc.script.target_words or 1
        doc.script.word_count = words
        ratio = words / target
        if ratio < 0.6 or ratio > 1.4:
            flags.append(Flag(code="length", severity="warning",
                              message=f"The script is {words} words; the target is about {target}."))
        elif ratio < 0.85 or ratio > 1.15:
            flags.append(Flag(code="length", severity="info",
                              message=f"The script is {words} words, {abs(ratio - 1):.0%} off the target of {target}."))
    return flags


def section_confidence(doc: DigestDoc) -> None:
    for section in doc.sections:
        sentences = list(section.intro) + [s for p in section.points for s in _walk_sentences(p)]
        severities = {f.severity for s in sentences for f in s.flags}
        if "error" in severities:
            section.confidence = "low"
        elif "warning" in severities:
            section.confidence = "medium"
        else:
            section.confidence = "high"


def _walk_sentences(point):
    yield from point.sentences
    for sub in point.sub_points:
        yield from _walk_sentences(sub)


def apply_judge(doc: DigestDoc, verdicts: dict[str, tuple[str, str]]) -> int:
    """Apply judge labels {sentence_id: (label, reason)}; returns how many were flagged."""
    flagged = 0
    for _, sentence in doc.all_sentences():
        if sentence.id not in verdicts:
            continue
        label, reason = verdicts[sentence.id]
        sentence.verdict = label  # type: ignore[assignment]
        sentence.flags = [f for f in sentence.flags if f.source != "judge"]
        severity = JUDGE_SEVERITY.get(label)
        if severity:
            flagged += 1
            sentence.flags.append(Flag(code=label, severity=severity, message=reason or label.replace("_", " "),
                                       source="judge"))
    return flagged


def needs_revision(sentence: Sentence) -> bool:
    return not sentence.generated and not sentence.edited and any(
        f.code in FIXABLE and f.severity in ("error", "warning") for f in sentence.flags)


def summarize(doc: DigestDoc, *, judge: str, checked: int, revised: int, dropped: int,
              whole: list[Flag], review_gate: str) -> Verification:
    errors = warnings = unsupported = 0
    for _, s in doc.all_sentences():
        for f in s.flags:
            if f.severity == "error":
                errors += 1
            elif f.severity == "warning":
                warnings += 1
            if f.code in ("unsupported", "misattributed", "stance_error"):
                unsupported += 1
    warnings += sum(1 for f in whole if f.severity == "warning")
    hold = review_gate == "always_review" or errors > 0
    parts = [f"{checked} sentences checked"]
    parts.append("judge: " + judge)
    if revised or dropped:
        parts.append(f"{revised} revised, {dropped} dropped")
    parts.append(f"{errors} errors, {warnings} warnings")
    return Verification(checked_at=iso(), judge=judge, sentences_checked=checked, errors=errors, warnings=warnings,
                        unsupported=unsupported, revised=revised, dropped=dropped, whole_digest=whole,
                        hold_audio=hold, summary="; ".join(parts) + ".")


def remove_sentence(doc: DigestDoc, sentence_id: str) -> bool:
    """Remove a sentence from wherever it is. Empty points and segments are removed too."""
    def strip(items: list[Sentence]) -> bool:
        for i, s in enumerate(items):
            if s.id == sentence_id:
                del items[i]
                return True
        return False

    if strip(doc.tldr):
        return True
    for section in doc.sections:
        if strip(section.intro):
            return True
        for point in list(section.points):
            if strip(point.sentences):
                if not point.sentences:
                    section.points.remove(point)
                return True
            for sub in list(point.sub_points):
                if strip(sub.sentences):
                    if not sub.sentences:
                        point.sub_points.remove(sub)
                    return True
    if doc.script:
        for chapter in doc.script.chapters:
            for segment in list(chapter.segments):
                if strip(segment.sentences):
                    if not segment.sentences:
                        chapter.segments.remove(segment)
                    return True
    return False


def find_sentence(doc: DigestDoc, sentence_id: str) -> Sentence | None:
    for _, s in doc.all_sentences():
        if s.id == sentence_id:
            return s
    return None


def speech_preview(doc: DigestDoc) -> str:
    state = SpeechState()
    return " ".join(render_text(s, doc, "speech", state) for _, s in doc.all_sentences() if _.startswith("script"))
