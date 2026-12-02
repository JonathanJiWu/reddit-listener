"""Assemble the digest document and the listening script from the writer's output."""

from __future__ import annotations

import re

from listener.pipeline.options import DigestOptions
from listener.pipeline.outline import OutlineSection
from listener.pipeline.render import (PLACEHOLDER_RE, SpeechState, build_author_refs, coverage_note,
                                      intro_sentences, outro_sentences, render_text)
from listener.schemas import (Analysis, DigestDoc, DigestOutput, Flag, Point, PositionRef, Script, ScriptChapter,
                              ScriptOutput, ScriptSegment, Section, Sentence, SourceRef, ThreadMeta, WSection,
                              WSentence)
from listener.snapshot import ThreadSnapshot
from listener.util import iso, truncate_words, word_count

SOURCE_MEMBERS_PER_POSITION = 12


class IdGen:
    def __init__(self, prefix: str, start: int = 1):
        self.prefix, self.n = prefix, start - 1

    def __call__(self) -> str:
        self.n += 1
        return f"{self.prefix}{self.n}"


def doc_skeleton(snapshot: ThreadSnapshot, analysis: Analysis, options: DigestOptions, engine: str,
                 *, coverage: dict) -> DigestDoc:
    post = snapshot.post
    doc = DigestDoc(
        snapshot_id=snapshot.id,
        thread=ThreadMeta(post_id=post.id, title=post.title, subreddit=post.subreddit,
                          url=snapshot.url, author=post.author, created_utc=post.created_utc,
                          captured_at=snapshot.captured_at, num_comments=post.num_comments, flair=post.flair,
                          is_self=post.is_self, link_domain=post.domain, nsfw=post.nsfw, locked=post.locked,
                          archived=post.archived),
        options=options.model_dump(mode="json"),
        engine=engine,
        thread_type=analysis.thread_type,
        question=analysis.question,
        coverage=coverage,
        verdict_tally=analysis.verdict_tally,
        content_notes=analysis.content_notes,
        created_at=iso(),
    )
    for pid, pos in analysis.positions.items():
        if pos.selected:
            doc.positions[pid] = PositionRef(id=pid, label=pos.label, statement=pos.statement,
                                             phrase=pos.stats.phrase, count_phrase=pos.stats.count_phrase,
                                             authors=pos.stats.authors, minority=pos.minority,
                                             theme_id=pos.theme_id)
    doc.authors = build_author_refs(doc, snapshot, analysis)
    doc.coverage_note = coverage_note(doc)
    return doc


def add_sources(doc: DigestDoc, snapshot: ThreadSnapshot, analysis: Analysis, ids: list[str]) -> None:
    for cid in ids:
        if cid in doc.sources or cid not in analysis.contributions:
            continue
        c = analysis.contributions[cid]
        if c.comment_id == "post":
            text, url, score, created = snapshot.post.text, snapshot.url, snapshot.post.score, snapshot.post.created_utc
        else:
            comment = snapshot.comments.get(c.comment_id)
            if comment is None:
                continue
            text, url, score, created = comment.text, snapshot.comment_url(c.comment_id), comment.score, \
                comment.created_utc
        evidence = c.evidence_type if c.evidence_type != "none" else None
        if evidence and c.evidence_detail:
            evidence = f"{evidence}: {c.evidence_detail}"
        doc.sources[cid] = SourceRef(id=cid, comment_id=c.comment_id, author_key=c.author_key, kind=c.kind,
                                     summary=c.summary, quote=c.quote, excerpt=truncate_words(text, 160),
                                     score=score, url=url, created_utc=created, is_op=c.is_op, depth=c.depth,
                                     expertise=c.expertise, evidence=evidence)


def position_sources(analysis: Analysis) -> list[str]:
    ids: list[str] = []
    for pos in analysis.positions.values():
        if not pos.selected:
            continue
        members = sorted((analysis.contributions[c] for c in pos.contribution_ids if c in analysis.contributions),
                         key=lambda c: (c.generated, -(c.score or 0)))
        ids += [c.id for c in members[:SOURCE_MEMBERS_PER_POSITION]]
        for variant in pos.variants:
            ids += variant.contribution_ids[:4]
    for fact in analysis.facts:
        ids += fact.contribution_ids[:6] + fact.disputed_by[:4]
    return ids


