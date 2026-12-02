"""An offline, deterministic engine that implements every stage with rules instead of a model.

It needs no API key, costs nothing, and is what the tests use. Because it can't paraphrase,
it quotes commenters' own words (verified verbatim) instead of summarizing them, and the
digest says so. Quality is well below the Claude engine, but the output has the same
structure and is fully attributed, so every downstream feature (review, editing, audio,
the feed) works without a key.
"""

from __future__ import annotations

import re

from listener.llm.base import (ConsolidateRequest, Engine, ExtractRequest, MergeRequest, ScriptRequest,
                               SectionRequest, Usage, WriteRequest)
from listener.llm.text import TfIdf, cosine, sentences
from listener.pipeline.outline import OutlineSection
from listener.pipeline.render import PLACEHOLDER_RE
from listener.pipeline.stats import edited_verdict, find_verdict
from listener.reddit.markdown import strip_spans
from listener.schemas import (CFact, ConsolidationOutput, Contribution, CPosition, CTheme, DigestOutput,
                              ExtractionOutput, SChapter, ScriptOutput, SSegment, WPoint, WSection, WSentence,
                              WSubPoint, XContribution, XEvidence, XExchange)
from listener.snapshot import ThreadSnapshot

HEURISTIC_VERSION = "3"
VERDICTS = ("NTA", "YTA", "ESH", "NAH", "INFO")
VERDICT_NAMES = {"NTA": "not the A-hole", "YTA": "you're the A-hole", "ESH": "everyone sucks here",
                 "NAH": "no A-holes here", "INFO": "more information needed"}
SIMILARITY_MERGE = 0.34  # seeds this similar (TF-IDF cosine) become one position
SIMILARITY_THEME = 0.22  # positions this similar share a theme

_VERDICT_RE = re.compile(r"\b(NTA|YTA|ESH|NAH|INFO|YWBTA|YWNBTA)\b")
_CORRECTION_RE = re.compile(r"^(actually|that's not (?:true|right|how)|thats not|this is (?:wrong|false|incorrect|"
                            r"outdated)|wrong|false|not true|incorrect|no,? (?:that|it|this|they)|small correction|"
                            r"correction|(?:that|this|it) (?:stopped being|is no longer|isn't|is not|was never) "
                            r"(?:true|the case|right|accurate))\b", re.I)
_ADVICE_RE = re.compile(r"\b(you should|you shouldn't|you need to|i'?d recommend|i recommend|i would recommend|"
                        r"i'd suggest|i suggest|make sure|consider|go with|look into|stick with|avoid|don't|"
                        r"do not|never|always|try)\b", re.I)
_EXPERIENCE_RE = re.compile(r"\b(i had|i was|i did|i've been|i have been|i went|i got|happened to me|"
                            r"my (?:wife|husband|mom|mum|dad|son|daughter|kid|boss|friend|sister|brother|partner|"
                            r"family|grandma|grandpa)|when i|in my experience|i used to|we had|i once|i worked|"
                            r"i interviewed|i spent|last (?:year|month|week))\b", re.I)
_FACT_RE = re.compile(r"(\d|%|\[link:|\baccording to\b|\bstud(?:y|ies)\b|\bresearch\b|\bdata\b|\bstatistic|"
                      r"\bhistorically\b|\bon average\b|\bthe law\b|\billegal\b|\bin \d{4}\b)", re.I)
_OPINION_RE = re.compile(r"\b(i think|i believe|imo|imho|in my opinion|honestly|i feel|personally|seems|should|"
                         r"better|worse|best|worst|overrated|underrated|nta|yta|esh|nah)\b", re.I)
_AGREE_START_RE = re.compile(r"^(yes\b|yep\b|yeah\b|agreed\b|exactly\b|this(?:[.!,]|$)|true[.!,]|right[.!,]|"
                             r"same\b|absolutely\b|100%|good point|fair point|great point|definitely\b|"
                             r"totally agree|i agree|seconding|came here to say)", re.I)
_DISAGREE_START_RE = re.compile(r"^(no\b|nope|nah\b|wrong|disagree|i disagree|hard disagree|not really|not true|"
                                r"that's not|thats not|eh\b|um\b|uh\b|lol no|i don't think|i dont think|"
                                r"respectfully)", re.I)
_QUALIFY_START_RE = re.compile(r"^(but|except|unless|although|however|that said|depends|it depends|only if)\b",
                               re.I)
# "X is valid, but…": a concession followed by an objection.
_CONCEDE_BUT_RE = re.compile(r"\b(valid|fair|true|sure|i get (?:that|it)|i see|i understand|technically|nice|ok|okay)"
                             r"\b[^.!?]{0,40}\bbut\b", re.I)
_NEGATION_RE = re.compile(r"\b(not|never|no longer|isn't|aren't|wasn't|weren't|don't|doesn't|didn't|won't|can't|"
                          r"cannot|shouldn't|wouldn't)\b|n't\b", re.I)
_FACT_CUE_RE = re.compile(r"\b(according to|historically|on average|stud(?:y|ies)|research|data|statistic|percent|"
                          r"the law|illegal|legally|in \d{4}|records?|source|documented|average[ds]?)\b", re.I)
_CLAUSE_RE = re.compile(r"[,;:—–]\s+|\s+-\s+|\s+(?:because|so|and then)\s+", re.I)
ANSWER_THEME_TITLES = {"advice": "The main answers", "recommendation": "The recommendations",
                       "expert_qa": "The answers", "other": "The main replies", "news": "Reactions",
                       "debate": "The arguments", "stories": "The stories"}
ANSWER_THEME_MAX = 6  # top-level answers grouped into the main theme
_SARCASM_RE = re.compile(r"/s\b|\b(oh sure|yeah,? because|yeah right|what could (?:possibly )?go wrong|"
                         r"sure,? jan|great idea|real genius|wow,? (?:such|what a)|because that always works)\b", re.I)
_HUMOR_RE = re.compile(r"\b(lol|lmao|lmfao|haha+|rofl|/j)\b|😂|🤣|💀|😭|😆|😅|🙃|🤡", re.I)
_HOSTILE_RE = re.compile(r"\b(idiot|moron|stupid|dumbass|pathetic|clown|braindead|shut up|loser)\b", re.I)
_CONCEDE_RE = re.compile(r"\b(fair point|you'?re right|you are right|good point|i stand corrected|i concede|"
                         r"changed my (?:mind|view)|you'?ve convinced me|Δ|!delta|ok,? i see|point taken|"
                         r"didn'?t think of (?:it|that))", re.I)
