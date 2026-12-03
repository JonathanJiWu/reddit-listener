/* Reddit Listener capture extension: popup (settings, connection test, capture this tab). */
(function () {
  "use strict";

  const S = globalThis.RedditListenerSettings;
  const C = globalThis.RedditListenerCapture;
  const $ = (id) => document.getElementById(id);

  const el = {
    unavailable: $("capture-unavailable"),
    available: $("capture-available"),
    threadTitle: $("thread-title"),
    captureButton: $("capture-button"),
    cancelButton: $("cancel-button"),
    progressBlock: $("progress-block"),
    phase: $("capture-phase"),
    detail: $("capture-detail"),
    error: $("capture-error"),
    done: $("capture-done"),
    doneText: $("capture-done-text"),
    openLink: $("open-link"),
    details: $("settings-details"),
    form: $("settings-form"),
    backend: $("backend-url"),
    token: $("device-token"),
    onPage: $("on-page-button"),
    toggleToken: $("toggle-token"),
    maxComments: $("max-comments"),
    delay: $("delay-ms"),
    testButton: $("test-button"),
    status: $("settings-status"),
  };

  const PHASE_LABELS = {
    opening: "Opening the thread…",
    fetching: "Fetching comments…",
    expanding: "Loading more replies…",
    uploading: "Uploading to the Listener app…",
  };
  const CAPTURABLE_URL_RE = /^https:\/\/(?:(?:www|old|new|np)\.)?reddit\.com\//i;

  let saved = S.normalizeSettings({});
  let tab = null;
  let target = null;
  let port = null;
  let jobId = null;
  let lastPhase = null;
  let dirty = false;

  // -- background connection ------------------------------------------------------------------

  function connect() {
    port = chrome.runtime.connect({ name: "popup" });
    port.onMessage.addListener(onPortMessage);
    port.onDisconnect.addListener(() => {
      void chrome.runtime.lastError;
      port = null;
      if (jobId) setTimeout(watch, 300); // the worker restarted: pick the capture up again
    });
  }

  function send(message) {
    if (!port) connect();
    port.postMessage(message);
  }

  function watch() {
    send({ type: "watch", tabId: tab ? tab.id : null, url: tab ? tab.url || "" : "" });
  }

  function onPortMessage(msg) {
    if (!msg || typeof msg !== "object") return;
    if (msg.type === "state") {
      if (msg.job) {
        jobId = msg.job.id;
        showRunning(msg.job.state);
      } else if (msg.last) {
        showLast(msg.last);
      }
    } else if (msg.type === "progress") {
      jobId = msg.jobId || jobId;
      showRunning(msg);
    } else if (msg.type === "result") {
      jobId = null;
      showResult(msg);
    }
  }

  // -- capture UI -------------------------------------------------------------------------------

  function cleanTitle(title) {
    const text = String(title || "")
      .replace(/^\(\d+\)\s*/, "")
      .replace(/\s*:\s*r\/[^:]+$/i, "")
      .trim();
    return /^reddit\b/i.test(text) ? "" : text;
  }

  function renderCaptureAvailability() {
    const capturable = Boolean(tab && target && target.kind === "thread" && CAPTURABLE_URL_RE.test(tab.url || ""));
    el.unavailable.hidden = capturable;
    el.available.hidden = !capturable;
    if (!capturable) return;
    const title = cleanTitle(tab.title);
    const where = target.subreddit ? "r/" + target.subreddit : "Reddit";
    el.threadTitle.textContent = (title || "Thread " + target.postId) + " · " + where + (target.commentId ? " · one comment and its replies" : "");
  }

  function resetCaptureMessages() {
    el.error.hidden = true;
    el.error.textContent = "";
    el.done.hidden = true;
  }

  function showRunning(state) {
    resetCaptureMessages();
    el.captureButton.disabled = true;
    el.cancelButton.hidden = false;
    el.progressBlock.hidden = false;
    // Only phase changes go to the live region, so screen readers aren't flooded with counts.
    if (state.phase !== lastPhase) {
      lastPhase = state.phase;
      el.phase.textContent = PHASE_LABELS[state.phase] || "Working…";
    }
    const counts = state.comments ? C.plural(state.comments, "comment") + " · " + C.plural(state.requests || 0, "request") : "";
    el.detail.textContent = state.message || counts;
  }

  function setOpenLink(url) {
    let ok = false;
    try {
      const parsed = new URL(url);
      ok = parsed.protocol === "http:" || parsed.protocol === "https:";
    } catch (_) {
      ok = false;
    }
    el.openLink.hidden = !ok;
    el.openLink.href = ok ? url : "#";
  }

  function idle() {
    el.captureButton.disabled = false;
    el.cancelButton.hidden = true;
    el.progressBlock.hidden = true;
    lastPhase = null;
  }

  function showResult(result) {
    idle();
    resetCaptureMessages();
    if (result.ok) {
      el.doneText.textContent = Number.isFinite(result.commentCount) ? "Captured " + C.plural(result.commentCount, "comment") + "." : "Captured.";
      setOpenLink(result.preflightUrl);
      el.done.hidden = false;
    } else {
      el.error.textContent = result.error || "The capture failed.";
      el.error.hidden = false;
    }
  }

  function ago(ms) {
    const minutes = Math.round((Date.now() - ms) / 60000);
    if (minutes < 1) return "just now";
    if (minutes < 60) return minutes + " min ago";
    return Math.round(minutes / 60) + " h ago";
  }

  function showLast(last) {
    if (el.available.hidden) return;
    resetCaptureMessages();
    if (last.ok) {
      el.doneText.textContent = "Captured " + ago(last.at) + ".";
      setOpenLink(last.preflightUrl);
      el.done.hidden = false;
    } else if (last.error) {
      el.error.textContent = "The last capture failed: " + last.error;
      el.error.hidden = false;
    }
  }

  el.captureButton.addEventListener("click", () => {
    resetCaptureMessages();
    if (!S.isConfigured(saved)) {
      el.error.textContent = "Add the device token in Settings first.";
      el.error.hidden = false;
      el.details.open = true;
      el.token.focus();
      return;
    }
    showRunning({ phase: "opening", comments: 0, requests: 0, message: "Starting…" });
    send({ type: "capture", tabId: tab.id, url: tab.url });
  });

  el.cancelButton.addEventListener("click", () => {
    if (jobId) send({ type: "cancel", jobId });
  });

  el.openLink.addEventListener("click", (event) => {
    if (el.openLink.getAttribute("href") === "#") return;
    event.preventDefault();
    chrome.tabs.create({ url: el.openLink.href });
    window.close();
  });

  // -- settings ---------------------------------------------------------------------------------

  function setStatus(kind, text) {
    el.status.className = "status" + (kind ? " " + kind : "");
    el.status.textContent = text;
  }

  function fillForm(s) {
    el.backend.value = s.backendUrl;
    el.token.value = s.deviceToken;
    const value = s.maxComments === null ? "unlimited" : String(s.maxComments);
    if (!Array.from(el.maxComments.options).some((o) => o.value === value)) {
      el.maxComments.add(new Option(Number(value).toLocaleString("en-US"), value)); // set by an older version or by hand
    }
    el.maxComments.value = value;
    for (const radio of el.form.querySelectorAll('input[name="mode"]')) radio.checked = radio.value === s.mode;
    el.delay.value = String(s.delayMs);
    if (el.onPage) el.onPage.checked = s.onPageButton !== false;
  }

  function readForm() {
    const mode = el.form.querySelector('input[name="mode"]:checked');
    return {
      backendUrl: el.backend.value,
      deviceToken: el.token.value.trim(),
      maxComments: el.maxComments.value === "unlimited" ? null : Number(el.maxComments.value),
      mode: mode ? mode.value : "full",
      delayMs: el.delay.value.trim(),
      onPageButton: el.onPage ? el.onPage.checked : true,
    };
  }

  function invalid(input, message) {
    input.setAttribute("aria-invalid", "true");
    setStatus("error", message);
    input.focus();
  }

  function clearInvalid() {
    for (const input of el.form.querySelectorAll("[aria-invalid]")) input.removeAttribute("aria-invalid");
  }

  function dropStalePermission(oldUrl, newUrl) {
    if (!S.needsOptionalPermission(oldUrl)) return;
    const old = S.hostPermissionPattern(oldUrl);
    if (!old || old === S.hostPermissionPattern(newUrl)) return;
    chrome.permissions.remove({ origins: [old] }).catch(() => {});
  }

  // Runs synchronously inside the click/submit handler: the permission prompt needs the user gesture.
  function save(thenTest) {
    clearInvalid();
    const values = readForm();
    const backend = S.parseBackendUrl(values.backendUrl);
    if (!backend.ok) {
      invalid(el.backend, backend.error);
      return;
    }
    const delay = Number(values.delayMs);
    if (!values.delayMs || !Number.isFinite(delay) || delay < S.MIN_DELAY_MS) {
      invalid(el.delay, "Use a pause of at least " + S.MIN_DELAY_MS + " ms between Reddit requests.");
      return;
    }
    const permission = S.needsOptionalPermission(backend.url)
      ? chrome.permissions.request({ origins: [S.hostPermissionPattern(backend.url)] })
      : Promise.resolve(true);
    finishSave(permission, Object.assign({}, values, { backendUrl: backend.url, delayMs: delay }), thenTest).catch((err) => {
      setStatus("error", "Couldn't save the settings: " + (err && err.message ? err.message : err));
    });
  }

  async function finishSave(permission, values, thenTest) {
    let granted = false;
    try {
      granted = await permission;
    } catch (_) {
      granted = false;
    }
    if (!granted) {
      setStatus("error", "The extension needs permission to contact " + S.originOf(values.backendUrl) + ". Save again and choose Allow.");
      return;
    }
    const previous = saved;
    const next = S.normalizeSettings(values);
    await chrome.storage.local.set({ [S.STORAGE_KEY]: next });
    saved = next;
    dirty = false;
    fillForm(next);
    dropStalePermission(previous.backendUrl, next.backendUrl);
    if (!thenTest) {
      setStatus("ok", "Saved.");
      return;
    }
    setStatus("", "Saved. Testing the connection…");
    el.testButton.disabled = true;
    try {
      const result = await chrome.runtime.sendMessage({ type: "test-connection" });
      if (result) setStatus(result.ok ? "ok" : "error", result.message);
      else setStatus("error", "The extension didn't answer. Try again.");
    } catch (err) {
      setStatus("error", "The extension didn't answer: " + (err && err.message ? err.message : err));
    } finally {
      el.testButton.disabled = false;
    }
  }

  el.form.addEventListener("submit", (event) => {
    event.preventDefault();
    save(false);
  });

  el.testButton.addEventListener("click", () => save(true));

  el.form.addEventListener("input", () => {
    if (dirty) return;
    dirty = true;
    setStatus("", "Unsaved changes.");
  });

  el.toggleToken.addEventListener("click", () => {
    const show = el.token.type === "password";
    el.token.type = show ? "text" : "password";
    el.toggleToken.setAttribute("aria-pressed", String(show));
  });

  // -- start --------------------------------------------------------------------------------------

  async function init() {
    const stored = await chrome.storage.local.get(S.STORAGE_KEY);
    saved = S.normalizeSettings(stored[S.STORAGE_KEY]);
    fillForm(saved);
    el.details.open = !S.isConfigured(saved);
    const tabs = await chrome.tabs.query({ active: true, currentWindow: true });
    tab = tabs[0] || null;
    target = tab ? C.parseThreadUrl(tab.url || "") : null;
    renderCaptureAvailability();
    watch();
  }

  init().catch((err) => setStatus("error", "Couldn't load the settings: " + (err && err.message ? err.message : err)));
})();
