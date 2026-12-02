"""Data models for analysis stages and the digest document.

Models prefixed with `X`, `C`, `W`, `S`, `J` and `R` are the structured outputs requested from
the analysis engine (extract, consolidate, write, script, judge, revise). They avoid dict
fields, recursion and defaults so their JSON schemas work with structured outputs: every
field is required, optional values are nullable. The remaining models are what code
stores and renders after validation.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

ContributionKind = Literal["claim", "fact_claim", "opinion", "experience", "advice", "question", "correction",
                           "agreement", "joke", "meta"]
Relation = Literal["answers", "supports", "opposes", "qualifies", "corrects", "asks", "jokes", "none"]
EvidenceType = Literal["link", "data", "personal_experience", "claimed_expertise", "example", "none"]
Tone = Literal["sincere", "sarcastic", "humorous", "hostile"]
Confidence = Literal["high", "medium", "low"]
ThreadType = Literal["advice", "recommendation", "debate", "judgment", "expert_qa", "stories", "news", "ama",
                     "megathread", "other"]
ExchangeOutcome = Literal["conceded", "unresolved", "agreed_to_disagree", "derailed", "resolved"]
FactStatus = Literal["uncontested", "disputed", "corrected", "mixed"]
PointKind = Literal["fact_claim", "opinion", "experience", "advice", "question", "correction", "summary", "verdict",
                    "answer"]
SectionKind = Literal["overview", "theme", "facts", "minority", "exchanges", "op_updates", "participants",
                      "verdicts", "whats_new", "wrap_up"]
Speaker = Literal["narrator", "host_a", "host_b"]
JudgeLabel = Literal["supported", "partially_supported", "unsupported", "misattributed", "stance_error",
                     "overstated", "lost_hedge"]

# ============================================================== engine outputs
# ------------------------------------------------------------------- extract


class XEvidence(BaseModel):
    type: EvidenceType
    detail: str | None = Field(description="Short description of the evidence, e.g. 'links a Vanguard study', or null.")


class XContribution(BaseModel):
    comment_id: str = Field(description="The id of the comment this contribution comes from, or 'post'.")
    kind: ContributionKind
    summary: str = Field(description=(
        "One neutral sentence in the third person ('The commenter argues...'). Keep the author's hedges and "
        "certainty level. Never use usernames or author keys."))
    target: str = Field(description="What it responds to: 'post' or the id of the comment it replies to.")
    relation: Relation
    evidence: XEvidence
    quote: str | None = Field(description=(
        "An exact, verbatim substring of the comment's own words (not text inside <quoting_parent>), at most 25 "
        "words, or null."))
    tone: Tone
    self_described_expertise: str | None = Field(description=(
        "Expertise the author claims for themselves in this comment, e.g. 'says they are a nurse', or null."))
    confidence: Confidence = Field(description="How confident you are in this reading of the comment.")
    stance: str | None = Field(description=(
        "A short stance tag shared by contributions that take the same side, e.g. 'NTA', 'invest', 'pay off', "
        "or null."))


class XExchange(BaseModel):
    comment_ids: list[str]
    participants: list[str] = Field(description="Author keys of the people in the exchange.")
    crux: str = Field(description="One sentence: what the disagreement is really about.")
    outcome: ExchangeOutcome


class ExtractionOutput(BaseModel):
    contributions: list[XContribution]
    exchanges: list[XExchange]
    noise_comment_ids: list[str] = Field(description="Ids of comments with no substantive content.")


# --------------------------------------------------------------- consolidate
class CVariant(BaseModel):
    statement: str
    contribution_ids: list[str]


class CPosition(BaseModel):
    key: str = Field(description="A short key unique in this output, e.g. 'p1'.")
    label: str = Field(description="A 2-6 word label.")
    statement: str = Field(description="One neutral sentence stating the position.")
    contribution_ids: list[str]
    variants: list[CVariant]
    counters: list[str] = Field(description="Keys of positions that directly oppose this one.")
    novel: bool = Field(description="True for a distinctive perspective worth keeping even if few people hold it.")


class CTheme(BaseModel):
    key: str = Field(description="A short key unique in this output, e.g. 't1'.")
    title: str
    question: str | None = Field(description="The question this theme answers, or null.")
    positions: list[CPosition]


class CFact(BaseModel):
    statement: str = Field(description="The factual claim, stated neutrally as a claim, not as truth.")
    contribution_ids: list[str] = Field(description="Contributions that make this claim.")
    status: FactStatus
    disputed_by: list[str] = Field(description="Contribution ids that dispute or correct the claim.")


class CParticipant(BaseModel):
    author_key: str
    summary: str = Field(description="What this person argued across their comments, in one or two sentences.")
    contribution_ids: list[str]
    changed_mind: bool


class ConsolidationOutput(BaseModel):
    thread_type: ThreadType
    question: str = Field(description="One neutral sentence: what the thread is about or asks.")
    themes: list[CTheme]
    facts: list[CFact]
    participants: list[CParticipant]
    exchange_ids: list[str] = Field(description="Ids of notable exchanges worth mentioning.")
    noise_contribution_ids: list[str] = Field(description="Contributions that belong in no position: jokes, meta.")
    content_notes: list[str] = Field(description="Sensitive topics a listener should be warned about, if any.")


# --------------------------------------------------------------------- write
class WSentence(BaseModel):
    text: str = Field(description=(
        "The sentence. Refer to people only with {{who:KEY}} placeholders and to support levels only with "
        "{{support:POSITION_ID}} placeholders."))
    cites: list[str] = Field(description="Contribution ids that support this sentence.")
    signpost: bool = Field(description="True only for structure sentences with no claims, e.g. 'Three camps emerged.'")


class WSubPoint(BaseModel):
    relation: Literal["variant", "dispute", "support", "correction", "answer"]
    kind: PointKind
    sentences: list[WSentence]
    quote_from: str | None = Field(description="A contribution id whose verified quote should be shown, or null.")


class WPoint(BaseModel):
    kind: PointKind
    position_id: str | None
    sentences: list[WSentence]
    quote_from: str | None = Field(description="A contribution id whose verified quote should be shown, or null.")
    sub_points: list[WSubPoint]


class WSection(BaseModel):
    outline_id: str = Field(description="The id of the outline section this implements.")
    title: str
    intro: list[WSentence]
    points: list[WPoint]


class DigestOutput(BaseModel):
    tldr: list[WSentence]
    sections: list[WSection]


class SSegment(BaseModel):
    speaker: Speaker
    sentences: list[WSentence]


class SChapter(BaseModel):
    title: str
    section_ids: list[str] = Field(description="Ids of the digest sections this chapter covers.")
    segments: list[SSegment]


class ScriptOutput(BaseModel):
    chapters: list[SChapter]


# --------------------------------------------------------------------- judge
class JVerdict(BaseModel):
    sentence_id: str
    label: JudgeLabel
    reason: str = Field(description="One short sentence explaining the label.")


class JudgeOutput(BaseModel):
    verdicts: list[JVerdict]


class RSentence(BaseModel):
    sentence_id: str
    action: Literal["rewrite", "drop"]
    text: str | None
    cites: list[str]


class ReviseOutput(BaseModel):
    sentences: list[RSentence]


# ============================================================ stored analysis
class Contribution(BaseModel):
    id: str
    comment_id: str
    author_key: str
    kind: ContributionKind
    summary: str
    target: str = "post"
    relation: Relation = "none"
    evidence_type: EvidenceType = "none"
    evidence_detail: str | None = None
    quote: str | None = None
    tone: Tone = "sincere"
    expertise: str | None = None
    confidence: Confidence = "medium"
    stance: str | None = None
    score: int | None = None
    depth: int = 0
    is_op: bool = False
    is_update: bool = False
    created_utc: float | None = None
    chunk: str | None = None
    generated: bool = False  # created by code (e.g. "This." replies counted as agreement)


class Exchange(BaseModel):
    id: str
    comment_ids: list[str]
    participants: list[str]
    crux: str
    outcome: ExchangeOutcome


class PositionStats(BaseModel):
    authors: int = 0
    comments: int = 0
    contributions: int = 0
    total_score: int = 0
    max_score: int = 0
    top_level_authors: int = 0
    theme_share: float = 0.0
    thread_share: float = 0.0
    op_engagement: Literal["op_position", "agreed", "pushed_back", "asked", "none"] = "none"
    earliest_utc: float | None = None
    weight: float = 0.0
    phrase: str = ""
    count_phrase: str = ""


class Variant(BaseModel):
    id: str
    statement: str
    contribution_ids: list[str]


class Position(BaseModel):
    id: str
    theme_id: str
    label: str
    statement: str
    contribution_ids: list[str]
    variants: list[Variant] = Field(default_factory=list)
    counters: list[str] = Field(default_factory=list)
    novel: bool = False
    minority: bool = False
    stats: PositionStats = Field(default_factory=PositionStats)
    rank: int = 0
    selected: bool = True


class Theme(BaseModel):
    id: str
    title: str
    question: str | None = None
    position_ids: list[str]
    authors: int = 0
    shape: Literal["single", "consensus", "lopsided", "split"] = "single"


class Fact(BaseModel):
    id: str
    statement: str
    contribution_ids: list[str]
    status: FactStatus = "uncontested"
    disputed_by: list[str] = Field(default_factory=list)
    sources: list[str] = Field(default_factory=list)  # link domains given by the cited comments
    high_stakes: bool = False


class Participant(BaseModel):
    author_key: str
    summary: str
    contribution_ids: list[str]
    changed_mind: bool = False
    roles: list[str] = Field(default_factory=list)  # "op", "most_active", "most_upvoted"


class AnalysisCoverage(BaseModel):
    comments_total: int = 0
    comments_selected: int = 0
    comments_skipped_budget: int = 0
    comments_noise: int = 0
    comments_extracted: int = 0
    comments_failed: int = 0
    chunks: int = 0
    contributions: int = 0


class Analysis(BaseModel):
    snapshot_id: str
    engine: str
    thread_type: ThreadType = "other"
    question: str = ""
    themes: list[Theme] = Field(default_factory=list)
    positions: dict[str, Position] = Field(default_factory=dict)
    facts: list[Fact] = Field(default_factory=list)
    participants: list[Participant] = Field(default_factory=list)
    exchanges: list[Exchange] = Field(default_factory=list)
    contributions: dict[str, Contribution] = Field(default_factory=dict)
    noise_ids: list[str] = Field(default_factory=list)
    unassigned_ids: list[str] = Field(default_factory=list)
    verdict_tally: dict[str, int] | None = None
    op_update_ids: list[str] = Field(default_factory=list)
    content_notes: list[str] = Field(default_factory=list)
    coverage: AnalysisCoverage = Field(default_factory=AnalysisCoverage)
    distinct_authors: int = 0
    warnings: list[str] = Field(default_factory=list)


# ============================================================== digest document
class Flag(BaseModel):
    code: str
    severity: Literal["error", "warning", "info"]
    message: str
    source: Literal["check", "judge", "user"] = "check"


class Sentence(BaseModel):
    id: str
    text: str
    cites: list[str] = Field(default_factory=list)
    signpost: bool = False
    generated: bool = False  # written by code (intro, coverage), not the writer
    edited: bool = False
    flags: list[Flag] = Field(default_factory=list)
    verdict: JudgeLabel | None = None


class Point(BaseModel):
    id: str
    kind: PointKind
    relation: Literal["main", "variant", "dispute", "support", "correction", "answer"] = "main"
    position_id: str | None = None
    sentences: list[Sentence]
    quote_from: str | None = None
    sub_points: list["Point"] = Field(default_factory=list)


class Section(BaseModel):
    id: str
    kind: SectionKind
    title: str
    intro: list[Sentence] = Field(default_factory=list)
    points: list[Point] = Field(default_factory=list)
    position_ids: list[str] = Field(default_factory=list)
    stats_line: str | None = None
    confidence: Literal["high", "medium", "low"] | None = None
    locked: bool = False
    hidden: bool = False


class ScriptSegment(BaseModel):
    id: str
    speaker: Speaker = "narrator"
    sentences: list[Sentence]


class ScriptChapter(BaseModel):
    id: str
    title: str
    section_ids: list[str] = Field(default_factory=list)
    segments: list[ScriptSegment]
    generated: bool = False


class Script(BaseModel):
    style: Literal["narrator", "two_hosts"] = "narrator"
    chapters: list[ScriptChapter]
    stale: bool = False
    word_count: int = 0
    target_words: int = 0


class SourceRef(BaseModel):
    id: str  # contribution id
    comment_id: str
    author_key: str
    kind: str
    summary: str
    quote: str | None = None
    excerpt: str = ""
    score: int | None = None
    url: str
    created_utc: float | None = None
    is_op: bool = False
    depth: int = 0
    expertise: str | None = None
    evidence: str | None = None


class AuthorRef(BaseModel):
    key: str
    username: str
    is_op: bool = False
    speakable: str | None = None
    descriptor: str | None = None  # e.g. "a commenter who says they're a nurse"
    main: bool = False  # named in audio under the "main participants" setting
    url: str | None = None


class PositionRef(BaseModel):
    id: str
    label: str
    statement: str
    phrase: str
    count_phrase: str
    authors: int
    minority: bool = False
    theme_id: str = ""


class Verification(BaseModel):
    checked_at: str
    judge: str = "skipped"
    sentences_checked: int = 0
    errors: int = 0
    warnings: int = 0
    unsupported: int = 0
    revised: int = 0
    dropped: int = 0
    whole_digest: list[Flag] = Field(default_factory=list)
    hold_audio: bool = False
    summary: str = ""


class ThreadMeta(BaseModel):
    post_id: str
    title: str
    subreddit: str
    url: str
    author: str
    created_utc: float | None = None
    captured_at: str
    num_comments: int | None = None
    flair: str | None = None
    is_self: bool = True
    link_domain: str | None = None
    nsfw: bool = False
    locked: bool = False
    archived: bool = False


class CostInfo(BaseModel):
    usd: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    calls: int = 0
    cached_calls: int = 0
    by_stage: dict[str, float] = Field(default_factory=dict)


class DigestDoc(BaseModel):
    format: str = "reddit-listener.digest.v1"
    snapshot_id: str
    thread: ThreadMeta
    options: dict
    engine: str
    thread_type: str
    question: str
    tldr: list[Sentence] = Field(default_factory=list)
    sections: list[Section] = Field(default_factory=list)
    script: Script | None = None
    coverage_note: str = ""
    coverage: dict = Field(default_factory=dict)
    sources: dict[str, SourceRef] = Field(default_factory=dict)
    authors: dict[str, AuthorRef] = Field(default_factory=dict)
    positions: dict[str, PositionRef] = Field(default_factory=dict)
    verdict_tally: dict[str, int] | None = None
    content_notes: list[str] = Field(default_factory=list)
    verification: Verification | None = None
    cost: CostInfo = Field(default_factory=CostInfo)
    created_at: str
    previous_snapshot_id: str | None = None
    analysis_key: str = ""  # artifact-cache key of the Analysis behind this digest (for regeneration)
    new_contribution_ids: list[str] = Field(default_factory=list)  # posted since the previous capture

    def all_sentences(self, *, include_script: bool = True):
        """Yield (location, sentence) for every sentence in the digest (and script)."""
        for s in self.tldr:
            yield "tldr", s
        for section in self.sections:
            for s in section.intro:
                yield section.id, s
            stack = list(section.points)
            while stack:
                point = stack.pop(0)
                for s in point.sentences:
                    yield section.id, s
                stack[0:0] = point.sub_points
        if include_script and self.script:
            for chapter in self.script.chapters:
                for segment in chapter.segments:
                    for s in segment.sentences:
                        yield f"script:{chapter.id}", s
