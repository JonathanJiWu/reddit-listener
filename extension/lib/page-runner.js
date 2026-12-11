/*
 * Forum Listener: in-page capture runner.
 *
 * background.js injects this file, after lib/capture-core.js, into a reddit.com tab (the
 * extension's isolated world) and then calls RedditListenerPageRunner.start(jobId, options).
 * The capture runs here so every Reddit request is a same-origin fetch made with your
 * logged-in session. Progress and the finished bundle go back to the service worker over a
 * runtime port: the bundle as a JSON string in 1 Mi-character chunks, each acknowledged
 * before the next is sent, so a bundle of tens of MB never sits in one message.
 */
(function () {
  "use strict";
  if (globalThis.RedditListenerPageRunner) return;

  const CHUNK_CHARS = 1 << 20;
  const HEARTBEAT_MS = 15 * 1000;
  const VISIBLE_WAIT_MS = 5000;
  const PAGE_WAIT_MS = 15 * 1000;
  // Reddit's own app, or an old-Reddit thread: the tab shows Reddit, not a check page.
  const REDDIT_PAGE_SELECTOR = "shreddit-app, shreddit-post, shreddit-comment, .thing.link, .thing.comment, #siteTable";

  function cancelledError() {
    const Core = globalThis.RedditListenerCapture;
    return new Core.CaptureError(Core.CANCELLED_MESSAGE, "cancelled");
  }

  function sleep(ms, signal) {
    return new Promise((resolve, reject) => {
      if (signal && signal.aborted) {
        reject(cancelledError());
        return;
      }
      const timer = setTimeout(() => {
        if (signal) signal.removeEventListener("abort", onAbort);
        resolve();
      }, Math.max(0, ms));
      function onAbort() {
        clearTimeout(timer);
        reject(cancelledError());
      }
      if (signal) signal.addEventListener("abort", onAbort, { once: true });
    });
  }

  /**
   * Whether the tab shows a page to capture from. Reddit sometimes first serves a blank
   * browser-check page that reloads itself into the thread a moment later: requests made from it
   * are refused, and the reload takes this script with it (the service worker then starts again
   * on the new page). Reddit's app, an old-Reddit thread, or any page with text on it (such as
   * Reddit's block page, which the capture then reports) is ready.
   */
  function pageReady(doc) {
    if (!doc || doc.readyState === "loading") return false;
    if (doc.querySelector(REDDIT_PAGE_SELECTOR)) return true;
    const body = doc.body;
    if (!body) return false;
    const text = typeof body.innerText === "string" ? body.innerText : body.textContent;
    return Boolean(text && text.trim());
  }

  async function waitForPage(doc, timeoutMs, signal) {
    const deadline = Date.now() + timeoutMs;
    while (!pageReady(doc) && Date.now() < deadline) await sleep(250, signal);
  }

  // Visible mode reads what is rendered; give a freshly loaded page a moment to render comments.
  async function waitForComments(doc, timeoutMs, signal) {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      if (doc.readyState !== "loading" && doc.querySelector("shreddit-comment, .thing.comment")) return;
      await sleep(250, signal);
    }
  }

  function start(jobId, options) {
    const Core = globalThis.RedditListenerCapture;
    const opts = options || {};
    const port = chrome.runtime.connect({ name: "capture-page:" + jobId });
    const controller = new AbortController();
    const acks = new Map();
    let open = true;

    function close() {
      if (!open) return;
      open = false;
      clearInterval(heartbeat);
      controller.abort(); // stop requesting from Reddit when nobody is listening any more
      for (const waiter of acks.values()) waiter.reject(new Error("disconnected"));
      acks.clear();
    }

    function send(message) {
      if (!open) return false;
      try {
        port.postMessage(message);
        return true;
      } catch (_) {
        close();
        return false;
      }
    }

    function waitForAck(index) {
      return new Promise((resolve, reject) => {
        if (!open) reject(new Error("disconnected"));
        else acks.set(index, { resolve, reject });
      });
    }

    port.onDisconnect.addListener(() => {
      void chrome.runtime.lastError;
      close();
    });
    port.onMessage.addListener((msg) => {
      if (!msg || typeof msg !== "object") return;
      if (msg.type === "cancel") {
        controller.abort();
      } else if (msg.type === "ack") {
        const waiter = acks.get(msg.index);
        if (waiter) {
          acks.delete(msg.index);
          waiter.resolve();
        }
      }
    });
    // Regular traffic keeps the service worker awake during long waits (e.g. a Retry-After).
    const heartbeat = setInterval(() => send({ type: "heartbeat" }), HEARTBEAT_MS);

    const onProgress = (p) => send({ type: "progress", phase: p.phase, comments: p.comments, requests: p.requests, message: p.message });

    (async () => {
      try {
        if (!pageReady(document)) {
          onProgress({ phase: "opening", comments: 0, requests: 0, message: "Waiting for Reddit to finish loading the thread…" });
          // opts.pageWaitMs only ever shortens the wait (the tests use it).
          const waitMs = Number.isFinite(opts.pageWaitMs) ? Math.max(0, Math.min(opts.pageWaitMs, PAGE_WAIT_MS)) : PAGE_WAIT_MS;
          await waitForPage(document, waitMs, controller.signal);
        }
        let bundle;
        if (opts.mode === "visible") {
          onProgress({ phase: "fetching", comments: 0, requests: 0, message: "Reading the comments shown on this page…" });
          await waitForComments(document, VISIBLE_WAIT_MS, controller.signal);
          bundle = Core.captureVisible({
            document,
            pageUrl: location.href,
            requestedUrl: opts.requestedUrl || location.href,
            version: opts.version,
            maxComments: opts.maxComments,
          });
        } else {
          bundle = await Core.captureThread({
            fetch: (url, init) => fetch(url, init),
            sleep,
            now: () => Date.now(),
            baseUrl: location.origin,
            requestedUrl: opts.requestedUrl || location.href,
            finalUrl: location.href,
            maxComments: opts.maxComments,
            maxRequests: opts.maxRequests,
            delayMs: opts.delayMs,
            sort: opts.sort,
            version: opts.version,
            signal: controller.signal,
            onProgress,
          });
        }
        const summary = Core.summarizeBundle(bundle);
        if (opts.mode === "visible") {
          onProgress({ phase: "fetching", comments: summary.comments, requests: 0, message: "Read " + Core.plural(summary.comments, "comment") + " from the page." });
        }
        const json = JSON.stringify(bundle);
        bundle = null;
        const bounds = Core.chunkBounds(json, CHUNK_CHARS);
        if (!send({ type: "result-start", chunks: bounds.length, length: json.length, summary })) return;
        for (let i = 0; i < bounds.length; i += 1) {
          const acked = waitForAck(i);
          acked.catch(() => {}); // a disconnect rejects it; handled by the await below or by close()
          if (!send({ type: "result-chunk", index: i, data: json.slice(bounds[i][0], bounds[i][1]) })) return;
          await acked;
        }
        send({ type: "result-end" });
      } catch (err) {
        send({ type: "error", error: err && err.message ? err.message : String(err), code: (err && err.code) || null });
      }
    })();
    return true;
  }

  globalThis.RedditListenerPageRunner = { start };
})();
