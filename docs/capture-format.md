# Capture format and extension protocol

This is the contract between the **capture extension** (`extension/`), which runs in your logged-in browser, and the **Listener app** (`listener/`), which runs on your machine. The app never contacts Reddit itself. The extension captures a thread from a reddit.com page and uploads it to the app as a *capture bundle*.

## 1. Capture bundle (`forum-listener.capture.v1`)

```jsonc
{
  "format": "forum-listener.capture.v1",
  "source": "browser_extension",            // or "file_import", "fixture"
  "captured_at": "2026-12-02T19:30:00Z",    // ISO-8601 UTC
  "url": "https://www.reddit.com/r/sub/comments/abc123/slug/",   // canonical thread URL after redirects
  "requested_url": "https://www.reddit.com/r/sub/s/XyZ",        // what the user pasted (may be a share link)
  "post_id": "abc123",                       // base-36 id, without the "t3_" prefix
  "focus_comment_id": null,                  // "def456" when a comment permalink was captured
  "sort": "confidence",                      // Reddit sort used: confidence (best), top, new, old, controversial, qa
  "listings": [ /* raw responses, see below */ ],
  "more_children": [ /* raw responses, see below */ ],
  "unexpanded": [                            // "more" stubs left unexpanded (budget hit or errors)
    { "parent_id": "t1_xxx", "count": 12, "children": ["a1", "b2"], "depth": 3 }
  ],
  "stats": {
    "requests": 17,
    "budget_hit": false,
    "max_comments": 2000,
    "elapsed_ms": 18000,
    "errors": ["morechildren failed for 3 ids: HTTP 500"]
  },
  "client": { "name": "forum-listener-extension", "version": "0.1.0", "mode": "full" }   // mode: full | visible
}
```

Captures saved before the product was renamed say `"format": "reddit-listener.capture.v1"`. The app reads them the same way.

### `listings`

`listings` is an array of **raw, unmodified** JSON responses from Reddit's thread endpoint. Each element is the two-item array Reddit returns: `[post_listing, comment_listing]`.

- **Element 0** is the initial fetch: `GET /comments/{post_id}.json?raw_json=1&limit=500&sort={sort}`. For a comment permalink, the URL is `/comments/{post_id}/_/{comment_id}.json?...` instead.
- **Later elements** come from "continue this thread" fetches: `GET /comments/{post_id}/_/{comment_id}.json?raw_json=1&limit=500&sort={sort}`. Their comment listing starts at that comment, with its replies nested.

### `more_children`

`more_children` is an array of **raw, unmodified** JSON responses from `GET /api/morechildren.json?api_type=json&raw_json=1&link_id=t3_{post_id}&children={comma-separated ids}&sort={sort}&limit_children=false`.

- Each response has the shape `{"json": {"errors": [], "data": {"things": [ {kind: "t1"|"more", data: {...}} ]}}}`.
- The things in a response are flat. Their nesting is given only by `parent_id`.

The app merges every comment it finds across all of these responses, deduplicates them by id, and rebuilds the tree from `parent_id`. The extension does **not** need to stitch trees together.

### Raw Reddit shapes the app relies on

- **Comment** (`kind: "t1"`): `id`, `name` (`t1_…`), `parent_id` (`t1_…` or `t3_…`), `link_id`, `author`, `body`, `score`, `created_utc`, `edited` (`false` or a timestamp), `depth`, `is_submitter`, `distinguished`, `stickied`, `score_hidden`, `collapsed`, `permalink`, and `replies`. `replies` is either `""` or a Listing.
- **"More" stub** (`kind: "more"`): `id`, `parent_id`, `count`, `depth`, `children` (a list of ids).
  - A stub with `count: 0` and an empty `children` list (usually `id: "_"`) means **"continue this thread"**. The deeper replies of `parent_id` must be fetched from that comment's permalink.

### Visible mode

Visible mode is the fallback for when the JSON endpoints are unavailable. The extension reads the comments rendered on the page and builds **one synthetic `listings[0]`** in the same Reddit shape:

- a `t3` post plus `t1` comments, each with at least `id`, `parent_id`, `author`, `body`, `score` (or `null`), `depth` and `created_utc` (or `null`);
- `client.mode` set to `"visible"`;
- `more_children` set to `[]`.

