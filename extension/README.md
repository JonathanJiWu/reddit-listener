# Forum Listener (browser extension)

This extension is the browser half of Forum Listener. It captures a thread **in your own logged-in browser** and uploads it to the Forum Listener app you run yourself (the Listener app, below). It supports Reddit for now; other forums may follow. Reddit no longer serves its JSON to unauthenticated clients, so the app never contacts Reddit itself: this extension fetches the thread from a reddit.com page, with your session, and hands the raw JSON to the app.

The contract with the app is [`docs/capture-format.md`](../docs/capture-format.md): the bundle format, the app endpoints and the page ↔ extension bridge.

Plain JavaScript, no build step, no dependencies. One Manifest V3 manifest works in Chrome and Edge 121 or later and in Firefox 140 or later (see [Firefox](#firefox)). [Publishing](#publishing) covers the store packages, and [PRIVACY.md](PRIVACY.md) is the privacy policy.

## Install (Chrome or Edge)

1. Open `chrome://extensions` (Edge: `edge://extensions`).
2. Turn on **Developer mode**.
3. Click **Load unpacked** and choose this `extension/` folder.
4. Pin **Forum Listener** to the toolbar if you want the button visible.

After changing or updating any file here (a `git pull` counts), click the reload icon on the extension's card. Until you do, the browser can keep running the old background script, even after a restart.

## Set up

1. Start the Listener app and open its **Settings** page. It shows the **device token**.
2. Click the extension's toolbar button. The **Settings** section opens the first time.
3. Paste the device token. Leave the app address at `http://localhost:8000` unless the app runs elsewhere.
4. Click **Test connection**. It saves the settings, then calls the app's `GET /api/ping` and `GET /api/whoami`. "Connected to the Listener app (version …). The device token works." means you are done.

You must also be **logged in to Reddit** in this browser profile.

## Use

**From the app.** Paste a thread link in the Listener app and press its **Capture** button. The app talks to the extension through the bridge (§4 of the contract): the extension opens the thread in a background tab, captures it there, closes the tab and uploads the snapshot. The app shows the progress and then the snapshot. If that thread is already open in a tab, that tab is used and left open.

**From the Reddit page.** While you read a thread on reddit.com, a small **Digest this thread** button sits in the bottom-right corner. Press it and the extension captures the tab you are in (the button shows the comment count as it goes, and ■ stops it). When the snapshot is saved, the Listener app's options page for it opens in a new tab next to the thread. × hides the button on that thread; the **Show a “Digest this thread” button** setting turns it off everywhere. Reddit is a single-page app, so the button follows you as you move between threads, and it is not shown on feeds, profiles or search.

**From the popup.** Open a thread on reddit.com, click the toolbar button and press **Capture this thread**. The popup shows what it is doing (opening, fetching, loading more replies, uploading). When it finishes, **Open in Listener** takes you to the snapshot's preflight page. You can close the popup during a capture; it keeps going, and the toolbar badge shows the count, then ✓ or !. **Cancel** stops it.

Any of these links works: `www.`, `old.`, `new.`, `np.` and `m.reddit.com` thread links, comment permalinks (the comment and its replies are captured), `/s/` share links and `redd.it` short links. Tracking parameters (`utm_*`, `share_id`, `context`) don't matter.

### Settings

| Setting | Default | Meaning |
|---|---|---|
| Listener app address | `http://localhost:8000` | Where snapshots are uploaded. Only pages at exactly this origin (scheme, host **and port**) can start captures through the bridge. Any address other than `http://localhost:*` or `http://127.0.0.1:*` asks for permission to contact it. |
| Device token | (empty) | From the app's Settings page. Sent as `Authorization: Bearer …` to the app only. |
| Max comments per capture | 2,000 | 500, 2,000, 5,000 or Unlimited. The app's Capture button may ask for a different cap per capture. |
| Mode | Full | **Full** loads the thread and its hidden replies through Reddit's JSON endpoints. **Visible** only reads the comments rendered on the page: no extra requests, but only what is loaded (the app marks it partial). Use it if full capture fails. |
| Pause between Reddit requests | 1000 ms | At least 500 ms. Applies to every capture, including ones started by the app. |
| Show a “Digest this thread” button on Reddit | On | The floating button on thread pages. Off removes it; pages already open lose it when reloaded. |

`localhost` and `127.0.0.1` are different origins. Use the address you actually open the app at.

## What it does on Reddit (etiquette)

- **Only when you ask.** Nothing runs in the background: no polling, no crawling. Each capture is one thread.
- **Your session, same origin.** Every Reddit request is a same-origin `fetch` from a reddit.com tab, with your cookies. No requests come from the app, and there are no proxies or spoofed headers.
- **One request at a time.** There are at least 1000 ms (your setting, never under 500 ms) between the end of one request and the start of the next.
  - On **HTTP 429** it waits for `Retry-After`, or backs off 5 s, 10 s, 20 s, and retries at most 3 times. If Reddit asks for more than 5 minutes, the capture stops instead.
  - When Reddit's `x-ratelimit-remaining` reaches 0, the next request waits for `x-ratelimit-reset`.
- **Stops when refused.** On HTTP 401/403, or a redirect to the login page, it stops with "Reddit refused the request — are you logged in?".
- **Budget.** A capture stops at the comment cap or at 150 requests, whichever comes first. `more` stubs are expanded highest value first, with at most 100 ids per `morechildren` call:
  - stubs whose parent has the higher score come first, then shallower ones;
  - top-level stubs rank like the post.
  - Whatever is left goes into `unexpanded`.

At the default pace, the 150-request budget takes about 3 minutes.

## Privacy

[PRIVACY.md](PRIVACY.md) is the privacy policy the stores link to. In technical terms:

- Captured data goes to one place: the Listener app address you configured. Nothing is sent anywhere else, and there is no analytics.
- The device token and settings live in `chrome.storage.local`. In Chrome and Edge, access is restricted to the extension's own pages and its service worker, so content scripts can't read the token. The token is sent only to the configured app.
- The bridge only listens to the app's own pages and only accepts messages from that page's own window and origin (§4).
- The button script (`onpage.js`) runs in the top frame of reddit.com pages. It reads only the page address, makes no requests, and lives in a closed shadow root, so the page can't read or restyle it. It can't see the device token: it asks the service worker whether the button is wanted, and the worker captures the tab's own address (from `chrome.tabs`), not anything the page says.
- The extension's permissions:
  - `tabs` reads the final URL of a thread tab;
  - `scripting` runs the capture in that tab;
  - `storage` keeps the settings.
- Host access covers reddit.com, redd.it and local addresses. Another app address is requested only when you set it.

## How it works

```
Listener app page ──postMessage──▶ bridge.js ──runtime port──▶ background.js (service worker)
                                                                │ opens/reuses a reddit.com tab, waits for load,
                                                                │ reads the final tab.url (resolves /s/ and redd.it)
                                                                ▼
                                    reddit.com tab: lib/capture-core.js + lib/page-runner.js
                                    (same-origin fetches with your session; progress + bundle over a port)
                                                                │
background.js ◀──── bundle in acknowledged 1 Mi-char chunks ────┘
      │
      └── POST {app}/api/captures (Bearer token) ──▶ { snapshot_id, preflight_url } ──▶ app page / popup
```

| File | Role |
|---|---|
| `manifest.json` | MV3 manifest for Chrome, Edge and Firefox. `bridge.js` is declared for `http://localhost/*` and `http://127.0.0.1/*`; `lib/capture-core.js` + `onpage.js` for reddit.com pages. |
| `background.js` | Service worker: job queue, tabs, injection, keep-alive, upload, connection test, bridge registration for a custom app address, the on-page button's port (`onpage`). |
| `bridge.js` | Content script on the app's pages (§4 of the contract). |
| `onpage.js` | Content script on reddit.com: the "Digest this thread" button. Its controller is DOM-free and tested in Node. |
| `lib/capture-core.js` | Everything that can be tested without a browser: URL parsing, endpoints, the paced request loop, stub priority, budget, bundle assembly, visible-mode scraper. `fetch`, `sleep` and `now` are injected. |
| `lib/page-runner.js` | Injected into the Reddit tab with the core; runs the capture there and streams the result back. |
| `lib/settings.js` | Settings defaults, validation and origin matching (shared by the worker, the popup and the tests). |
| `popup.html`, `popup.css`, `popup.js` | Toolbar popup. |
| `icons/`, `tools/make-icons.cjs` | Toolbar icons and the script that draws them. |
| `tools/package.cjs` | Builds the store packages (see [Publishing](#publishing)). |
| `PRIVACY.md` | The privacy policy. |

### Why the upload comes from the service worker

A public page (reddit.com) sending requests to `localhost` is blocked by the browser's private-network protections. The service worker has host permission for the app's origin, so it uploads from there. The app sees requests with `Origin: chrome-extension://<id>`.

### Long captures and the service worker's lifetime

Chrome stops an idle MV3 service worker after about 30 seconds. A capture can take minutes (150 paced requests, plus any `Retry-After` waits), so while a capture runs:

- the worker holds a **keep-alive** that calls `chrome.runtime.getPlatformInfo()` every 20 s. Since Chrome 110, extension API calls reset the idle timer.
- the Reddit tab sends **progress after every request** and a **heartbeat every 15 s** over its port. Since Chrome 114, port messages also keep the worker alive.
- no single event handler or API call runs anywhere near Chrome's 5-minute limit. Every step is its own short event.

Watchdogs keep a stuck capture from hanging forever:

| Watchdog | Limit |
|---|---|
| tab load | 60 s |
| runner start in the tab | 20 s |
| silence from the tab | 150 s (a `Retry-After` wait is at most 5 min, but heartbeats continue during it) |
| upload | 10 min |

If the browser still stops the worker mid-capture:

- the runner in the tab notices that its port closed and stops requesting from Reddit;
- the next worker start closes any background tab the extension had opened (recorded in `chrome.storage.session`);
- the app gets "The extension stopped before the capture finished. Try again."

### Large results

A bundle can be tens of MB (the app accepts up to 64 MB), so it never travels as one message:

1. The runner serializes it once.
2. It sends `result-start`, then `result-chunk` messages of at most 2^20 UTF-16 code units (about 1–3 MB). Each chunk waits for the worker's `ack` before the next goes out, which gives flow control and bounded memory.
3. Cuts never split a surrogate pair. Each chunk is turned into UTF-8 on its own, and a split emoji would become two U+FFFD characters.
4. The worker checks the chunk count and order, joins the chunks into a `Blob`, checks the 64 MB limit, and POSTs the `Blob` as the request body.

If a capture is too large, it says so and suggests a lower "Max comments".

### When Reddit reloads the page

Reddit doesn't always show the thread straight away:

- It can first answer with a blank browser-check page, which reloads itself into the thread a moment later. Requests made from it are refused.
- It moves a link without the title part (`/r/sub/comments/abc123/`, the form the app uses) to the thread's full address once the page has loaded.

Either takes the capture running in the page with it. So:

1. Before it fetches or reads anything, the runner waits until the page is Reddit's app, an old-Reddit thread or a page with text on it, such as Reddit's block page, which the capture then reports. It waits at most 15 s, then starts anyway.
2. When the page goes away mid-capture but the tab is still on the same thread, the worker waits for the new page and starts again, up to three times. A tab that closes or moves to another thread ends the capture with a message.

Chrome's `scripting.executeScript` drops `null`-valued properties from its `args`. "Unlimited" is therefore passed to the tab as the string `"unlimited"`, which the core reads as `null`.

### The app address, ports and permissions

- **Built-in addresses.** Match patterns without a port, such as `http://localhost/*`, match every port in Chrome. Firefox doesn't support ports in match patterns at all. So the bridge is injected on any local port. It then reports `backendMatches` by comparing the page's exact origin with the configured address. Captures are forwarded only from that origin. The worker checks the sender's origin again before it starts anything.
- **Other addresses** (for example `https://listener.example.com` or a LAN IP). When you press Save, the popup asks for the host permission `<scheme>://<host>/*`, again without a port. The worker then registers `bridge.js` for that pattern with `chrome.scripting.registerContentScripts` (persisted across restarts), and injects it into app tabs that are already open. If the permission is revoked, or you switch back to a local address, the registration is removed, and the old optional permission is released too.
- **After a reload or update**, the extension injects the bridge into open app tabs again. The bridge left behind by the old version detects that it is orphaned (`chrome.runtime.id` is gone). It unhooks itself without answering, so the app never sees a stray "extension isn't responding" error.

## Limitations

- **Logged-in browser only.** If you're logged out, or Reddit changes its JSON endpoints, full capture fails with a clear message. Try **Visible** mode then.
- **Visible mode** only gets what the page has rendered. It doesn't click "more replies", so collapsed and unloaded comments are missing, and scores can be hidden. It reads new Reddit (`shreddit-comment` elements) and old Reddit (`.thing.comment`) markup. Reddit can change that markup at any time. Bodies are converted from the rendered HTML back to Markdown on a best-effort basis.
- **The budget is a cap, not a goal.** Very large threads come back partial. `stats.budget_hit` and `unexpanded` say what was left.
- **Sort.** Full captures use the sort the app requests (default: best/`confidence`). The `?sort=` of a pasted link is ignored. Visible captures record the sort the page shows.
- **One capture at a time.** A second request waits for the first. The same thread with the same options joins the running capture.
- **Automatic background tab.** The automatic tab opens next to the app's tab, unfocused. Closing it, or moving it to another thread, ends the capture with a message.
- **`m.reddit.com` links** are opened on `www.reddit.com`.

## Firefox

The same files work in Firefox 140 or later, and Mozilla's validator passes the package. It was tried in Firefox 162, as a temporary add-on driven by a test script:

- the app's capture page reaches the extension;
- the **Digest this thread** button shows on a thread and starts a capture;
- a visible-mode capture of a public thread reaches the app.

Full captures couldn't be tried there: Reddit refuses JSON requests from that test machine, in Chrome too.

To load it: `about:debugging` → This Firefox → **Load Temporary Add-on…** → `manifest.json`. A temporary add-on is removed when Firefox closes; for a lasting install, use the signed package from [Publishing](#publishing).

How the manifest serves both browsers:

- **Background.** Firefox has no extension service workers. It runs `background.scripts` as an event page; Chrome runs `background.service_worker` and ignores `scripts` (since Chrome 121, hence the minimum). `background.js` calls `importScripts` only when it exists, so the same file works in both. A test checks that `scripts` lists exactly what `background.js` imports.
- **Add-on ID.** `browser_specific_settings.gecko.id` is `forum-listener@jonathanjiwu.github.io`. addons.mozilla.org ties the add-on and its updates to this ID, so it must not change after the first upload.
- **Data consent.** `data_collection_permissions` declares `websiteContent` as required: the thread you capture leaves the extension for your Listener app. Firefox 140+ shows this at install. Older versions would need a consent screen of the extension's own, hence the minimum.
- **Firefox for Android** isn't supported yet. The manifest has no `gecko_android` key, which would list the add-on for Android on addons.mozilla.org. Mozilla's validator warns that the minimum version doesn't cover Android; that warning is expected.

What differs from Chrome:

1. **Site access.** Since Firefox 127 the install prompt lists reddit.com, redd.it and localhost, and installing grants them. Users can revoke them in `about:addons` → Forum Listener → Permissions; without them, neither the bridge nor the capture can run.
2. **No ports in match patterns.** The manifest doesn't use any. The exact-origin check (port included) happens in code, as in Chrome.
3. **Custom app address.** The popup may close when Firefox shows the permission prompt. Allow, then open the popup and press Save again.
4. **Token storage.** `storage.local.setAccessLevel` doesn't exist in Firefox (the call is skipped). There, the token is readable by the extension's own content scripts, but still not by web pages.
5. **Keep-alive.** It relies on Chrome's rule that API calls and port messages keep the service worker alive. Firefox's event page follows its own idle rules. The heartbeats over the open port should keep it busy, but watch long captures (hundreds of requests, or long `Retry-After` waits).
6. **Same-origin fetches.** Content scripts in Firefox MV3 make their `fetch` requests from the page's origin with its cookies, which is what the capture relies on.
7. **Content-script globals.** A Firefox content script's `globalThis` is a sandbox that reaches the page's `window` through its prototype; it isn't `window` itself. So the bridge listens on `window` (messages from the page come from `window`), and the Digest button's top-frame check compares with `window`. `tests/firefox-sandbox.test.cjs` runs both scripts in such a sandbox.
8. **Error pages.** On a tab showing one of Firefox's error pages (no connection, a certificate warning), running a script fails with "Missing host permission for the tab". So before it says site access is missing, the worker checks whether the extension has access to the tab's address. If it has, it reports that Reddit didn't load instead.

## Publishing

`node extension/tools/package.cjs` builds both store packages into `dist/`:

- `forum-listener-<version>-chrome.zip`, for the Chrome Web Store and Microsoft Edge Add-ons;
- `forum-listener-<version>-firefox.zip`, for addons.mozilla.org.

Each package keeps only the manifest keys its browser uses, and leaves out tests, tools and Markdown files. The same files always make the same zip. CI builds both on every run, checks the Firefox one with Mozilla's validator (`addons-linter`, the check addons.mozilla.org runs), and keeps them as the `extension-store-packages` artifact.

Raise `version` in `manifest.json` before each upload: the stores refuse a version number they already have.

**Unlisted, for now.** A public listing would offer the capture tool to anyone, and [§2 of the plan](../docs/PLAN.md#2-reddit-access-in-december-2026) says that needs Reddit's permission. Both stores offer a link-only option, reviewed the same way as a public listing:

- **Chrome Web Store:** visibility *Unlisted*. Anyone with the item's link can install it; it doesn't show up in search.
- **addons.mozilla.org:** *On your own* (self-distribution). Mozilla signs the package, and you host the signed file. Firefox installs only signed add-ons.

What the stores ask for:

| Field | Answer |
|---|---|
| Privacy policy | `https://github.com/JonathanJiWu/reddit-listener/blob/main/extension/PRIVACY.md` |
| Single purpose (Chrome) | Captures the forum thread you choose, in your logged-in browser, and sends it to the Listener app you run yourself. |
| Permission reasons (Chrome) | The [permissions table](PRIVACY.md#permissions) in the privacy policy. |
| Remote code (Chrome) | No: everything the extension runs is in the package. |
| Data use (Chrome) | Website content: the thread the user captures, sent only to the user's own Listener app. |
| Data collection (Firefox) | Already in the manifest: `websiteContent`, required. |
| Source code (Firefox) | Not needed: the files aren't minified or bundled. |
| Screenshots (Chrome) | At least one, 1280×800 or 640×400. |

Notes for reviewers, since the extension does nothing on its own:

> Forum Listener sends Reddit threads to the Listener app, which the user runs on their own computer. To try it: install Python 3.11+, then run `git clone https://github.com/JonathanJiWu/reddit-listener.git && cd reddit-listener && python3 -m venv .venv && . .venv/bin/activate && pip install -e . && listener serve`. Open http://localhost:8000/settings, click **Show the device token** and copy it into the extension's popup (Settings → Device token → Save → Test connection). Then, logged in to Reddit, open any thread and press **Capture this thread** in the popup. When it's done, **Open in Listener** shows the captured thread in the app. Logged out, Reddit refuses the requests and the extension says so. A read-only demo of the app: https://jonathanjiwu.github.io/reddit-listener/

## Development

Run the tests with Node 22's built-in runner. They need no network and no dependencies:

```sh
node --test extension/tests/
```

On Node 22, `node --test <dir>` treats a directory argument as a module path and runs `<dir>/index.js`. `tests/index.js` loads every `*.test.cjs` file, so that exact command runs the suite. Running `node --test` from `extension/`, or `node --test extension/tests/*.test.cjs`, also works.

| Test file | What it covers |
|---|---|
| `tests/capture-core.test.cjs` | A fake Reddit behind an injected `fetch`, with a virtual clock. Initial fetch, exact bundle fields, stub priority and ≤ 100-id batching, continue-this-thread, 429 with `Retry-After` and backoff, 401/403, login redirects, comment and request budgets, comment permalinks, share links, pacing, `x-ratelimit` headers, server errors, cancellation, progress. |
| `tests/urls.test.cjs` | URL parsing for every link form, endpoint strings, `Retry-After`, option limits. |
| `tests/bridge.test.cjs` | The bridge's message validation, ping/pong, the backend-match and token checks, progress and result relaying, disconnects, duplicate requests, orphan clean-up. |
| `tests/page-runner.test.cjs` | The in-tab runner in a `vm` context. Chunked transfer with acks and surrogate pairs, cancellation, refusal, visible mode, waiting out Reddit's blank check page. |
| `tests/firefox-sandbox.test.cjs` | `bridge.js` and `onpage.js` in a sandbox built like Firefox's, where `window` isn't `globalThis`. |
| `tests/visible.test.cjs` | The visible-mode scraper on new- and old-Reddit markup (a tiny DOM in `tests/helpers/mini-dom.cjs`), the synthetic listing, HTML → Markdown. |
| `tests/settings.test.cjs` | Address parsing, exact-origin matching, permission patterns, settings defaults and limits. |
| `tests/package.test.cjs` | The manifest for both browsers, the store packages' manifests and files, repeatable zips. |

To redraw the icons (no dependencies):

```sh
node extension/tools/make-icons.cjs
```