# Self-described credentials and backgrounds ("ER nurse here", "I'm a CFP", "I work in HR").
_ROLE_NOUNS = (
    r"nurse|doctor|physician|surgeon|lawyer|attorney|paralegal|planner|cfp|cpa|advisor|adviser|engineer|teacher|"
    r"professor|historian|developer|dev|programmer|accountant|pharmacist|paramedic|emt|therapist|psychologist|"
    r"psychiatrist|counselor|social worker|scientist|researcher|economist|mechanic|electrician|plumber|carpenter|"
    r"roofer|welder|contractor|installer|technician|tech|auditor|inspector|pilot|police officer|cop|firefighter|"
    r"veterinarian|dentist|hygienist|realtor|broker|banker|recruiter|librarian|archivist|maintainer|manager|"
    r"lead|director|consultant|analyst|designer|architect|chef|cook|baker|barista|bartender|farmer|gardener|"
    r"volunteer|keeper|driver|trucker|landlord|candidate|student|resident|intern|clerk|owner|founder|"
    r"translator|editor|journalist|reporter|actuary|underwriter|adjuster|dietitian|nutritionist|trainer|coach|"
    r"midwife|optometrist|radiologist|specialist|officer|veteran"
)
_MODS = r"(?:(?!(?:of|the|my|your|his|her|their|to|for|with|like|and|or|in|at|on)\b)[\w'-]+\s+){0,3}"
_RELATIVE = (r"cousin|brother|sister|mom|dad|mother|father|wife|husband|partner|friend|uncle|aunt|grandfather|"
             r"grandmother|grandpa|grandma|son|daughter|roommate|neighbou?r|buddy|boss|coworker|co-worker")
_EXPERTISE_PATTERNS = [
    (re.compile(rf"\b(?:i'?m|i am)\s+(?:an?\s+)({_MODS}(?:{_ROLE_NOUNS}))\b", re.I), "says they're {a}"),
    (re.compile(rf"(?:^|[.!?,;(]\s*)as\s+(?:an?\s+)({_MODS}(?:{_ROLE_NOUNS}))\b", re.I | re.M), "says they're {a}"),
    (re.compile(rf"\bi\s+(?:work|have worked|'ve worked|worked)\s+as\s+(?:an?\s+)({_MODS}[\w-]+)", re.I),
     "says they work as {a}"),
    (re.compile(rf"\bi(?:'ve| have) been\s+(?:an?\s+)({_MODS}(?:{_ROLE_NOUNS}))s?\s+for\b", re.I), "says they're {a}"),
    (re.compile(r"\bi work in\s+((?:an?\s+)?[A-Za-z&/-]+(?:\s+[A-Za-z&/-]+){0,2}?)"
                r"(?=\s*[,.;:!?)]|\s+(?:and|but|so|for|at|with|where)\b|$)", re.I), "says they work in {}"),
    (re.compile(r"\bi(?:'ve| have)\s+((?:managed|run|taught|trained|hired|supervised|led|worked with)\s+"
                r"(?:[\w-]+\s+){1,4}?for\s+(?:\d+|a|an|one|two|three|four|five|six|seven|eight|nine|ten|"
                r"\w+teen|twenty|thirty)\s+(?:years?|decades?))", re.I), "says they've {}"),
    (re.compile(r"\bi\s+(?:also\s+)?own\s+(an?\s+(?:[\w-]+\s+){0,2}?(?:shop|store|business|restaurant|cafe|café|bar|"
                r"bakery|company|salon|practice|firm|farm|clinic|rental|duplex|franchise))\b", re.I),
     "says they own {}"),
    (re.compile(rf"\bi was\s+(?:one of the|an?)\s+({_MODS}(?:{_ROLE_NOUNS}))s?\b", re.I), "says they were {a}"),
    (re.compile(r"\bi maintain\s+((?:an?|the|two|three|several|some|a few)\s+(?:[\w.-]+\s+){0,3}?(?:plugin|library|"
                r"package|project|tool|module|extension|app|repo|fork|crate|framework)s?)\b", re.I),
     "says they maintain {}"),
    (re.compile(r"\bi\s+((?:write|review|teach|build|design|repair|fix|install|inspect|audit|run|coach|train)\s+"
                r"[\w-]+(?:\s+[\w-]+){0,2}?\s+for\s+(?:a living|(?:an?|the)\s+[\w-]+))", re.I), "says they {}"),
    (re.compile(rf"\bmy\s+({_RELATIVE})(?:'s|’s|\s+is|\s+was)\s+(?:an?\s+)({_MODS}(?:{_ROLE_NOUNS}))\b", re.I),
     "says their {rel} {verb} {a}"),
]
_HERE_RE = re.compile(r"^\s*(?:an?\s+)?((?:[A-Za-z][\w'’/&.-]*\s+){0,6}?[A-Za-z][\w'’/&.-]*)\s+here\b"
                      r"(?=\s*(?:[,.;:!(—–-]|$))")
_HERE_STOP = {"same", "me", "you", "i", "it", "this", "that", "the", "there", "click", "look", "see", "read", "go",
              "come", "right", "over", "out", "in", "up", "down", "from", "op", "edit", "update", "also", "nothing",
              "everything", "something", "anyone", "someone", "link", "source", "more", "info", "details", "answer",
              "problem", "question", "thread", "post", "comment", "lurker", "long", "long-time", "longtime", "new",
              "just", "not", "so", "and", "but", "or", "because", "if", "when", "what", "why", "how", "who",
              "where", "hi", "hello", "hey", "fellow", "first", "late", "glad", "happy", "sorry", "stuck", "context",
              "background", "disclaimer", "tldr", "tl;dr", "ok", "okay", "yes", "no", "well", "all", "everyone"}
_HERE_VERBS = {"is", "are", "was", "were", "am", "be", "been", "i", "you", "it", "we", "they", "he", "she", "get",
               "got", "have", "has", "had", "do", "does", "did", "can", "will", "would", "should", "could", "put",
               "posted", "said", "start", "starts", "stop", "stops", "ends", "lives", "comes"}
_SENSITIVE = {
    "self-harm or suicide": r"\b(suicid|self[- ]harm|kill myself)",
    "abuse": r"\b(abus(?:e|ive)|assault)",
    "death or grief": r"\b(passed away|funeral|grief|died)\b",
    "medical emergencies": r"\b(overdose|seizure|heart attack|stroke|anaphyla)",
    "drug use": r"\b(cocaine|heroin|meth|fentanyl)\b",
}
VERB = {"fact_claim": "claims", "opinion": "argues", "experience": "shares", "advice": "recommends",
        "question": "asks", "correction": "corrects this", "agreement": "agrees", "joke": "jokes", "meta": "notes",
        "claim": "says"}