def _sentence(ws: WSentence, ids: IdGen, known: set[str]) -> Sentence | None:
    text = " ".join((ws.text or "").split())
    if not text:
        return None
    cites = list(dict.fromkeys(c.strip() for c in ws.cites if c and c.strip()))
    flags = []
    unknown = [c for c in cites if c not in known]
    if unknown:
        flags.append(Flag(code="bad_citation", severity="error",
                          message=f"Cites unknown source(s): {', '.join(unknown[:5])}"))
        cites = [c for c in cites if c in known]
    return Sentence(id=ids(), text=text, cites=cites, signpost=bool(ws.signpost), flags=flags)


def _sentences(items: list[WSentence], ids: IdGen, known: set[str]) -> list[Sentence]:
    return [s for s in (_sentence(w, ids, known) for w in items) if s is not None]


def stats_line(section_kind: str, position_ids: list[str], analysis: Analysis, doc: DigestDoc,
               fact_ids: list[str] | None = None) -> str | None:
    if section_kind == "verdicts" and doc.verdict_tally:
        return " · ".join(f"{k} {v}" for k, v in sorted(doc.verdict_tally.items(), key=lambda kv: -kv[1]) if v)
    if section_kind == "facts" and fact_ids:
        facts = [f for f in analysis.facts if f.id in fact_ids]
        disputed = sum(1 for f in facts if f.status != "uncontested")
        return f"{len(facts)} claims" + (f" · {disputed} disputed or corrected" if disputed else "")
    positions = [analysis.positions[p] for p in position_ids if p in analysis.positions]
    if not positions:
        return None
    if len(positions) == 1:
        st = positions[0].stats
        line = st.count_phrase
        if st.phrase == "most of the top-voted replies":
            line += " · most top-voted replies"
        return line
    authors = len({analysis.contributions[c].author_key for p in positions for c in p.contribution_ids
                   if c in analysis.contributions})
    return f"{len(positions)} positions · {authors} commenters"


def build_section(ws: WSection, plan: OutlineSection, analysis: Analysis, doc: DigestDoc, sid: IdGen,
                  *, point_prefix: str | None = None) -> Section | None:
    """Turn one written section into a stored Section (None if it has no content)."""
    known = set(analysis.contributions)
    pid_gen = IdGen(point_prefix or f"{plan.id}p")
    points: list[Point] = []
    for wp in ws.points:
        sentences = _sentences(wp.sentences, sid, known)
        if not sentences:
            continue
        subs = []
        for wsub in wp.sub_points:
            sub_sentences = _sentences(wsub.sentences, sid, known)
            if sub_sentences:
                subs.append(Point(id=pid_gen(), kind=wsub.kind, relation=wsub.relation, sentences=sub_sentences,
                                  quote_from=_quote_ref(wsub.quote_from, analysis)))
        position_id = wp.position_id if wp.position_id in analysis.positions else None
        points.append(Point(id=pid_gen(), kind=wp.kind, position_id=position_id, sentences=sentences,
                            quote_from=_quote_ref(wp.quote_from, analysis), sub_points=subs))
    intro = _sentences(ws.intro, sid, known)
    if not points and not intro:
        return None
    return Section(id=plan.id, kind=plan.kind, title=" ".join(ws.title.split()) or plan.title_hint,
                   intro=intro, points=points, position_ids=plan.position_ids,
                   stats_line=stats_line(plan.kind, plan.position_ids, analysis, doc, plan.fact_ids))


def assemble_digest(doc: DigestDoc, output: DigestOutput, outline: list[OutlineSection], analysis: Analysis,
                    snapshot: ThreadSnapshot) -> None:
    known = set(analysis.contributions)
    sid = IdGen("d")
    doc.tldr = _sentences(output.tldr, sid, known)
    by_outline = {sec.id: sec for sec in outline}
    used: set[str] = set()
    sections: list[Section] = []
    for ws in output.sections:
        plan = by_outline.get(ws.outline_id)
        if plan is None or plan.id in used:
            continue
        used.add(plan.id)
        section = build_section(ws, plan, analysis, doc, sid)
        if section is not None:
            sections.append(section)
    order = {sec.id: n for n, sec in enumerate(outline)}
    sections.sort(key=lambda s: order.get(s.id, 999))
    doc.sections = sections
    refresh_sources(doc, snapshot, analysis)


def refresh_sources(doc: DigestDoc, snapshot: ThreadSnapshot, analysis: Analysis) -> None:
    cited = [c for _, s in doc.all_sentences() for c in s.cites]
    quotes = [p.quote_from for sec in doc.sections for p in _walk_points(sec.points) if p.quote_from]
    add_sources(doc, snapshot, analysis, cited + quotes + position_sources(analysis))


