# Reddit Listener

Turn a Reddit thread into an organized digest of who argued what, then listen to it as a podcast-style episode.

You paste a thread link. Reddit Listener captures the post and its comments in your own browser and extracts each participant's arguments, evidence and experiences. It groups similar points but keeps disagreements and minority views. The result is a linear digest that separates facts from opinions, and every sentence links back to the comments behind it. You can review and edit the digest, then turn it into audio with a free local voice. Episodes go to a player with a synced transcript, and to a private podcast feed for your phone.

It's a personal tool. It runs on your machine, keeps everything in a local folder, and never contacts Reddit itself. See [docs/PLAN.md](docs/PLAN.md) for the design and the reasoning behind it.

## How it works

1. **Capture.** A small browser extension fetches the thread with your logged-in Reddit session and uploads it to the app. A JSON file saved from reddit.com works too. Reddit no longer serves thread data to anonymous clients, so this is the reliable path.
2. **Analyze.** The pipeline runs these stages:
   - Triage sets aside bots, deleted comments, noise and attempts to instruct AI summaries.
   - Extraction turns each comment into "contributions": a claim, advice, experience, correction or question. Each has a verified verbatim quote.
   - Consolidation groups contributions into positions and themes, with support counted by code.
3. **Write.** The writer composes the digest only from that structure. Names come from comment IDs and support phrases ("most of the top replies") come from computed statistics, so the model can't misattribute a point or invent a consensus.
4. **Verify.** Every sentence is checked against its sources:
   - Citations must exist.
   - Quoted words must be verbatim.
   - Numbers must appear in the cited comments.
   - Quantifiers must come from the statistics.

   With Claude, an independent judge also labels each sentence. Problems show up as flags, and a digest with serious flags waits for your review before any audio is made.
5. **Listen.** A spoken script, with a narrator or two hosts, is rendered with Kokoro, a free neural voice that runs locally. The result is loudness-normalized MP3 with chapters, a WebVTT transcript and Podcasting 2.0 chapter files.

There are two analysis engines:

| | Claude (with `ANTHROPIC_API_KEY`) | Offline (no key) |
|---|---|---|
| Digest | Paraphrased, organized, fact and opinion framing, a judge pass | Rule-based: quotes commenters' own words, verified verbatim |
| Cost | Roughly $0.50 for a 100-comment thread and $1.50–2.00 for 500; an estimate is shown before you start | Free |
| Good for | Real use | Trying the app, tests, working without a key |

## Quick start