POINT_KIND = {"fact_claim": "fact_claim", "opinion": "opinion", "experience": "experience", "advice": "advice",
              "question": "question", "correction": "correction", "agreement": "opinion", "joke": "opinion",
              "meta": "summary", "claim": "opinion"}
QUOTE_VERB = {"advice": "recommended", "experience": "shared", "fact_claim": "said", "question": "asked",
              "correction": "said"}


def _words(text: str) -> int:
    return len(text.split())


def _limit(text: str, n: int = 25) -> str:
    words = text.split()
    return " ".join(words[:n]).rstrip(",;:—-") if len(words) > n else " ".join(words)


def _spoken_words(text: str) -> int:
    """Rough spoken length of a sentence: each placeholder renders as about three words."""
    return len(PLACEHOLDER_RE.sub(" x x x ", text).split())


# ======================================================================== engine
class HeuristicEngine(Engine):
    name = "heuristic"
    supports_judge = False
    supports_batch = False
    deterministic = True
    consolidation_group_limit = None

    def identity(self, stage: str) -> dict:
        return {"engine": "heuristic", "version": HEURISTIC_VERSION}

    # --------------------------------------------------------------- extract
    def extract(self, req: ExtractRequest):
        snap, chunk = req.snapshot, req.chunk
        judgment = req.thread_type_hint == "judgment"
        contributions: list[XContribution] = []
        noise: list[str] = []
        if chunk.includes_post:
            contributions += self._post_contributions(snap)
        for cid in chunk.comment_ids:
            comment = snap.comments[cid]
            if not comment.has_content:
                continue
            own = strip_spans(comment.text, comment.quote_spans)
            picked = self._key_sentences(own)
            if not picked:
                noise.append(cid)
                continue
            expertise = _expertise(own)
            stance = None
            if judgment:
                stance = find_verdict(own, window=200)
                if stance:
                    if "/s" in own.lower() and stance in ("NTA", "YTA"):
                        stance = "YTA" if stance == "NTA" else "NTA"
                stance = edited_verdict(comment) or stance
            tone = "sincere"
            if _SARCASM_RE.search(own):
                tone = "sarcastic"
            elif _HOSTILE_RE.search(own):
                tone = "hostile"
            elif _HUMOR_RE.search(own) and _words(own) < 25:
                tone = "humorous"
            lead = next((own[s:e] for s, e in sentences(own)), own).strip()
            relation = _relation(lead, comment.depth, _classify(lead, comment.depth),
                                 quotes_parent=bool(comment.quote_spans))
            for n, sentence in enumerate(picked):
                kind = _classify(sentence, comment.depth)
                if tone == "humorous" and kind in ("opinion", "claim"):
                    kind = "joke"
                quote = _limit(sentence)
                summary = f"{VERB[kind].capitalize()}: “{quote}{'…' if quote != sentence else ''}”"
                contributions.append(XContribution(
                    comment_id=cid, kind=kind, summary=summary, target=comment.parent_id or "post",
                    relation="jokes" if kind == "joke" and comment.depth else relation,
                    evidence=_evidence(sentence, own, kind, expertise), quote=quote, tone=tone,
                    self_described_expertise=expertise if n == 0 else None,
                    confidence="low" if tone == "sarcastic" else "medium", stance=stance))
        exchanges = self._exchanges(snap, chunk.comment_ids)
        return ExtractionOutput(contributions=contributions, exchanges=exchanges, noise_comment_ids=noise), \
            Usage(note="heuristic")

    def _post_contributions(self, snap: ThreadSnapshot) -> list[XContribution]:
        post = snap.post
        out: list[XContribution] = []
        body = [(" ".join(post.text[s:e].split()), any(us <= s < ue for us, ue in post.update_spans))
                for s, e in sentences(post.text)]
        title = " ".join(post.title.split())
        question = title if title.endswith("?") else next(
            (t for t, upd in body if t.endswith("?") and not upd and _words(t) >= 3), None)
        if question:
            q = _limit(question)
            out.append(_post_item("question", f"Asks: “{q}”", q))
        informative = [(n, t) for n, (t, upd) in enumerate(body)
                       if not upd and not t.endswith("?") and _words(t) >= 5]
        best = sorted(informative, key=lambda nt: (-bool(re.search(r"\d", nt[1])), -min(_words(nt[1]), 30)))[:2]
        for _, text in sorted(best):
            q = _limit(text)
            out.append(_post_item("claim", f"Explains: “{q}”", q))
        if not body and post.link_summary:
            for s, e in sentences(post.link_summary)[:1]:
                q = _limit(post.link_summary[s:e])
                out.append(_post_item("claim", f"Shares a link about: “{q}”", q))
        for text, upd in body:
            if upd:
                q = _limit(re.sub(r"^\s*(?:edit|update|eta)[^:]*:\s*", "", text, flags=re.I))
                if _words(q) >= 3:
                    out.append(_post_item("claim", f"Adds in an update: “{q}”", q))
        out = out[:4]
        if out:
            out[0].self_described_expertise = _expertise(post.text)
        return out

    @staticmethod
    def _key_sentences(own: str) -> list[str]:
        cands = []
        for i, (s, e) in enumerate(sentences(own)):
            text = " ".join(own[s:e].split())
            words = _words(text)
            if words < 3:
                continue
            score = min(words, 30) / 30.0
            if re.search(r"\d|%|\$", text):
                score += 0.6
            if "[link:" in text:
                score += 0.5
            if re.search(r"\b(because|should|recommend|worth|means|since|so that|the reason)\b", text, re.I):
                score += 0.4
            if i == 0:
                score += 0.3
            if text.endswith("?"):
                score -= 0.3
            cands.append((score, i, text))
        if not cands:
            return []
        total = _words(own)
        n = 1 if total < 120 else 2 if total < 300 else 3
        best = sorted(cands, key=lambda c: (-c[0], c[1]))[:n]
        return [text for _, _, text in sorted(best, key=lambda c: c[1])]

    @staticmethod
    def _exchanges(snap: ThreadSnapshot, ids: list[str]) -> list[XExchange]:
        """Back-and-forths: chains of at least three replies alternating between two people."""
        out: list[XExchange] = []
        seen: set[str] = set()
        for cid in ids:
            c = snap.comments[cid]
            if cid in seen or not c.has_content or not c.children:
                continue
            chain, authors, current = [cid], [c.author_key], c
            while len(chain) < 8:
                replies = [snap.comments[ch] for ch in current.children
                           if ch in snap.comments and snap.comments[ch].has_content]
                nxt = next((r for r in replies if r.author_key != current.author_key
                            and (len(authors) < 2 or r.author_key == authors[-2])), None)
                if nxt is None:
                    break
                chain.append(nxt.id)
                authors.append(nxt.author_key)
                current = nxt
            if len(chain) < 3:
                continue
            second = snap.comments[chain[1]].text.strip()
            if not (_DISAGREE_START_RE.match(second) or _CORRECTION_RE.match(second)
                    or _QUALIFY_START_RE.match(second)):
                continue
            seen.update(chain)
            later = " ".join(snap.comments[x].text for x in chain[2:])
            root_own = strip_spans(c.text, c.quote_spans)
            first_sentence = next((root_own[s:e] for s, e in sentences(root_own)), root_own)
            out.append(XExchange(comment_ids=chain, participants=list(dict.fromkeys(authors)),
                                 crux=_limit(first_sentence, 20),
                                 outcome="conceded" if _CONCEDE_RE.search(later) else "unresolved"))
        return out

    # ----------------------------------------------------------- consolidate
    def consolidate(self, req: ConsolidateRequest):
        snap = req.snapshot
        contribs = [c for c in req.contributions if not c.generated]
        by_id = {c.id: c for c in contribs}
        by_comment: dict[str, list[Contribution]] = {}
        for c in contribs:
            by_comment.setdefault(c.comment_id, []).append(c)
        judgment = req.thread_type_hint == "judgment"
        ama = req.thread_type_hint == "ama"
        noise: list[str] = []

        # 1. Seeds: a top-level comment and the replies that side with it. Push-back starts a new seed.
        seeds: list[dict] = []
        seed_of: dict[str, int] = {}
        counters: set[tuple[int, int]] = set()

        def new_seed(c: Contribution) -> int:
            seeds.append({"members": [c.id], "stance": c.stance if judgment else None})
            seed_of[c.id] = len(seeds) - 1
            return len(seeds) - 1

        def join(c: Contribution, idx: int) -> None:
            seeds[idx]["members"].append(c.id)
            seed_of[c.id] = idx

        def ancestor_seed(comment_id: str) -> int | None:
            same = [x for x in by_comment.get(comment_id, []) if x.id in seed_of]
            if same:
                return seed_of[same[0].id]
            for anc in reversed(snap.ancestors(comment_id)):
                for x in by_comment.get(anc.id, []):
                    if x.id in seed_of:
                        return seed_of[x.id]
            return None

        for c in sorted(contribs, key=lambda c: (c.depth, c.created_utc or 0, c.id)):
            if c.comment_id == "post":
                continue
            if c.kind in ("joke", "meta") or c.tone == "humorous":
                noise.append(c.id)
                continue
            parent = ancestor_seed(c.comment_id)
            if ama:
                if c.depth == 0 and c.kind == "question":
                    new_seed(c)
                elif parent is not None and c.is_op:
                    join(c, parent)
                else:
                    noise.append(c.id)
                continue
            if parent is None:
                if c.kind == "question" and not c.is_op:
                    noise.append(c.id)
                else:
                    new_seed(c)
            elif c.relation in ("opposes", "corrects"):
                idx = new_seed(c)
                counters.add((min(idx, parent), max(idx, parent)))
            elif c.kind == "question" and c.comment_id not in {by_id[m].comment_id for m in seeds[parent]["members"]}:
                noise.append(c.id)
            elif judgment and c.stance and seeds[parent]["stance"] and c.stance != seeds[parent]["stance"]:
                new_seed(c)
            elif (c.relation == "none" and c.kind in ("advice", "opinion", "experience", "claim", "fact_claim")
                  and _words(c.quote or "") >= 8 and not c.is_op):
                new_seed(c)  # a reply with its own point; similarity may still merge it back
            else:
                join(c, parent)
        top_level = {i for i, s in enumerate(seeds) if by_id[s["members"][0]].depth == 0}

        # 2. Merge seeds into positions: the same verdict, or similar wording, never across a counter.
        parent_of = list(range(len(seeds)))

        def find(i: int) -> int:
            while parent_of[i] != i:
                parent_of[i] = parent_of[parent_of[i]]
                i = parent_of[i]
            return i

        def conflict(ri: int, rj: int) -> bool:
            return any({find(a), find(b)} == {ri, rj} for a, b in counters)

        def union(i: int, j: int) -> None:
            ri, rj = find(i), find(j)
            if ri != rj:
                parent_of[max(ri, rj)] = min(ri, rj)

        texts = [" ".join(by_id[m].quote or by_id[m].summary for m in s["members"]) for s in seeds]
        tfidf = TfIdf(texts)
        if judgment:
            first_by_stance: dict[str, int] = {}
            for i, s in enumerate(seeds):
                if s["stance"] in VERDICTS:
                    if s["stance"] in first_by_stance and not conflict(find(first_by_stance[s["stance"]]), find(i)):
                        union(first_by_stance[s["stance"]], i)
                    else:
                        first_by_stance.setdefault(s["stance"], i)
        if len(seeds) > 1:
            sims = tfidf.matrix @ tfidf.matrix.T
            pairs = sorted(((float(sims[i, j]), i, j) for i in range(len(seeds)) for j in range(i + 1, len(seeds))),
                           key=lambda p: (-p[0], p[1], p[2]))
            for sim, i, j in pairs:
                if sim < SIMILARITY_MERGE:
                    break
                ri, rj = find(i), find(j)
                if ri == rj or conflict(ri, rj):
                    continue
                si, sj = seeds[ri]["stance"], seeds[rj]["stance"]
                if judgment and (si or sj) and si != sj:
                    continue
                union(i, j)
        groups: dict[int, list[int]] = {}
        for i in range(len(seeds)):
            groups.setdefault(find(i), []).append(i)
        members_of = {g: [m for i in idxs for m in seeds[i]["members"]] for g, idxs in groups.items()}
        group_counters = {(min(find(a), find(b)), max(find(a), find(b))) for a, b in counters if find(a) != find(b)}

        # 3. Themes: positions linked by a counter, or similar enough to be about the same thing.
        theme_of = {g: g for g in groups}

        def tfind(g: int) -> int:
            while theme_of[g] != g:
                g = theme_of[g]
            return g

        def tunion(a: int, b: int) -> None:
            ra, rb = tfind(a), tfind(b)
            if ra != rb:
                theme_of[max(ra, rb)] = min(ra, rb)

        def weight(g: int) -> tuple:
            authors = {by_id[m].author_key for m in members_of[g]}
            return (-len(authors), -sum(max(0, by_id[m].score or 0) for m in members_of[g]), g)

        for a, b in sorted(group_counters):
            tunion(a, b)
        keys = sorted(groups)
        answer_root = None
        if judgment:
            verdict_groups = [g for g in keys if seeds[g]["stance"] in VERDICTS]
            for g in verdict_groups[1:]:
                tunion(verdict_groups[0], g)
        elif len(keys) > 1:
            # Answers to OP (top-level comments, and replies making their own point) share one theme;
            # push-back joins the theme of what it pushes back on through the counter links above.
            countering = {max(pair) for pair in group_counters}  # the later seed is the reply
            answers = sorted((g for g in keys if set(groups[g]) & top_level or g not in countering),
                             key=weight)[:ANSWER_THEME_MAX]
            for g in answers[1:]:
                tunion(answers[0], g)
            answer_root = tfind(answers[0]) if len(answers) > 1 else None
            centroids = {g: tfidf.matrix[groups[g]].sum(axis=0) for g in keys}
            for x in range(len(keys)):
                for y in range(x + 1, len(keys)):
                    if cosine(centroids[keys[x]], centroids[keys[y]]) >= SIMILARITY_THEME:
                        tunion(keys[x], keys[y])
            answer_root = tfind(answer_root) if answer_root is not None else None

        key_of = {g: f"p{n}" for n, g in enumerate(keys, 1)}
        by_theme: dict[int, list[int]] = {}
        for g in keys:
            by_theme.setdefault(tfind(g), []).append(g)
        themes: list[CTheme] = []
        for t_index, root in enumerate(sorted(by_theme), 1):
            gs = sorted(by_theme[root], key=weight)
            positions = []
            for g in gs:
                rep = _representative([by_id[m] for m in members_of[g]])
                quote = rep.quote or rep.summary
                stance = seeds[g]["stance"]
                label = _label(quote)
                if judgment and stance in VERDICTS:
                    label = f"{stance} — {label}"
                positions.append(CPosition(
                    key=key_of[g], label=label, statement=f"{stance}: {quote}" if judgment and stance else quote,
                    contribution_ids=members_of[g], variants=[],
                    counters=[key_of[b if a == g else a] for a, b in sorted(group_counters) if g in (a, b)],
                    novel=False))
            if judgment and any(seeds[g]["stance"] in VERDICTS for g in gs):
                title = "The verdicts"
            elif root == answer_root:
                title = ANSWER_THEME_TITLES.get(req.thread_type_hint, "The main replies")
            else:
                title = f"“{_label_quote(positions[0])}”"
            themes.append(CTheme(key=f"t{t_index}", title=title, question=None, positions=positions))

        # 4. Facts: checkable claims (links, figures, "historically", "studies"...) and who disputed them.
        facts: list[CFact] = []
        candidates = [c for c in contribs if c.comment_id != "post" and c.comment_id in snap.comments and c.quote
                      and (c.evidence_type == "link" or c.kind == "correction"
                           or (c.kind == "fact_claim" and _checkable(c.quote)))]
        for c in sorted(candidates, key=lambda c: (-(c.score or 0), c.id))[:15]:
            disputers = [x for child in snap.comments[c.comment_id].children for x in by_comment.get(child, [])
                         if x.relation in ("opposes", "corrects")]
            corrected = any(x.kind == "correction" and x.evidence_type in ("link", "data") for x in disputers)
            facts.append(CFact(statement=f"Claims: “{c.quote}”", contribution_ids=[c.id],
                               status="corrected" if corrected else "disputed" if disputers else "uncontested",
                               disputed_by=[x.id for x in disputers]))

        text_all = " ".join([snap.post.title, snap.post.text] + [c.quote or "" for c in contribs]).lower()
        placed = {m for t in themes for p in t.positions for m in p.contribution_ids}
        output = ConsolidationOutput(
            thread_type=req.thread_type_hint, question=" ".join(snap.post.title.split()), themes=themes, facts=facts,
            participants=[],
            exchange_ids=[e.id for e in sorted(req.exchanges, key=lambda e: (e.outcome != "conceded", e.id))][:5],
            noise_contribution_ids=[n for n in noise if n not in placed],
            content_notes=[label for label, pattern in _SENSITIVE.items() if re.search(pattern, text_all)])
        return output, Usage(note="heuristic")

    def merge(self, req: MergeRequest):  # pragma: no cover - this engine never splits consolidation
        raise NotImplementedError("The offline engine consolidates in one pass.")

    # ----------------------------------------------------------------- write
    def write_digest(self, req: WriteRequest):
        a = req.analysis
        sections = [s for s in (self._section(req, sec, "") for sec in req.outline) if s.points or s.intro]
        tldr: list[WSentence] = []
        post_q = next((c for c in a.contributions.values() if c.comment_id == "post" and c.kind == "question"
                       and c.quote), None)
        if post_q:
            tldr.append(WSentence(text=f"{{{{who:OP}}}} asks: “{post_q.quote}”", cites=[post_q.id], signpost=False))
        ranked = [p for p in sorted(a.positions.values(), key=lambda p: p.rank) if p.selected and not p.minority]
        if ranked:
            top = ranked[0]
            counter = next((a.positions[c] for c in top.counters if c in a.positions and a.positions[c].selected),
                           None)
            if _clear_leader(ranked):
                tldr.append(WSentence(text=_end(f"The view with the most support, from {{{{support:{top.id}}}}}: "
                                                f"“{_label_quote(top)}”"), cites=_label_cites(a, top),
                                      signpost=False))
            else:
                other = counter or (ranked[1] if len(ranked) > 1 else None)
                text = f"No single view dominated; replies ranged from “{_label_quote(top)}”"
                cites = _label_cites(a, top)[:3]
                if other is not None:
                    text += f" to “{_label_quote(other)}”"
                    cites += [c for c in _label_cites(a, other)[:3] if c not in cites]
                tldr.append(WSentence(text=_end(text), cites=cites, signpost=False))
                counter = None
            if counter:
                tldr.append(WSentence(text=_end(f"Pushback came from {{{{count:{counter.id}}}}}: "
                                                f"“{_label_quote(counter)}”"),
                                      cites=_label_cites(a, counter), signpost=False))
        return DigestOutput(tldr=tldr, sections=sections), Usage(note="heuristic")

    def regenerate_section(self, req: SectionRequest):
        wreq = WriteRequest(snapshot=req.snapshot, analysis=req.analysis, outline=[req.outline], options=req.options,
                            doc=req.doc)
        return self._section(wreq, req.outline, req.instruction.lower()), Usage(note="heuristic")

    def _section(self, req: WriteRequest, sec: OutlineSection, instruction: str) -> WSection:
        a = req.analysis
        points: list[WPoint] = []
        intro: list[WSentence] = []
        shorter = any(w in instruction for w in ("short", "brief", "concise"))
        longer = any(w in instruction for w in ("long", "detail", "more", "expand"))
        extra_quotes = 0 if shorter else (3 if longer else 1)

        def quoted(c: Contribution, lead: str) -> WSentence:
            return WSentence(text=f"{lead} “{c.quote}”", cites=[c.id], signpost=False)

        def point(kind: str, sents: list[WSentence], pid: str | None = None, subs=None) -> WPoint:
            return WPoint(kind=kind, position_id=pid, sentences=sents, quote_from=None, sub_points=subs or [])

        if sec.kind == "overview":
            for cid in sec.contribution_ids[: (1 if shorter else 3)]:
                c = a.contributions.get(cid)
                if c and c.quote:
                    verb = "asks" if c.kind == "question" else "explains"
                    points.append(point("question" if c.kind == "question" else "summary",
                                        [quoted(c, f"{{{{who:OP}}}} {verb}:")]))
            if not req.snapshot.post.is_self and req.snapshot.post.domain:
                intro.append(WSentence(text=f"The post shares a link to {req.snapshot.post.domain}.", cites=[],
                                       signpost=True))
        elif sec.kind == "whats_new":
            for cid in sec.contribution_ids[: (2 if shorter else 5)]:
                c = a.contributions.get(cid)
                if c and c.quote:
                    points.append(point(POINT_KIND.get(c.kind, "opinion"),
                                        [quoted(c, f"Since the last capture, {{{{who:{c.author_key}}}}} added:")]))
        elif sec.kind == "verdicts":
            if req.doc.verdict_tally:
                tally_cites = [c.id for c in a.contributions.values() if c.depth == 0 and c.stance in VERDICTS]
                intro.append(WSentence(text="The verdict tally: {{tally}}.", cites=tally_cites[:12], signpost=False))
            for pid in sec.position_ids:
                if pid in a.positions:
                    points.append(self._position_point(a, a.positions[pid], extra_quotes, mode="verdict"))
        elif sec.kind in ("theme", "minority"):
            if sec.kind == "theme" and len(sec.position_ids) > 1 and sec.position_ids[0] in a.positions:
                shape = next((t.shape for t in a.themes if t.id == a.positions[sec.position_ids[0]].theme_id), None)
                lead = {"split": "Opinions were divided here.",
                        "lopsided": "One view clearly had more support than the others.",
                        "consensus": "There was broad agreement here."}.get(shape or "")
                if lead:
                    intro.append(WSentence(text=lead, cites=[], signpost=True))
            for n, pid in enumerate(sec.position_ids):
                if pid in a.positions:
                    mode = "minority" if sec.kind == "minority" else ("other" if n else "main")
                    points.append(self._position_point(a, a.positions[pid], extra_quotes, mode=mode))
        elif sec.kind == "facts":
            # Skip claims already quoted as a position's main quote, unless someone disputed them.
            quoted_already = {self._representative_of(a, p).id for p in a.positions.values()
                              if p.selected and self._representative_of(a, p) is not None}
            for fid in sec.fact_ids:
                fact = next((f for f in a.facts if f.id == fid), None)
                c = a.contributions.get(fact.contribution_ids[0]) if fact else None
                if fact is None or c is None or not c.quote:
                    continue
                if c.id in quoted_already and not fact.disputed_by:
                    continue
                citing = f" (citing {', '.join(fact.sources[:2])})" if fact.sources else ""
                sents = [quoted(c, f"{{{{who:{c.author_key}}}}} claims{citing}:")]
                if fact.high_stakes:
                    sents.append(WSentence(text="Treat that as a claim from the thread, not checked advice.",
                                           cites=[], signpost=True))
                subs = []
                for did in fact.disputed_by[:2]:
                    d = a.contributions.get(did)
                    if d and d.quote:
                        corrected = fact.status == "corrected"
                        subs.append(WSubPoint(
                            relation="correction" if corrected else "dispute",
                            kind="correction" if d.kind == "correction" else "opinion",
                            sentences=[quoted(d, f"{{{{who:{d.author_key}}}}} "
                                                 f"{'corrected' if corrected else 'disputed'} this:")],
                            quote_from=None))
                points.append(point("fact_claim", sents, subs=subs))
        elif sec.kind == "exchanges":
            for xid in sec.exchange_ids:
                ex = next((e for e in a.exchanges if e.id == xid), None)
                if ex is None or len(ex.participants) < 2:
                    continue
                first, second = ex.participants[:2]
                cites = []
                for who in (first, second):
                    cite = next((f"{cid}.1" for cid in ex.comment_ids if f"{cid}.1" in a.contributions
                                 and a.contributions[f"{cid}.1"].author_key == who), None)
                    if cite:
                        cites.append(cite)
                if len(cites) < 2:
                    continue
                sents = [WSentence(text=f"{{{{who:{first}}}}} and {{{{who:{second}}}}} went back and forth, starting "
                                        f"from: “{ex.crux}”", cites=cites, signpost=False)]
                last = next((f"{cid}.1" for cid in reversed(ex.comment_ids) if f"{cid}.1" in a.contributions), None)
                if ex.outcome == "conceded" and last:
                    sents.append(WSentence(text="It ended with one of them conceding the point.", cites=[last],
                                           signpost=False))
                elif last:
                    sents.append(WSentence(text="Neither of them changed their mind.", cites=[last], signpost=False))
                points.append(point("summary", sents))
        elif sec.kind == "op_updates":
            for cid in sec.contribution_ids[:3]:
                c = a.contributions.get(cid)
                if c and c.quote:
                    points.append(point("summary", [quoted(c, "In an update, {{who:OP}} added:")]))
        elif sec.kind == "wrap_up":
            ranked = [a.positions[p] for p in sec.position_ids if p in a.positions]
            if ranked and not _clear_leader(ranked):
                points.append(point("summary", [WSentence(
                    text="No single view clearly won out; the leading positions had about the same number of "
                         "supporters.",
                    cites=[c for p in ranked[:3] for c in _label_cites(a, p)[:2]], signpost=False)]))
            elif ranked:
                top = ranked[0]
                points.append(point("summary", [WSentence(
                    text=_end(f"Overall, the view with the most support, from {{{{support:{top.id}}}}}, was "
                              f"“{_label_quote(top)}”"), cites=_label_cites(a, top), signpost=False)], top.id))
                counter = next((a.positions[c] for c in top.counters if c in a.positions), None)
                if counter:
                    points.append(point("summary", [WSentence(
                        text=_end(f"The main pushback, from {{{{count:{counter.id}}}}}, was "
                                  f"“{_label_quote(counter)}”"),
                        cites=_label_cites(a, counter), signpost=False)], counter.id))
            intro.append(WSentence(text="This digest was put together offline, without an AI model, so it quotes "
                                        "commenters instead of summarizing them.", cites=[], signpost=True))
        return WSection(outline_id=sec.id, title=sec.title_hint, intro=intro, points=points)

    @staticmethod
    def _members(a, pos) -> list[Contribution]:
        members = [a.contributions[c] for c in pos.contribution_ids
                   if c in a.contributions and a.contributions[c].quote and not a.contributions[c].generated]
        members.sort(key=lambda c: (-(c.score or 0), c.id))
        return members

    @classmethod
    def _representative_of(cls, a, pos) -> Contribution | None:
        members = cls._members(a, pos)
        return members[0] if members else None

    @classmethod
    def _position_point(cls, a, pos, extra_quotes: int, *, mode: str) -> WPoint:
        members = cls._members(a, pos)
        rep = members[0] if members else None
        cites = _cites(a, pos.contribution_ids)
        if rep is not None:
            cites = [rep.id] + [c for c in cites if c != rep.id]
        pid = pos.id
        sents: list[WSentence] = []
        if mode == "verdict":
            stance = pos.label.split(" ")[0]
            sents.append(WSentence(text=f"{{{{support:{pid}}}}} gave the verdict {stance}, meaning "
                                        f"{VERDICT_NAMES.get(stance, stance)}.", cites=cites, signpost=False))
            if rep is not None:
                sents.append(WSentence(text=f"{{{{who:{rep.author_key}}}}} explained: “{rep.quote}”", cites=[rep.id],
                                       signpost=False))
        elif rep is not None:
            verb = QUOTE_VERB.get(rep.kind, "put it this way")
            lead = {"main": f"{{{{support:{pid}}}}} took this view.",
                    "other": f"Another view came from {{{{support:{pid}}}}}.",
                    "minority": f"A less common view came from {{{{count:{pid}}}}}."}[mode]
            sents.append(WSentence(text=lead, cites=cites, signpost=False))
            sents.append(WSentence(text=f"{{{{who:{rep.author_key}}}}} {verb}: “{rep.quote}”", cites=[rep.id],
                                   signpost=False))
        else:
            sents.append(WSentence(text=f"{{{{support:{pid}}}}} agreed with this.", cites=cites, signpost=False))
        subs = []
        seen = {rep.author_key} if rep else set()
        for c in members[1:]:
            if len(subs) >= extra_quotes:
                break
            if c.author_key in seen:
                continue
            seen.add(c.author_key)
            subs.append(WSubPoint(relation="support", kind=POINT_KIND.get(c.kind, "opinion"), sentences=[WSentence(
                text=f"{{{{who:{c.author_key}}}}} added: “{c.quote}”", cites=[c.id], signpost=False)],
                quote_from=None))
        kind = "verdict" if mode == "verdict" else POINT_KIND.get(rep.kind if rep else "opinion", "opinion")
        return WPoint(kind=kind, position_id=pid, sentences=sents, quote_from=None, sub_points=subs)

    # ---------------------------------------------------------------- script
    def write_script(self, req: ScriptRequest):
        """Read the digest aloud: signposts between sections, sub-points only while the length budget lasts."""
        doc, opts = req.doc, req.options
        two = opts.style == "two_hosts"
        sections = [s for s in doc.sections if not s.hidden]
        budget = max(150, opts.target_words - sum(_spoken_words(t) for t in req.intro) - 45)
        base = sum(_spoken_words(s.text) for sec in sections for s in sec.intro) + sum(
            _spoken_words(s.text) for sec in sections for p in sec.points for s in p.sentences) + 6 * len(sections)
        remaining = budget - base
        chapters: list[SChapter] = []
        for n, section in enumerate(sections):
            title = section.title.rstrip(".")
            if n == 0:
                opener = "Let's start with the situation."
            elif section.kind == "wrap_up":
                opener = "Finally, where the thread landed."
            else:
                opener = f"Next: {title}."
            # A title quoting a commenter cites them, so the quote check can verify it.
            cites = next((list(p.sentences[0].cites) for p in section.points if p.sentences), []) \
                if "“" in title else []
            segments = [SSegment(speaker="host_a" if two else "narrator",
                                 sentences=[WSentence(text=opener, cites=cites, signpost=True)])]
            if two and 0 < n and section.kind != "wrap_up":
                about = title if "“" in title else title[:1].lower() + title[1:]
                segments[0] = SSegment(speaker="host_b", sentences=[WSentence(
                    text=f"So what did people say about {about}?", cites=cites, signpost=True)])
            speaker = "host_a"
            if section.intro:
                segments.append(SSegment(speaker=speaker if two else "narrator", sentences=_copy(section.intro)))
            for p in section.points:
                items = _copy(p.sentences)
                for sub in p.sub_points:
                    words = sum(_spoken_words(s.text) for s in sub.sentences)
                    if words <= remaining:
                        items += _copy(sub.sentences)
                        remaining -= words
                if two:
                    speaker = "host_b" if speaker == "host_a" else "host_a"
                segments.append(SSegment(speaker=speaker if two else "narrator", sentences=items))
            chapters.append(SChapter(title=section.title, section_ids=[section.id], segments=segments))
        return ScriptOutput(chapters=chapters), Usage(note="heuristic")


