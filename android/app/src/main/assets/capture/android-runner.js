/*
 * Reddit Listener for Android: the capture runner of the in-app browser.
 *
 * The app's WebView loads extension/lib/capture-core.js (copied into the APK at build time) and
 * this file into the reddit.com page you are reading, inside a private scope (see
 * BrowserCapture.kt), then calls createRunner(env).start(options). The capture runs in the page,
 * so every Reddit request is a same-origin fetch with your own session, exactly as in the
 * extension.
 *
 * Messages go to the app through the `RedditListenerBridge` object that the app injects into
 * reddit.com pages (androidx.webkit WebMessageListener), as JSON strings that carry the capture's
 * id: progress, heartbeats, then the bundle as chunks the app acknowledges one at a time (so a
 * bundle of tens of MB never sits in one message), or an error. The app sends back
 * {type: "ack", index} and {type: "cancel"}.
 */
(function (root, factory) {
  "use strict";
  const api = factory();
  if (typeof module === "object" && module && module.exports) module.exports = api;
  else root.RedditListenerAndroid = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  const CLIENT_NAME = "reddit-listener-android";
  const CHUNK_CHARS = 512 * 1024;
  const HEARTBEAT_MS = 15 * 1000;
  const VISIBLE_WAIT_MS = 5000;

  /**
   * env: { Core, bridge, fetch, setTimeout, clearTimeout, setInterval, clearInterval, now,
   *        document, location }   (all injected, so Node can test this file)
   */
  function createRunner(env) {
    const Core = env.Core;
    let active = null;

    function cancelledError() {
      return new Core.CaptureError(Core.CANCELLED_MESSAGE, "cancelled");
    }

    function sleep(ms, signal) {
      return new Promise((resolve, reject) => {
        if (signal && signal.aborted) {
          reject(cancelledError());
          return;
        }
        const timer = env.setTimeout(() => {
          if (signal) signal.removeEventListener("abort", onAbort);
          resolve();
        }, Math.max(0, ms));
        function onAbort() {
          env.clearTimeout(timer);
          reject(cancelledError());
        }
        if (signal) signal.addEventListener("abort", onAbort, { once: true });
      });
    }

    async function waitForComments(signal) {
      const doc = env.document;
      const deadline = env.now() + VISIBLE_WAIT_MS;
      while (env.now() < deadline) {
        if (doc.readyState !== "loading" && doc.querySelector("shreddit-comment, .thing.comment")) return;
        await sleep(250, signal);
      }
    }

    /** Runs one capture; resolves when its last message has been sent. */
    function start(options) {
      const opts = options || {};
      if (active) active.stop();
      const id = String(opts.captureId || "");
      const controller = new AbortController();
      const acks = new Map();
      let open = true;

      const session = {
        stop() {
          controller.abort();
          close();
        },
      };
      active = session;

      function close() {
        if (!open) return;
        open = false;
        env.clearInterval(heartbeat);
        controller.abort(); // nobody is listening any more: stop requesting from Reddit
        for (const waiter of acks.values()) waiter.reject(new Error("closed"));
        acks.clear();
        env.bridge.removeEventListener("message", onAppMessage);
        if (active === session) active = null;
      }

      function send(message) {
        if (!open) return false;
        try {
          env.bridge.postMessage(JSON.stringify(Object.assign({ captureId: id }, message)));
          return true;
        } catch (_) {
          close();
          return false;
        }
      }

      function onAppMessage(event) {
        let msg;
        try {
          msg = JSON.parse(event && event.data);
        } catch (_) {
          return;
        }
        if (!msg || msg.captureId !== id) return;
        if (msg.type === "cancel") {
          controller.abort();
        } else if (msg.type === "ack") {
          const waiter = acks.get(msg.index);
          if (waiter) {
            acks.delete(msg.index);
            waiter.resolve();
          }
        }
      }

      function waitForAck(index) {
        return new Promise((resolve, reject) => {
          if (!open) reject(new Error("closed"));
          else acks.set(index, { resolve, reject });
        });
      }

      env.bridge.addEventListener("message", onAppMessage);
      const heartbeat = env.setInterval(() => send({ type: "heartbeat" }), HEARTBEAT_MS);
      const onProgress = (p) =>
        send({ type: "progress", phase: p.phase, comments: p.comments, requests: p.requests, message: p.message });

      return (async () => {
        try {
          let bundle;
          const pageUrl = env.location.href;
          if (opts.mode === "visible") {
            onProgress({ phase: "fetching", comments: 0, requests: 0, message: "Reading the comments shown on this page…" });
            await waitForComments(controller.signal);
            bundle = Core.captureVisible({
              document: env.document,
              pageUrl,
              requestedUrl: opts.requestedUrl || pageUrl,
              version: opts.version,
              clientName: CLIENT_NAME,
              maxComments: opts.maxComments,
            });
          } else {
            bundle = await Core.captureThread({
              fetch: env.fetch,
              sleep,
              now: env.now,
              baseUrl: env.location.origin,
              requestedUrl: opts.requestedUrl || pageUrl,
              finalUrl: pageUrl,
              maxComments: opts.maxComments,
              maxRequests: opts.maxRequests,
              delayMs: opts.delayMs,
              sort: opts.sort,
              version: opts.version,
              clientName: CLIENT_NAME,
              signal: controller.signal,
              onProgress,
            });
          }
          const summary = Core.summarizeBundle(bundle);
          if (opts.mode === "visible") {
            onProgress({ phase: "fetching", comments: summary.comments, requests: 0,
              message: "Read " + Core.plural(summary.comments, "comment") + " from the page." });
          }
          const json = JSON.stringify(bundle);
          bundle = null;
          const bounds = Core.chunkBounds(json, CHUNK_CHARS);
          if (!send({ type: "result-start", chunks: bounds.length, length: json.length, summary })) return;
          for (let i = 0; i < bounds.length; i += 1) {
            const acked = waitForAck(i);
            acked.catch(() => {}); // a close rejects it; the await below sees that
            if (!send({ type: "result-chunk", index: i, data: json.slice(bounds[i][0], bounds[i][1]) })) return;
            await acked;
          }
          send({ type: "result-end" });
        } catch (err) {
          send({ type: "error", error: err && err.message ? err.message : String(err), code: (err && err.code) || null });
        } finally {
          close();
        }
      })();
    }

    return { start, get running() { return active !== null; } };
  }

  return { createRunner, CLIENT_NAME, CHUNK_CHARS };
});
