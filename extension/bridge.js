/*
 * Forum Listener extension: bridge between the Listener web app and the extension.
 *
 * Content script on the Listener app's pages (docs/capture-format.md §4). The page and the
 * bridge talk through window.postMessage; the bridge relays to the background service worker.
 *
 *   page -> bridge   { source: "reddit-listener-app", type: "ping", requestId }
 *                    { source: "reddit-listener-app", type: "capture", requestId, url, options }
 *   bridge -> page   { source: "reddit-listener-extension", type: "pong", requestId, version, configured, backendMatches }
 *                    { source: "reddit-listener-extension", type: "capture-progress", requestId, phase, comments, requests, message }
 *                    { source: "reddit-listener-extension", type: "capture-result", requestId, ok: true, snapshotId, preflightUrl }
 *                    { source: "reddit-listener-extension", type: "capture-result", requestId, ok: false, error, code? }
 *
 * `code` is the capture's error code when it has one: "refused" means Reddit refused the
 * requests (not logged in, or blocked), so a visible-mode capture may still work.
 *
 * Only messages from this window, from this page's own origin, with the app's source tag are
 * read. Captures are forwarded only when this page's origin is the backend configured in the
 * extension; the background checks that again before it starts anything.
 *
 * The bridge is installed on `window`, not `globalThis`. In Chrome they are the same object; in a
 * Firefox content script `globalThis` is the script's sandbox, and the page's messages come from
 * `window`, so checking them against the sandbox would turn every one of them away.
 */