# ====================================================================== helpers
def _copy(items) -> list[WSentence]:
    return [WSentence(text=s.text, cites=list(s.cites), signpost=s.signpost) for s in items]


def _post_item(kind: str, summary: str, quote: str) -> XContribution:
    return XContribution(comment_id="post", kind=kind, summary=summary, target="post", relation="none",
                         evidence=XEvidence(type="none", detail=None), quote=quote, tone="sincere",
                         self_described_expertise=None, confidence="medium", stance=None)


def _classify(sentence: str, depth: int) -> str:
    s = sentence.strip()
    low = s.lower()
    if _CORRECTION_RE.match(low):
        return "correction"
    if s.endswith("?") and _words(s) <= 30:
        return "question"
    if _EXPERIENCE_RE.search(low):
        return "experience"
    if _ADVICE_RE.search(low):
        return "advice"
    if _FACT_RE.search(s):
        return "fact_claim"
    if _OPINION_RE.search(low):
        return "opinion"
    return "opinion" if depth == 0 else "claim"


def _relation(lead: str, depth: int, kind: str, *, quotes_parent: bool = False) -> str:
    if depth == 0:
        return "answers"
    if kind == "correction":
        return "corrects"
    if _DISAGREE_START_RE.match(lead) or _CONCEDE_BUT_RE.search(lead):
        return "opposes"
    if _AGREE_START_RE.match(lead):
        return "supports"
    if quotes_parent:
        # Quoting someone (a "> …" block) to reply is almost always push-back or a correction; people
        # who agree rarely quote. Without this, the reply would count toward the view it quotes.
        return "opposes"
    if _QUALIFY_START_RE.match(lead):
        return "qualifies"
    if kind == "question":
        return "asks"
    return "none"


