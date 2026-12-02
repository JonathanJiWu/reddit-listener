"""Consolidate contributions into themes, positions and facts (reduce step) and validate in code."""

from __future__ import annotations

from dataclasses import dataclass, field

from listener.schemas import (Analysis, CFact, ConsolidationOutput, CPosition, CTheme, Contribution, CVariant,
                              Exchange, Fact, Participant, Position, Theme, Variant)
from listener.snapshot import ThreadSnapshot

GROUP_LIMIT = 450  # contributions per consolidation call before merging in stages
HIGH_STAKES_WORDS = ("dose", "medication", "mg", "doctor", "symptom", "diagnos", "lawyer", "legal", "sue", "court",
                     "tax", "invest", "loan", "mortgage", "insurance", "pregnan", "suicid", "overdose", "drug")


@dataclass
class ConsolidationIssues:
    errors: list[str] = field(default_factory=list)
    duplicates: int = 0
    missing_required: list[str] = field(default_factory=list)


def groups_for(contributions: list[Contribution], limit: int = GROUP_LIMIT) -> list[list[Contribution]]:
    """Split contributions into consolidation groups, keeping each chunk's contributions together."""
    groups: list[list[Contribution]] = []
    current: list[Contribution] = []
    last_chunk = None
    for c in contributions:
        if current and len(current) >= limit and c.chunk != last_chunk:
            groups.append(current)
            current = []
        current.append(c)
        last_chunk = c.chunk
    if current:
        groups.append(current)
    return groups


def required_comment_ids(snapshot: ThreadSnapshot, contributions: dict[str, Contribution], k: int = 10) -> set[str]:
    """Top-k top-level comments by score plus all of OP's comments must be placed or marked noise."""
    with_contrib = {c.comment_id for c in contributions.values() if not c.generated}
    top = sorted((c for c in snapshot.comments.values() if c.depth == 0 and c.id in with_contrib),
                 key=lambda c: -(c.score or 0))[:k]
    required = {c.id for c in top}
    required |= {c.comment_id for c in contributions.values() if c.is_op and not c.generated}
    return required


def check_consolidation(output: ConsolidationOutput, contributions: dict[str, Contribution],
                        snapshot: ThreadSnapshot, *, allowed_ids: set[str] | None = None) -> ConsolidationIssues:
    issues = ConsolidationIssues()
    allowed = allowed_ids if allowed_ids is not None else set(contributions)
    placed: set[str] = set()
    for theme in output.themes:
        for pos in theme.positions:
            for cid in pos.contribution_ids + [i for v in pos.variants for i in v.contribution_ids]:
                if cid not in allowed:
                    issues.errors.append(f"Position {pos.key} cites unknown contribution {cid!r}.")
                elif cid in placed:
                    issues.duplicates += 1
                placed.add(cid)
    noise = set(output.noise_contribution_ids)
    placed_comments = {contributions[c].comment_id for c in placed | noise if c in contributions}
    for fact in output.facts:
        placed_comments |= {contributions[c].comment_id for c in fact.contribution_ids if c in contributions}
    required = required_comment_ids(snapshot, {k: v for k, v in contributions.items() if k in allowed})
    issues.missing_required = sorted(required - placed_comments)
    return issues


