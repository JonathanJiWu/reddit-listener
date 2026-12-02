"""Build prompt text for each stage from structured requests.

Each request becomes a system prompt (common rules + the stage's versioned prompt file)
and user content split into a stable prefix (the thread, cacheable) and the variable part.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from listener.llm.base import (ConsolidateRequest, ExtractRequest, JudgeRequest, MergeRequest, ReviseRequest,
                               ScriptRequest, SectionRequest, WriteRequest)
from listener.pipeline.encode import attr, encode_comment, encode_comments, encode_contribution, encode_post, safe_text
from listener.pipeline.render import SpeechState, render_text
from listener.schemas import Analysis, DigestDoc, Sentence
from listener.snapshot import ThreadSnapshot
from listener.util import sha256_hex, spoken_date

PROMPT_DIR = Path(__file__).resolve().parent.parent / "pipeline" / "prompts"
STAGE_PROMPT = {"extract": "extract", "consolidate": "consolidate", "merge": "merge", "write": "write",
                "section": "write", "script": "script", "judge": "judge", "revise": "revise"}
MEMBERS_PER_POSITION = 10


@lru_cache(maxsize=None)
def load_prompt(name: str) -> str:
    return (PROMPT_DIR / f"{name}.md").read_text(encoding="utf-8")


def system_prompt(stage: str) -> str:
    return load_prompt("common").strip() + "\n\n" + load_prompt(STAGE_PROMPT[stage]).strip()


def prompt_version(stage: str) -> str:
    return sha256_hex(system_prompt(stage))[:12]


def thread_block(snapshot: ThreadSnapshot) -> str:
    return f"<thread>\n{encode_post(snapshot)}\n</thread>"


def _feedback(lines: list[str]) -> str:
    if not lines:
        return ""
    items = "\n".join(f"- {line}" for line in lines[:30])
    return f"\n<validation_feedback>\nYour previous answer had these problems. Fix them:\n{items}\n</validation_feedback>"


# ------------------------------------------------------------------- extract
def extract_content(req: ExtractRequest) -> tuple[str, str]:
    chunk = req.chunk
    parts = []
    if chunk.comment_ids or chunk.context_ids:
        parts.append(f"<chunk id=\"{chunk.id}\">\n{encode_comments(req.snapshot, chunk.comment_ids, chunk.context_ids)}"
                     "\n</chunk>")
    if chunk.comment_ids:
        task = "Extract contributions from every comment in the chunk above (not from <context>)."
        if chunk.includes_post:
            task += " Also extract contributions from the post itself, using comment_id \"post\"."
    else:
        task = ("Extract contributions from the post only, using comment_id \"post\". Include OP's question, the "
                "key facts OP states about their situation, and any updates.")
    task += f" The thread looks like a '{req.thread_type_hint}' thread."
    return thread_block(req.snapshot), "\n\n".join(parts + [task]) + _feedback(req.feedback)


# ---------------------------------------------------------------- consolidate
def consolidate_content(req: ConsolidateRequest, required: list[str]) -> tuple[str, str]:
    group_attr = ' group="%s"' % attr(req.group) if req.group else ""
    lines = [f"<contributions{group_attr}>"]
    lines += [encode_contribution(c) for c in req.contributions]
    lines.append("</contributions>")
    if req.exchanges:
        lines.append("<exchanges>")
        for ex in req.exchanges:
            lines.append(f"<x id=\"{attr(ex.id)}\" comments=\"{attr(','.join(ex.comment_ids))}\" "
                         f"participants=\"{attr(','.join(ex.participants))}\" outcome=\"{ex.outcome}\">"
                         f"{safe_text(ex.crux)}</x>")
        lines.append("</exchanges>")
    if required:
        lines.append(f"<must_place comment_ids=\"{attr(','.join(required))}\">The contributions from these comments "
                     "(top-voted and OP's) must be placed in a position, a fact or noise.</must_place>")
    lines.append(f"The thread looks like a '{req.thread_type_hint}' thread; correct this if it's wrong.")
    if req.focus:
        lines.append(f"<listener_focus>{safe_text(req.focus)}</listener_focus> Use the focus only to judge relevance; "
                     "never drop disagreement or minority views because of it.")
    if req.group:
        lines.append(f"This is group {req.group} of a large thread; the groups will be merged later.")
    return thread_block(req.snapshot), "\n".join(lines) + _feedback(req.feedback)


def merge_content(req: MergeRequest) -> tuple[str, str]:
    lines = ["<group_positions>"]
    for p in req.positions:
        lines.append(f"<gp key=\"{attr(p['key'])}\" theme=\"{attr(p['theme'])}\" label=\"{attr(p['label'])}\" "
                     f"novel=\"{'yes' if p['novel'] else 'no'}\" counters=\"{attr(','.join(p['counters']))}\" "
                     f"members=\"{len(p['contribution_ids'])}\">{safe_text(p['statement'])}</gp>")
    lines.append("</group_positions>\n<group_facts>")
    for f in req.facts:
        lines.append(f"<gf key=\"{attr(f['key'])}\" status=\"{f['status']}\">{safe_text(f['statement'])}</gf>")
    lines.append("</group_facts>")
    lines.append(f"The thread looks like a '{req.thread_type_hint}' thread.")
    if req.focus:
        lines.append(f"<listener_focus>{safe_text(req.focus)}</listener_focus>")
    return thread_block(req.snapshot), "\n".join(lines)


# --------------------------------------------------------------------- write
def _people(analysis: Analysis, doc: DigestDoc) -> str:
    lines = ["<people>"]
    roles = {p.author_key: p for p in analysis.participants}
    keys = {c.author_key for c in analysis.contributions.values()}
    shown = 0
    for key in sorted(keys, key=lambda k: (k != "OP", k not in roles, k)):
        ref = doc.authors.get(key)
        if ref is None:
            continue
        participant = roles.get(key)
        if participant is None and not ref.descriptor and key != "OP":
            continue
        bits = [f'key="{attr(key)}"']
        if key == "OP":
            bits.append('role="original poster"')
        if participant and participant.roles:
            bits.append(f'roles="{attr(",".join(participant.roles))}"')
        if ref.descriptor:
            bits.append(f'expertise="{attr(ref.descriptor)}"')
        if participant and participant.changed_mind:
            bits.append('changed_mind="yes"')
        summary = safe_text(participant.summary) if participant else ""
        lines.append(f"<person {' '.join(bits)}>{summary}</person>")
        shown += 1
        if shown >= 40:
            break
    lines.append("</people>")
    return "\n".join(lines)


def _member(analysis: Analysis, cid: str) -> str:
    c = analysis.contributions[cid]
    bits = [f'id="{attr(cid)}"', f'author="{attr(c.author_key)}"', f'kind="{c.kind}"']
    if c.evidence_type != "none":
        bits.append(f'evidence="{attr(c.evidence_type + (": " + c.evidence_detail if c.evidence_detail else ""))}"')
    if c.tone != "sincere":
        bits.append(f'tone="{c.tone}"')
    if c.expertise:
        bits.append(f'expertise="{attr(c.expertise)}"')
    if c.quote:
        bits.append(f'verified_quote="{attr(c.quote)}"')
    if c.depth == 0 and c.comment_id != "post":
        bits.append('top_level="yes"')
    return f"<member {' '.join(bits)}>{safe_text(c.summary)}</member>"


def _top_members(analysis: Analysis, ids: list[str], limit: int = MEMBERS_PER_POSITION) -> list[str]:
    members = [analysis.contributions[c] for c in ids if c in analysis.contributions and
               not analysis.contributions[c].generated]
    members.sort(key=lambda c: (-(c.score or 0), c.id))
    return [c.id for c in members[:limit]]


def write_material(req: WriteRequest, outline_ids: list[str] | None = None) -> str:
    a, doc, opts = req.analysis, req.doc, req.options
    t = doc.thread
    lines = [f"<meta subreddit=\"{attr(t.subreddit)}\" posted=\"{attr(spoken_date(t.created_utc, with_year=True))}\" "
             f"captured=\"{attr(spoken_date(t.captured_at, with_year=True))}\" thread_type=\"{a.thread_type}\" "
             f"comments_covered=\"{doc.coverage.get('captured', 0)}\" distinct_authors=\"{a.distinct_authors}\"/>",
             f"<question>{safe_text(a.question)}</question>", _people(a, doc)]
    sections = [s for s in req.outline if outline_ids is None or s.id in outline_ids]
    wanted_positions = {p for s in sections for p in s.position_ids}
    wanted_facts = {f for s in sections for f in s.fact_ids}
    wanted_exchanges = {e for s in sections for e in s.exchange_ids}
    lines.append("<positions>")
    for pid in [p for p in a.positions if p in wanted_positions]:
        pos = a.positions[pid]
        theme = next((th for th in a.themes if th.id == pos.theme_id), None)
        lines.append(
            f"<position id=\"{pid}\" theme=\"{attr(theme.title if theme else '')}\" label=\"{attr(pos.label)}\" "
            f"support=\"{attr(pos.stats.phrase)}\" count=\"{attr(pos.stats.count_phrase)}\" "
            f"minority=\"{'yes' if pos.minority else 'no'}\" op=\"{pos.stats.op_engagement}\" "
            f"counters=\"{attr(','.join(c for c in pos.counters if c in wanted_positions))}\">")
        lines.append(f"<statement>{safe_text(pos.statement)}</statement>")
        for cid in _top_members(a, pos.contribution_ids):
            lines.append(_member(a, cid))
        for variant in pos.variants:
            lines.append(f"<variant id=\"{variant.id}\" statement=\"{attr(variant.statement)}\">")
            for cid in _top_members(a, variant.contribution_ids, 4):
                lines.append(_member(a, cid))
            lines.append("</variant>")
        lines.append("</position>")
    lines.append("</positions>")
    if wanted_facts:
        lines.append("<facts>")
        for fact in a.facts:
            if fact.id not in wanted_facts:
                continue
            lines.append(f"<fact id=\"{fact.id}\" status=\"{fact.status}\" sources=\"{attr(','.join(fact.sources))}\" "
                         f"high_stakes=\"{'yes' if fact.high_stakes else 'no'}\">")
            lines.append(f"<statement>{safe_text(fact.statement)}</statement>")
            for cid in fact.contribution_ids[:5]:
                lines.append(_member(a, cid))
            for cid in fact.disputed_by[:4]:
                lines.append(_member(a, cid).replace("<member ", "<disputed_by ", 1).replace("</member>",
                                                                                             "</disputed_by>"))
            lines.append("</fact>")
        lines.append("</facts>")
    if wanted_exchanges:
        lines.append("<exchanges>")
        for ex in a.exchanges:
            if ex.id in wanted_exchanges:
                ids = [f"{cid}.1" for cid in ex.comment_ids if f"{cid}.1" in a.contributions]
                lines.append(f"<exchange id=\"{ex.id}\" participants=\"{attr(','.join(ex.participants))}\" "
                             f"outcome=\"{ex.outcome}\" contributions=\"{attr(','.join(ids))}\">"
                             f"{safe_text(ex.crux)}</exchange>")
        lines.append("</exchanges>")
    other = sorted({c for s in sections for c in s.contribution_ids})
    if other:
        lines.append("<other_contributions>")
        lines += [_member(a, cid) for cid in other if cid in a.contributions]
        lines.append("</other_contributions>")
    if doc.verdict_tally and any(s.kind == "verdicts" for s in sections):
        lines.append("<verdict_tally>" + ", ".join(f"{k} {v}" for k, v in doc.verdict_tally.items() if v)
                     + " — write it with the {{tally}} placeholder.</verdict_tally>")
    lines.append("<outline>")
    for s in sections:
        bits = [f'id="{s.id}"', f'kind="{s.kind}"', f'title="{attr(s.title_hint)}"', f'words="{s.words}"']
        if s.position_ids:
            bits.append(f'positions="{",".join(s.position_ids)}"')
        if s.fact_ids:
            bits.append(f'facts="{",".join(s.fact_ids)}"')
        if s.exchange_ids:
            bits.append(f'exchanges="{",".join(s.exchange_ids)}"')
        if s.contribution_ids:
            bits.append(f'contributions="{",".join(s.contribution_ids[:20])}"')
        lines.append(f"<section {' '.join(bits)}>{safe_text(s.guidance)}</section>")
    lines.append("</outline>")
    if opts.focus:
        lines.append(f"<listener_focus>{safe_text(opts.focus)}</listener_focus> Prioritize what's relevant to this "
                     "focus, without dropping disagreement or minority views.")
    lines.append(f"Length setting: {opts.length} (about {opts.target_minutes} minutes when spoken).")
    return "\n".join(lines)


def write_content(req: WriteRequest) -> tuple[str, str]:
    return thread_block(req.snapshot), write_material(req) + "\n\nWrite the digest."


def section_content(req: SectionRequest, current: str) -> tuple[str, str]:
    wreq = WriteRequest(snapshot=req.snapshot, analysis=req.analysis, outline=[req.outline], options=req.options,
                        doc=req.doc)
    material = write_material(wreq, [req.outline.id])
    text = (f"{material}\n\n<current_section>\n{safe_text(current)}\n</current_section>\n"
            f"<instruction>{safe_text(req.instruction)}</instruction>\n"
            f"Rewrite only section {req.outline.id} following the instruction, with the same rules. "
            "Return the section in the `sections` list with an empty tldr.")
    return thread_block(req.snapshot), text


# -------------------------------------------------------------------- script
def _s(sentence: Sentence) -> str:
    cites = ",".join(sentence.cites)
    sign = ' signpost="yes"' if sentence.signpost else ""
    return f"<s id=\"{sentence.id}\" cites=\"{attr(cites)}\"{sign}>{safe_text(sentence.text)}</s>"


def digest_xml(doc: DigestDoc) -> str:
    lines = ["<digest>", "<tldr>"] + [_s(s) for s in doc.tldr] + ["</tldr>"]
    for section in doc.sections:
        if section.hidden:
            continue
        lines.append(f"<section id=\"{section.id}\" kind=\"{section.kind}\" title=\"{attr(section.title)}\">")
        lines += [_s(s) for s in section.intro]
        for point in section.points:
            quote_attr = ' quote_from="%s"' % attr(point.quote_from) if point.quote_from else ""
            lines.append(f"<point kind=\"{point.kind}\"{quote_attr}>")
            lines += [_s(s) for s in point.sentences]
            for sub in point.sub_points:
                lines.append(f"<sub relation=\"{sub.relation}\" kind=\"{sub.kind}\">")
                lines += [_s(s) for s in sub.sentences]
                lines.append("</sub>")
            lines.append("</point>")
        lines.append("</section>")
    lines.append("</digest>")
    return "\n".join(lines)


def script_content(req: ScriptRequest) -> tuple[str, str]:
    doc = req.doc
    quotes = []
    for src in doc.sources.values():
        if src.quote:
            quotes.append(f"<q id=\"{src.id}\" author=\"{src.author_key}\">{safe_text(src.quote)}</q>")
    intro = " ".join(req.intro)
    words = max(150, req.options.target_words - 90)
    text = "\n".join([
        digest_xml(doc),
        "<verified_quotes>", *quotes[:80], "</verified_quotes>",
        f"<intro>{safe_text(intro)}</intro>",
        f"<style>{req.options.style}</style>",
        f"<target_words>{words}</target_words>",
        "Write the listening script.",
    ])
    head = f"<thread subreddit=\"{attr(doc.thread.subreddit)}\">{safe_text(doc.thread.title)}</thread>"
    return head, text


# --------------------------------------------------------------- judge/revise
def _sources_xml(cites: list[str], analysis: Analysis, snapshot: ThreadSnapshot, seen: set[str]) -> list[str]:
    lines = []
    for cid in cites:
        c = analysis.contributions.get(cid)
        if c is None or cid in seen:
            continue
        seen.add(cid)
        lines.append(f"<c id=\"{attr(cid)}\" author=\"{attr(c.author_key)}\" kind=\"{c.kind}\" "
                     f"tone=\"{c.tone}\">{safe_text(c.summary)}</c>")
        key = "comment:" + c.comment_id
        if key in seen:
            continue
        seen.add(key)
        if c.comment_id == "post":
            lines.append(f"<post author=\"OP\">{safe_text(snapshot.post.title)}\n{safe_text(snapshot.post.text[:3000])}"
                         "</post>")
        elif c.comment_id in snapshot.comments:
            lines.append(encode_comment(snapshot, snapshot.comments[c.comment_id], max_chars=2500))
    return lines


def judge_content(req: JudgeRequest) -> tuple[str, str]:
    lines = ["<sentences>"]
    for s in req.sentences:
        lines.append(f"<item>\n<sentence id=\"{s.id}\">{safe_text(s.text)}</sentence>\n<sources>")
        lines += _sources_xml(s.cites, req.analysis, req.snapshot, set())
        lines.append("</sources>\n</item>")
    lines.append("</sentences>\nLabel every sentence.")
    return thread_block(req.snapshot), "\n".join(lines)


def revise_content(req: ReviseRequest) -> tuple[str, str]:
    lines = ["<flagged>"]
    for s in req.sentences:
        problems = "; ".join(f"{f.code}: {f.message}" for f in s.flags if f.severity in ("error", "warning"))
        lines.append(f"<item>\n<sentence id=\"{s.id}\" cites=\"{attr(','.join(s.cites))}\">{safe_text(s.text)}"
                     f"</sentence>\n<problems>{safe_text(problems)}</problems>\n<sources>")
        # The cited sources plus others from the same positions, so the reviser can re-cite.
        extra: list[str] = []
        for pos in req.analysis.positions.values():
            if set(pos.contribution_ids) & set(s.cites):
                extra += _top_members(req.analysis, pos.contribution_ids, 6)
        lines += _sources_xml(list(dict.fromkeys(s.cites + extra)), req.analysis, req.snapshot, set())
        lines.append("</sources>\n</item>")
    lines.append("</flagged>\nRevise or drop every flagged sentence.")
    return thread_block(req.snapshot), "\n".join(lines)


def render_section_text(doc: DigestDoc, section) -> str:
    state = SpeechState()
    parts = [render_text(s, doc, "plain", state) for s in section.intro]
    for p in section.points:
        parts += [render_text(s, doc, "plain", state) for s in p.sentences]
        for sub in p.sub_points:
            parts += ["  ↳ " + render_text(s, doc, "plain", state) for s in sub.sentences]
    return "\n".join(parts)