def _clear_leader(ranked) -> bool:
    """True when the top position has more distinct supporters than the runner-up."""
    if not ranked:
        return False
    if len(ranked) == 1:
        return ranked[0].stats.authors >= 2
    return ranked[0].stats.authors > max(1, ranked[1].stats.authors)


def _checkable(quote: str) -> bool:
    """A factual-sounding claim: a fact cue ("historically", "studies"), or a figure without opinion words."""
    if _FACT_CUE_RE.search(quote):
        return True
    return (bool(re.search(r"\d", quote)) and _words(quote) >= 6 and not _OPINION_RE.search(quote)
            and not _ADVICE_RE.search(quote))


def _end(text: str) -> str:
    """End a sentence that finishes with a quoted fragment."""
    return text if text.endswith(("…”", ".”", "!”", "?”", ".")) else text + "."


def _label(quote: str, limit: int = 10) -> str:
    """A short verbatim label: the first substantial clause of the quote."""
    clauses = [c for c in _CLAUSE_RE.split(quote) if c.strip()]
    clause = quote
    if clauses:
        clause = clauses[0]
        if len(clause.split()) <= 3 and len(clauses) > 1 and len(clauses[1].split()) > 3:
            clause = clauses[1]  # skip a lead-in like "Honestly," or "Whatever they said,"
    clause = _limit(clause.strip(), limit).rstrip(".!?,;:")
    return clause[:1].upper() + clause[1:] if clause else quote