(function (root, factory) {
  "use strict";
  const api = factory();
  if (typeof module === "object" && module && module.exports) module.exports = api;
  else api.install(root);
})(typeof window !== "undefined" ? window : typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  const APP_SOURCE = "reddit-listener-app";
  const EXT_SOURCE = "reddit-listener-extension";
  const MAX_REQUEST_ID_LENGTH = 200;
  const MAX_URL_LENGTH = 4096;
  const PHASES = ["opening", "fetching", "expanding", "uploading"];

  const MESSAGES = {
    notMatching: (origin) =>
      "This page (" + origin + ") isn't the Listener app address set in the extension. " +
      "Open the extension's popup, set the app address to " + origin + " and try again.",
    notConfigured: "The extension isn't set up yet. Open its popup and paste the device token from this app's Settings page.",
    unavailable: "The extension isn't responding. Reload this page; if that doesn't help, reload the extension.",
    stopped: "The extension stopped before the capture finished. Try again.",
    noUrl: "The capture request needs the thread's URL.",
    badOptions: "The capture options must be an object like { maxComments: 2000, mode: \"full\" }.",
    badMaxComments: "options.maxComments must be a positive whole number, or null for unlimited.",
    badMode: "options.mode must be \"full\" or \"visible\".",
  };

  function isValidRequestId(id) {
    if (typeof id === "string") return id.length > 0 && id.length <= MAX_REQUEST_ID_LENGTH;
    return typeof id === "number" && Number.isFinite(id);
  }

  /** Validate `options` from a capture request. Returns { value } or { error }. */
  function readOptions(raw) {
    if (raw === undefined || raw === null) return { value: {} };
    if (typeof raw !== "object" || Array.isArray(raw)) return { error: MESSAGES.badOptions };
    const value = {};
    if (raw.maxComments !== undefined) {
      const m = raw.maxComments;
      if (m === null || m === "unlimited") value.maxComments = null;
      else if (typeof m === "number" && Number.isInteger(m) && m > 0) value.maxComments = m;
      else return { error: MESSAGES.badMaxComments };
    }
    if (raw.mode !== undefined) {
      if (raw.mode !== "full" && raw.mode !== "visible") return { error: MESSAGES.badMode };
      value.mode = raw.mode;
    }
    if (typeof raw.sort === "string") value.sort = raw.sort;
    return { value };
  }

  /**
   * Read a window "message" event. Returns null for anything the bridge must ignore, else
   * { type: "ping", requestId } or { type: "capture", requestId, url, options } or
   * { type: "capture", requestId, error } for a malformed capture request.
   */
  function readAppMessage(event, win) {
    if (!event || !win || event.source !== win) return null;
    let pageOrigin;
    try {
      pageOrigin = win.location.origin;
    } catch (_) {
      return null;
    }
    if (!pageOrigin || pageOrigin === "null" || event.origin !== pageOrigin) return null;
    const data = event.data;
    if (!data || typeof data !== "object" || data.source !== APP_SOURCE) return null;
    const requestId = data.requestId;
    if (!isValidRequestId(requestId)) return null;
    if (data.type === "ping") return { type: "ping", requestId };
    if (data.type !== "capture") return null;
    if (typeof data.url !== "string" || !data.url.trim() || data.url.length > MAX_URL_LENGTH) {
      return { type: "capture", requestId, error: MESSAGES.noUrl };
    }
    const options = readOptions(data.options);
    if (options.error) return { type: "capture", requestId, error: options.error };
    return { type: "capture", requestId, url: data.url.trim(), options: options.value };
  }

  function finiteOrZero(value) {
    return typeof value === "number" && Number.isFinite(value) ? value : 0;
  }

  /**
   * The bridge itself, with the window and chrome.runtime injected (so tests can drive it).
   * runtime needs sendMessage(message, callback), lastError and connect({ name }).
   */
  function createBridge(deps) {
    const win = deps.win;
    const runtime = deps.runtime;
    const inflight = new Set();

    function alive() {
      try {
        return Boolean(runtime && runtime.id);
      } catch (_) {
        return false;
      }
    }

    function post(message) {
      try {
        win.postMessage(Object.assign({ source: EXT_SOURCE }, message), win.location.origin);
      } catch (_) {
        /* the page went away */
      }
    }

    // The background answers with { version, configured, backendMatches } for this page.
    function askStatus() {
      return new Promise((resolve, reject) => {
        try {
          runtime.sendMessage({ type: "bridge-ping" }, (response) => {
            const error = runtime.lastError;
            if (error || !response || typeof response !== "object") reject(error || new Error("no response"));
            else resolve(response);
          });
        } catch (err) {
          reject(err);
        }
      });
    }

    function handlePing(msg) {
      askStatus().then(
        (status) =>
          post({
            type: "pong",
            requestId: msg.requestId,
            version: String(status.version || ""),
            configured: Boolean(status.configured),
            backendMatches: Boolean(status.backendMatches),
          }),
        () => {
          /* extension unavailable (e.g. reloaded): stay silent, the app times out */
        }
      );
    }

    function handleCapture(msg) {
      const requestId = msg.requestId;
      const fail = (error, code) =>
        post(Object.assign({ type: "capture-result", requestId, ok: false, error }, typeof code === "string" && code ? { code } : {}));
      if (msg.error) {
        fail(msg.error);
        return;
      }
      if (inflight.has(requestId)) return; // the same request twice: one capture is enough
      inflight.add(requestId);
      const done = () => inflight.delete(requestId);

      askStatus().then(
        (status) => {
          if (!status.backendMatches) {
            done();
            fail(MESSAGES.notMatching(win.location.origin));
            return;
          }
          if (!status.configured) {
            done();
            fail(MESSAGES.notConfigured);
            return;
          }
          let port;
          try {
            port = runtime.connect({ name: "bridge-capture" });
          } catch (_) {
            done();
            fail(MESSAGES.unavailable);
            return;
          }
          let settled = false;
          port.onMessage.addListener((m) => {
            if (settled || !m || typeof m !== "object") return;
            if (m.type === "progress") {
              post({
                type: "capture-progress",
                requestId,
                phase: PHASES.includes(m.phase) ? m.phase : "opening",
                comments: finiteOrZero(m.comments),
                requests: finiteOrZero(m.requests),
                message: typeof m.message === "string" ? m.message : "",
              });
            } else if (m.type === "result") {
              settled = true;
              done();
              if (m.ok) post({ type: "capture-result", requestId, ok: true, snapshotId: m.snapshotId, preflightUrl: m.preflightUrl });
              else fail(typeof m.error === "string" && m.error ? m.error : "The capture failed.", m.code);
              try {
                port.disconnect();
              } catch (_) {
                /* already gone */
              }
            }
          });
          port.onDisconnect.addListener(() => {
            void runtime.lastError;
            if (settled) return;
            settled = true;
            done();
            fail(MESSAGES.stopped);
          });
          port.postMessage({ type: "capture", url: msg.url, options: msg.options });
        },
        () => {
          done();
          fail(MESSAGES.unavailable);
        }
      );
    }

    function onMessage(event) {
      if (!alive()) {
        // Left behind by an extension reload or update (chrome.runtime.id is gone). The new copy
        // of the bridge answers; this one must not reply "unavailable" over it.
        try {
          win.removeEventListener("message", onMessage);
        } catch (_) {
          /* the page went away */
        }
        return;
      }
      const msg = readAppMessage(event, win);
      if (!msg) return;
      if (msg.type === "ping") handlePing(msg);
      else handleCapture(msg);
    }

    return { onMessage, alive };
  }

  /** Content-script entry point. Safe to run twice (static + programmatic injection). */
  function install(win) {
    const runtime = typeof chrome !== "undefined" && chrome && chrome.runtime ? chrome.runtime : null;
    if (!win || !runtime || !runtime.id) return null;
    const previous = win.__redditListenerBridge;
    if (previous && previous.alive()) return previous;
    if (previous) win.removeEventListener("message", previous.onMessage); // left over from a reloaded extension
    const bridge = createBridge({ win, runtime });
    win.__redditListenerBridge = bridge;
    win.addEventListener("message", bridge.onMessage);
    return bridge;
  }

  return { APP_SOURCE, EXT_SOURCE, PHASES, MESSAGES, isValidRequestId, readOptions, readAppMessage, createBridge, install };
});