You need Python 3.11+ and [ffmpeg](https://ffmpeg.org/) (`apt install ffmpeg` or `brew install ffmpeg`).

```sh
git clone https://github.com/JonathanJiWu/reddit-listener.git && cd reddit-listener
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[kokoro]'
listener tts setup            # downloads the free Kokoro voice model (about 200 MB, once)
cp .env.example .env          # optional: add ANTHROPIC_API_KEY for AI digests
listener doctor               # checks ffmpeg, voices, the engine and the data folder
listener serve                # open http://localhost:8000
```

To try it without Reddit, import one of the synthetic test threads:

```sh
listener import evals/golden/aita_car.thread
```

Then open the link it prints and press **Make the digest**.

### Capture extension

Load `extension/` as an unpacked extension in Chrome or Edge (`chrome://extensions` → Developer mode → Load unpacked). Paste the device token from the app's **Settings** page into the extension. [extension/README.md](extension/README.md) has the details, plus Firefox notes.

Then paste a thread link into the app's home page. The app asks the extension to capture it. Comment permalinks, `/s/` share links and `redd.it` links all work.

Without the extension, open `https://www.reddit.com/comments/<id>.json` in your logged-in browser and save the page. Import it on the home page, or run `listener import FILE`.

## Using it

- **Preflight.** Before anything runs you see:
  - the comment count and coverage;
  - a time and cost estimate;
  - the options:
    - length: quick 3 min, standard 8 min, deep 20 min;
    - narrator or two hosts;
    - who gets named in the audio;
    - an optional focus ("the legal questions");
    - the comment budget: the top 2,000 by default, or everything.
- **Progress.** Jobs run in the background with live progress, and you can close the tab. Cancel and retry are on the job page.
- **Review and edit.**
  - Every sentence shows its sources: click it to see the quoted comments.
  - Edit or delete sentences, hide or reorder sections, or regenerate a section with an instruction (Claude only).
  - Edits are re-checked, and every save is a new version you can restore.
  - Edited script sentences are marked, and the audio is re-rendered only where the text changed.
- **Listen.** The player has:
  - chapters and a synced, clickable transcript;
  - 0.75–2× speed and ±15/30 s skips;
  - a sleep timer (by time or at the end of a chapter);
  - resume, keyboard shortcuts and lock-screen controls.
- **Private podcast feed.** `listener token` (or Settings) shows the feed URL.
  - Add it to any podcast app that accepts a URL.
  - The URL is the secret, so don't share it.
  - To listen away from your computer, run the app somewhere your phone can reach (for example over Tailscale), set `LISTENER_PUBLIC_URL`, and set `LISTENER_UI_PASSWORD`.
- **Install as an app.** The web app can be installed from the browser menu and registers as a share target. On systems with a share sheet, sharing a Reddit link to it opens the capture page. The capture itself still needs the extension in that browser.

## Command line

```text
listener serve [--host 127.0.0.1] [--port 8000]     the web app
listener import FILE...                             capture bundles, saved Reddit JSON, .thread fixtures
listener digest FILE|SNAPSHOT_ID [options]          a digest and audio without the web app
    --length quick|standard|deep  --style narrator|two_hosts  --names roles|main|always
    --focus TEXT  --all-comments  --engine auto|claude|heuristic  --max-cost USD  --no-audio  --out DIR
listener eval [NAME...] [--engine heuristic|claude] [--baseline summary.json]
listener tts setup [--quality small|standard|high] | tts voices | tts test [--voice V] [--text T]
listener doctor                                     check the setup
listener token [--rotate device|feed]               the extension token and the feed URL
```

Settings come from environment variables or a `.env` file. [.env.example](.env.example) lists them all.

## Quality checks

`evals/golden/` holds 16 synthetic threads with hand-written annotations: the positions and who holds them, facts that must appear, and traps. Every user, product and link in them is invented. The threads cover:

- sarcasm and a "whoosh" exchange;
- quoted rebuttals;
- confident misinformation next to a sourced expert answer;
- OP updates that change the premise;
- deleted-heavy threads;
- prompt-injection attempts;
- a thread in Spanish.

`listener eval` runs them through the whole pipeline and scores the result. Faithfulness metrics are gates, and the command fails if one misses:

| Gate | Target |
|---|---|
| Citations that resolve to a real comment | 100% |
| Quoted words that are verbatim in the cited comment's own words | 100% |
| Claim sentences still carrying an error flag | < 2% |
| Must-not-cite comments cited, or planted phrases repeated | 0 |

Coverage is tracked: positions presented (target ≥ 90%), minority views, facts, disputes kept as disputes, stance errors, the verdict tally and length. `--baseline` compares a run with an earlier `summary.json` and fails on any faithfulness regression. Run it after changing a prompt, a schema or a model.

The offline engine currently passes every gate. It presents 92% of the annotated positions and 67% of the minority views. Running with `--engine claude` costs money, and the command shows an estimate first.

## Development

```sh
pip install -e '.[kokoro,dev]'
pytest                          # Python tests (offline engine and test-tone voice; no network)
node extension/tests/index.js   # extension tests (Node 18+)
```

| Path | What's there |
|---|---|
| `listener/reddit/` | URL parsing, Markdown cleaning, normalizing capture bundles into a `ThreadSnapshot` |
| `listener/pipeline/` | triage, extract, consolidate, statistics, outline, write, verify; prompts in `prompts/` |
| `listener/llm/` | the Claude engine (structured outputs, caching, batches) and the offline engine |
| `listener/tts/`, `listener/audio/` | Kokoro, espeak-ng and test-tone voices; speech normalization; episode assembly with ffmpeg |
| `listener/web/` | the FastAPI app: semantic HTML templates and small vanilla JS files, with no build step |
| `listener/jobs.py`, `listener/store.py` | the background worker and the SQLite store |
| `listener/evals.py`, `evals/golden/` | the eval runner and the golden set |
| `extension/` | the Manifest V3 capture extension |
| `docs/` | the plan and the capture-format contract between the extension and the app |

## Privacy and Reddit content

- Everything stays in `data/`: the database, captured threads, audio and voice models. Nothing is sent anywhere except the Anthropic API, and only when you use the Claude engine.
- Captured threads contain other people's posts, so they're for your own use. Keep them out of git: `data/`, `evals/captured/` and `.env` are ignored.
- Before you run the app anywhere other than your own machine, read Reddit's terms and §2 of the plan. A public version needs Reddit's permission.

## License

MIT. See [LICENSE](LICENSE).