def _evidence(sentence: str, own: str, kind: str, expertise: str | None) -> XEvidence:
    m = re.search(r"\[link: ([^\]]+)\]", sentence) or re.search(r"\[link: ([^\]]+)\]", own)
    if m:
        return XEvidence(type="link", detail=m.group(1))
    if re.search(r"\d", sentence):
        return XEvidence(type="data", detail=None)
    if expertise:
        return XEvidence(type="claimed_expertise", detail=expertise)
    if kind == "experience":
        return XEvidence(type="personal_experience", detail=None)
    if re.search(r"\b(for example|e\.g\.|for instance)\b", sentence, re.I):
        return XEvidence(type="example", detail=None)
    return XEvidence(type="none", detail=None)


def _with_article(role: str) -> str:
    first = role.split()[0]
    if first.isupper() and len(first) > 1:  # an acronym, read letter by letter: "an HR person", "a CFP"
        vowel = first[0] in "AEFHILMNORSX"
    else:
        vowel = first[0].lower() in "aeiou" and not re.match(r"(?i)(?:u(?:ni|s[eu])|eu|one\b)", first)
    return f"{'an' if vowel else 'a'} {role}"


def _role_case(phrase: str) -> str:
    """Lower-case a sentence-initial capital ("Carpet installer") but keep acronyms ("ER nurse")."""
    words = " ".join(phrase.split()).split(" ")
    if len(words[0]) > 1 and words[0][0].isupper() and words[0][1:].islower():
        words[0] = words[0].lower()
    return " ".join(words)