def build_analysis(snapshot: ThreadSnapshot, engine_name: str, output: ConsolidationOutput,
                   contributions: dict[str, Contribution], exchanges: list[Exchange],
                   agreements: list[Contribution]) -> Analysis:
    """Turn a validated consolidation output into an Analysis with stable ids."""
    analysis = Analysis(snapshot_id=snapshot.id, engine=engine_name, thread_type=output.thread_type,
                        question=" ".join(output.question.split()), contributions=dict(contributions),
                        content_notes=[n for n in output.content_notes if n.strip()][:5])
    placed: set[str] = set()
    key_to_pid: dict[str, str] = {}
    pending_counters: list[tuple[str, list[str]]] = []
    n_pos = 0
    for t_index, ctheme in enumerate(output.themes, 1):
        theme = Theme(id=f"T{t_index}", title=" ".join(ctheme.title.split()) or f"Theme {t_index}",
                      question=ctheme.question, position_ids=[])
        for cpos in ctheme.positions:
            members = _claim(cpos.contribution_ids, contributions, placed)
            variants = []
            for v_index, cvar in enumerate(cpos.variants, 1):
                v_members = _claim(cvar.contribution_ids, contributions, placed)
                if v_members:
                    variants.append(Variant(id="", statement=" ".join(cvar.statement.split()),
                                            contribution_ids=v_members))
            if not members and not variants:
                continue
            n_pos += 1
            pid = f"P{n_pos}"
            for v_index, variant in enumerate(variants, 1):
                variant.id = f"{pid}.v{v_index}"
            key_to_pid[cpos.key] = pid
            analysis.positions[pid] = Position(
                id=pid, theme_id=theme.id, label=" ".join(cpos.label.split()) or f"Position {n_pos}",
                statement=" ".join(cpos.statement.split()), contribution_ids=members, variants=variants,
                novel=cpos.novel)
            pending_counters.append((pid, cpos.counters))
            theme.position_ids.append(pid)
        if theme.position_ids:
            analysis.themes.append(theme)
    for pid, keys in pending_counters:
        analysis.positions[pid].counters = [key_to_pid[k] for k in keys if k in key_to_pid and key_to_pid[k] != pid]
    # Counters are symmetric.
    for pid, pos in analysis.positions.items():
        for other in pos.counters:
            if pid not in analysis.positions[other].counters:
                analysis.positions[other].counters.append(pid)

    # "This."-style agreement replies join the position of the comment they agree with.
    by_comment: dict[str, str] = {}
    for pid, pos in analysis.positions.items():
        for cid in pos.contribution_ids + [i for v in pos.variants for i in v.contribution_ids]:
            by_comment.setdefault(contributions[cid].comment_id, pid)
    for agreement in agreements:
        analysis.contributions[agreement.id] = agreement
        pid = by_comment.get(agreement.target)
        if pid:
            analysis.positions[pid].contribution_ids.append(agreement.id)
            placed.add(agreement.id)

    for f_index, cfact in enumerate(output.facts, 1):
        ids = [c for c in dict.fromkeys(cfact.contribution_ids) if c in contributions]
        if not ids:
            continue
        disputed = [c for c in dict.fromkeys(cfact.disputed_by) if c in contributions and c not in ids]
        status = cfact.status
        if disputed and status == "uncontested":
            status = "disputed"
        domains = sorted({link.domain for cid in ids for link in _links(snapshot, contributions[cid].comment_id)})
        text = (cfact.statement + " " + " ".join(contributions[c].summary for c in ids)).lower()
        analysis.facts.append(Fact(id=f"F{len(analysis.facts) + 1}", statement=" ".join(cfact.statement.split()),
                                   contribution_ids=ids, status=status, disputed_by=disputed, sources=domains,
                                   high_stakes=any(w in text for w in HIGH_STAKES_WORDS)))

    known_authors = {c.author_key for c in contributions.values()}
    for cp in output.participants:
        if cp.author_key not in known_authors:
            continue
        ids = [c for c in cp.contribution_ids if c in contributions and contributions[c].author_key == cp.author_key]
        if not ids:
            ids = [c.id for c in contributions.values() if c.author_key == cp.author_key][:20]
        analysis.participants.append(Participant(author_key=cp.author_key, summary=" ".join(cp.summary.split()),
                                                 contribution_ids=ids, changed_mind=cp.changed_mind))
    wanted = set(output.exchange_ids)
    analysis.exchanges = [e for e in exchanges if e.id in wanted] or [
        e for e in exchanges if e.outcome in ("conceded", "resolved")][:5]
    analysis.noise_ids = [c for c in output.noise_contribution_ids if c in contributions and c not in placed]
    in_facts = {c for f in analysis.facts for c in f.contribution_ids + f.disputed_by}
    analysis.unassigned_ids = [c for c in contributions if c not in placed and c not in analysis.noise_ids
                               and c not in in_facts and contributions[c].comment_id != "post"]
    analysis.op_update_ids = [c.id for c in contributions.values() if c.is_update]
    return analysis


def _claim(ids: list[str], contributions: dict[str, Contribution], placed: set[str]) -> list[str]:
    out = []
    for cid in dict.fromkeys(ids):
        if cid in contributions and cid not in placed:
            placed.add(cid)
            out.append(cid)
    return out


def _links(snapshot: ThreadSnapshot, comment_id: str):
    if comment_id == "post":
        return snapshot.post.links
    comment = snapshot.comments.get(comment_id)
    return comment.links if comment else []


