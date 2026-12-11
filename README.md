# Forum Listener

Turn a Reddit thread into an organized digest of who argued what, then listen to it as a podcast-style episode. Use it in the web app or in the Android app: each one does the whole job, on the same server.

You find a thread in the built-in browser, or paste or share a link. Forum Listener captures the post and its comments in your own browser and extracts each participant's arguments, evidence and experiences. It groups similar points but keeps disagreements and minority views. The result is a linear digest that separates facts from opinions, and every sentence links back to the comments behind it. You can review and edit the digest, then turn it into audio with a free local voice. Episodes go to a player with a synced transcript, and to a private podcast feed for your phone.

It's a personal tool. It runs on your machine, keeps everything in a local folder, and never contacts Reddit itself. See [docs/PLAN.md](docs/PLAN.md) for the design and the reasoning behind it.

It supports Reddit for now; other forums may follow. Until its first release it was called Reddit Listener, and the repository still has that name.

**Try it:**
- [The demo](https://jonathanjiwu.github.io/reddit-listener/) is a read-only copy of the web app with four made-up threads. You can read the digests and play the episodes. Capturing and making digests need your own copy (see the quick start).
- [The Android app](https://github.com/JonathanJiWu/reddit-listener/releases/latest) is on the releases page.

## How it works

1. **Capture.** The thread is fetched with your logged-in Reddit session and uploaded to the app: by a small extension in your desktop browser, or by the Android app's built-in browser, which runs the same capture code. A JSON file saved from reddit.com works too. Reddit no longer serves thread data to anonymous clients, so this is the reliable path.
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

To update, run `git pull`, then the same `pip install -e '.[kokoro]'`. The next start upgrades the database in place, after saving a copy next to it (`data/listener.sqlite3.v<old version>.bak`). If you use the capture extension, also click the reload icon on its card in `chrome://extensions`: the browser can keep running the old version, even after a restart, until you do. [CHANGELOG.md](CHANGELOG.md) says what changed.

### Capture extension

The browser extension is called **Forum Listener**. It supports Reddit for now. Load `extension/` as an unpacked extension in Chrome or Edge (`chrome://extensions` → Developer mode → Load unpacked), or in Firefox as a temporary add-on (`about:debugging` → This Firefox → Load Temporary Add-on). Paste the device token from the app's **Settings** page into the extension. [extension/README.md](extension/README.md) has the details, including Firefox and the store packages.

Then paste a thread link into the app's home page. The app asks the extension to capture it. Comment permalinks, `/s/` share links and `redd.it` links all work.

Without the extension, open `https://www.reddit.com/comments/<id>.json` in your logged-in browser and save the page. Import it on the home page, or run `listener import FILE`.

## The Android app

The app does everything the web app does, against the same server:
- browse Reddit in a built-in browser and capture threads there;
- start digests and follow their progress, with a notification when one is ready;
- review and edit digests;
- listen with the screen off, or offline.

Digests, edits, favorite subreddits and listening positions are shared with the web app, so you can start on one and carry on with the other.

**Get it.** Download `forum-listener-0.1.0.apk` from the [latest release](https://github.com/JonathanJiWu/reddit-listener/releases/latest) and open it on the phone. The first time, Android asks you to allow installs from your browser or file manager. It needs Android 8.0 or newer. The release notes give the file's SHA-256 checksum and the signing certificate's fingerprint, so you can check what you downloaded.

There are two other ways to get it: build it yourself (below), or download the `forum-listener-debug-apk` artifact from any CI run. The debug build installs as a separate app, next to the release.

**Pair it with your server:**
1. Start the server so the phone can reach it, on the same Wi-Fi or over Tailscale. Use your computer's address:

   ```sh
   LISTENER_UI_PASSWORD=choose-one LISTENER_PUBLIC_URL=http://192.168.1.20:8000 listener serve --host 0.0.0.0
   ```

2. In the web app, open **Settings → Phones** and press **Pair a phone**. The page warns you if the address it shows can't be reached from a phone.
3. In the app, tap **Scan the QR code**, or type the address and the 8-digit code. A code works once, for 10 minutes.

Each phone gets its own token, kept encrypted on the phone. Remove a phone from the settings of either app.

**Browse and capture:**
- The **Browse** tab shows your subreddits, suggestions and recent threads. Reddit opens in the built-in browser.
- Log in to Reddit there with your username and password. Signing in with Google or Apple doesn't work inside apps.
- Logged out, Reddit refuses full captures. You can still capture the comments shown on the page.
- On a thread, tap **Digest this thread**. Or share a link to Forum Listener from the Reddit app, or from any other app.

**Listen.** Playback carries on in the background, with notification, lock-screen and headset controls. Download an episode to listen offline; a setting limits downloads to Wi-Fi.

**Build it yourself.** You need JDK 17 or newer and the Android SDK with platform 37.2 (`sdkmanager "platforms;android-37.2"`). Point `android/local.properties` at the SDK (`sdk.dir=…`) or set `ANDROID_HOME`.

```sh
cd android
./gradlew assembleDebug        # app/build/outputs/apk/debug/app-debug.apk
./gradlew testDebugUnitTest    # unit and flow tests; no phone or emulator needed
```

For a release build, put `store_file`, `store_password`, `key_alias` and `key_password` in `android/keystore.properties` (or set `LISTENER_STORE_FILE` and the others). Then run `./gradlew assembleRelease`. Without them, the release build is signed with the debug key, which is fine for your own phone.

## Using it

- **Browse.** Your subreddits, suggestions and recently captured threads, and a box that goes to a thread, a subreddit, a user or a search.
  - On the web, Reddit opens in a tab next to the app, and the extension adds a **Digest this thread** button to every thread page.
  - In the Android app, Reddit opens in the built-in browser.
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
- **Install as an app.** The web app can be installed from the browser menu and registers as a share target. On systems with a share sheet, sharing a Reddit link to it opens the capture page. The capture itself still needs the extension in that browser. On Android, the app (above) captures on its own.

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
listener demo-site FOLDER [--base-path PATH]        the read-only demo, as static files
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
node extension/tools/package.cjs   # the extension's store packages for Chrome and Firefox, in dist/
node --test android/app/src/test/js/android-runner.test.cjs   # the Android app's capture runner
(cd android && ./gradlew testDebugUnitTest)                     # Android unit and flow tests
```

To look at the Android screens without a phone, `LISTENER_SCREENS=/tmp/screens ./gradlew testDebugUnitTest --tests '*ScreenTourTest*'` (in `android/`) renders the main ones to PNG files: a phone in light and dark, and a tablet.

The demo is made by `listener demo-site`, which needs the `dev` extra. It digests four golden threads with the offline engine, voices them with Kokoro when it's set up, and saves every page the web app shows for them. Links are relative, and whatever needs the server shows a note instead. The demo is served from the `gh-pages` branch. To update it:

```sh
git worktree add ../gh-pages gh-pages
listener demo-site ../gh-pages --base-path /reddit-listener/
cd ../gh-pages && git add -A && git commit -m "Update the demo" && git push
```

The API is described by example: the server's tests compare its responses with `contracts/api/*.json`, and the Android tests decode the same files. After a deliberate API change, rewrite them with `UPDATE_CONTRACT=1 pytest tests/test_api.py`, then run the Android tests.

| Path | What's there |
|---|---|
| `listener/reddit/` | URL parsing, Markdown cleaning, normalizing capture bundles into a `ThreadSnapshot` |
| `listener/pipeline/` | triage, extract, consolidate, statistics, outline, write, verify; prompts in `prompts/` |
| `listener/llm/` | the Claude engine (structured outputs, caching, batches) and the offline engine |
| `listener/tts/`, `listener/audio/` | Kokoro, espeak-ng and test-tone voices; speech normalization; episode assembly with ffmpeg |
| `listener/web/` | the FastAPI app: semantic HTML templates and small vanilla JS files, with no build step, and the JSON API for the Android app (`/api/v1`) |
| `listener/jobs.py`, `listener/store.py` | the background worker and the SQLite store |
| `listener/evals.py`, `evals/golden/` | the eval runner and the golden set |
| `extension/` | Forum Listener, the Manifest V3 capture extension for Chrome, Edge and Firefox; `lib/capture-core.js` also runs in the Android app's browser |
| `android/` | the Android app: Kotlin and Jetpack Compose, Media3 for playback, WorkManager for downloads and notifications |
| `contracts/` | API fixtures and URL test vectors that the server's and the app's tests both use |
| `docs/` | the plan and the capture-format contract between the capture code and the app |

## Privacy and Reddit content

- Everything stays in `data/`: the database, captured threads, audio and voice models. Nothing is sent anywhere except the Anthropic API, and only when you use the Claude engine.
- The Android app talks to your server, and to Reddit in its built-in browser. Your Reddit login stays in that browser on the phone; the server never sees it. Links to other sites open in your usual browser, and the pairing QR code is read by Google Play services' on-device scanner.
- Captured threads contain other people's posts, so they're for your own use. Keep them out of git: `data/`, `evals/captured/` and `.env` are ignored.
- Before you run the app anywhere other than your own machine, read Reddit's terms and §2 of the plan. A public version needs Reddit's permission.

## License

MIT. See [LICENSE](LICENSE).