def _here_role(text: str) -> tuple[int, str] | None:
    """"ER nurse here." at the start of a sentence."""
    for s, e in sentences(text):
        m = _HERE_RE.match(text[s:e])
        if not m:
            continue
        words = m.group(1).split()
        if words[0].lower() in _HERE_STOP or any(w.lower() in _HERE_VERBS for w in words):
            continue
        return s + m.start(1), f"says they're {_with_article(_role_case(m.group(1)))}"
    return None


def _expertise(text: str) -> str | None:
    """A self-described credential or background, phrased as a claim ("says they're an ER nurse")."""
    found: list[tuple[int, str]] = []
    here = _here_role(text)
    if here:
        found.append(here)
    for rx, template in _EXPERTISE_PATTERNS:
        m = rx.search(text)
        if not m:
            continue
        if "{rel}" in template:
            verb = "was" if re.search(r"\bwas\b", m.group(0), re.I) else "is"
            claim = template.format(rel=m.group(1).lower(), verb=verb, a=_with_article(_role_case(m.group(2))))
        elif "{a}" in template:
            role = _role_case(m.group(1))
            if template.startswith("says they were") and role.endswith("s") and not role.endswith("ss"):
                role = role[:-1]
            claim = template.format(a=_with_article(role))
        else:
            claim = template.format(" ".join(m.group(1).split()))
        found.append((m.start(), claim))
    return min(found)[1] if found else None


