/*
 * Reddit Listener capture core.
 *
 * Pure capture logic, shared by the extension and the Node tests:
 *   - Reddit URL parsing and endpoint URLs,
 *   - the sequential, paced request loop ("full" mode),
 *   - the DOM scraper ("visible" mode),
 *   - assembling the reddit-listener.capture.v1 bundle (see docs/capture-format.md).
 *
 * Nothing here calls chrome.* APIs. The network, timers and clock are injected
 * (fetch, sleep, now), so the same code runs inside a reddit.com tab and under `node --test`.
 * Loaded as a classic script it defines `RedditListenerCapture`; under CommonJS it exports it.
 */
(function (root, factory) {
  "use strict";
  const api = factory();
  if (typeof module === "object" && module && module.exports) module.exports = api;
  else root.RedditListenerCapture = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  const FORMAT = "reddit-listener.capture.v1";
  const SOURCE = "browser_extension";
  const CLIENT_NAME = "reddit-listener-extension";
  // The Android app runs this same file in its built-in browser and labels its captures.
  const CLIENTS = {
    "reddit-listener-extension": "browser_extension",
    "reddit-listener-android": "android_app",
  };
  const DEFAULT_CLIENT_VERSION = "0.1.0";

  const DEFAULT_DELAY_MS = 1000;
  const MIN_DELAY_MS = 500;
  const DEFAULT_MAX_COMMENTS = 2000;
  const DEFAULT_MAX_REQUESTS = 150;
  const MORECHILDREN_MAX_IDS = 100;
  const THREAD_LIMIT = 500;
  const RETRY_BACKOFF_MS = [5000, 10000, 20000];
  const MAX_RETRIES = 3;
  // A Retry-After longer than this ends the capture instead of stalling it.
  const MAX_WAIT_MS = 5 * 60 * 1000;
  // Reddit's x-ratelimit-reset is at most one 10-minute window; anything longer means stop.
  const MAX_RESET_WAIT_MS = 10 * 60 * 1000;
  const MAX_CONSECUTIVE_FAILURES = 3;
  const SORTS = ["confidence", "top", "new", "old", "controversial", "qa"];
  const DEFAULT_SORT = "confidence";
  const CANONICAL_ORIGIN = "https://www.reddit.com";
  const REFUSED_MESSAGE = "Reddit refused the request — are you logged in?";
  const BLOCKED_MESSAGE = "Reddit is blocking this browser: it showed its “blocked by network security” or " +
    "“prove your humanity” page instead of the thread. Open reddit.com in this browser, log in and complete any " +
    "check it shows, then try again. Reddit often blocks VPNs.";
  // Phrases on the pages Reddit shows instead of a thread when it blocks a browser or a network.
  const BLOCK_PAGE_RE = /blocked by network security|blocked due to a network policy|prove your humanity/i;
  const CANCELLED_MESSAGE = "Capture cancelled.";

  const REDDIT_HOST_RE = /^(?:(?:www|old|new|np|m|i|amp|sh)\.)?reddit\.com$/;
  const SHORT_HOST_RE = /^(?:www\.)?redd\.it$/;
  const ID_RE = /^[a-z0-9]{1,13}$/;
  const PROFILE_PREFIX_RE = /^(?:r|u|user)$/i;

  class CaptureError extends Error {
    constructor(message, code, extra) {
      super(message);
      this.name = "CaptureError";
      this.code = code || "error";
      if (extra && extra.status !== undefined) this.status = extra.status;
    }
  }

  // ---------------------------------------------------------------------------------------
  // URLs
  // ---------------------------------------------------------------------------------------

  function toUrl(input) {
    if (typeof input !== "string") return null;
    let text = input.trim();
    if (!text) return null;
    if (text.startsWith("//")) text = "https:" + text;
    else if (!/^[a-z][a-z0-9+.-]*:/i.test(text)) text = "https://" + text;
    let url;
    try {
      url = new URL(text);
    } catch (_) {
      return null;
    }
    return url.protocol === "https:" || url.protocol === "http:" ? url : null;
  }

  /**
   * Parse a Reddit thread link. Query strings (utm_*, share_id, context, ...) and fragments
   * are ignored. Returns null for anything that is not a thread or a share link.
   *
   *   { kind: "thread", postId, commentId, subreddit, slug, host, shortLink, needsResolution: false }
   *   { kind: "share", postId: null, commentId: null, subreddit, code, host, needsResolution: true }
   */
  function parseThreadUrl(input) {
    const url = toUrl(input);
    if (!url) return null;
    const host = url.hostname.toLowerCase();
    const segs = url.pathname.split("/").filter(Boolean);
    if (segs.length) segs[segs.length - 1] = segs[segs.length - 1].replace(/\.json$/i, "");

    if (SHORT_HOST_RE.test(host)) {
      const id = (segs[0] || "").toLowerCase();
      if (segs.length !== 1 || !ID_RE.test(id)) return null;
      return thread({ postId: id, host, shortLink: true });
    }
    if (!REDDIT_HOST_RE.test(host)) return null;

    // Share links: /r/{sub}/s/{code} (also /u/{name}/s/{code}). Only the browser can resolve them.
    if (segs.length >= 4 && PROFILE_PREFIX_RE.test(segs[0]) && segs[2] === "s" && segs[3]) {
      return {
        kind: "share",
        postId: null,
        commentId: null,
        subreddit: segs[0].toLowerCase() === "r" ? segs[1] : null,
        code: segs[3],
        host,
        shortLink: false,
        needsResolution: true,
      };
    }

    if (segs.length >= 2 && segs[0].toLowerCase() === "gallery") {
      const id = segs[1].toLowerCase();
      return ID_RE.test(id) ? thread({ postId: id, host }) : null;
    }

    let rest;
    let subreddit = null;
    if (segs.length >= 2 && segs[0].toLowerCase() === "comments") {
      rest = segs.slice(1);
    } else if (segs.length >= 4 && PROFILE_PREFIX_RE.test(segs[0]) && segs[2].toLowerCase() === "comments") {
      rest = segs.slice(3);
      if (segs[0].toLowerCase() === "r") subreddit = segs[1];
    } else {
      return null;
    }
    const postId = rest[0].toLowerCase();
    if (!ID_RE.test(postId)) return null;

    // After the id: [], [slug], [slug, commentId], ["comment", commentId] (new Reddit),
    // [slug, "comment", commentId] or ["_", commentId].
    const after = rest.slice(1);
    let slug = null;
    let candidate = null;
    const marker = after.findIndex((s) => s.toLowerCase() === "comment");
    if (marker >= 0) {
      slug = marker > 0 ? after[0] : null;
      candidate = after[marker + 1] || null;
    } else {
      slug = after[0] || null;
      candidate = after[1] || null;
    }
    if (slug === "_") slug = null;
    const commentId = candidate && ID_RE.test(candidate.toLowerCase()) ? candidate.toLowerCase() : null;
    return thread({ postId, commentId, subreddit, slug, host });
  }

  function thread(fields) {
    return Object.assign(
      { kind: "thread", postId: null, commentId: null, subreddit: null, slug: null, host: null, shortLink: false },
      fields,
      { needsResolution: false }
    );
  }

  /** True for /s/ share links, which must be opened in a tab to learn the thread they point to. */
  function needsTabResolution(input) {
    const parsed = parseThreadUrl(input);
    return Boolean(parsed && parsed.needsResolution);
  }

  /**
   * The URL to open in a tab: tracking parameters dropped, m.reddit.com and bare reddit.com
   * moved to www.reddit.com (the extension has no host permission for m.reddit.com).
   * redd.it links are kept so the browser follows Reddit's redirect.
   */
  function navigableUrl(input) {
    const parsed = parseThreadUrl(input);
    if (!parsed) return null;
    const url = toUrl(input);
    if (parsed.shortLink) return "https://" + url.hostname.toLowerCase() + url.pathname;
    let host = url.hostname.toLowerCase();
    if (!["www.reddit.com", "old.reddit.com", "new.reddit.com", "np.reddit.com"].includes(host)) host = "www.reddit.com";
    return "https://" + host + url.pathname.replace(/\.json$/i, "");
  }

  /** The canonical thread URL on www.reddit.com, preferring the permalink Reddit returned. */
  function canonicalThreadUrl(target, permalink) {
    if (typeof permalink === "string" && /^\/(?:r|u|user)\/[^/]+\/comments\/[a-z0-9]+(?:\/|$)/i.test(permalink)) {
      return CANONICAL_ORIGIN + (permalink.endsWith("/") ? permalink : permalink + "/");
    }
    const sub = target && target.subreddit ? "r/" + target.subreddit + "/" : "";
    const slug = target && target.slug ? target.slug + "/" : "";
    return CANONICAL_ORIGIN + "/" + sub + "comments/" + target.postId + "/" + slug;
  }

  function normalizeSort(sort) {
    if (sort === "best") return "confidence";
    return SORTS.includes(sort) ? sort : DEFAULT_SORT;
  }

  /** GET /comments/{post}.json (or /comments/{post}/_/{comment}.json) with the spec's parameters. */
  function threadPath(postId, commentId, sort) {
    const base = commentId ? "/comments/" + postId + "/_/" + commentId + ".json" : "/comments/" + postId + ".json";
    return base + "?raw_json=1&limit=" + THREAD_LIMIT + "&sort=" + normalizeSort(sort);
  }

  function moreChildrenPath(postId, ids, sort) {
    return (
      "/api/morechildren.json?api_type=json&raw_json=1&link_id=t3_" + postId +
      "&children=" + ids.map(encodeURIComponent).join(",") +
      "&sort=" + normalizeSort(sort) + "&limit_children=false"
    );
  }

  // ---------------------------------------------------------------------------------------
  // Small helpers
  // ---------------------------------------------------------------------------------------

  function finite(value) {
    return typeof value === "number" && Number.isFinite(value) ? value : NaN;
  }

  function finiteOr(value, fallback) {
    const n = finite(value);
    return Number.isNaN(n) ? fallback : n;
  }

  function isoSeconds(ms) {
    return new Date(ms).toISOString().replace(/\.\d{3}Z$/, "Z");
  }

  function headerValue(headers, name) {
    if (!headers || typeof headers.get !== "function") return null;
    try {
      return headers.get(name);
    } catch (_) {
      return null;
    }
  }

  /** Retry-After as milliseconds (delta-seconds or an HTTP date), or null when absent/invalid. */
  function parseRetryAfter(value, nowMs) {
    if (value === null || value === undefined) return null;
    const text = String(value).trim();
    if (!text) return null;
    if (/^\d+(?:\.\d+)?$/.test(text)) return Math.round(parseFloat(text) * 1000);
    const at = Date.parse(text);
    if (Number.isNaN(at)) return null;
    return Math.max(0, at - (Number.isFinite(nowMs) ? nowMs : Date.now()));
  }

  /** Reddit's x-ratelimit-* headers: how long to hold off when the window is used up (else 0). */
  function rateLimitPauseMs(headers) {
    const remaining = parseFloat(headerValue(headers, "x-ratelimit-remaining"));
    const reset = parseFloat(headerValue(headers, "x-ratelimit-reset"));
    if (Number.isFinite(remaining) && remaining < 1 && Number.isFinite(reset) && reset > 0) {
      return Math.round(reset * 1000);
    }
    return 0;
  }

  function seconds(ms) {
    return Math.max(1, Math.round(ms / 1000)) + " s";
  }

  function plural(n, word) {
    return n.toLocaleString("en-US") + " " + word + (n === 1 ? "" : "s");
  }

  function normalizeMaxComments(value) {
    if (value === undefined) return DEFAULT_MAX_COMMENTS;
    if (value === null || value === Infinity || value === "unlimited") return null;
    const n = Number(value);
    return Number.isFinite(n) && n >= 1 ? Math.floor(n) : DEFAULT_MAX_COMMENTS;
  }

  /** Capture options with the etiquette limits enforced (delay >= 500 ms, sane budgets). */
  function normalizeOptions(raw) {
    const o = raw || {};
    const maxRequests = Number(o.maxRequests);
    const delay = o.delayMs === null || o.delayMs === undefined || o.delayMs === "" ? NaN : Number(o.delayMs);
    return {
      maxComments: normalizeMaxComments(o.maxComments),
      maxRequests: Number.isFinite(maxRequests) && maxRequests >= 1 ? Math.floor(maxRequests) : DEFAULT_MAX_REQUESTS,
      delayMs: Number.isFinite(delay) ? Math.max(MIN_DELAY_MS, Math.round(delay)) : DEFAULT_DELAY_MS,
      sort: normalizeSort(o.sort),
    };
  }

  function isListing(value) {
    return Boolean(value && typeof value === "object" && value.data && Array.isArray(value.data.children));
  }

  function isThreadResponse(value) {
    return (
      Array.isArray(value) &&
      value.length >= 2 &&
      isListing(value[0]) &&
      value[0].data.children.length > 0 &&
      value[0].data.children[0] &&
      value[0].data.children[0].kind === "t3" &&
      isListing(value[1])
    );
  }

  function looksLikeLoginPage(res) {
    if (!res || !res.redirected || typeof res.url !== "string") return false;
    try {
      return /^\/(?:account\/)?(?:login|register)\b/i.test(new URL(res.url).pathname);
    } catch (_) {
      return false;
    }
  }

  /** Whether a refused response is Reddit's block page (HTML), rather than a plain refusal. */
  async function looksLikeBlockPage(res) {
    if (!/html|text\/plain/i.test(headerValue(res.headers, "content-type") || "")) {
      discardBody(res);
      return false;
    }
    try {
      return BLOCK_PAGE_RE.test(String(await res.text()).slice(0, 500000));
    } catch (_) {
      return false;
    }
  }

  function discardBody(res) {
    try {
      if (res && res.body && typeof res.body.cancel === "function") res.body.cancel().catch(() => {});
    } catch (_) {
      /* ignore */
    }
  }

  function describeError(err) {
    if (!err) return "unknown error";
    if (err.code === "http") return "HTTP " + err.status;
    if (err.code === "rate_limited") return "HTTP 429 (rate limited)";
    return err.message || String(err);
  }

  /** A share of a stub's `count` for part of its children (count includes descendants). */
  function portion(count, part, whole) {
    if (!(whole > 0)) return part;
    return Math.max(part, Math.round((count * part) / whole));
  }

  function compareStubs(a, b) {
    if (a.parentScore !== b.parentScore) return a.parentScore > b.parentScore ? -1 : 1;
    if (a.depth !== b.depth) return a.depth < b.depth ? -1 : 1;
    return a.seq - b.seq;
  }

  function resolveTarget(requestedUrl, finalUrl) {
    const requested = parseThreadUrl(requestedUrl);
    const landed = finalUrl ? parseThreadUrl(finalUrl) : null;
    if (requested && requested.kind === "thread") {
      return {
        postId: requested.postId,
        commentId: requested.commentId,
        subreddit: requested.subreddit || (landed && landed.subreddit) || null,
        slug: requested.slug || (landed && landed.slug) || null,
      };
    }
    // Share links (and anything else) are identified by where the tab ended up.
    if (landed && landed.kind === "thread") {
      return { postId: landed.postId, commentId: landed.commentId, subreddit: landed.subreddit, slug: landed.slug };
    }
    if (requested && requested.kind === "share") {
      throw new CaptureError("This share link has to be opened in a tab first so the browser can resolve it.", "needs_resolution");
    }
    throw new CaptureError("That isn't a link to a Reddit thread.", "bad_url");
  }

  function explainInitialFailure(err) {
    if (!(err instanceof CaptureError)) return err;
    switch (err.code) {
      case "refused":
      case "cancelled":
        return err;
      case "rate_limited":
        return new CaptureError("Reddit is rate-limiting requests (HTTP 429). Wait a few minutes and try again.", "rate_limited", err);
      case "network":
        return new CaptureError("Couldn't reach Reddit. Check your connection and try again.", "network");
      case "bad_response":
        return new CaptureError("Reddit's reply wasn't thread JSON. Are you logged in?", "bad_response");
      case "http":
        if (err.status === 404) {
          return new CaptureError("Reddit says this thread doesn't exist (HTTP 404). It may have been deleted, or the link is wrong.", "http", err);
        }
        return new CaptureError("Reddit returned HTTP " + err.status + " for the thread. Try again in a little while.", "http", err);
      default:
        return err;
    }
  }

  function assembleBundle(o) {
    const clientName = Object.prototype.hasOwnProperty.call(CLIENTS, o.clientName) ? o.clientName : CLIENT_NAME;
    return {
      format: FORMAT,
      source: CLIENTS[clientName] || SOURCE,
      captured_at: isoSeconds(o.capturedAt),
      url: o.url,
      requested_url: o.requestedUrl,
      post_id: o.postId,
      focus_comment_id: o.focusCommentId || null,
      sort: o.sort,
      listings: o.listings,
      more_children: o.moreChildren,
      unexpanded: o.unexpanded,
      stats: {
        requests: o.stats.requests,
        budget_hit: o.stats.budget_hit,
        max_comments: o.stats.max_comments,
        elapsed_ms: o.stats.elapsed_ms,
        errors: o.stats.errors,
      },
      client: { name: clientName, version: o.version || DEFAULT_CLIENT_VERSION, mode: o.mode },
    };
  }

  // ---------------------------------------------------------------------------------------
  // Full capture
  // ---------------------------------------------------------------------------------------

  /**
   * Capture a thread through Reddit's JSON endpoints, one paced request at a time.
   *
   * params:
   *   fetch(url, init) -> Response-like   (same-origin fetch in the reddit.com tab)
   *   sleep(ms, signal) -> Promise         now() -> epoch ms
   *   baseUrl        origin to fetch from (the tab's origin), default https://www.reddit.com
   *   requestedUrl   what the user asked for (may be a share link)
   *   finalUrl       where the tab ended up (resolves share links)
   *   maxComments    number | null (unlimited), default 2000
   *   maxRequests    default 150;  delayMs default 1000 (min 500);  sort default "confidence"
   *   version        client version for the bundle
   *   clientName     "reddit-listener-extension" (default) or "reddit-listener-android"
   *   onProgress({ phase, comments, requests, message })
   *   signal         AbortSignal to cancel
   * Resolves with a reddit-listener.capture.v1 bundle. Rejects with a CaptureError on
   * 401/403 ("refused"), cancellation, or when the initial fetch fails.
   */
  async function captureThread(params) {
    const p = params || {};
    const fetchFn = p.fetch;
    const sleep = p.sleep;
    const now = typeof p.now === "function" ? p.now : Date.now;
    if (typeof fetchFn !== "function") throw new TypeError("captureThread needs a fetch function");
    if (typeof sleep !== "function") throw new TypeError("captureThread needs a sleep function");
    const opts = normalizeOptions(p);
    const signal = p.signal || null;
    const baseUrl = String(p.baseUrl || CANONICAL_ORIGIN).replace(/\/+$/, "");
    const requestedUrl = typeof p.requestedUrl === "string" ? p.requestedUrl.trim() : "";
    const target = resolveTarget(requestedUrl, p.finalUrl);

    const startedAt = now();
    const stats = { requests: 0, budget_hit: false, max_comments: opts.maxComments, elapsed_ms: 0, errors: [] };
    const listings = [];
    const moreChildren = [];
    const failed = [];
    const comments = new Map(); // id -> { score, depth }  (absolute depth)
    const queue = []; // "more" stubs still to expand
    const continued = new Set(); // parent fullnames already fetched via "continue this thread"
    const attempts = new Map(); // child id -> times requested through morechildren
    let seq = 0;
    let postScore = 0;
    let phase = "fetching";
    let lastRequestEnd = null;
    let holdUntil = 0; // set from x-ratelimit-* headers when Reddit's window is used up
    let holdTooLong = false;

    function progress(message) {
      if (typeof p.onProgress !== "function") return;
      try {
        p.onProgress({ phase, comments: comments.size, requests: stats.requests, message });
      } catch (_) {
        /* a broken listener must not break the capture */
      }
    }

    function checkAbort() {
      if (signal && signal.aborted) throw new CaptureError(CANCELLED_MESSAGE, "cancelled");
    }

    async function pause(ms) {
      if (ms > 0) await sleep(ms, signal);
      checkAbort();
    }

    // Applies to the *next* request, so a successful response is never thrown away.
    function noteRateLimit(res) {
      const ms = rateLimitPauseMs(res && res.headers);
      if (!ms) return;
      holdUntil = Math.max(holdUntil, now() + ms);
      if (ms > MAX_RESET_WAIT_MS) holdTooLong = true;
    }

    // One Reddit request at a time, at least delayMs after the previous one finished.
    async function getJson(path) {
      const url = baseUrl + path;
      for (let attempt = 0; ; attempt += 1) {
        checkAbort();
        if (holdTooLong) {
          throw new CaptureError("Reddit's rate limit is used up for the next " + seconds(holdUntil - now()) + ".", "rate_limited");
        }
        if (lastRequestEnd !== null) {
          const wait = Math.max(lastRequestEnd + opts.delayMs, holdUntil) - now();
          if (holdUntil - now() > opts.delayMs) {
            progress("Reddit's rate limit is used up; waiting " + seconds(wait) + " before the next request…");
          }
          await pause(wait);
        }
        stats.requests += 1;
        let res;
        try {
          res = await fetchFn(url, { credentials: "include", signal: signal || undefined });
        } catch (err) {
          lastRequestEnd = now();
          checkAbort();
          throw new CaptureError("network error" + (err && err.message ? " (" + err.message + ")" : ""), "network");
        }
        lastRequestEnd = now();
        const status = res.status;
        if (status === 429) {
          discardBody(res);
          if (attempt >= MAX_RETRIES) throw new CaptureError("Reddit is rate-limiting requests (HTTP 429).", "rate_limited", { status });
          const hinted = parseRetryAfter(headerValue(res.headers, "retry-after"), now());
          const wait = hinted !== null ? hinted : RETRY_BACKOFF_MS[attempt];
          if (wait > MAX_WAIT_MS) {
            throw new CaptureError("Reddit asked to wait " + seconds(wait) + " (HTTP 429).", "rate_limited", { status });
          }
          progress("Reddit asked us to slow down (HTTP 429). Waiting " + seconds(wait) + " before retry " + (attempt + 1) + " of " + MAX_RETRIES + "…");
          await pause(wait);
          continue;
        }
        if (status === 401 || status === 403 || looksLikeLoginPage(res)) {
          const blocked = await looksLikeBlockPage(res);
          lastRequestEnd = now();
          throw new CaptureError(blocked ? BLOCKED_MESSAGE : REFUSED_MESSAGE, "refused", { status });
        }
        if (!(status >= 200 && status < 300)) {
          discardBody(res);
          throw new CaptureError("HTTP " + status, "http", { status });
        }
        noteRateLimit(res);
        let text;
        try {
          text = await res.text();
        } catch (err) {
          lastRequestEnd = now();
          checkAbort();
          throw new CaptureError("network error while reading the response", "network");
        }
        lastRequestEnd = now();
        try {
          return JSON.parse(text);
        } catch (_) {
          throw new CaptureError("the response wasn't JSON", "bad_response", { status });
        }
      }
    }

    function withinBudget() {
      if (stats.requests >= opts.maxRequests) return false;
      return opts.maxComments === null || comments.size < opts.maxComments;
    }

    function batchLimit() {
      if (opts.maxComments === null) return MORECHILDREN_MAX_IDS;
      return Math.max(1, Math.min(MORECHILDREN_MAX_IDS, opts.maxComments - comments.size));
    }

    function scoreOf(parentId) {
      if (parentId.startsWith("t3_")) return postScore; // top-level stubs rank like the post
      if (parentId.startsWith("t1_")) {
        const parent = comments.get(parentId.slice(3));
        if (parent) return parent.score;
      }
      return -Infinity;
    }

    function depthFromParent(parentId) {
      if (typeof parentId === "string" && parentId.startsWith("t1_")) {
        const parent = comments.get(parentId.slice(3));
        if (parent) return parent.depth + 1;
      }
      return 0;
    }

    function isFresh(id) {
      return !comments.has(id) && (attempts.get(id) || 0) < 2;
    }

    function registerComment(data, offset) {
      if (!data || typeof data.id !== "string" || !data.id || comments.has(data.id)) return;
      const depth = finite(data.depth);
      comments.set(data.id, {
        score: finiteOr(data.score, 0),
        depth: Number.isNaN(depth) ? depthFromParent(data.parent_id) : depth + offset,
      });
    }

    function enqueueStub(data, offset) {
      if (!data || typeof data.parent_id !== "string") return;
      const parentId = data.parent_id;
      const children = Array.isArray(data.children) ? data.children.filter((id) => typeof id === "string" && id) : [];
      const rawDepth = finite(data.depth);
      const depth = Number.isNaN(rawDepth) ? depthFromParent(parentId) : rawDepth + offset;
      const count = finiteOr(Number(data.count), children.length);
      const stub = { parent_id: parentId, count, children, depth, continueThread: false, parentScore: scoreOf(parentId), seq: seq++ };
      if (children.length === 0) {
        // "Continue this thread": the deeper replies of parent_id live on its permalink.
        if (!parentId.startsWith("t1_")) {
          failed.push(stub); // nothing we can fetch for it; record it as left over
          return;
        }
        if (continued.has(parentId) || queue.some((s) => s.continueThread && s.parent_id === parentId)) return;
        stub.continueThread = true;
        queue.push(stub);
        return;
      }
      const fresh = children.filter(isFresh);
      if (!fresh.length) return;
      stub.children = fresh;
      stub.count = portion(count, fresh.length, children.length);
      queue.push(stub);
    }

    function walk(children, offset) {
      if (!Array.isArray(children)) return;
      for (const child of children) {
        if (!child || typeof child !== "object" || !child.data) continue;
        if (child.kind === "t1") {
          registerComment(child.data, offset);
          const replies = child.data.replies;
          if (isListing(replies)) walk(replies.data.children, offset);
        } else if (child.kind === "more") {
          enqueueStub(child.data, offset);
        }
      }
    }

    // A continue-thread listing starts at the anchor comment with depth 0; shift it to its real depth.
    function depthOffset(anchorId, listing) {
      const known = comments.get(anchorId);
      const first = listing.data.children.find((c) => c && c.kind === "t1" && c.data && c.data.id === anchorId);
      const listed = first ? finite(first.data.depth) : NaN;
      return known && !Number.isNaN(listed) ? known.depth - listed : 0;
    }

    function collectThings(things) {
      // morechildren things are flat; register every comment before ranking the new stubs.
      for (const thing of things) {
        if (thing && thing.kind === "t1" && thing.data) {
          registerComment(thing.data, 0);
          if (isListing(thing.data.replies)) walk(thing.data.replies.data.children, 0);
        }
      }
      for (const thing of things) {
        if (thing && thing.kind === "more" && thing.data) enqueueStub(thing.data, 0);
      }
    }

    function bestIndex() {
      let best = -1;
      for (let i = 0; i < queue.length; i += 1) {
        if (best < 0 || compareStubs(queue[i], queue[best]) < 0) best = i;
      }
      return best;
    }

    // Fill one morechildren call (at most 100 ids) from the best stubs, in priority order.
    function takeBatch(first) {
      const parts = [];
      let room = batchLimit();
      const take = (stub) => {
        const fresh = stub.children.filter(isFresh);
        if (!fresh.length) return;
        const ids = fresh.slice(0, room);
        const rest = fresh.slice(room);
        room -= ids.length;
        parts.push({ stub, ids, count: portion(stub.count, ids.length, fresh.length) });
        if (rest.length) queue.push(Object.assign({}, stub, { children: rest, count: portion(stub.count, rest.length, fresh.length) }));
      };
      take(first);
      while (room > 0) {
        const i = bestIndex();
        if (i < 0 || queue[i].continueThread) break;
        take(queue.splice(i, 1)[0]);
      }
      return parts;
    }

    function pendingCount() {
      return queue.reduce((sum, stub) => sum + Math.max(stub.count, stub.children.length), 0);
    }

    // -- initial fetch ----------------------------------------------------------------------
    progress(target.commentId ? "Fetching the comment and its replies…" : "Fetching the thread…");
    let first;
    try {
      first = await getJson(threadPath(target.postId, target.commentId, opts.sort));
    } catch (err) {
      throw explainInitialFailure(err);
    }
    if (!isThreadResponse(first)) throw explainInitialFailure(new CaptureError("not a thread", "bad_response"));
    listings.push(first);
    const post = first[0].data.children[0].data || {};
    postScore = finiteOr(post.score, 0);
    walk(first[1].data.children, 0);

    // -- expand "more" stubs, highest value first -----------------------------------------------
    phase = "expanding";
    if (queue.length) progress("Got " + plural(comments.size, "comment") + "; loading more replies…");
    let consecutiveFailures = 0;
    while (queue.length) {
      checkAbort();
      if (!withinBudget()) {
        stats.budget_hit = true;
        break;
      }
      const stub = queue.splice(bestIndex(), 1)[0];
      let ok = true;
      let rateLimited = false;
      if (stub.continueThread) {
        const anchorId = stub.parent_id.slice(3);
        continued.add(stub.parent_id);
        try {
          const res = await getJson(threadPath(target.postId, anchorId, opts.sort));
          if (!isThreadResponse(res)) throw new CaptureError("unexpected response", "bad_response");
          listings.push(res);
          walk(res[1].data.children, depthOffset(anchorId, res[1]));
        } catch (err) {
          if (!(err instanceof CaptureError) || err.code === "refused" || err.code === "cancelled") throw err;
          ok = false;
          rateLimited = err.code === "rate_limited";
          stats.errors.push("continue thread failed for " + stub.parent_id + ": " + describeError(err));
          failed.push(stub);
        }
      } else {
        const parts = takeBatch(stub);
        const ids = [];
        for (const part of parts) ids.push.apply(ids, part.ids);
        if (!ids.length) continue;
        for (const id of ids) attempts.set(id, (attempts.get(id) || 0) + 1);
        try {
          const res = await getJson(moreChildrenPath(target.postId, ids, opts.sort));
          const body = res && res.json;
          const things = body && body.data && body.data.things;
          if (!Array.isArray(things)) {
            const errors = body && Array.isArray(body.errors) && body.errors.length ? JSON.stringify(body.errors) : "";
            throw new CaptureError(errors ? "Reddit error " + errors : "unexpected response", "bad_response");
          }
          moreChildren.push(res);
          collectThings(things);
        } catch (err) {
          if (!(err instanceof CaptureError) || err.code === "refused" || err.code === "cancelled") throw err;
          ok = false;
          rateLimited = err.code === "rate_limited";
          stats.errors.push("morechildren failed for " + ids.length + " ids: " + describeError(err));
          for (const part of parts) failed.push(Object.assign({}, part.stub, { children: part.ids, count: part.count }));
        }
      }
      consecutiveFailures = ok ? 0 : consecutiveFailures + 1;
      if (rateLimited) {
        stats.errors.push("Stopped expanding early because Reddit kept rate-limiting requests.");
        break;
      }
      if (consecutiveFailures >= MAX_CONSECUTIVE_FAILURES) {
        stats.errors.push("Stopped expanding after " + MAX_CONSECUTIVE_FAILURES + " failed requests in a row.");
        break;
      }
      const pending = pendingCount();
      progress("Loaded " + plural(comments.size, "comment") + (pending ? "; about " + pending.toLocaleString("en-US") + " more not loaded yet…" : "."));
    }

    // -- leftovers ------------------------------------------------------------------------------
    const unexpanded = [];
    for (const stub of failed.concat(queue).sort(compareStubs)) {
      let children = stub.children;
      let count = stub.count;
      if (!stub.continueThread && children.length) {
        const missing = children.filter((id) => !comments.has(id));
        if (!missing.length) continue;
        count = portion(count, missing.length, children.length);
        children = missing;
      }
      unexpanded.push({ parent_id: stub.parent_id, count, children, depth: stub.depth });
    }

    stats.elapsed_ms = Math.max(0, Math.round(now() - startedAt));
    let summary = "Captured " + plural(comments.size, "comment") + " in " + plural(stats.requests, "request") + ".";
    if (stats.budget_hit) summary += " Stopped at the budget; about " + plural(pendingCount(), "comment") + " left unexpanded.";
    progress(summary);

    return assembleBundle({
      capturedAt: startedAt,
      url: canonicalThreadUrl(target, post.permalink),
      requestedUrl,
      postId: typeof post.id === "string" && ID_RE.test(post.id) ? post.id : target.postId,
      focusCommentId: target.commentId,
      sort: opts.sort,
      listings,
      moreChildren,
      unexpanded,
      stats,
      version: p.version,
      clientName: p.clientName,
      mode: "full",
    });
  }

  /**
   * Where to cut a long string into pieces of at most `size` UTF-16 code units for sending
   * over a port, never between the two halves of a surrogate pair: each piece is turned into
   * UTF-8 on its own (messaging, Blob), and a lone half would become U+FFFD.
   * Returns [[start, end], ...]; an empty string gives one empty piece.
   */
  function chunkBounds(text, size) {
    const step = Math.max(2, Math.floor(size) || 0);
    const bounds = [];
    let start = 0;
    while (start < text.length) {
      let end = Math.min(text.length, start + step);
      if (end < text.length) {
        const code = text.charCodeAt(end - 1);
        if (code >= 0xd800 && code <= 0xdbff) end -= 1;
      }
      bounds.push([start, end]);
      start = end;
    }
    if (!bounds.length) bounds.push([0, 0]);
    return bounds;
  }

  /** Counts for progress messages: unique comments, requests, comments left unexpanded. */
  function summarizeBundle(bundle) {
    const ids = new Set();
    const visit = (children) => {
      if (!Array.isArray(children)) return;
      for (const child of children) {
        if (!child || child.kind !== "t1" || !child.data) continue;
        ids.add(child.data.id);
        if (isListing(child.data.replies)) visit(child.data.replies.data.children);
      }
    };
    for (const listing of bundle.listings || []) if (Array.isArray(listing) && isListing(listing[1])) visit(listing[1].data.children);
    for (const res of bundle.more_children || []) visit(res && res.json && res.json.data && res.json.data.things);
    const left = (bundle.unexpanded || []).reduce((sum, u) => sum + Math.max(u.count || 0, (u.children || []).length), 0);
    return {
      postId: bundle.post_id,
      comments: ids.size,
      requests: bundle.stats ? bundle.stats.requests : 0,
      budgetHit: Boolean(bundle.stats && bundle.stats.budget_hit),
      unexpandedComments: left,
      mode: bundle.client ? bundle.client.mode : "full",
    };
  }

  // ---------------------------------------------------------------------------------------
  // Visible mode
  // ---------------------------------------------------------------------------------------

  function listingOf(children) {
    return { kind: "Listing", data: { after: null, before: null, dist: null, modhash: "", children } };
  }

  function numberOrNull(value) {
    if (value === null || value === undefined || value === "") return null;
    const n = typeof value === "number" ? value : Number(String(value).replace(/[,\s]/g, ""));
    return Number.isFinite(n) ? n : null;
  }

  /** ISO strings (incl. "2024-05-01T12:34:56.789000+0000"), epoch seconds or ms -> epoch seconds. */
  function parseTimestamp(value) {
    if (value === null || value === undefined || value === "") return null;
    if (typeof value === "number") return Number.isFinite(value) ? (value > 1e11 ? Math.floor(value / 1000) : value) : null;
    let text = String(value).trim();
    if (/^\d+(?:\.\d+)?$/.test(text)) {
      const n = parseFloat(text);
      return n > 1e11 ? Math.floor(n / 1000) : n;
    }
    text = text.replace(/(\.\d{3})\d+/, "$1").replace(/([+-]\d{2})(\d{2})$/, "$1:$2");
    const ms = Date.parse(text);
    return Number.isNaN(ms) ? null : Math.floor(ms / 1000);
  }

  function stripPrefix(fullname) {
    if (typeof fullname !== "string") return null;
    const id = fullname.trim().replace(/^t[1-6]_/i, "").toLowerCase();
    return ID_RE.test(id) ? id : null;
  }

  /**
   * Build one synthetic `[post_listing, comment_listing]` in Reddit's shape from scraped data.
   * `comments` must be in document order (parents before replies).
   */
  function buildVisibleListing(post, comments) {
    const postId = post.id;
    const linkId = "t3_" + postId;
    const subreddit = post.subreddit || null;
    const postThing = {
      kind: "t3",
      data: {
        id: postId,
        name: linkId,
        title: post.title || "",
        author: post.author || "[deleted]",
        subreddit,
        subreddit_name_prefixed: subreddit ? "r/" + subreddit : null,
        selftext: post.selftext || "",
        is_self: post.is_self !== undefined ? Boolean(post.is_self) : true,
        url: post.url || null,
        permalink: post.permalink || null,
        score: numberOrNull(post.score),
        num_comments: numberOrNull(post.num_comments),
        created_utc: parseTimestamp(post.created_utc),
        over_18: Boolean(post.over_18),
        link_flair_text: post.link_flair_text || null,
      },
    };
    const byId = new Map();
    const roots = [];
    for (const c of comments || []) {
      if (!c || !c.id || byId.has(c.id)) continue;
      const parentId = typeof c.parent_id === "string" && /^t[13]_/.test(c.parent_id) ? c.parent_id : linkId;
      const thing = {
        kind: "t1",
        data: {
          id: c.id,
          name: "t1_" + c.id,
          parent_id: parentId,
          link_id: linkId,
          author: c.author || "[deleted]",
          body: typeof c.body === "string" ? c.body : "",
          score: numberOrNull(c.score),
          created_utc: parseTimestamp(c.created_utc),
          edited: c.edited === undefined || c.edited === null ? false : c.edited,
          depth: Number.isFinite(c.depth) ? c.depth : 0,
          is_submitter: Boolean(c.is_submitter),
          distinguished: c.distinguished || null,
          stickied: Boolean(c.stickied),
          score_hidden: Boolean(c.score_hidden),
          collapsed: Boolean(c.collapsed),
          permalink: c.permalink || null,
          replies: "",
        },
      };
      byId.set(c.id, thing);
      const parent = parentId.startsWith("t1_") ? byId.get(parentId.slice(3)) : null;
      if (parent) {
        if (!parent.data.replies) parent.data.replies = listingOf([]);
        parent.data.replies.data.children.push(thing);
      } else {
        roots.push(thing); // top-level, or a reply whose parent isn't on the page
      }
    }
    return [listingOf([postThing]), listingOf(roots)];
  }

  /** Wrap scraped page data as a visible-mode bundle (one synthetic listing, no requests). */
  function buildVisibleBundle(o) {
    const scraped = o.scraped || { post: {}, comments: [] };
    const pageUrl = o.pageUrl || "";
    let target;
    try {
      target = resolveTarget(o.requestedUrl || pageUrl, pageUrl);
    } catch (_) {
      target = { postId: null, commentId: null, subreddit: null, slug: null };
    }
    const post = Object.assign({}, scraped.post);
    post.id = post.id || target.postId;
    if (!post.id) throw new CaptureError("Couldn't find the post on this page.", "visible_failed");
    if (!post.subreddit && target.subreddit) post.subreddit = target.subreddit;
    target.postId = post.id;
    // The page shows its own sort (new Reddit puts a changed sort in ?sort=).
    const page = toUrl(pageUrl);
    const sort = normalizeSort(page ? page.searchParams.get("sort") : null);
    const capturedAt = Number.isFinite(o.capturedAt) ? o.capturedAt : Date.now();
    return assembleBundle({
      capturedAt,
      url: canonicalThreadUrl(target, post.permalink),
      requestedUrl: (o.requestedUrl || pageUrl || "").trim(),
      postId: post.id,
      focusCommentId: target.commentId,
      sort,
      listings: [buildVisibleListing(post, scraped.comments || [])],
      moreChildren: [],
      unexpanded: [],
      stats: {
        requests: 0,
        budget_hit: false,
        max_comments: normalizeMaxComments(o.maxComments),
        elapsed_ms: Math.max(0, Math.round(o.elapsedMs || 0)),
        errors: [],
      },
      version: o.version,
      clientName: o.clientName,
      mode: "visible",
    });
  }

  // -- DOM helpers (only used in a page; kept tolerant of missing pieces) ----------------------

  function attr(el, name) {
    if (!el || typeof el.getAttribute !== "function") return null;
    const value = el.getAttribute(name);
    return value === null || value === undefined ? null : String(value);
  }

  function hasAttr(el, name) {
    return Boolean(el && typeof el.hasAttribute === "function" && el.hasAttribute(name));
  }

  function hasClass(el, name) {
    return Boolean(el && el.classList && el.classList.contains(name));
  }

  function textOf(el) {
    return el && typeof el.textContent === "string" ? el.textContent.replace(/\s+/g, " ").trim() : "";
  }

  function childWith(el, test) {
    const kids = el && el.children ? Array.from(el.children) : [];
    return kids.find(test) || null;
  }

  function closestAbove(el, selector) {
    const parent = el && el.parentElement;
    return parent && typeof parent.closest === "function" ? parent.closest(selector) : null;
  }

  function countAncestors(el, selector) {
    let n = 0;
    for (let cur = closestAbove(el, selector); cur; cur = closestAbove(cur, selector)) n += 1;
    return n;
  }

  function absolutize(href, base) {
    if (!href) return href;
    try {
      return new URL(href, base || CANONICAL_ORIGIN).href;
    } catch (_) {
      return href;
    }
  }

  const SKIP_TAGS = new Set(["script", "style", "noscript", "template", "button", "svg", "iframe", "form", "input", "textarea", "select"]);

  /** Best-effort HTML -> Reddit-flavoured markdown for rendered comment bodies. */
  function htmlToMarkdown(rootNode, base) {
    if (!rootNode) return "";
    const codeBlocks = []; // kept out of the whitespace tidying, restored at the end
    const inline = (node) => {
      if (!node) return "";
      if (node.nodeType === 3) return (node.nodeValue || "").replace(/\s+/g, " ");
      if (node.nodeType !== 1) return "";
      const tag = String(node.tagName || node.nodeName || "").toLowerCase();
      if (SKIP_TAGS.has(tag)) return "";
      const kids = () => Array.from(node.childNodes || []).map(inline).join("");
      const block = (text) => "\n\n" + text.trim() + "\n\n";
      switch (tag) {
        case "br":
          return "\n";
        case "p":
        case "div":
        case "section":
        case "article":
          return block(kids());
        case "h1":
        case "h2":
        case "h3":
        case "h4":
        case "h5":
        case "h6":
          return block("#".repeat(Number(tag[1])) + " " + kids().trim());
        case "hr":
          return "\n\n---\n\n";
        case "blockquote": {
          const inner = tidy(kids());
          return block(inner.split("\n").map((line) => (line ? "> " + line : ">")).join("\n"));
        }
        case "ul":
        case "ol": {
          let n = 0;
          const items = Array.from(node.childNodes || [])
            .filter((child) => child.nodeType === 1 && String(child.tagName || "").toLowerCase() === "li")
            .map((li) => {
              n += 1;
              const marker = tag === "ol" ? n + ". " : "- ";
              const body = tidy(inline(li).replace(/^\n+/, ""));
              return marker + body.split("\n").join("\n   ");
            });
          return block(items.join("\n"));
        }
        case "li":
          return kids();
        case "pre":
          codeBlocks.push((node.textContent || "").replace(/\n$/, ""));
          return "\n\n\u0000" + (codeBlocks.length - 1) + "\u0000\n\n";
        case "code":
          return "`" + (node.textContent || "") + "`";
        case "strong":
        case "b":
          return wrap("**", kids());
        case "em":
        case "i":
          return wrap("*", kids());
        case "del":
        case "s":
        case "strike":
          return wrap("~~", kids());
        case "sup":
          return "^(" + kids().trim() + ")";
        case "a": {
          const text = kids();
          const href = attr(node, "href");
          if (!href || href.startsWith("#") || /^javascript:/i.test(href)) return text;
          const abs = absolutize(href, base);
          const label = text.trim();
          return !label || label === href || label === abs ? abs : "[" + label + "](" + abs + ")";
        }
        case "img":
          return attr(node, "alt") || "";
        case "table": {
          const rows = Array.from(node.querySelectorAll ? node.querySelectorAll("tr") : []).map((tr) => Array.from(tr.children || []));
          const lines = rows.map((cells) => cells.map((cell) => tidy(inline(cell)).replace(/\n+/g, " ")).join(" | "));
          if (rows.length && rows[0].some((cell) => String(cell.tagName || "").toLowerCase() === "th")) {
            lines.splice(1, 0, rows[0].map(() => "---").join(" | ")); // header separator
          }
          return block(lines.join("\n"));
        }
        case "span":
          if (hasClass(node, "md-spoiler-text")) return ">!" + kids().trim() + "!<";
          return kids();
        case "spoiler-text":
          return ">!" + kids().trim() + "!<";
        default:
          return kids();
      }
    };
    return tidy(inline(rootNode)).replace(/\u0000(\d+)\u0000/g, (_, i) => "```\n" + codeBlocks[Number(i)] + "\n```");
  }

  function wrap(marker, text) {
    const trimmed = text.trim();
    return trimmed ? marker + trimmed + marker : "";
  }

  function tidy(text) {
    return text
      .replace(/[ \t]+\n/g, "\n")
      .replace(/\n[ \t]+/g, "\n")
      .replace(/[ \t]{2,}/g, " ")
      .replace(/\n{3,}/g, "\n\n")
      .trim();
  }

  function scrapeNewReddit(doc, pageUrl, target) {
    const base = toUrl(pageUrl) ? toUrl(pageUrl).origin : CANONICAL_ORIGIN;
    const el = doc.querySelector("shreddit-post");
    const postId = stripPrefix(attr(el, "id")) || stripPrefix(attr(el, "post-id")) || (target && target.postId) || null;
    const prefixed = attr(el, "subreddit-prefixed-name") || (attr(el, "subreddit-name") ? "r/" + attr(el, "subreddit-name") : null);
    const postType = attr(el, "post-type");
    const domain = attr(el, "domain");
    const titleEl = el && (childWith(el, (c) => attr(c, "slot") === "title") || el.querySelector('[slot="title"]'));
    const bodyEl = el && el.querySelector('[slot="text-body"]');
    const post = {
      id: postId,
      title: attr(el, "post-title") || textOf(titleEl) || textOf(doc.querySelector("h1")),
      author: attr(el, "author") || "[deleted]",
      subreddit: prefixed ? prefixed.replace(/^r\//i, "") : (target && target.subreddit) || null,
      selftext: bodyEl ? htmlToMarkdown(bodyEl, base) : "",
      score: numberOrNull(attr(el, "score")),
      num_comments: numberOrNull(attr(el, "comment-count")),
      created_utc: parseTimestamp(attr(el, "created-timestamp")),
      permalink: attr(el, "permalink"),
      url: attr(el, "content-href"),
      is_self: postType ? postType === "text" : domain ? /^self\./i.test(domain) : true,
    };
    const comments = [];
    for (const node of Array.from(doc.querySelectorAll("shreddit-comment"))) {
      const id = stripPrefix(attr(node, "thingid"));
      if (!id) continue;
      const ancestor = closestAbove(node, "shreddit-comment");
      const parentAttr = attr(node, "parentid");
      let parentId;
      if (parentAttr && /^t[13]_/.test(parentAttr)) parentId = parentAttr;
      else if (ancestor && stripPrefix(attr(ancestor, "thingid"))) parentId = "t1_" + stripPrefix(attr(ancestor, "thingid"));
      else parentId = "t3_" + postId;
      const depthAttr = numberOrNull(attr(node, "depth"));
      const author = attr(node, "author") || "[deleted]";
      const score = numberOrNull(attr(node, "score"));
      const meta = childWith(node, (c) => attr(c, "slot") === "commentMeta");
      const timeEl = meta && (meta.querySelector("faceplate-timeago[ts]") || meta.querySelector("time[datetime]"));
      const created = attr(node, "created-timestamp") || attr(node, "created") || (timeEl && (attr(timeEl, "ts") || attr(timeEl, "datetime")));
      const body = childWith(node, (c) => attr(c, "slot") === "comment") || (doc.getElementById ? doc.getElementById("t1_" + id + "-comment-rtjson-content") : null);
      let text = body ? htmlToMarkdown(body, base) : "";
      if (!text && author === "[deleted]") text = "[deleted]";
      comments.push({
        id,
        parent_id: parentId,
        author,
        body: text,
        score,
        depth: depthAttr !== null ? depthAttr : countAncestors(node, "shreddit-comment"),
        created_utc: parseTimestamp(created),
        is_submitter: author !== "[deleted]" && author === post.author,
        distinguished: attr(node, "distinguished") || null,
        stickied: hasAttr(node, "stickied"),
        collapsed: hasAttr(node, "collapsed"),
        score_hidden: score === null,
        permalink: attr(node, "permalink"),
      });
    }
    return { layout: "new", post, comments };
  }

  function scrapeOldReddit(doc, pageUrl, target) {
    const base = toUrl(pageUrl) ? toUrl(pageUrl).origin : CANONICAL_ORIGIN;
    const el = doc.querySelector("#siteTable .thing.link") || doc.querySelector(".thing.link");
    const postId = stripPrefix(attr(el, "data-fullname")) || (target && target.postId) || null;
    const bodyEl = el && el.querySelector(".expando .usertext-body .md");
    const post = {
      id: postId,
      title: textOf(el && el.querySelector("a.title")),
      author: attr(el, "data-author") || "[deleted]",
      subreddit: attr(el, "data-subreddit") || (target && target.subreddit) || null,
      selftext: bodyEl ? htmlToMarkdown(bodyEl, base) : "",
      score: numberOrNull(attr(el, "data-score")),
      num_comments: numberOrNull(attr(el, "data-comments-count")),
      created_utc: parseTimestamp(attr(el, "data-timestamp")),
      permalink: attr(el, "data-permalink"),
      url: absolutize(attr(el, "data-url"), CANONICAL_ORIGIN),
      is_self: el ? hasClass(el, "self") : true,
    };
    const comments = [];
    for (const node of Array.from(doc.querySelectorAll(".thing.comment"))) {
      const id = stripPrefix(attr(node, "data-fullname"));
      if (!id) continue;
      const ancestor = closestAbove(node, ".thing.comment");
      const ancestorId = ancestor && stripPrefix(attr(ancestor, "data-fullname"));
      const entry = childWith(node, (c) => hasClass(c, "entry"));
      const tagline = entry && entry.querySelector(".tagline");
      const scoreEl = tagline && tagline.querySelector(".score.unvoted");
      const timeEl = tagline && tagline.querySelector("time:not(.edited-timestamp)");
      const editedEl = tagline && tagline.querySelector("time.edited-timestamp");
      const authorEl = tagline && tagline.querySelector(".author");
      const bodyEl = entry && entry.querySelector(".usertext-body .md");
      const hidden = Boolean(tagline && tagline.querySelector(".score-hidden"));
      const score = scoreEl ? numberOrNull(attr(scoreEl, "title")) : null;
      let text = bodyEl ? htmlToMarkdown(bodyEl, base) : "";
      if (!text && hasClass(node, "deleted")) text = "[deleted]";
      comments.push({
        id,
        parent_id: ancestorId ? "t1_" + ancestorId : "t3_" + postId,
        author: attr(node, "data-author") || "[deleted]",
        body: text,
        score: hidden ? null : score,
        depth: countAncestors(node, ".thing.comment"),
        created_utc: parseTimestamp(attr(timeEl, "datetime")),
        edited: editedEl ? parseTimestamp(attr(editedEl, "datetime")) || false : false,
        is_submitter: hasClass(authorEl, "submitter"),
        distinguished: hasClass(authorEl, "moderator") ? "moderator" : hasClass(authorEl, "admin") ? "admin" : null,
        stickied: hasClass(node, "stickied"),
        collapsed: hasClass(node, "collapsed"),
        score_hidden: hidden,
        permalink: attr(node, "data-permalink"),
      });
    }
    return { layout: "old", post, comments };
  }

  /** Read the post and the comments rendered on a new-Reddit (shreddit) or old-Reddit page. */
  function scrapeVisible(doc, pageUrl) {
    if (!doc || typeof doc.querySelector !== "function") {
      throw new CaptureError("Visible mode needs the page's document.", "visible_failed");
    }
    const target = parseThreadUrl(pageUrl || "");
    if (doc.querySelector("shreddit-post, shreddit-comment")) return scrapeNewReddit(doc, pageUrl, target);
    if (doc.querySelector(".thing.link, .thing.comment")) return scrapeOldReddit(doc, pageUrl, target);
    if (doc.body && BLOCK_PAGE_RE.test(String(doc.body.textContent || ""))) {
      throw new CaptureError(BLOCKED_MESSAGE, "visible_failed");
    }
    throw new CaptureError("Couldn't find a Reddit thread on this page.", "visible_failed");
  }

  /** Visible-mode capture of the current page. No network requests. */
  function captureVisible(params) {
    const p = params || {};
    const now = typeof p.now === "function" ? p.now : Date.now;
    const startedAt = now();
    const doc = p.document;
    const pageUrl = p.pageUrl || (doc && doc.location && doc.location.href) || "";
    const scraped = scrapeVisible(doc, pageUrl);
    return buildVisibleBundle({
      scraped,
      requestedUrl: p.requestedUrl || pageUrl,
      pageUrl,
      capturedAt: startedAt,
      elapsedMs: now() - startedAt,
      version: p.version,
      clientName: p.clientName,
      maxComments: p.maxComments,
    });
  }

  return {
    FORMAT,
    SOURCE,
    CLIENT_NAME,
    CLIENTS,
    DEFAULT_CLIENT_VERSION,
    DEFAULT_DELAY_MS,
    MIN_DELAY_MS,
    DEFAULT_MAX_COMMENTS,
    DEFAULT_MAX_REQUESTS,
    MORECHILDREN_MAX_IDS,
    RETRY_BACKOFF_MS,
    MAX_RETRIES,
    SORTS,
    REFUSED_MESSAGE,
    BLOCKED_MESSAGE,
    CANCELLED_MESSAGE,
    CaptureError,
    parseThreadUrl,
    needsTabResolution,
    navigableUrl,
    canonicalThreadUrl,
    normalizeSort,
    normalizeOptions,
    threadPath,
    moreChildrenPath,
    parseRetryAfter,
    parseTimestamp,
    isoSeconds,
    captureThread,
    chunkBounds,
    plural,
    summarizeBundle,
    buildVisibleListing,
    buildVisibleBundle,
    htmlToMarkdown,
    scrapeVisible,
    captureVisible,
  };
});