def assign_roles(analysis: Analysis, snapshot: ThreadSnapshot) -> None:
    """Make sure OP, the most active and the most upvoted people are profiled."""
    by_author: dict[str, list[Contribution]] = {}
    for c in analysis.contributions.values():
        if not c.generated:
            by_author.setdefault(c.author_key, []).append(c)
    existing = {p.author_key: p for p in analysis.participants}

    def ensure(key: str, role: str) -> None:
        if key not in by_author:
            return
        participant = existing.get(key)
        if participant is None:
            contribs = by_author[key]
            summary = " ".join(c.summary for c in contribs[:3])
            participant = Participant(author_key=key, summary=summary, contribution_ids=[c.id for c in contribs])
            analysis.participants.append(participant)
            existing[key] = participant
        if role not in participant.roles:
            participant.roles.append(role)

    ensure("OP", "op")
    active = sorted(by_author, key=lambda k: (-len({c.comment_id for c in by_author[k]}), k))
    for key in active[:2]:
        if len({c.comment_id for c in by_author[key]}) >= 3:
            ensure(key, "most_active")
    upvoted = sorted(by_author, key=lambda k: -sum(max(0, c.score or 0) for c in by_author[k]
                                                   if c.comment_id != "post"))
    if upvoted:
        ensure(upvoted[0], "most_upvoted")


def merge_inputs(partials: list[ConsolidationOutput]) -> tuple[list[dict], list[dict]]:
    """Flatten group-level positions and facts into keyed items for the merge step."""
    positions, facts = [], []
    for g, part in enumerate(partials, 1):
        for theme in part.themes:
            for pos in theme.positions:
                positions.append({
                    "key": f"g{g}{pos.key}", "theme": theme.title, "label": pos.label, "statement": pos.statement,
                    "contribution_ids": pos.contribution_ids,
                    "variants": [{"statement": v.statement, "contribution_ids": v.contribution_ids}
                                 for v in pos.variants],
                    "counters": [f"g{g}{c}" for c in pos.counters], "novel": pos.novel,
                })
        for n, fact in enumerate(part.facts, 1):
            facts.append({"key": f"g{g}f{n}", "statement": fact.statement, "status": fact.status,
                          "contribution_ids": fact.contribution_ids, "disputed_by": fact.disputed_by})
    return positions, facts


def expand_merge(output: ConsolidationOutput, positions: list[dict], facts: list[dict],
                 partials: list[ConsolidationOutput]) -> ConsolidationOutput:
    """Replace group-level keys in a merge output with the underlying contribution ids."""
    pos_by_key = {p["key"]: p for p in positions}
    fact_by_key = {f["key"]: f for f in facts}

    def expand_ids(ids: list[str]) -> list[str]:
        out: list[str] = []
        for i in ids:
            if i in pos_by_key:
                out += pos_by_key[i]["contribution_ids"]
            elif i in fact_by_key:
                out += fact_by_key[i]["contribution_ids"]
            else:
                out.append(i)
        return out

    themes = []
    for theme in output.themes:
        new_positions = []
        for pos in theme.positions:
            variants = [CVariant(statement=v.statement, contribution_ids=expand_ids(v.contribution_ids))
                        for v in pos.variants]
            for key in pos.contribution_ids:
                src = pos_by_key.get(key)
                if src:  # a merged group position brings its own variants along
                    variants += [CVariant(statement=v["statement"], contribution_ids=v["contribution_ids"])
                                 for v in src["variants"]]
            new_positions.append(CPosition(key=pos.key, label=pos.label, statement=pos.statement,
                                           contribution_ids=expand_ids(pos.contribution_ids), variants=variants,
                                           counters=pos.counters, novel=pos.novel))
        themes.append(CTheme(key=theme.key, title=theme.title, question=theme.question, positions=new_positions))
    new_facts = [CFact(statement=f.statement, contribution_ids=expand_ids(f.contribution_ids), status=f.status,
                       disputed_by=expand_ids(f.disputed_by)) for f in output.facts]
    participants = [p for part in partials for p in part.participants]
    seen: set[str] = set()
    merged_participants = []
    for p in participants:
        if p.author_key not in seen:
            seen.add(p.author_key)
            merged_participants.append(p)
    noise = [i for part in partials for i in part.noise_contribution_ids] + list(output.noise_contribution_ids)
    exchange_ids = list(dict.fromkeys([i for part in partials for i in part.exchange_ids] + output.exchange_ids))
    notes = list(dict.fromkeys([n for part in partials for n in part.content_notes] + output.content_notes))
    return ConsolidationOutput(thread_type=output.thread_type, question=output.question, themes=themes,
                               facts=new_facts, participants=merged_participants or output.participants,
                               exchange_ids=exchange_ids, noise_contribution_ids=noise, content_notes=notes)