def _representative(members: list[Contribution]) -> Contribution:
    """The highest-scored member with a quote (top-level comments first on ties)."""
    with_quote = [c for c in members if c.quote] or members
    return min(with_quote, key=lambda c: (-(c.score or 0), c.depth, c.id))


def _cites(a, ids: list[str], limit: int = 6) -> list[str]:
    members = [a.contributions[c] for c in ids if c in a.contributions]
    members.sort(key=lambda c: (c.generated, -(c.score or 0), c.id))
    return [c.id for c in members[:limit]]


def _label_cites(a, pos) -> list[str]:
    """Cites for a sentence quoting the position's label: the label's source first."""
    fragment = pos.label.split(" — ", 1)[-1].lower()
    cites = _cites(a, pos.contribution_ids)
    source = next((c for c in pos.contribution_ids if c in a.contributions and
                   fragment in (a.contributions[c].quote or "").lower()), None)
    return ([source] + [c for c in cites if c != source])[:6] if source else cites


def _label_quote(pos) -> str:
    """A verbatim fragment for the position: its label is a clause of its representative quote."""
    label = pos.label.split(" — ", 1)[-1]
    statement = pos.statement.split(": ", 1)[-1] if " — " in pos.label else pos.statement
    fragment = label.rstrip(".!?…")
    return fragment + ("…" if len(statement.split()) > len(fragment.split()) else "")
