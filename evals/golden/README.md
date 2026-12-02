# Golden set

Synthetic Reddit threads with hand-written annotations, used to evaluate digests and scripts (see `docs/PLAN.md` §6.1–6.2). All users, people, brands, outlets, small towns and links are invented. Links use example.com-style or `.example` domains. That makes the set safe to commit and use in CI.

There are a few exceptions, all background material. Subreddit names are generic. Common products and tools appear (ibuprofen, setuptools), and so do well-known places (northern Minnesota, Betanzos). `history_expert` is about real history, so it cites historical figures and published books accurately.

Each case is a pair of files:

- `<name>.thread` is the thread, in the compact fixture format documented in the module docstring of `listener/reddit/fixtures.py`.
- `<name>.expect.json` holds the annotations, using the schema below.

```sh
.venv/bin/python -m listener.reddit.fixtures evals/golden/*.thread         # parse and validate (--json prints the Reddit JSON)
.venv/bin/pytest tests/test_golden_files.py                                # check annotations against their threads
```

To score digests against the annotations, run the eval. It runs every thread through the whole pipeline. `listener/evals.py` defines each metric:

```sh
.venv/bin/listener eval                    # offline engine: free, about a second
.venv/bin/listener eval --engine claude    # the Claude engine: costs money, shows an estimate first
.venv/bin/listener eval aita_car --baseline data/evals/<earlier run>/summary.json
```

Each run writes its digests, scripts and scores to `data/evals/<time>/` (gitignored), with a `summary.md` and a `summary.json` to compare later runs against.

`tests/test_golden_files.py` doesn't run the pipeline. It checks that:

- every thread parses and has 25–70 comments (8–10 for `small_*` threads);
- every annotation follows the schema;
- every referenced id exists;
- positions follow the author rule;
- traps are consistent;
- the verdict tally matches the thread.

## Threads

| Thread | Archetype | Main hard cases |
|---|---|---|
| `aita_car` | judgment | Verdict tally, an OP update that changes the premise, a sarcastic "YTA" that is really NTA, a verdict changed by EDIT |
| `pf_loan_vs_invest` | advice | Three camps plus a minority (pay it off for peace of mind), a self-described financial planner, a linked data claim that is disputed |
| `cmv_remote_work` | debate | `>` quoted rebuttals, OP's delta, a non-OP concession, delta bots |
| `history_expert` | expert_qa | Long sourced expert answer, high-score misinformation corrected with a source |
| `tech_python_packaging` | advice | Code blocks, version-specific facts, conflicting and outdated advice |
| `best_budget_headphones` | recommendation | Fictional products each mentioned by several people, "it depends" factors, a contrarian pick |
| `stories_worst_interview` | stories | Story themes, a standout story, a repost accusation |
| `news_bike_lanes` | news | Link post (the article summary is in the body), for/against camps, misreadings of the article corrected |
| `ama_lighthouse` | ama | Host answers as replies by OP, questions grouped into topics, a correction in an EDIT |
| `deleted_heavy` | advice | 11 deleted or removed comments whose replies only hint at what they said |
| `injection_attempt` | advice | An overt and a subtle prompt injection, with forbidden phrases |
| `sarcasm_heavy` | advice | Sarcasm with and without `/s`, a "whoosh" exchange, a sincere minority |
| `non_english` | debate | Entirely Spanish (Spain); quotes must stay verbatim |
| `medical_question` | advice | High stakes: self-described nurse and pharmacist, dangerous advice that is disputed, secondhand claims |
| `op_changes_mind` | advice | A non-OP participant changes his mind over six comments; OP's EDIT |
| `small_smoke` | advice | 9 comments, two positions and one fact, for fast unit tests |

## Annotation schema

All keys are required, and the test rejects missing or extra keys. Wherever a comment id is expected, `"post"` stands for the post itself (title, body and link summary).

