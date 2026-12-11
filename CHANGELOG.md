# Changelog

## 0.1.0 (December 2026)

The first release: the web app, the capture extension and the Android app.

### The web app

- Capture a thread with the extension, which uses your logged-in browser, or import a JSON file saved from reddit.com. Thread, comment, `/s/` share and `redd.it` links all work.
- If Reddit refuses the extension's requests, the capture page offers to capture just the comments the page shows. Reddit's “blocked by network security” and “prove your humanity” pages get a message of their own.
- Browse your subreddits, suggestions and recently captured threads.
- Preflight shows the coverage, a time and cost estimate, and the options: length, narrator or two hosts, who gets named, an optional focus and the comment budget.
- Jobs run in the background with live progress, cancel and retry, and resume after a restart.
- The digest separates facts from opinions, and every sentence links to the comments behind it. Edits are re-checked and saved as versions you can restore.
- Audio uses Kokoro, a free voice that runs locally. You get an MP3 with chapters and a WebVTT transcript, a player with a synced transcript, and a private podcast feed.
- Two analysis engines: Claude, with an API key, and an offline engine that needs no key.
- The command line: `serve`, `import`, `digest`, `eval`, `tts`, `doctor`, `token` and `demo-site`.

### The browser extension

- It's called **Forum Listener**. It supports Reddit; other forums may follow.
- One manifest works in Chrome and Edge 121+ and in Firefox 140+. `node extension/tools/package.cjs` builds the packages for the Chrome Web Store and addons.mozilla.org, and [extension/PRIVACY.md](extension/PRIVACY.md) is its privacy policy.
- Captures wait out Reddit's blank browser-check page, and start again when Reddit reloads the thread's page or moves it to the thread's full address.

### The Android app

- A built-in Reddit browser that captures threads. Links shared from other apps work too.
- Every screen of the web flow, against the same server: preflight, progress with notifications, review and editing, the library and settings.
- A player with background playback, lock-screen controls, a sleep timer and offline downloads.
- Pairing with a single-use code or a QR code. Listening positions sync with the web app.

### Data

- Everything stays in the data folder. The only thing that leaves it is requests to the Anthropic API, when you use Claude.
- The database records its schema version. A later release upgrades a 0.1.0 database in place, after saving a copy next to it (`listener.sqlite3.v1.bak`). A database from a newer release is refused rather than changed.
- The voice model download checks each file against its published SHA-256, and resumes where it stopped.

### Known limits

- Capture is tested against a simulated Reddit. On reddit.com itself it has only been tried from a cloud server. There Reddit blocks full captures, and the extension recognises the block page and says so; a visible-mode capture of a public thread worked in Firefox. A logged-in capture from a home connection hasn't been tried yet.
- The Claude engine's requests follow the current API documentation, but no full digest has been run against the live API yet. The cost estimates come from published prices.
- The Android app's tests run on a computer (Robolectric). It hasn't been run on a physical phone yet.
- The extension isn't in the browser stores yet, so you load it unpacked (Chrome, Edge) or as a temporary add-on (Firefox).
- The Python tests run on Linux and macOS. Windows isn't tested.
- It's a personal tool. Running it for other people needs Reddit's permission.