The app labels these snapshots as partial.

### File import

The app also accepts a plain saved Reddit thread file: the raw `[post_listing, comment_listing]` array you get by opening `https://www.reddit.com/comments/{id}.json` in a logged-in browser and saving it. It treats that as a bundle with one listing.

## 2. Capture etiquette (what the extension must do)

- **Only on demand.** Capture runs only when you ask (popup button, or the app's "Capture" button). No background crawling or polling.
- **Logged-in session only.** All Reddit requests run in a reddit.com page context (a content script, same origin), using your logged-in session. There are no requests from the backend, no proxies, and no spoofed headers.
- **Sequential and paced.** One Reddit request at a time, at least `delayMs` between requests (default 1000 ms, minimum 500 ms). On HTTP 429, wait for `Retry-After` (or back off: 5 s, then 10 s, then 20 s) and retry at most 3 times.
- **Stop when refused.** On HTTP 401 or 403, stop and report "Reddit refused the request — are you logged in?".
- **Budget.** Default 2,000 comments or 150 requests, whichever comes first. The comment cap is configurable: 500 / 2,000 / 5,000 / unlimited. Expand `more` stubs highest-value first: stubs whose parent has a higher score come first, then shallower depth; top-level stubs rank like the post. Each `morechildren` call takes at most 100 ids.
- **Record the leftovers.** Anything left unexpanded goes in `unexpanded`.

## 3. App endpoints used by the extension

The device token is shown on the app's **Settings** page. The extension stores it in `chrome.storage.local`.

| Method & path | Auth | Purpose |
|---|---|---|
| `GET /api/ping` | none | `{"app": "forum-listener", "version": "0.1.0"}`. Used to check that the backend URL is right. |
| `GET /api/whoami` | `Authorization: Bearer <device token>` | `200 {"ok": true}` or `401`. Used to check the token. |
| `POST /api/captures` | `Authorization: Bearer <device token>`, `Content-Type: application/json` | The body is a capture bundle (up to 64 MB). Returns `201 {"snapshot_id", "thread_id", "title", "comment_count", "preflight_url"}`. `preflight_url` is absolute. |

The extension uploads from its **background service worker**, which has host permission for the app's origin. It does not upload from the reddit.com content script, because a public page sending requests to `localhost` is blocked by the browser's private-network protections.

## 4. Web app ↔ extension bridge (`window.postMessage`)

The extension injects `bridge.js` into the Listener app's pages. By default the app runs on `http://localhost:*` or `http://127.0.0.1:*`; another origin works once you set it in the extension and grant permission. The page and the bridge talk through `window.postMessage`:

```js
// page → extension
window.postMessage({ source: "forum-listener-app", type: "ping", requestId }, location.origin)
window.postMessage({ source: "forum-listener-app", type: "capture", requestId, url,
                     options: { maxComments: 2000 } }, location.origin)   // mode: "full" | "visible" is optional

// extension → page
{ source: "forum-listener-extension", type: "pong", requestId, version, configured, backendMatches }
{ source: "forum-listener-extension", type: "capture-progress", requestId,
  phase: "opening" | "fetching" | "expanding" | "uploading", comments, requests, message }
{ source: "forum-listener-extension", type: "capture-result", requestId,
  ok: true, snapshotId, preflightUrl }        // or { ok: false, error, code? }
```

Without `options.mode`, the extension's own Mode setting applies. The app asks for `"visible"` only when the user picks that fallback after a refusal. A failed result carries the capture's error `code` when there is one: `"refused"` means Reddit refused the requests (not logged in, or blocked), so the comments the page shows may still be readable.

Rules:

- **Bridge input.** The bridge accepts only messages where `event.source === window`, `event.origin === location.origin` and `data.source === "forum-listener-app"`.
- **Capture requests.** The bridge forwards a capture request only if the page's origin matches the backend URL configured in the extension (`backendMatches`). The capture always uploads to that configured backend.
- **Where capture runs.** The background script opens the thread in a **background tab** (`active: false`), or reuses a tab already showing that thread. It waits for the tab to load, then reads the final `tab.url`, which resolves `/s/` share links and `redd.it` short links. It runs the capture in that tab and closes the tab afterwards if it opened it.