def next_id_number(doc: DigestDoc, prefix: str) -> int:
    """The next free number for sentence ids with this prefix ("d" for digest, "v" for script)."""
    highest = 0
    for _, s in doc.all_sentences():
        if s.id.startswith(prefix) and s.id[len(prefix):].isdigit():
            highest = max(highest, int(s.id[len(prefix):]))
    return highest + 1


def replace_section(doc: DigestDoc, ws: WSection, plan: OutlineSection, analysis: Analysis,
                    snapshot: ThreadSnapshot) -> Section | None:
    """Swap in a regenerated section, keeping its place, title edits aside. Marks the script stale."""
    sid = IdGen("d", start=next_id_number(doc, "d"))
    old = next((s for s in doc.sections if s.id == plan.id), None)
    stamp = sid.n + 1
    section = build_section(ws, plan, analysis, doc, sid, point_prefix=f"{plan.id}r{stamp}p")
    if section is None:
        return None
    if old is not None:
        section.hidden = old.hidden
        doc.sections[doc.sections.index(old)] = section
    else:
        doc.sections.append(section)
    if doc.script:
        doc.script.stale = True
    refresh_sources(doc, snapshot, analysis)
    return section


def _walk_points(points: list[Point]):
    for p in points:
        yield p
        yield from _walk_points(p.sub_points)


def _quote_ref(cid: str | None, analysis: Analysis) -> str | None:
    if cid and cid in analysis.contributions and analysis.contributions[cid].quote:
        return cid
    return None


def generated_sentence(text: str, ids: IdGen) -> Sentence:
    return Sentence(id=ids(), text=text, signpost=True, generated=True)


def assemble_script(doc: DigestDoc, output: ScriptOutput, options: DigestOptions, analysis: Analysis,
                    snapshot: ThreadSnapshot) -> Script:
    known = set(analysis.contributions)
    sid = IdGen("v")
    chapters: list[ScriptChapter] = [ScriptChapter(
        id="ch0", title="Introduction", generated=True,
        segments=[ScriptSegment(id="ch0g1", speaker="narrator" if options.style == "narrator" else "host_a",
                                sentences=[generated_sentence(t, sid) for t in intro_sentences(doc)])],
    )]
    section_ids = {s.id for s in doc.sections}
    for n, sch in enumerate(output.chapters, 1):
        segments = []
        for m, seg in enumerate(sch.segments, 1):
            sentences = _sentences(seg.sentences, sid, known)
            if not sentences:
                continue
            speaker = seg.speaker if options.style == "two_hosts" and seg.speaker in ("host_a", "host_b") \
                else ("narrator" if options.style == "narrator" else "host_a")
            segments.append(ScriptSegment(id=f"ch{n}g{m}", speaker=speaker, sentences=sentences))
        if segments:
            chapters.append(ScriptChapter(id=f"ch{n}", title=" ".join(sch.title.split()) or f"Part {n}",
                                          section_ids=[s for s in sch.section_ids if s in section_ids],
                                          segments=segments))
    last = len(output.chapters) + 1
    chapters.append(ScriptChapter(
        id=f"ch{last}", title="Wrap-up", generated=True,
        segments=[ScriptSegment(id=f"ch{last}g1", speaker="narrator" if options.style == "narrator" else "host_a",
                                sentences=[generated_sentence(t, sid) for t in outro_sentences(doc)])],
    ))
    script = Script(style=options.style, chapters=chapters, target_words=options.target_words)
    doc.script = script
    script.word_count = script_word_count(doc)
    cited = [c for _, s in doc.all_sentences() for c in s.cites]
    add_sources(doc, snapshot, analysis, cited)
    return script


def script_word_count(doc: DigestDoc) -> int:
    if not doc.script:
        return 0
    state = SpeechState()
    return sum(word_count(render_text(s, doc, "speech", state))
               for ch in doc.script.chapters for seg in ch.segments for s in seg.sentences)


def placeholder_keys(text: str) -> list[tuple[str, str | None]]:
    return [(m.group(1), m.group(2)) for m in PLACEHOLDER_RE.finditer(text)]


_RAW_NAME_RE = re.compile(r"(?<![\w/])/?u/[A-Za-z0-9_-]{3,}")


def has_raw_username(text: str) -> bool:
    return bool(_RAW_NAME_RE.search(PLACEHOLDER_RE.sub("", text)))
