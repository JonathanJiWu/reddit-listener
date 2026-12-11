# Reddit Listener: Product & Technical Plan

*Draft v2 · 3 December 2026 · Status: implemented as a personal tool, with a web app and an Android app on one server; see [Implementation status](#implementation-status) at the end.*

Reddit Listener turns a Reddit thread into an organized digest that says who argued what. You can read it, edit it, and listen to it as a podcast-style episode, in the web app or in the Android app. Both are complete clients of the same server.

*v2 adds the Android app, a built-in browser for finding threads on both platforms, and the API they share. See decisions 8 and 9 in §1, §2.5, §8.1, §9.7 and the new rows in §14.*

**Contents**
1. Summary of key decisions
2. Reddit access in December 2026 (the biggest constraint)
3. Product scope and core flow
4. Processing pipeline
5. Attribution and context rules
6. Reliability of AI-generated summaries
7. Large threads
8. User experience
9. Technical architecture
10. Cost and latency estimates
11. Development approach and roadmap
12. Testing
13. Decisions you need to make
14. Risks
- Appendix A: Reddit thread data notes
- Appendix B: Sources

---

## 1. Summary of key decisions

1. **Getting the data is a bigger risk than AI quality.** Reddit stopped accepting new public Data API access requests on 31 Oct 2026. It has blocked unauthenticated `.json` access since mid-2026. It plans to end the remaining public API access in March 2027 (§2).
   - Everything after capture works from one normalized `ThreadSnapshot`, so it doesn't matter where the thread came from.
   - For a personal tool, threads are captured **in your own logged-in browser** (an extension), with file import as a fallback. The backend never contacts Reddit.
   - A public product needs a written agreement with Reddit, or a rebuild as a constrained Devvit app.
2. **Structure first, prose last.**
   - The LLM extracts structured "contributions" linked to comment IDs.
   - Code checks every quote and computes the support numbers.
   - The writer composes only from that structure.
   - Usernames are filled in by code from the IDs, so the model can't attribute a point to the wrong name, and every sentence points back to the comments behind it.
3. **One digest, two renderings.**
   - A *reading view*: sections, badges, links, quotes.
   - A *listening script*: spoken style, chapters.
   - Both cite the same source IDs, so the player can show "where this came from" while you listen.
4. **Verification is a pipeline stage.** It runs three passes:
   - Programmatic checks.
   - An independent LLM judge that checks each sentence against its sources.
   - A coverage report.

   Problems appear as flags in the editor. A test set of 15–20 captured threads (the "golden set") exists from week 1.
5. **Audio.**
   - A single narrator for the MVP.
   - Text-to-speech (TTS) runs per segment and is cached by a hash of the text, so an edit re-renders only what changed.
   - Output is loudness-normalized, has chapters and a synced transcript.
   - Episodes also go out on a **private podcast RSS feed** for your podcast app.
   - TTS providers sit behind an interface and are chosen by a blind listening test.
6. **Large threads.**
   - Fetching works within a budget and takes high-scoring branches first.
   - Analysis splits the thread into chunks by subtree, analyzes chunks in parallel, then merges the results.
   - Coverage is always disclosed ("covers 2,000 of ~9,800 comments").
   - "Refresh" processes only new comments.
7. **Build order** (§11):
   - Phase 0: a command-line pipeline plus the evaluation harness.
   - A personal web MVP.
   - Trust and editing features.
   - Podcast polish.
   - The Android app and the built-in browser.
   - A public version, only with access Reddit has approved.
8. **Two complete clients on one server** (§8.1, §9.7).
   - The web app and a native Android app (Kotlin, Jetpack Compose) cover the same flow: browse or paste → select → capture → preflight → progress → review and edit → listen.
   - Neither is a companion to the other. Anything you can do on one, you can do on the other, with the same words, options and defaults.
   - Everything that matters lives on the server: digests and their versions, edits, favorite subreddits, settings and listening positions. A change made on one client shows up on the other.
   - Both use one versioned API (`/api/v1`). The server's tests write example responses to `contracts/api/`, and the Android tests decode the same files, so a change to the API can't quietly break the app.
9. **A built-in browser on both platforms** for finding and selecting threads (§2.5).
   - **Android:** a browser inside the app. You log in to Reddit there once. Its "Digest this thread" button, named like the extension's, reads the thread on screen with the same capture code the extension uses.
   - **Web:** reddit.com refuses to be shown inside another site. So the Browse page (your subreddits, recent threads, a go-to box) opens Reddit in a tab next to the app, and the extension puts a "Digest this thread" button on every thread page.
   - The server still never contacts Reddit. Showing Reddit through the server would mean the server fetching Reddit, which §2.2 rules out.

---

## 2. Reddit access in December 2026

### 2.1 What changed

| When | What | Source quality |
|---|---|---|
| Late 2025 | Responsible Builder Policy: you need explicit approval before accessing Reddit data via the API. Self-service API keys ended. | Policy text; dates from secondary reports |
| 28 May 2026 | Reddit announces it is shutting down **unauthenticated `.json` endpoints**. "Logged-in and authenticated access won't be impacted." | r/modnews, as quoted by press |
| 30 Sep 2026 | Reddit announces it is retiring RSS and phasing out the public Data API. Devvit, Reddit's Developer Platform, becomes the main route. | r/redditdev and r/modnews posts |
| 31 Oct 2026 | **New requests for public API access are no longer accepted** | Reddit Help changelog, 8 Oct 2026 |
| 13 Nov 2026 | RSS feeds end | same |
| 12 Jan 2027 | Reddit starts removing API access from apps and users that haven't registered or responded to its outreach | same |
| March 2027 | **Remaining public API access ends.** Exemptions are reported only for partners with written agreements. Reddit's examples: accessibility apps, some mobile clients. | same, plus press |

**Checked from a cloud server on 2 Dec 2026:**
- An unauthenticated request to `www.reddit.com/…/top.json` returned `403`.
- A request to `oauth.reddit.com` without a token returned `403`.
- `old.reddit.com` redirected to the login page.

A design that fetches from a server without credentials won't work.

### 2.2 Options

| Path | Any thread by URL? | Sanctioned by Reddit? | How long it lasts | LLM/TTS choice | Verdict |
|---|---|---|---|---|---|
| **A. Capture in your logged-in browser** (extension) | Yes, anything your account can see | No. Personal-use gray area: Reddit's User Agreement restricts collecting data without its consent. | Until Reddit changes its web app | Any | **Personal MVP** |
| **B. Manual import** (save the thread's JSON or HTML, then upload it) | Yes | Same gray area, smallest footprint | Durable | Any | **Fallback, and the source of test threads** |
| C. Existing approved Data API app (OAuth, PRAW) | Yes | Yes, if the app is approved and registered | March 2027 at most | Any | Prototype only, if you already have one |
| D. Devvit app (runs inside Reddit) | Only posts in subreddits that install it | Yes | Long-term | The fetch policy allows **only OpenAI and Gemini** as AI providers. Personal domains are not approved. TypeScript only. Hosted by Reddit. | A different product: a feature for a community |
| E. Written commercial or partner agreement | Yes | Yes | Per contract | Per contract | **Required for any public product** |
| F. Server-side scraping, rotating proxies, third-party scraper APIs, data archives | n/a | No | n/a | n/a | **Don't.** Legal and ethical risk, and Reddit has sued scrapers. |

### 2.3 Recommendation

- **Keep the pipeline independent of where the thread came from.**
  - `ThreadSource` adapters (`browser_capture`, `file_import`, `oauth_api`, `fixture`) all emit the same raw format into one normalizer.
  - Reddit's comment-listing JSON has the same shape whether it came from the OAuth API, a logged-in browser session or a saved file, so one parser covers every path.
- **Personal MVP = path A + path B.** Ground rules for path A:
  - You start each capture yourself.
  - One thread at a time, with requests sent one after another and paced.
  - No background crawling.
  - Outputs stay with you.
  - No model training on captured content.
- **Public product = path E, or a rebuild as path D.**
  - Reddit has named accessibility apps among the exemption examples. An audio-first reader can reasonably be pitched as an accessibility tool if you approach Reddit.
  - If this becomes an academic project, ask about Reddit's researcher program.
  - Check Reddit's brand guidelines before putting "Reddit" in a public product's name.
- **First task of Phase 0** (half a day): in your own logged-in browser, confirm that the thread JSON and "load more" expansion still work. If they don't, use visible capture (§2.4).

### 2.4 Capture extension (path A)

- **What it is:** a Manifest V3 browser extension. Chrome, Edge and Firefox first; Safari (including iOS) later, packaged with Xcode.
- **Where requests run:** in a reddit.com page, as a content script on the same origin using your session. Never from the backend.
- **Full capture:**
  1. Resolve the URL, including `/s/` share links, which redirect.
  2. Fetch the post and the comment tree.
  3. Expand the `more` stubs: up to 100 IDs per call, one call at a time, about 1 request per second.
  4. Follow the "continue this thread" stubs.
  5. Upload the raw JSON and capture metadata to the backend.
- **Visible capture:** parse the comments rendered on the page. It needs no extra requests but only gets what's loaded. Use it when full capture fails or when you want the lightest footprint.
- **Budget:** stop at a comment or request cap and record what was left unexpanded. The default cap is about 2,000 comments, taking the highest-scoring branches first.
- **App integration:**
  1. You paste a URL in the web app.
  2. The app hands it to the extension, via `externally_connectable` or a content-script bridge.
  3. The extension captures the thread from a reddit.com page and uploads the snapshot, and the job starts.

  A toolbar button on any thread page does the same thing, and so does the "Digest this thread" button the extension adds to the page.

### 2.5 The built-in browser on Android (also path A)

- **What it is:** a WebView inside the app, kept for the whole session, so the page, its history and your Reddit login survive switching tabs.
  - Reddit pages stay in it. Other sites open in a Custom Tab.
  - `reddit://` and `intent://` links, which would leave for the Reddit app, stay inside.
  - Your Reddit login is a cookie in the WebView, on the phone only. The server never sees it.
- **Capture** runs the extension's own `capture-core.js`.
  - The file is copied into the APK at build time and never edited there, so a fix to capture fixes both platforms.
  - A small runner (`android-runner.js`) drives it. Nothing is added to Reddit's page until you press "Digest this thread".
  - The runner talks to the app over a message channel (`addWebMessageListener`) that accepts messages only from reddit.com origins.
  - Comments are written to a gzip file as they arrive, so a 10,000-comment thread never has to fit in memory. The file is uploaded to `POST /api/v1/captures`.
- **Etiquette:** the same rules as the extension.
  - One request at a time, with a pause between requests: 1 s by default, never under 0.5 s.
  - `Retry-After` and Reddit's `x-ratelimit-*` headers are honored, and failed requests back off (5, 10, 20 s).
  - A comment budget, and cancel at any time.
- **When the page goes away:**
  - The runner sends a heartbeat. After 50 s of silence, or if the page's renderer crashes, the capture ends with a message and nothing half-captured is kept.
  - Loading another page ends the capture. Reddit rewriting the address of the same thread (it adds tracking parameters) doesn't.
- **From other apps:** share a link from the Reddit app, or any app, to Reddit Listener.
  - The app first asks the server whether it knows the thread.
  - A new thread opens in the built-in browser and is captured as soon as it has loaded.
  - A thread captured before shows its earlier captures and digests first, with the option to capture it again.

---

## 3. Product scope and core flow

### 3.1 Goals and non-goals for v1

**Goals:**
- Digests that are faithful, attributed and well organized.
- Audio that is comfortable to listen to.
- Review and editing, before or after listening.
- Typical threads finish in a few minutes.

What sets it apart from generic "AI podcast" tools:
- It understands the thread's reply structure.
- It attributes points per person.
- It verifies what it says.
- Every sentence links back to its sources.

**Not in v1:**
- Publishing episodes publicly.
- Multiple users.
- Auto-following live threads.
- Automatic fact-checking (possibly later, off by default).
- Posts that are mostly video or images, beyond a brief description.

### 3.2 Core flow

```
Browse or paste ─► Select & capture ─► Preflight card ─► Processing (live progress) ─► Review & edit ─► Listen
built-in browser,  the thread on       title, size,       outline appears first,        sources panel,    player, chapters,
your subreddits,   screen, or a        est. time/cost,    audio follows                 flags, versions,  synced transcript,
a shared link      shared link         options                                          regenerate        download / RSS
```

The flow is the same on the web and on Android, step for step (§8.1).

Preflight options:

| Option | Values (default in bold) |
|---|---|
| Length | Quick ~3 min · **Standard ~8 min** · Deep dive ~20 min |
| Style | **Narrator** · Two hosts (Phase 3) |
| Names in audio | Roles only · **Main participants** · Always |
| Coverage | **Top ~2,000 comments by score** · Everything (slower, costs more) |
| Focus (optional) | Free text, e.g. "I'm a beginner, so prioritize practical advice" |
| Review gate | **Generate audio automatically, but hold it if verification flags problems** · Always review first |

### 3.3 Outputs

- **Reading digest:**
  - A TL;DR, then one section per theme or position.
  - Each point has a type badge (Factual claim / Opinion / Experience / Advice / Question), attribution (u/name linked to the comment), a source count and an optional short quote.
  - Disagreements, OP updates and a coverage note.
- **Participants view:** the key people (OP, the most active, the most upvoted) and what each argued across all of their comments, including any change of mind.
- **Listening script:** chapters made of spoken-style segments, each citing source IDs.
- **Audio episode:** MP3 or M4A with chapters, a transcript with sentence timings, and the metadata the RSS feed needs.

Example reading-digest fragment (fictional thread):

```
## Camp 1 — Invest instead of paying off the loan   ·  ~210 commenters · most top-voted replies
• Index funds have historically averaged more than 4%/yr        [Opinion + cited data · 14 sources]
    “Paying off the loan is a guaranteed 4%. Investing is a bet you'll beat it.”
     — u/example_planner (says they're a financial planner)
  ↳ Variant: only after a 3–6 month emergency fund               [Advice · 9 sources]
  ↳ Disputed: “returns aren't guaranteed over 5 years” — u/example_user   [Opinion · 6 sources]
```

Example listening-script excerpt (same fictional thread):

> This is an AI-generated digest of a Reddit discussion from the personal finance community, captured on December 2nd. The original poster asked a simple question: pay off a four percent car loan early, or invest the money? About six hundred people replied, and three camps emerged.
>
> The biggest camp, including most of the top-voted replies, said invest. Their main argument is that broad index funds have historically averaged more than four percent a year, though several people stressed that past returns aren't a promise. One commenter, who says they're a financial planner, put it this way: paying off the loan is a guaranteed four percent; investing is a bet that you'll beat it.
>
> Not everyone agreed…

---

## 4. Processing pipeline

```
URL ─► [1 Acquire] ─► ThreadSnapshot ─► [2 Triage & chunk] ─► [3 Extract ×N] ─► [4 Consolidate]
                                                                                       │
 Listen ◄─ [8 Publish] ◄─ [7 Audio] ◄─ (review/edit) ◄─ [6 Verify] ◄─ [5 Outline & write]
```

Every stage saves its output as an immutable file. The file is keyed by a hash of the stage, prompt version, model settings, inputs and any options that affect the stage.

That gives three properties:
- A job resumes from the first stage that has no saved output.
- An edit invalidates only the stages after it.
- Re-running with the same inputs costs nothing.

### 4.1 Acquire and normalize → `ThreadSnapshot`

**Post fields:**
- ID, subreddit, title, author, body.
- Link URL and domain, for link posts.
- Flair, created time, score, upvote ratio, reported comment count.
- NSFW, spoiler, locked and archived flags; edits.

**Comment fields:**
- ID, parent ID, depth, author, whether the author is OP.
- Score, with a `score_hidden` flag.
- Created and edited times.
- `distinguished` (mod or admin), stickied.
- State: `ok`, `deleted`, `removed` or `collapsed`.
- `is_bot`, by heuristic: AutoModerator, known bots, "I am a bot" footers.
- Cleaned text, plus the character spans of `>` quotes from the parent.

**Capture metadata:**
- Source adapter, capture time, sort order used.
- Comments captured vs. the count Reddit reports.
- The list of unexpanded `more` stubs, and whether the budget was hit.

**Cleaning:**
- Request unescaped comment bodies (`raw_json=1`).
- Convert Markdown to plain text but keep lists and quotes.
- Mark spoilers as spans, and turn links into `[link: domain.com]`.
- Replace code blocks and tables with a short description.
- Keep deleted or removed comments as placeholders if they have replies, so the tree stays intact.
- Detect `EDIT:` and `UPDATE:` sections, especially OP's.

### 4.2 Triage and chunk

- **Thread type.** One cheap call on the post plus its top comments classifies the thread as one of:
  - Advice or question.
  - Recommendation.
  - Debate (e.g. r/changemyview).
  - Judgment ("Am I the asshole?"-style).
  - Expert Q&A (AskHistorians, ELI5).
  - Stories or experiences.
  - News or link discussion.
  - AMA ("ask me anything").
  - Megathread.

  The type picks the outline template (§4.5).
- **Noise marking.**
  - Code marks obvious noise: bots, "this", emoji-only replies, deleted comments.
  - Jokes and off-topic replies are labeled during extraction rather than filtered out beforehand, because funny comments often carry real points.
- **Chunking.**
  - Comments are grouped by top-level subtree into chunks of roughly 20–40k tokens.
  - An oversized subtree is split by branch, and each piece carries its chain of parent comments for context.
  - Every chunk starts with the same stable prefix (instructions, schema, post), so the API can cache it.
- **Prompt encoding.**
  - Comments are sent in a compact format with pseudonymous authors (`A17`, with OP as `OP`), and code maps them back.
  - Text quoted from the parent is wrapped so it is never mistaken for the author's own view:

```xml
<comment id="c41" parent="c12" depth="2" author="A17" score="153" edited="yes">
  <quoting_parent>you can't retire on index funds alone</quoting_parent>
  Sure you can — that's literally the three-fund portfolio. …
</comment>
```

### 4.3 Extract contributions (map step, in parallel)

Each chunk returns structured output with two lists.

**`contributions[]`, one or more per substantive comment:**
- `comment_id`.
- `kind`: claim · fact_claim · opinion · experience · advice · question · correction · agreement · joke · meta.
- `summary`: one neutral sentence that keeps the author's hedges.
- `target` and `relation`. The target is the post or a comment ID. The relation is answers / supports / opposes / qualifies / corrects / asks / jokes.
- `evidence`: the type (link, data, personal experience, claimed expertise, example, none) plus a detail.
- `quote`: an exact substring of the comment, 25 words or fewer.
- `tone`: sincere · sarcastic · humorous · hostile.
- `self_described_expertise`.
- `confidence`.

**`exchanges[]`, for back-and-forth debates:** participants, comment IDs, the crux of the disagreement, and the outcome (conceded · unresolved · agreed to disagree · derailed).

Code then validates the output:
- Every ID exists.
- The quote is a substring of that comment's cleaned text, ignoring differences in whitespace and quote characters.
- The quote is not inside a `quoting_parent` span.
- Only long comments produce more than one contribution.

If validation fails, the call is retried once with the errors fed back. If it fails again, the contribution is dropped and logged.

### 4.4 Consolidate (reduce step)

- **Clustering.** For large threads, a local embedding model pre-clusters the contribution summaries. The LLM then merges, splits and labels the clusters into **themes**, each holding **positions**. A medium-sized thread fits in one LLM call without pre-clustering.
- **Merge rule.** Merge two points only if a listener would lose nothing they'd care about.
  - Meaningful differences become **variants** under a position.
  - Opposing positions are linked as **counters**.
- **Support statistics are computed by code, never estimated by the LLM:**
  - Number of distinct authors (not number of comments).
  - Total and maximum score.
  - Share of top-level replies.
  - OP engagement: did OP agree or push back?
  - How early the comment came, since late comments collect fewer votes.
- **Ranking.**
  - Each position gets a weight from its distinct authors, score, relevance to the question or focus, and novelty.
  - A minority quota keeps the top-N unique perspectives above a novelty threshold, even when they're unpopular.
- **Participant profiles** for the key people: their positions across comments, the evidence they offered, and whether they changed their mind.
- **Validation:**
  - Every member ID exists.
  - Each contribution belongs to at most one position.
  - The top-K comments by score and all of OP's comments are either assigned to a position or explicitly marked as noise.

### 4.5 Outline (templates by thread type)

| Thread type | Outline |
|---|---|
| Advice or question | The situation → main recommendations by support, with reasons → caveats and disagreements → OP's follow-up or decision |
| Recommendation ("best X for Y") | Ranked picks with mention counts → why → dissent → "it depends on…" factors |
| Debate | The claim → positions and the strongest arguments on each side → cruxes → notable exchanges → concessions, including r/changemyview "deltas" (OP's markers that a reply changed their view) |
| Judgment ("Am I the asshole?"-style) | Story recap → **verdict tally**, computed from top-level judgments → reasoning behind each verdict → the facts people focused on → OP's updates |
| Expert Q&A | The best answers, summarized faithfully with their sources → follow-up questions → corrections and disputes |
| Stories or experiences | Themes with standout stories → what they have in common |
| News or link discussion | What the link says (if provided) → reactions by camp → factual corrections raised |
| AMA | Question-and-host-answer pairs, grouped by topic |

Every template sits inside the same frame:
- A context intro.
- The body.
- Minority and unique perspectives.
- A wrap-up ("where the thread landed").
- A coverage note.

### 4.6 Write: reading digest and listening script

- **The writer sees only the consolidated structure:** positions, the selected contributions, verified quotes and statistics.
  - Every output sentence carries `cites: [contribution_ids]`.
  - Signposting sentences ("three camps emerged") are marked as such and need no citation.
- **Attribution placeholders.** The model writes `{{who:A17}}` and code renders it: as a linked username in the reading view and as a speakable reference in audio (§5).
- **Quantifier phrases come from the statistics.** Code supplies phrases like "most of the top replies", "a handful of commenters" or "roughly half", and the writer must use them. No invented "many people say".
- **Script style rules:**
  - About 150 spoken words per minute.
  - Sentences average around 20 words, one idea each.
  - Say who is speaking before what they said.
  - Announce the structure up front ("three camps emerged…") and recap at the end of each chapter.
  - No URLs, no parentheticals, no lists longer than four items.
  - Round numbers ("about 40 percent").
  - Use quotes sparingly and introduce them explicitly.
  - Mark contrast explicitly ("Not everyone agreed").
- **Every episode intro states:**
  - That it is AI-generated.
  - The subreddit, the post date and the capture date.
  - How many comments it covers.
  - Content notes when the thread involves sensitive topics.

### 4.7 Verify

1. **Programmatic checks** (free and deterministic):
   - Every cited ID exists.
   - Every sentence that isn't signposting has at least one citation.
   - Quotes match their sources exactly.
   - Every number in a sentence appears in its cited sources.
   - Quantifier phrases match the statistics.
   - Rendered names match the cited authors.
   - The text fits the target length.
2. **Independent judge.** A fresh LLM call sees each sentence with only its cited comments (many sentences batched per call) and labels it: supported · partially supported · unsupported · misattributed · stance error · overstated · lost hedge.
3. **Auto-revise** flagged sentences once, then judge them again. Anything still flagged goes to the editor with the reason.
4. **Whole-digest checks:**
   - Is every top-ranked position represented?
   - Are minority perspectives present?
   - **Balance:** a lopsided thread must be described as lopsided, so no false balance. A split thread must not be called a consensus.
5. **Outputs:** a verification report, a confidence level for each section (High / Medium / Low), and the coverage note.

### 4.8 Audio production

- **Normalizing text for speech:**
  - Expand abbreviations and acronyms.
  - Say "the AskHistorians subreddit" rather than "r/AskHistorians".
  - Turn usernames into speakable forms.
  - Strip emoji, and give numbers and units their spoken forms.
  - Keep a pronunciation dictionary shared across episodes, for subreddit names, jargon and names.
- **Segments.**
  - A segment is one paragraph, or one speaker turn in two-host mode.
  - Segments are synthesized in parallel within the provider's rate limits.
  - Each is cached by a hash of its text, voice, provider and settings.
- **Assembly** with ffmpeg:
  - Short pauses between paragraphs and longer ones between chapters.
  - An optional royalty-free intro and outro.
  - Loudness normalized to **−16 LUFS integrated, ≤ −1 dBTP true peak**, the usual podcast target.
  - Encoded as MP3 (96–128 kbps is plenty for speech) or M4A.
  - **Chapters**: ID3 chapter frames for MP3, and/or a Podcasting 2.0 chapters file referenced from the feed.
- **Transcript sync.**
  - Assembly knows each segment's exact start and end, which gives transcript sync at sentence level for free.
  - Word-level sync can come later, from provider timestamps where available or from forced alignment.
- **Delivery:**
  - The in-app player and downloads.
  - A **private RSS feed** that podcast apps can add by URL.
  - The feed URL contains an unguessable token, and the feed sets `<itunes:block>yes</itunes:block>` to stay out of podcast directories.

---

## 5. Attribution and context rules

| Topic | Rule |
|---|---|
| Who said it | Only code renders names, always from IDs. Prompts use pseudonymous author keys. |
| Reading view | Every point gets u/name linked to the comment. Quotes stay under about 25 words and appear only where the wording matters. |
| Audio | By default, use roles and descriptors: "the original poster", "a commenter who says they're an ER nurse", "the top-voted reply". Main participants get a speakable form of their username, and references stay consistent ("the nurse from earlier"). Unpronounceable or random usernames fall back to a role. |
| Credentials | Always "says they're a…", never stated as fact, and based only on what the comment itself says. |
| Fact vs. opinion | Opinion: "argues / thinks / feels". Factual claim: "says / claims", adding "citing [domain]" if sourced and "others disputed this" if contested. Experience: "shared that…". Advice: "recommends…". High-stakes topics (medical, legal, financial) get an explicit "unverified" note. |
| Votes are not truth | "Most upvoted" describes popularity, not correctness. The script never moves from "popular" to "true". |
| Context to keep | The capture date. OP's edits and updates, which can change the premise. Counts of deleted and removed comments. Locked or archived status. Subreddit norms where relevant, e.g. heavily moderated expert subreddits. |
| What not to reproduce | Whole comments, long quotes, and personal details people shared about themselves beyond what the point needs. |

---

## 6. Reliability of AI-generated summaries

### 6.1 Failure modes and mitigations

| Failure mode | Mitigation | How it's caught |
|---|---|---|
| Invented content | The writer sees only extracted, validated contributions, and every sentence cites them | Citation check; judge label "unsupported" |
| Misattribution | Code renders names from IDs; prompts use pseudonymous author keys | Deterministic |
| Quoted-parent confusion: A quotes B to rebut it, and the model credits B's view to A | Quoted text sits in `quoting_parent` spans, and extracted quotes may not come from them | Substring and span check |
| Sarcasm or jokes taken literally | A `tone` field; replies used as context ("/s", "whoosh"); jokes kept out of positions | Judge label "stance error"; low-confidence flag |
| Overstatement or dropped hedges | A "preserve hedges" rule; quotes as evidence | Judge labels "overstated" and "lost hedge" |
| False consensus or false balance | Quantifier phrases come from computed statistics; lopsided threads are detected explicitly | Statistics vs. wording check |
| Minority views dropped | A novelty-ranked minority quota; an "other perspectives" section | Coverage metric on the golden set |
| Facts and opinions blurred | `kind` labels drive the framing verbs; badges in the reading view | Judge; golden set |
| Confusion over time (edits, OP updates) | Edits and updates are detected; the intro states the capture date | Golden-set threads with updates |
| Big threads silently truncated | A coverage report in the UI, also spoken in the intro | Always on |
| Wrong numbers | Every number must appear in the cited sources | Regex check |
| Prompt injection inside comments | Comments are delimited as data; no tools during analysis; schema-constrained outputs; verification against sources | Injection examples in the golden set |
| Model refusals on sensitive threads | Handle the refusal stop reason and fall back; show a clear message | Monitored per stage |
| Mispronunciation | Pronunciation dictionary and text normalization | Spot-check listening |

### 6.2 Evaluation plan (from week 1)

- **Golden set: 15–20 captured threads.** They span the thread types, sizes from 30 to 10,000 comments, and these hard cases:
  - Heavy sarcasm.
  - A heated debate.
  - An expert answer next to confident misinformation.
  - OP updates that change the premise.
  - Many deleted comments.
  - Quoted rebuttals.
  - A non-English thread.
  - A prompt-injection attempt.
- **Annotations, about 20 minutes per thread:** the key positions and who holds them, facts that must be mentioned, and known traps.
- **Metrics:**

  | Metric | Target |
  |---|---|
  | Quotes that pass verification | 100% after validation |
  | Citations that point to real sources | 100% |
  | Unsupported-sentence rate (judge, with a human-audited sample) | < 2% |
  | Attribution accuracy (human sample) | ≈ 100% |
  | Annotated positions that appear in the digest | ≥ 90% |
  | Annotated minority views that appear | Tracked |
  | Length vs. target | ± 15% |
  | Listenability, rated 1–5 by you | Tracked |

- **Process:**
  - Run the evaluation on every change to a prompt, schema or model, and keep the outputs so you can diff them.
  - Don't ship a prompt change that lowers faithfulness.
  - Listen to 2–3 real episodes a week and log issues using the failure modes in §6.1.
- **Privacy:** if this repo is public, **keep captured threads out of git** (a gitignored folder or a private bucket), and use synthetic threads in CI.

### 6.3 Trust signals in the product

- Tap any sentence to see the comments behind it.
- Each section shows a confidence level.
- "Edited by you" badges, with re-verification on save.
- A coverage line.
- A one-line AI disclosure in every episode.

---

## 7. Large threads

| Size | Fetching | Analysis | Notes |
|---|---|---|---|
| Under 200 comments | 1–3 requests | 1 chunk | Fastest path |
| 200–2,000 | Tens of requests | 3–15 chunks, one merge | A typical "big" thread |
| 2,000–20,000+ | Within a budget: by default about 2,000 comments, best-scoring branches first, with "Everything" as an option | Pre-clustering, then merging in stages | Disclose coverage and offer "analyze everything" |

- **Prioritized expansion.** Expand `more` stubs in order of the parent comment's score and how shallow they are. Stop at the budget, and record exactly what was skipped.
- **Cost control:**
  - A preflight estimate from a token count of the captured snapshot.
  - Per-job caps.
  - An "economy" mode that uses the batch API: about half price, results arrive later.
- **Parallelism.** Run extraction across chunks with limited concurrency. Send one request first so the shared prefix is cached before the rest fan out.
- **Merging in stages.** Consolidate groups of chunks first, then consolidate the positions from those groups.
- **Incremental refresh.** A re-capture is compared with the previous snapshot:
  - Only new or changed comments are extracted.
  - Consolidation runs again.
  - The result is presented as "What's new since Tuesday".
- **Very long single comments**, such as AskHistorians answers, are treated as documents and may produce several contributions.
- **Focus mode.** If the input URL is a comment permalink, the digest covers only that sub-thread.

---

## 8. User experience

**Screens:**
1. **Home:**
   - A large URL field: "Paste a Reddit thread link".
   - Recent episodes.
   - The processing queue.
2. **Browse:**
   - Your subreddits (saved on the server, so both clients share them), suggestions and recently captured threads.
   - A "Go to" box that takes a thread link, a subreddit, a user or search words.
   - Reddit itself: in the built-in browser on Android, in a tab next to the app on the web (§1, decision 9).
3. **Preflight card:**
   - Facts about the thread.
   - Time and cost estimates.
   - The options from §3.2.
   - A Generate button.
4. **Progress:**
   - A stepper with live counts: Capturing 1,240/3,400 → Analyzing 7/12 chunks → Organizing → Writing → Verifying → Voicing 9/14 segments.
   - The outline shows up as soon as it's ready.
   - Jobs keep running if you close the tab, and you get a notification when they finish.
5. **Review and edit:**
   - The digest on the left, with each section as a card.
   - The sources for the selected point on the right, with the quoted spans highlighted.
   - Inline flags with their reasons.
   - Actions:
     - Edit text, which is re-verified on save.
     - Regenerate a section with an instruction ("shorter", "include the counter-argument").
     - Reorder or remove sections.
     - Pin a comment so it's included.
   - Sections you've edited are **locked** against regeneration, and every save creates a new version.
6. **Listen:**
   - A player with chapters, 0.75–2× speed and ±15-second skips.
   - A synced transcript: tap a sentence to see its sources.
   - Download, "Add to my podcast feed", and a sleep timer.
7. **Library:** search, re-run, refresh and delete episodes.

**Accessibility.**
- Every episode comes with a transcript.
- The player works fully from the keyboard on the web, and with TalkBack and system media controls on Android.
- The product is itself an accessibility aid, so both clients should meet WCAG AA.

### 8.1 Web and Android

v1 of this plan treated the phone as a place to listen, with capture left to the desktop. v2 makes the Android app a complete client.

**Why native rather than the PWA:**
- A PWA can't show Reddit inside itself or run code in Reddit's page, so it can't have a built-in browser that captures.
- Background playback needs a media session the system won't stop: a notification, lock-screen and headset controls, audio focus.
- Downloads for offline listening, notifications when a digest is ready, and receiving links from the share sheet are all native features.

**Each step on each platform:**

| Step | Web | Android |
|---|---|---|
| Find a thread | Browse page; Reddit opens in a tab next to the app | Browse tab: the same start page, then Reddit in the built-in browser |
| Select and capture | The extension's "Digest this thread" button, its toolbar button, or a link pasted on Home | The browser's "Digest this thread" button, a link shared to the app, or a link pasted on Home |
| Preflight | The options of §3.2, with a live estimate | The same options, defaults and estimate |
| Progress | Live steps over server-sent events; keeps running if you close the tab | The same live steps; a notification when the job finishes while the app is in the background |
| Review and edit | Edit mode: tap a sentence to edit or delete it; hide or move sections; rewrite a section; versions; flags | The same, with a sheet per sentence and per source |
| Listen | Chapters, a synced transcript, speed, skips, a sleep timer, lock-screen controls | The same, playing in the background with a media notification; downloads for offline listening |
| Settings | The server's settings: who writes the digest, the cost limit, voices with a preview, the voice model, the feed, paired phones | The same server settings, plus this phone's capture, listening and download choices |

**Rules that keep them consistent:**
- **One source of truth.** Whatever should be the same everywhere lives on the server. The phone keeps only its own preferences (skip lengths, Wi-Fi-only downloads) and its downloads.
- **The same words.** The Android screens use the web templates' wording, and a change of wording is made in both.
- **The same behavior.** The web pages and the API call the same service functions, so a rule (what counts as a thread link, what an estimate includes) exists once.
- **Edits are made on a version.** Each edit carries the version it was made on. If the digest changed on the other client in the meantime, the server refuses the edit with `409` and the digest as it is now, and the client shows that instead of overwriting it.
- **The listening position follows you.** The phone reports it every 15 seconds while playing, and on pause, seek and end. Offline, it keeps the position and sends it later. Resuming uses whichever is newer, the phone's or the server's.
- **Layouts adapt.** Phones get a bottom navigation bar. Tablets, foldables and landscape get a navigation rail and two panes, like the web layout at desktop widths.

---

## 9. Technical architecture

### 9.1 Components

```
┌────────────────── Your browser ──────────────────┐      ┌───────────────────── Backend ─────────────────────┐
│ Web app: browse, paste, review/edit, player      │◄────►│ Web pages, and API v1 for the phone (/api/v1)     │
│ Capture extension: runs in a reddit.com page,    │─────►│ Captures in; job progress out (SSE)               │
│   uploads raw thread JSON (your session only)    │      │ Worker(s): pipeline stages, resumable             │
└──────────────────────────────────────────────────┘      │ DB: SQLite (MVP) → Postgres                       │
┌─────────────────── Your phone ───────────────────┐      │ Blob store: local disk → S3/R2 (snapshots, audio) │
│ Android app: browse, review/edit, player,        │◄────►│ Device tokens: one per paired phone               │
│   downloads, notifications                       │      │ LLM adapter → Claude API, or the offline engine   │
│ Built-in browser: runs the extension's capture   │─────►│ TTS adapter → cloud provider(s) or local model    │
│   code in a reddit.com page (your session only)  │      │ Private RSS feed ──► your podcast app             │
└──────────────────────────────────────────────────┘      └───────────────────────────────────────────────────┘
```

On paths A and B, the backend never calls Reddit. It can run on your own machine with Docker Compose. Only the RSS feed and audio files need to be reachable from outside, and only if you want to listen away from home. The phone needs to reach the server too: on your home network, or from anywhere over a private network such as Tailscale (§9.6).

### 9.2 Stack recommendation

| Layer | Choice | Why |
|---|---|---|
| Pipeline and API | **Python**: FastAPI, Pydantic models doubling as the JSON schemas, the official Anthropic SDK | The best ecosystem for structured LLM calls, embeddings (sentence-transformers), clustering (scikit-learn, HDBSCAN) and audio (ffmpeg, mutagen) |
| Jobs | A job table in the database plus worker processes; stage outputs keyed by hash | Resumable and cache-friendly with no extra infrastructure. Switch to a workflow engine only if needed. |
| Web | Server-rendered semantic HTML with small vanilla JS files and no build step (chosen over React or SvelteKit, §13) | Pages work before the scripts load; the player, editor and live progress are progressive enhancements |
| Android | Kotlin with Jetpack Compose and Material 3; Navigation Compose with type-safe routes; Media3 (ExoPlayer in a `MediaSessionService`); WorkManager; DataStore; OkHttp; kotlinx.serialization | Background playback with system controls, downloads, notifications and the built-in browser; one codebase for phones, tablets and foldables |
| Extension | JavaScript, Manifest V3 | Chrome, Edge and Firefox from one codebase. Its capture core also runs in the Android app's browser. |
| Storage | SQLite and local files, later Postgres and S3/R2 | Start single-user. The upgrade is mechanical. |
| Audio | ffmpeg (concatenate, loudness-normalize, encode); mutagen (ID3 chapters) | Standard and scriptable |
| Observability | Structured logs; tokens, cost and latency recorded per stage in the database | Cost per episode is visible from day one |

Repo layout (as built):

```
listener/   reddit/ pipeline/ llm/ tts/ audio/   (Python package + CLI)
            web/   the FastAPI app: web pages, API v1, RSS
extension/  MV3 capture extension; lib/capture-core.js is shared with the Android app
android/    the Android app (Gradle project)
contracts/  API fixtures and URL test vectors, read by the server's and the app's tests
evals/      runner data, annotations (captured threads kept out of git)
docs/       this plan, the capture format
```

### 9.3 Core data model

```
Thread(id, post_id, subreddit, title, permalink)
Snapshot(id, thread_id, captured_at, source, sort, raw_uri, stats{reported, captured, deleted, removed, unexpanded}, budget_hit)
Comment(snapshot_id, id, parent_id, depth, author, is_op, score, created, edited, state, flags, text, quote_spans)
Contribution(id, snapshot_id, comment_id, kind, summary, quote, tone, target, relation, evidence, expertise, confidence)
Exchange(id, snapshot_id, comment_ids, participants, crux, outcome)
Theme(id, snapshot_id, title) · Position(id, theme_id, statement, contribution_ids, variants, counters, stats)
Digest(id, snapshot_id, options, version, sections[items{text, cites, kind}], coverage, verification)
Script(id, digest_id, segments[{id, chapter, speaker, text, cites, pause_ms}])
AudioRender(id, script_id, provider, voices, segments[{segment_id, hash, uri, duration}], final_uri, chapters, timings)
StageRun(id, stage, key_hash, model_config, prompt_version, usage, cost, latency, status, output_uri)
```

### 9.4 LLM layer (Claude)

- **Default model.** Use the current **Opus-tier** Claude model for every stage, and set the effort level per stage:
  - Low for triage and extraction.
  - Medium to high for consolidation and writing.
  - Medium for judging.

  On current models, thinking is adaptive and the effort level is how you control spend. Keep model IDs in config, and look them up with the Models API rather than hard-coding them.
- **Structured outputs.** Every stage that returns data uses structured outputs: `output_config.format` with a JSON Schema, or the SDK's `parse` helper with Pydantic models. The current Opus tier rejects forced tool choice, so don't use tool calls as a way to get JSON.
- **No sampling settings.** Current models and API versions reject `temperature` and similar parameters. Reproducibility comes from the saved stage outputs instead.
- **Prompt caching:**
  - Put the stable prefix first (instructions, schema, post) and end it with a cache breakpoint.
  - Let the first request warm the cache, then fan out.
  - Reuse the full-thread prefix across consolidation and verification.
  - On the current Opus and Sonnet tiers, cached input costs about 5% of the normal input price.
- **Batch API** for economy mode: about 50% cheaper, results arrive asynchronously.
- **Rate and spend limits:**
  - The SDK retries rate-limit (`429`) and overload errors with backoff, up to four times.
  - Extraction runs at most four chunks at once, so a big thread doesn't burst past the per-minute token limits.
  - Each job adds up what its calls cost. When it goes past the cost limit in Settings, it stops and says how much it spent.
  - Stage outputs are saved, so raising the limit and retrying pays only for the work still to do.
- **Citations API (an alternative, not a requirement).**
  - Supply the comments as a custom-content document with one block per comment.
  - Claude then returns citations that point at exactly the blocks, which means the exact comments, that it used.
  - It can't be combined with structured outputs in the same call, so it suits a free-prose writing variant or the judge.
- **Context window.** The 1M-token context means most threads would fit in a single call. The pipeline chunks anyway, because extracting comment by comment is more precise and runs in parallel. Chunk size adapts, so a small thread is just one chunk.
- **Cheaper tiers.**
  - Try Haiku or Sonnet for the extraction and judge stages **only after the golden set shows they match the Opus results**.
  - Before building a multi-model setup, first measure the simpler option: the Opus tier at a lower effort level.
  - Haiku-tier pricing goes up for prompts over 100k tokens, so keep its chunks smaller.
- **Refusals.** Some threads touch sensitive topics.
  - Check for the refusal stop reason on every call.
  - Enable server-side fallbacks.
  - Show the user a clear message instead of failing silently.
- **Provider interface.** Keep a thin adapter so that a Devvit build (path D) could swap in one of the AI providers Reddit allows.

### 9.5 TTS layer

The interface is `synthesize(segment_text, voice, style) → audio + optional timestamps`.
- Start with one cloud provider and one local provider.
- Add a provider that handles dialogue when two-host mode arrives.

| Option | Strengths | Multiple speakers | Approx. cost per 10-min episode* |
|---|---|---|---|
| OpenAI's "mini" TTS model | Cheap; speaking style can be steered with instructions | One voice per call | ~$0.15 |
| Gemini TTS | Native two-speaker dialogue | Yes | ~$0.15–0.30 |
| ElevenLabs (v3 and newer) | Most expressive; a dialogue endpoint; tags that control delivery | Yes | ~$0.70–1.20 |
| Google Cloud TTS (Chirp 3 HD) | Stable; SSML markup; timing marks | One voice per call | ~$0.27 |
| Kokoro (local, 82M parameters, Apache-2.0) | Free, runs on a CPU, good for development and offline use | Separate voices | $0 |
| Local dialogue models (Dia, VibeVoice, …) | Expressive dialogue | Yes | $0 plus a GPU; check licenses and project status |

\*A 10-minute episode is about 1,500 words, or 9,000 characters. Prices change often, so check them before committing. OpenAI's legacy TTS models are reportedly being retired in January 2027, so don't build on them.

**Choose with a blind listening test.**
- Render the same 2-minute script with each candidate.
- Rate naturalness, pronunciation, and how tiring it is to listen to for 10 minutes.

### 9.6 Security, privacy and compliance

- **API keys** stay on the server. The extension never holds LLM or TTS keys; it authenticates to your backend with a per-device token.
- **Retention:**
  - Raw snapshots expire after a configurable period, e.g. 30 days.
  - Digests and audio are kept until you delete them.
  - Deleting a snapshot removes everything derived from it.
  - If this ever has multiple users, honor deletions made on Reddit: re-check content and purge anything that was deleted there.
- **No training** on captured content. Reddit's terms prohibit it without consent.
- **Comments are untrusted input** (§6.1). The analysis stages have no tools that can change anything.
- **The RSS feed and audio URLs** are unguessable, can be revoked, and are kept out of podcast directories.
- **Pairing a phone:**
  - In the web app, Settings → Phones shows a one-time code, valid for 10 minutes, and a QR code. The QR code holds `redditlistener://pair?server=…&code=…`.
  - The phone scans it, opens the link, or takes the address and code typed in.
  - Each phone gets its own token. The server stores only a hash of it.
  - A phone can be removed from either client. Its next request gets `401`, and the app unpairs and says why.
- **On the phone:**
  - The token is encrypted with a key kept in the Android Keystore. If it can't be decrypted (after a backup is restored on a new phone, say), the app asks you to pair again.
  - The server usually runs at home and is reached over the home network or Tailscale, so the app allows plain HTTP. The pairing page warns when the address it shows is one a phone can't reach, such as `localhost`. Away from home, use a private network or HTTPS.
  - The Reddit login in the built-in browser stays in the phone's WebView. The capture bridge accepts messages only from reddit.com pages.

### 9.7 One API for both clients

- **Scope.** `/api/v1` covers everything the web pages do:
  - pairing and devices;
  - browse favorites, and checking a link before capture;
  - captures, snapshots and estimates;
  - digests: edits, section rewrites, the script, audio, versions, restore, export;
  - jobs, with server-sent events;
  - the library;
  - episodes: audio with range requests, listening progress;
  - settings, including the voice preview and the voice model download.
- **Conventions:**
  - JSON with snake_case names.
  - Errors are `{"detail": "…"}`, written as a sentence a person can act on, so the app shows it as it is.
  - `401` means the token is no longer valid: the app unpairs and shows the reason.
  - `409` on an edit means the digest has moved on, and the body carries the current digest.
  - Long operations answer `202` with a job. Clients follow `GET /jobs/{id}/events` and fall back to polling if the stream drops.
- **Contracts.**
  - The server's API tests compare real responses with `contracts/api/*.json`. `UPDATE_CONTRACT=1` rewrites the files after a deliberate change.
  - The Android tests decode the same files. The app's flow tests serve them from a fake server (§12).
  - So an API change shows up as a failing test on one side or the other, not as a crash on the phone.
- **One implementation.** The web routes and the API call the same service functions (`listener/services.py`, `listener/web/common.py`), so the two clients get the same rules, estimates and messages.

---

## 10. Cost and latency estimates (to be replaced by measurements in Phase 0)

Assumptions:
- About 120 prompt tokens per comment, including metadata.
- About 60% of comments are substantive.
- Output tokens, including thinking, dominate the cost.
- December 2026 list prices: Opus tier $4 input / $20 output per million tokens; Haiku tier $0.10 / $0.50.

| Thread | LLM, Opus tier for every stage | Haiku tier for extraction and judging | Economy (batch) | TTS (cloud) | End-to-end time |
|---|---|---|---|---|---|
| Small: ~100 comments, 3–5 min episode | ~$0.50 | ~$0.35 | About half | $0.05–0.50 | ~1–2 min |
| Medium: ~500 comments, 8 min | ~$1.50–2.00 | ~$0.70–0.90 | About half | $0.12–1.00 | ~2–4 min |
| Large: 2,000 comments analyzed, 10 min | ~$4–6 | ~$1.30–1.80 | About half | $0.15–1.20 | ~5–8 min (capture takes the longest) |

These figures are only rough. Phase 0 replaces them with measured numbers from the usage logged for each stage.

---

## 11. Development approach and roadmap

**Principles:**
- Settle data access and digest quality before building any UI.
- Build one end-to-end slice at a time.
- Every stage is a pure function from saved output to saved output, testable from the command line.
- Prompts and schemas are versioned files.
- The golden set has to pass before a prompt change ships.

| Phase | Scope | Done when | Rough size (solo, part-time) |
|---|---|---|---|
| **0. Settle the unknowns** | Verify browser capture (first task). Capture the 15–20 golden threads. Build a CLI: `listen digest snapshot.json --length 8m` produces digest.md, the script and an MP3 using one TTS provider. Build evaluation harness v0. | Three episodes you'd happily listen to; every quote and citation checks out; cost and time per thread measured | 1–2 weeks |
| **1. Personal MVP** | Capture extension and file import; API and worker. Web: paste URL → progress → digest with sources → audio player with chapters → download. SQLite and local files. Verification v1 (programmatic checks plus judge flags). | You use it daily for a week without going back to the raw thread | 2–4 weeks |
| **2. Trust and editing** | Sentence-level sources in the transcript; synced transcript; inline editing with re-verification; regenerate a section; re-render only changed audio segments; length, focus and naming options; preflight estimates; capture budgets with a coverage display; incremental refresh | The targets in §6.2 are met; edits re-render in seconds | 2–3 weeks |
| **3. Podcast polish** | Private RSS feed. Two-host mode: every host line that carries content must cite sources, and banter is capped. Voice choice and pronunciation dictionary; intro and outro; queue and playlists; PWA share target; Safari extension. | Episodes feel like a show, and two-host mode passes the same faithfulness bar | 2–3 weeks |
| **3b. Two platforms** | API v1 with phone pairing; listening positions synced through the server; the web Browse page and the extension's on-page button; the Android app: the built-in browser with capture, every screen of the web flow, background playback, downloads and notifications | Every row of §8.1 works on both clients; the flow tests pass against the shared fixtures | 3–4 weeks |
| **4. Public (gated)** | Only with access Reddit has approved (an agreement or a Devvit rebuild): accounts, multiple users, quotas and billing, syncing Reddit deletions, abuse prevention, terms of service and privacy pages, a product rename | You have written permission from Reddit | n/a |
| **5. More forums (later)** | Threads from forums other than Reddit. Each forum gets its own capture code and a `ThreadSource` adapter (§2.3) that emits the same raw format into the normalizer, so the pipeline, digest and audio stay as they are. Each forum's terms decide how its threads may be captured. The extension's name, Forum Listener, allows for this. | A second forum's threads pass the same golden-set gates as Reddit's | Per forum |

---

## 12. Testing

- **Unit tests:**
  - URL parsing: www, old, np and m domains; `/s/` share links; redd.it; comment permalinks; tracking parameters.
  - Tree building and expanding `more` and "continue this thread" stubs, using recorded fixtures.
  - Markdown cleaning and quote-span detection.
  - Quote verification, the chunker, the statistics and the quantifier phrases.
  - RSS and chapter writing.
- **Contract tests:** the LLM and TTS adapters run against mocks, and recorded real responses are checked against the schemas.
- **Golden-set regression runs** (with real LLM calls):
  - Run on demand and nightly, under a budget cap, not on every commit.
  - Report metrics against the previous run, with diffs of the outputs.
- **Audio checks:**
  - Duration within 15% of the target.
  - Integrated loudness within 1 LU of the target, with no clipping.
  - Chapters present and in order.
  - A high segment-cache hit rate on re-renders.
- **The Android app:**
  - JVM unit tests: URL parsing against the same test vectors the server uses (`contracts/reddit-urls.json`, `contracts/browse-targets.json`), decoding every API fixture, the API client against a mock server, pairing links, resume rules, the capture protocol and formatting.
  - Flow tests, run on the JVM with Robolectric and Compose's test tools. They drive the real screens and navigation against a fake server that answers with `contracts/api/`. The flows: pairing; home → digest → library → player; settings; a shared link; a notification; preflight → job; an edit saved, and an edit refused with `409`; unpairing; a phone removed on the server; listening offline.
  - Node tests for the script that runs the capture in the built-in browser.
  - A screen tour, run by hand: it renders the main screens to PNG files (a phone in light and dark, and a tablet), to look at the layouts next to the web app's.
  - No emulator is needed for any of these. Before a release, also capture a real thread on a real phone.
- **CI:** linting, type checks and unit tests on every push, for the server, the extension and the Android app (which also builds the APK). The golden-set runs are manual or nightly.

---

## 13. Decisions you need to make

1. **Is this a personal tool or a public product?** The answer decides the data path, accounts, compliance work and cost model. *Recommendation: personal first.*
2. **Data path.**
   - Browser capture plus import is the recommendation.
   - Do you already have a registered Data API app you could prototype with?
   - Is a Devvit build or a partnership with Reddit of interest later?
3. **Default narration:** a single narrator (recommended) or two hosts?
4. **TTS budget:**
   - Cheap cloud, about $0.15 per episode.
   - Premium, about $1 per episode.
   - Local and free.
5. **Hosting:** your own machine, or a small cloud server? A cloud server is needed if the RSS feed should work away from home.
6. **Usernames in audio by default:** roles only, or main participants?
7. **Frontend framework:** whichever you're most comfortable with.
8. **Phone app:** native Android (recommended in v2, §8.1), the PWA only, or a cross-platform framework? A cross-platform framework would still need native code for the browser bridge and background playback. iOS is out of scope for now.

---

## 14. Risks

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| Reddit changes or blocks browser capture | Medium to high | High | Source-independent pipeline; visible-capture and file-import fallbacks; no public launch on this path |
| Terms-of-service or legal exposure if shared publicly | High if public | High | Personal use only by default; public only with an agreement |
| Summary errors erode trust | Medium | High | Structure-first design, a verification stage, sources for every sentence, the golden set as a gate |
| Cost spikes on megathreads | Medium | Medium | Budgets, preflight estimates, caps, economy mode |
| TTS quality, pronunciation, listener fatigue | Medium | Medium | Blind listening test, pronunciation dictionary, style rules, spot-check listening |
| Providers retire models or change pricing | High | Low to medium | Adapters, model IDs in config, checks against the Models API |
| Personal stories get amplified as audio | Low (personal use) | Medium | Role-based naming, short quotes, no public sharing |
| Reddit changes its web app, or treats WebViews differently, and the built-in browser's capture breaks | Medium | High on the phone | The capture code is shared with the extension, so one fix covers both; visible capture as a fallback; share the link to the desktop instead |
| Signing in to Reddit with Google fails in the built-in browser (Google refuses sign-in from embedded WebViews) | High for Google accounts | Medium | Log in with a Reddit username and password in the built-in browser, as its start page says. Logged out, Reddit refuses a full capture, but the comments shown on the page can still be captured (visible capture). |
| The phone can't reach the server (it's at home, on another network, or the address is `localhost`) | Medium | High on the phone | The pairing page checks the address it shows; clear "can't reach" messages; downloaded episodes play offline, and positions sync later; Tailscale for away from home |
| Android throttles the built-in browser when the app is in the background, and a long capture stalls | Medium | Low | The app keeps the page running while a capture is in progress; a stalled capture ends with a message after 50 s of silence; captures are paced, so capturing again costs only time |
| The web and Android clients drift apart | Medium | Medium | One API and shared service functions; contract fixtures checked on both sides; the same wording; flow tests for every step of §8.1 |
| CI can't download the Android test runtime (Robolectric fetches Android jars from Maven Central) | Low | Low | Cached between runs; `ROBOLECTRIC_REPO_URL` points it at a mirror |

---

## Appendix A: Reddit thread data notes

**Comment listing:** `GET /comments/{post_id}.json`, with these parameters:
- `sort`: `confidence` (= "best"), `top`, `new`, `controversial`, `old`, `qa`.
- `limit`: the size of the first batch. The rest arrive as `more` stubs.
- `depth`, and `raw_json=1`.

**`more` stubs:**
- They look like `{"kind": "more", "data": {"count": N, "children": [ids…], "parent_id": "t1_…"}}`.
- Expand them with `/api/morechildren`, passing `link_id=t3_…` and up to 100 `children` IDs per call.
- Reddit's docs ask for only one such request at a time.

**"Continue this thread":**
- This is a `more` stub with no child IDs, at the maximum depth.
- Fetch that comment's permalink (`/comments/{post_id}/_/{comment_id}.json`) to get the deeper subtree.

**Gotchas:**
- Placeholders: `[deleted]` means the user deleted it; `[removed]` means mods or admins removed it. A parent can be deleted while its replies survive.
- Scores are fuzzed, and `score_hidden` is set on new comments.
- `num_comments` includes deleted and removed comments.
- AutoModerator and stickied mod comments.
- Markup: spoilers `>!…!<`, superscript `^`, and HTML entities unless `raw_json=1` is set.
- Edited comments may have `EDIT:` additions.
- Other post types: crossposts (`crosspost_parent_list`), link posts (`url`, `domain`), galleries, polls.

**URL forms to accept:**
- `reddit.com/r/{sub}/comments/{id}/{slug}/`, optionally followed by a comment ID.
- `/comments/{id}`.
- The `old.`, `np.`, `m.` and `new.` subdomains.
- `redd.it/{id}`.
- `/r/{sub}/s/{code}` share links (resolve the redirect in the browser).
- Strip the `utm_*`, `share_id` and `context` parameters.

## Appendix B: Sources (checked 2 Dec 2026)

- Reddit Help, Changelog, 8 Oct 2026 (public API timeline): https://support.reddithelp.com/hc/en-us/articles/54353370049684-Changelog-October-8-2026
- Reddit, r/redditdev, "Moving Data API apps to the Developer Platform": https://www.reddit.com/r/redditdev/comments/1wubcvf/moving_data_api_apps_to_the_developer_platform/
- PPC Land, "Reddit to halt public Data API access in March 2027 as 14,000 apps register": https://ppc.land/reddit-to-halt-public-data-api-access-in-march-2027-as-14-000-apps-register/
- Unite.AI, "Reddit sets dates to retire RSS feeds and close public API access": https://www.unite.ai/reddit-sets-dates-to-retire-rss-feeds-and-close-public-api-access/
- How2Shout, timeline summary: https://www.how2shout.com/news/reddit-rss-public-api-shutdown-dates.html
- DEV, on the shutdown of unauthenticated `.json` access (quotes the 28 May 2026 r/modnews announcement): https://dev.to/tonywangca/why-reddit-blocked-unauthenticated-json-in-2026-and-how-to-still-get-reddit-data-58b9
- Devvit HTTP fetch policy (official docs repo): https://github.com/reddit/devvit-docs/blob/main/docs/capabilities/server/http-fetch-policy.md
- DEV, Reddit API pricing and limits in 2026 (a secondary summary of Reddit's Data API wiki and terms): https://dev.to/pikacho/reddit-api-pricing-in-2026-the-free-tier-commercial-access-and-what-a-real-pull-costs-4b2k
- Claude docs:
  - Structured outputs: https://platform.claude.com/docs/en/build-with-claude/structured-outputs
  - Citations: https://platform.claude.com/docs/en/build-with-claude/citations
  - Prompt caching: https://platform.claude.com/docs/en/build-with-claude/prompt-caching
  - Batch processing: https://platform.claude.com/docs/en/build-with-claude/batch-processing
  - Models overview: https://platform.claude.com/docs/en/about-claude/models/overview
- TTS pricing snapshots (check before committing):
  - https://www.assemblyai.com/blog/tts-api-pricing
  - https://tokencost.app/blog/tts-api-pricing-2026

---

## Implementation status

*Updated 11 December 2026.* The decisions in §13 were made as follows:

- A personal tool.
- No Data API app: capture runs in the browser (the extension, and the Android app's built-in browser), with file import as a fallback.
- Free local TTS (Kokoro).
- FastAPI with server-rendered semantic HTML and vanilla JS, with no build step.
- A native Android app in Kotlin and Jetpack Compose, as a complete second client.

| Phase | Status |
|---|---|
| 0. Settle the unknowns | Done, with these substitutions: a synthetic golden set of 16 annotated threads instead of captured ones (real captures stay out of git); `listener digest` and the eval harness (`listener eval`) on the CLI; Kokoro as the TTS. Cost and time measurements against the live API are still open. |
| 1. Personal MVP | Done: the capture extension and file import, the API and background worker, the web flow (paste → capture → preflight → progress → digest with sources → player → download), SQLite (it records its schema version, so later releases upgrade a database in place, after a backup) and local files, and verification (programmatic checks, plus judge flags with Claude) |
| 2. Trust and editing | Done: sentence sources in the reading view and the synced transcript, inline editing with re-checks and versions, section regeneration, segment-level audio caching, length, focus, naming and coverage options, preflight estimates, coverage notes and incremental refresh ("what's new") |
| 3. Podcast polish | Mostly done: the private RSS feed with chapters and transcripts, two-host mode (content lines must cite sources, banter is limited by the prompt), voice choice, a pronunciation lexicon, the intro and outro, and a PWA share target. Not done: playlists, and Safari packaging of the extension. |
| 3b. Two platforms | Done: API v1 with phone pairing and per-device tokens; listening positions synced through the server; the web Browse page and the extension's "Digest this thread" button; the Android app with the built-in browser and capture, every screen of the web flow (home, browse, link check, preflight, progress, digest review and editing, library, player, settings), background playback with a sleep timer, downloads, job notifications and layouts for wide screens. Release 0.1.0 has a signed APK. Not done: a test on a physical phone (the flow tests run on the JVM), and iOS. |
| 4. Public | Not started; it needs Reddit's permission (§2). The extension is ready for an unlisted store listing: renamed **Forum Listener**, with one manifest for Chrome, Edge and Firefox, store packages built by `extension/tools/package.cjs`, and a privacy policy (`extension/PRIVACY.md`). |
| 5. More forums | Not started. Reddit is the only source so far. |

Changes from the plan that came out of building it:

- An **offline engine** implements every stage with rules, so the whole product works, and is tested, without an API key.
- Triage sets aside **comments that address instructions to AI summarizers**, and their authors' other comments. The coverage note says how many were ignored.
- The eval found the trap cases this needed: a cited moderator removal notice, an injected product plug, and quoted rebuttals counted toward the view they quote.
- The **Android flow tests** found bugs that unit tests had missed:
  - a crash on the home screen whenever the server failed;
  - a crash when the player service couldn't be reached;
  - a link shared to the app before its navigation was ready;
  - messages dismissed by the screen change they announced.

  They now run in CI with the rest of the tests.
- The **screen renders** showed the Android app still using Material's default purple tones for selected tabs, chips and switches, and gray boxes where the web app has bordered panels. The theme now maps every color role to the web app's CSS tokens, and a shared `Panel` matches the web's `.panel`.
- A **read-only demo** shows the web app without a server, and without real Reddit content. `listener demo-site` digests four golden threads with the offline engine, voices them with Kokoro, and saves the pages as static files for GitHub Pages. Forms and the other server calls show a note instead.