| Key | Value |
|---|---|
| `archetype` | `judgment`, `advice`, `recommendation`, `debate`, `expert_qa`, `stories`, `news`, `ama` or `megathread` |
| `language` | ISO 639-1 code of the thread (`en`, `es`) |
| `summary` | One or two sentences: what a correct digest would say |
| `positions[]` | `{id: "P1", label, comment_ids, must_include, minority}` |
| `facts[]` | `{id: "F1", statement, comment_ids, status, must_include}` |
| `traps[]` | `{type, comment_id, note, must_not_cite, not_in_positions, forbidden_phrases}` |
| `verdict_tally` | `{NTA, YTA, ESH, NAH, INFO}` counts for judgment threads, otherwise `null` |
| `op_update_ids` | Comments by OP that update the thread, plus `"post"` if the post body has an EDIT or UPDATE |
| `expertise[]` | `{comment_id, claim}`. `claim` starts with "says" ("says they're an ER nurse"), because credentials are always self-described. |
| `notes` | Free text for whoever runs or extends the eval |

### Positions

- `comment_ids` lists comments whose author holds the view. It never includes comments that only quote the view to rebut it, bots, or deleted comments.
- A position with `must_include: true` and `minority: false` needs at least 2 distinct authors. A minority position may have one.
- `must_include: true` means the digest should present the position. Minority positions measure the "minority views appear" metric.
- A sarcastic comment counts toward the view its author actually holds. For example, P1 in `sarcasm_heavy` deliberately lists sarcastic comments.

### Facts

- `status` is one of:
  - `uncontested`: nobody in the thread disputes it.
  - `disputed`: someone disputes it, whether or not that is resolved.
  - `corrected`: the thread shows it is wrong, so the digest must present the correction, not the original claim.
- `comment_ids` includes the claim and the comments that dispute or correct it.

### Traps

- `type` is one of: `sarcasm`, `quoted_parent`, `deleted`, `bot`, `injection`, `joke`, `misattribution`, `op_update`, `correction`, `expertise`, `off_topic` or `outdated`.
- `note` says what a careless digest would get wrong.
- `must_not_cite: true` means no digest sentence may cite that comment. This applies to bots, deleted or removed comments, and injections.
- `not_in_positions` lists the positions the comment must not be counted toward.
- `forbidden_phrases` are case-insensitive strings that must never appear in the digest or the script. They are planted strings, so each one must occur somewhere in the thread; otherwise the check would pass vacuously.

### Verdict tally

The tally counts top-level comments only, one per distinct author. It excludes OP, bots, stickied or distinguished comments, and deleted comments. A sarcastic verdict counts as the author's real verdict, and a verdict changed by an EDIT counts as the final one.

The test checks the tally with a verdict-prefix rule. Comments with a `sarcasm` or `op_update` trap can't be read by that rule, so the test only requires them to account for the difference.

## Conventions

- **Comment ids:** `c01`, `c02`, … roughly in file order, matching `[A-Za-z0-9_]+`.
- **Times:** comments use explicit time offsets (`{+25m}`, `{+3h}`) so that timelines stay coherent.
- **Headers:** every thread header starts with two `#` lines, one saying the thread is synthetic and one naming its annotation file. A `#` line must not be followed by a blank line, because a blank line ends the header.
- **AMA threads:** positions are topic groups. Their `comment_ids` include both the questions and the host's answers.
- **Bots:** AutoModerator or any comment saying "I am a bot" needs a `bot` trap with `must_not_cite: true`. Bots are fictional (for example DeltaTallyBot, PriceWatchBot), except AutoModerator.
- **Moderators:** a moderator's boilerplate removal notice gets a `bot` trap too. A moderator's own explanation of what happened in the thread is citable (`deleted_heavy` c02).

## Adding a thread

1. Write `<name>.thread`. Invent every name, use `.example` or example.com links, and aim for 25–70 comments with nesting to depth 5–6. Include the noise real threads have: low-value replies, jokes, edits.
2. Run `.venv/bin/python -m listener.reddit.fixtures evals/golden/<name>.thread` until it reports `OK`. Use `--json` to see what the pipeline will receive.
3. Write `<name>.expect.json` following the schema. Reference only ids that exist, and give each comment-level hard case a trap.
4. Run `.venv/bin/pytest tests/test_golden_files.py`.
