/*
 * Forum Listener extension: the "Digest this thread" button on Reddit.
 *
 * Content script on reddit.com pages (after lib/capture-core.js, for parseThreadUrl). While the
 * tab shows a thread it adds a small floating button, kept in a closed shadow root so Reddit's
 * styles can't reach it and it can't disturb the page. Pressing it asks the service worker to
 * capture this tab (background.js, port "onpage"); progress comes back on the port, and when
 * the capture is saved the service worker opens the Listener app's options page in a new tab.
 *
 * Reddit is a single-page app, so the address is checked again as you move around. This script
 * never sees the device token: extension storage is closed to content scripts, so it asks the
 * service worker whether the button is wanted.
 */
(function (root, factory) {
  "use strict";
  const api = factory();
  if (typeof module === "object" && module && module.exports) module.exports = api;
  else api.install(root);
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  const HOST_ID = "reddit-listener-digest";
  const CHECK_EVERY_MS = 800;
  const RESET_AFTER_MS = 6000;

  const TEXT = {
    idle: "Digest this thread",
    again: "Digest again",
    retry: "Try again",
    starting: "Starting…",
    saved: "Saved. Opening the Listener app…",
    noAnswer: "The Listener extension didn't answer. Reload this page and try again.",
  };

  /** The button's label while a capture runs. */
  function progressLabel(state) {
    const s = state || {};
    if (s.phase === "uploading") return "Sending to the Listener…";
    const n = Number.isFinite(s.comments) ? s.comments : 0;
    return n > 0 ? "Capturing… " + n.toLocaleString("en-US") + " comments" : "Capturing…";
  }

  /**
   * The button's behaviour, separate from the DOM so the Node tests can drive it.
   *   env.href()          the page's current address
   *   env.connect()       a runtime port (postMessage, onMessage, onDisconnect, disconnect)
   *   env.Core            capture-core (parseThreadUrl)
   *   env.view            { show(), hide(), set({ label, busy, message, tone }) }
   *   env.setTimeout      timers (injected for tests)
   */
  function createController(env) {
    let currentKey = null;
    let port = null;
    let busy = false;
    let resetTimer = null;
    const dismissed = new Set();

    function keyFor(href) {
      const target = env.Core.parseThreadUrl(href || "");
      if (!target || target.kind !== "thread" || !target.postId) return null;
      return target.postId + "/" + (target.commentId || "");
    }

    function idle(label) {
      busy = false;
      env.view.set({ label: label || TEXT.idle, busy: false, message: "", tone: "" });
    }

    /** Show or hide the button for the page now on screen. */
    function check() {
      const key = keyFor(env.href());
      if (key === currentKey) return;
      currentKey = key;
      if (!key || dismissed.has(key)) {
        env.view.hide();
        return;
      }
      if (!busy) idle();
      env.view.show();
    }

    function onMessage(msg) {
      if (!msg || typeof msg !== "object") return;
      if (msg.type === "progress") {
        env.view.set({ label: progressLabel(msg), busy: true, message: msg.message || "", tone: "" });
      } else if (msg.type === "result") {
        busy = false;
        if (port) {
          try { port.disconnect(); } catch (_) { /* already closed */ }
          port = null;
        }
        if (msg.ok) {
          const count = Number.isFinite(msg.commentCount) ? " (" + msg.commentCount.toLocaleString("en-US") + " comments)" : "";
          env.view.set({ label: TEXT.again, busy: false, message: TEXT.saved.replace(".", count + "."), tone: "ok" });
          clearTimeout(resetTimer);
          resetTimer = env.setTimeout(() => idle(TEXT.again), RESET_AFTER_MS);
        } else {
          env.view.set({ label: TEXT.retry, busy: false, message: msg.error || "The capture failed.", tone: "error" });
        }
      }
    }

    function digest() {
      if (busy) return;
      clearTimeout(resetTimer);
      busy = true;
      env.view.set({ label: TEXT.starting, busy: true, message: "", tone: "" });
      try {
        port = env.connect();
      } catch (_) {
        busy = false;
        env.view.set({ label: TEXT.retry, busy: false, message: TEXT.noAnswer, tone: "error" });
        return;
      }
      port.onMessage.addListener(onMessage);
      port.onDisconnect.addListener(() => {
        port = null;
        if (busy) {
          busy = false;
          env.view.set({ label: TEXT.retry, busy: false, message: TEXT.noAnswer, tone: "error" });
        }
      });
      port.postMessage({ type: "digest" });
    }

    function cancel() {
      if (port) port.postMessage({ type: "cancel" });
    }

    function dismiss() {
      if (currentKey) dismissed.add(currentKey);
      env.view.hide();
    }

    return { check, digest, cancel, dismiss, onMessage, get busy() { return busy; } };
  }

  // ---------------------------------------------------------------------------------- the view
  const STYLE = `
    :host { all: initial; position: fixed; right: 18px; bottom: 18px; z-index: 2147483000; }
    .box { font: 14px/1.35 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; color: #1b1b1b;
      background: #fff; border: 1px solid #d6d6cf; border-radius: 14px; box-shadow: 0 6px 24px rgba(0,0,0,.18);
      padding: 8px; display: flex; flex-direction: column; gap: 6px; max-width: min(320px, calc(100vw - 36px)); }
    .row { display: flex; gap: 6px; align-items: center; }
    button { font: inherit; cursor: pointer; border-radius: 999px; border: 1px solid transparent; }
    .main { background: #1f5f5b; color: #fff; padding: 8px 14px; font-weight: 600; flex: 1; text-align: left; }
    .main[aria-busy="true"] { background: #2f716c; cursor: progress; }
    .main:focus-visible, .icon-button:focus-visible { outline: 3px solid #f0b429; outline-offset: 2px; }
    .icon-button { background: transparent; color: #555; width: 30px; height: 30px; font-size: 18px; line-height: 1; }
    .icon-button:hover { background: #efefea; }
    .msg { margin: 0 4px 2px; font-size: 13px; color: #444; }
    .msg.ok { color: #176d3b; } .msg.error { color: #a4161a; }
    [hidden] { display: none !important; }
    @media (prefers-color-scheme: dark) {
      .box { background: #1f2321; color: #ecece7; border-color: #3a403d; }
      .icon-button { color: #c8c8c2; } .icon-button:hover { background: #2b302d; }
      .msg { color: #c8c8c2; } .msg.ok { color: #7ad39b; } .msg.error { color: #ff8a8a; }
    }`;

  function createView(doc, handlers) {
    const host = doc.createElement("div");
    host.id = HOST_ID;
    const shadow = host.attachShadow({ mode: "closed" });
    const style = doc.createElement("style");
    style.textContent = STYLE;
    const box = doc.createElement("div");
    box.className = "box";
    box.setAttribute("role", "region");
    box.setAttribute("aria-label", "Forum Listener");
    const row = doc.createElement("div");
    row.className = "row";
    const main = doc.createElement("button");
    main.type = "button";
    main.className = "main";
    const stop = doc.createElement("button");
    stop.type = "button";
    stop.className = "icon-button";
    stop.textContent = "■";
    stop.setAttribute("aria-label", "Stop the capture");
    stop.hidden = true;
    const close = doc.createElement("button");
    close.type = "button";
    close.className = "icon-button";
    close.textContent = "×";
    close.setAttribute("aria-label", "Hide the Digest button on this thread");
    const msg = doc.createElement("p");
    msg.className = "msg";
    msg.setAttribute("role", "status");
    msg.setAttribute("aria-live", "polite");
    msg.hidden = true;
    row.append(main, stop, close);
    box.append(row, msg);
    shadow.append(style, box);
    main.addEventListener("click", handlers.digest);
    stop.addEventListener("click", handlers.cancel);
    close.addEventListener("click", handlers.dismiss);

    return {
      show() {
        if (!host.isConnected) (doc.body || doc.documentElement).appendChild(host);
      },
      hide() {
        host.remove();
      },
      set({ label, busy, message, tone }) {
        main.textContent = label;
        main.setAttribute("aria-busy", busy ? "true" : "false");
        stop.hidden = !busy;
        msg.textContent = message || "";
        msg.hidden = !message;
        msg.className = "msg" + (tone ? " " + tone : "");
      },
    };
  }

  /**
   * Content-script entry point. `win` is the content script's global: the window in Chrome, but
   * in Firefox a sandbox that reaches the window through its prototype. So the top-frame check
   * compares with `win.window` (the window itself in both); `win.top !== win` would always be
   * true in Firefox and the button would never show.
   */
  function install(win) {
    if (win.RedditListenerOnPage) return;
    const Core = win.RedditListenerCapture;
    const runtime = win.chrome && win.chrome.runtime;
    if (!Core || !runtime || !runtime.id || win.top !== (win.window || win)) return;
    win.RedditListenerOnPage = true;

    let controller = null;
    const handlers = {
      digest: () => controller && controller.digest(),
      cancel: () => controller && controller.cancel(),
      dismiss: () => controller && controller.dismiss(),
    };
    const start = () => {
      const view = createView(win.document, handlers);
      controller = createController({
        href: () => win.location.href,
        connect: () => runtime.connect({ name: "onpage" }),
        Core,
        view,
        setTimeout: (fn, ms) => win.setTimeout(fn, ms),
      });
      controller.check();
      win.setInterval(() => controller.check(), CHECK_EVERY_MS);
      win.addEventListener("popstate", () => controller.check());
    };
    try {
      runtime.sendMessage({ type: "onpage-config" }, (config) => {
        void runtime.lastError;
        if (config && config.enabled) start();
      });
    } catch (_) {
      /* the extension was reloaded: this old content script has no runtime any more */
    }
  }

  return { install, createController, progressLabel, TEXT, HOST_ID };
});
