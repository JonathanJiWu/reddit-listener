/*
 * Forum Listener extension: background service worker.
 *
 *  - Answers the bridge (ping, capture), the popup (capture, status, test connection) and the
 *    "Digest this thread" button on Reddit pages (onpage.js: capture this tab, then open the
 *    app's options page for it).
 *  - Runs one capture at a time: opens the thread in a background tab (or reuses a tab that
 *    already shows it), waits for it to load, reads the final tab URL (which resolves /s/ share
 *    links and redd.it), injects lib/capture-core.js + lib/page-runner.js and receives progress
 *    and the bundle over a runtime port. Closes the tab afterwards if it opened it.
 *  - Uploads the bundle to the Listener app from here, never from the reddit.com page: a public
 *    page sending requests to localhost is blocked by private-network protections.
 *  - Keeps itself alive while a capture runs: MV3 service workers stop after ~30 s without
 *    events or extension API calls, so a capture holds a keep-alive that calls a cheap API
 *    every 20 s, on top of the page's progress and heartbeat messages.
 */
"use strict";

if (typeof importScripts === "function") importScripts("lib/settings.js", "lib/capture-core.js");
const Settings = globalThis.RedditListenerSettings;
const Core = globalThis.RedditListenerCapture;

const VERSION = chrome.runtime.getManifest().version;
const CUSTOM_BRIDGE_ID = "listener-bridge-custom";
const PAGE_PORT_PREFIX = "capture-page:";
const PHASES = ["opening", "fetching", "expanding", "uploading"];
const KEEPALIVE_INTERVAL_MS = 20 * 1000;
const TAB_LOAD_TIMEOUT_MS = 60 * 1000;
const PAGE_CONNECT_TIMEOUT_MS = 20 * 1000;
const PAGE_SILENCE_TIMEOUT_MS = 150 * 1000;
const MAX_PAGE_RESTARTS = 3; // a reload or a move to the thread's full address, see captureWithRestarts
const UPLOAD_TIMEOUT_MS = 10 * 60 * 1000;
const CHECK_TIMEOUT_MS = 10 * 1000;
const MAX_UPLOAD_BYTES = 64 * 1024 * 1024;
const BADGE_CLEAR_MS = 30 * 1000;
const REDDIT_TAB_PATTERNS = [
  "https://www.reddit.com/*",
  "https://old.reddit.com/*",
  "https://new.reddit.com/*",
  "https://np.reddit.com/*",
  "https://reddit.com/*",
];
const CAPTURABLE_HOST_RE = /^(?:(?:www|old|new|np)\.)?reddit\.com$/i;

const TEXT = {
  notConfigured: "The extension isn't set up yet: open its popup and paste the device token from the Listener app's Settings page.",
  notMatching: "This page isn't the Listener app address set in the extension.",
  notThread: "That isn't a link to a Reddit thread.",
  pageGone: "The Reddit tab was closed or left the thread before the capture finished.",
  cancelled: Core.CANCELLED_MESSAGE,
};

/** An error whose message is meant for the person using the extension. */
class UserError extends Error {}

/** The page the capture was running in went away: the tab reloaded, moved on or closed. */
class PageGoneError extends UserError {}

function errorText(err) {
  if (err instanceof UserError || (err && err.name === "CaptureError")) return err.message;
  return "Unexpected error: " + (err && err.message ? err.message : String(err));
}

function quiet(maybePromise) {
  if (maybePromise && typeof maybePromise.catch === "function") maybePromise.catch(() => {});
}

// Content scripts never need extension storage; keep the device token out of their reach.
try {
  quiet(chrome.storage.local.setAccessLevel && chrome.storage.local.setAccessLevel({ accessLevel: "TRUSTED_CONTEXTS" }));
} catch (_) {
  /* not supported in this browser */
}

const session = chrome.storage && chrome.storage.session ? chrome.storage.session : null;

async function loadSettings() {
  const stored = await chrome.storage.local.get(Settings.STORAGE_KEY);
  return Settings.normalizeSettings(stored && stored[Settings.STORAGE_KEY]);
}

function senderOrigin(sender) {
  if (!sender) return null;
  if (sender.origin && sender.origin !== "null") return sender.origin;
  return Settings.originOf(sender.url || "");
}

function isExtensionPage(sender) {
  return Boolean(sender && sender.id === chrome.runtime.id && typeof sender.url === "string" && sender.url.startsWith(chrome.runtime.getURL("")));
}

function isBackendPage(sender, settings) {
  return Boolean(sender && sender.tab && (sender.frameId || 0) === 0 && Settings.backendMatches(senderOrigin(sender), settings.backendUrl));
}

// ---------------------------------------------------------------------------------------------
// Keep-alive
// ---------------------------------------------------------------------------------------------

let keepAliveHolds = 0;
let keepAliveTimer = null;

function holdKeepAlive() {
  keepAliveHolds += 1;
  if (!keepAliveTimer) {
    // Since Chrome 110 any extension API call resets the service worker's idle timer.
    keepAliveTimer = setInterval(() => quiet(chrome.runtime.getPlatformInfo()), KEEPALIVE_INTERVAL_MS);
  }
}

function releaseKeepAlive() {
  keepAliveHolds = Math.max(0, keepAliveHolds - 1);
  if (!keepAliveHolds && keepAliveTimer) {
    clearInterval(keepAliveTimer);
    keepAliveTimer = null;
  }
}

// ---------------------------------------------------------------------------------------------
// Badge
// ---------------------------------------------------------------------------------------------

let badgeTimer = null;

function setBadge(text, color) {
  clearTimeout(badgeTimer);
  try {
    quiet(chrome.action.setBadgeText({ text }));
    if (color) quiet(chrome.action.setBadgeBackgroundColor({ color }));
  } catch (_) {
    /* no action API */
  }
}

function shortCount(n) {
  if (n < 1000) return String(n);
  if (n < 10000) return (n / 1000).toFixed(1).replace(/\.0$/, "") + "k";
  return Math.round(n / 1000) + "k";
}

// ---------------------------------------------------------------------------------------------
// Tabs this worker opened (closed again if the worker is stopped mid-capture)
// ---------------------------------------------------------------------------------------------

const openedTabIds = new Set();

function persistOpenedTabs() {
  if (session) quiet(session.set({ openedTabs: Array.from(openedTabIds) }));
}

function rememberOpenedTab(tabId) {
  openedTabIds.add(tabId);
  persistOpenedTabs();
}

function forgetOpenedTab(tabId) {
  openedTabIds.delete(tabId);
  persistOpenedTabs();
}

async function cleanupOrphanTabs() {
  if (!session) return;
  try {
    const stored = await session.get("openedTabs");
    const ids = Array.isArray(stored.openedTabs) ? stored.openedTabs : [];
    if (!ids.length) return;
    persistOpenedTabs();
    for (const id of ids) {
      try {
        const tab = await chrome.tabs.get(id);
        if (!tab.active && Core.parseThreadUrl(tab.url || "")) await chrome.tabs.remove(id);
      } catch (_) {
        /* already closed */
      }
    }
  } catch (_) {
    /* session storage unavailable */
  }
}

// A fresh worker has no capture running, so tabs recorded by a previous worker are leftovers.
const startupCleanup = cleanupOrphanTabs();

// ---------------------------------------------------------------------------------------------
// Capture jobs
// ---------------------------------------------------------------------------------------------

const jobs = new Map();
let queueTail = Promise.resolve();
let activeJob = null;
let jobCounter = 0;

function sanitizeRequestOptions(raw) {
  const out = {};
  if (!raw || typeof raw !== "object") return out;
  if (Object.prototype.hasOwnProperty.call(raw, "maxComments")) {
    const max = Settings.normalizeMaxComments(raw.maxComments, "invalid");
    if (max !== "invalid") out.maxComments = max;
  }
  if (Settings.MODES.includes(raw.mode)) out.mode = raw.mode;
  if (typeof raw.sort === "string") out.sort = Settings.normalizeSort(raw.sort);
  return out;
}

/** Queue a capture, or return the queued/running one for the same thread and options. */
function createJob({ requestedUrl, options, reuseTabId, openerTab }) {
  const target = Core.parseThreadUrl(requestedUrl);
  if (!target) throw new UserError(TEXT.notThread);
  const key = [target.postId || Core.navigableUrl(requestedUrl), target.commentId || "", reuseTabId === undefined ? "" : reuseTabId, JSON.stringify(options)].join("|");
  for (const job of jobs.values()) if (!job.finished && job.key === key) return job;
  jobCounter += 1;
  const job = {
    id: Date.now().toString(36) + "-" + jobCounter.toString(36) + "-" + Math.random().toString(36).slice(2, 8),
    key,
    requestedUrl,
    target,
    postId: target.postId,
    options,
    reuseTabId: Number.isInteger(reuseTabId) ? reuseTabId : null,
    openerTab: openerTab || null,
    state: { phase: "opening", comments: 0, requests: 0, message: activeJob ? "Waiting for the current capture to finish…" : "Starting…" },
    listeners: new Set(),
    finished: false,
    cancelled: false,
    abort: new AbortController(),
    tabId: null,
    openedTab: false,
    page: null,
  };
  jobs.set(job.id, job);
  queueTail = queueTail.then(() => runJob(job));
  return job;
}

function snapshot(job) {
  return { id: job.id, requestedUrl: job.requestedUrl, state: Object.assign({}, job.state) };
}

function subscribe(job, port) {
  unsubscribe(port);
  job.listeners.add(port);
}

function unsubscribe(port) {
  for (const job of jobs.values()) job.listeners.delete(port);
}

function broadcast(job, message) {
  for (const port of job.listeners) {
    try {
      port.postMessage(message);
    } catch (_) {
      job.listeners.delete(port);
    }
  }
}

function progressMessage(job) {
  return Object.assign({ type: "progress", jobId: job.id }, job.state);
}

function setProgress(job, patch) {
  const state = job.state;
  if (PHASES.includes(patch.phase)) state.phase = patch.phase;
  if (typeof patch.message === "string") state.message = patch.message;
  if (Number.isFinite(patch.comments)) state.comments = patch.comments;
  if (Number.isFinite(patch.requests)) state.requests = patch.requests;
  broadcast(job, progressMessage(job));
  if (activeJob === job) setBadge(state.comments ? shortCount(state.comments) : "…", "#4338ca");
}

function finishJob(job, result) {
  if (job.finished) return;
  job.finished = true;
  broadcast(job, Object.assign({ type: "result", jobId: job.id }, result));
  jobs.delete(job.id);
  rememberResult(job, result);
  setBadge(result.ok ? "✓" : "!", result.ok ? "#15803d" : "#b91c1c");
  badgeTimer = setTimeout(() => {
    if (!activeJob) setBadge("");
  }, BADGE_CLEAR_MS);
}

function cancelJob(job) {
  if (!job || job.finished) return;
  job.cancelled = true;
  job.abort.abort();
  if (activeJob !== job) finishJob(job, { ok: false, error: TEXT.cancelled }); // still queued
}

function checkCancelled(job) {
  if (job.cancelled) throw new UserError(TEXT.cancelled);
}

async function runJob(job) {
  if (job.finished) return;
  activeJob = job;
  holdKeepAlive();
  try {
    await startupCleanup;
    checkCancelled(job);
    const settings = await loadSettings();
    if (!Settings.isConfigured(settings)) throw new UserError(TEXT.notConfigured);
    const options = Settings.captureOptions(settings, job.options);
    const tab = await openThreadTab(job);
    checkCancelled(job);
    job.postId = assertCapturableUrl(tab.url).postId || job.postId;
    const blob = await captureWithRestarts(job, tab.id, {
      mode: options.mode,
      // scripting.executeScript drops null-valued properties from `args`, so "unlimited" is
      // spelled out here (capture-core reads it as null).
      maxComments: options.maxComments === null ? "unlimited" : options.maxComments,
      delayMs: options.delayMs,
      sort: options.sort,
      requestedUrl: job.requestedUrl,
      version: VERSION,
    });
    await closeOpenedTab(job);
    checkCancelled(job);
    if (blob.size > MAX_UPLOAD_BYTES) {
      throw new UserError("This capture is " + formatBytes(blob.size) + ", over the Listener app's 64 MB limit. Choose a lower “Max comments” setting and try again.");
    }
    setProgress(job, { phase: "uploading", message: "Uploading " + formatBytes(blob.size) + " to the Listener app…" });
    const saved = await uploadCapture(settings, blob, job.abort.signal);
    finishJob(job, Object.assign({ ok: true }, saved));
    if (job.openWhenDone) await openPreflight(job, saved.preflightUrl);
  } catch (err) {
    const failure = { ok: false, error: job.cancelled ? TEXT.cancelled : errorText(err) };
    if (!job.cancelled && err && typeof err.code === "string") failure.code = err.code;
    finishJob(job, failure);
  } finally {
    await closeOpenedTab(job);
    if (activeJob === job) activeJob = null;
    releaseKeepAlive();
  }
}

/** After a capture started from the on-page button: show the app's options page next to the thread. */
async function openPreflight(job, url) {
  const opener = job.openerTab;
  if (opener && Number.isInteger(opener.windowId) && Number.isInteger(opener.index)) {
    try {
      await chrome.tabs.create({ url, active: true, windowId: opener.windowId, index: opener.index + 1, openerTabId: opener.id });
      return;
    } catch (_) {
      /* the thread's window is gone */
    }
  }
  quiet(chrome.tabs.create({ url, active: true }));
}

function formatBytes(bytes) {
  if (bytes < 1024 * 1024) return Math.max(1, Math.round(bytes / 1024)) + " KB";
  return (bytes / (1024 * 1024)).toFixed(1) + " MB";
}

// ---------------------------------------------------------------------------------------------
// Tabs
// ---------------------------------------------------------------------------------------------

async function openThreadTab(job) {
  if (job.reuseTabId !== null) {
    job.tabId = job.reuseTabId;
    setProgress(job, { phase: "opening", message: "Using this tab…" });
    return waitForTabReady(job, job.reuseTabId);
  }
  const existing = job.target.postId ? await findThreadTab(job.target) : null;
  if (existing) {
    job.tabId = existing.id;
    setProgress(job, { phase: "opening", message: "Using the Reddit tab that's already open…" });
    return waitForTabReady(job, existing.id);
  }
  setProgress(job, { phase: "opening", message: "Opening the thread in a background tab…" });
  const tab = await createBackgroundTab(Core.navigableUrl(job.requestedUrl), job.openerTab);
  job.tabId = tab.id;
  job.openedTab = true;
  rememberOpenedTab(tab.id);
  return waitForTabReady(job, tab.id);
}

async function findThreadTab(target) {
  let tabs = [];
  try {
    tabs = await chrome.tabs.query({ url: REDDIT_TAB_PATTERNS });
  } catch (_) {
    return null;
  }
  for (const tab of tabs) {
    if (tab.discarded || tab.frozen) continue;
    const parsed = Core.parseThreadUrl(tab.url || "");
    if (parsed && parsed.postId === target.postId && (parsed.commentId || null) === (target.commentId || null)) return tab;
  }
  return null;
}

async function createBackgroundTab(url, opener) {
  const props = { url, active: false };
  if (opener && Number.isInteger(opener.id) && Number.isInteger(opener.windowId)) {
    try {
      return await chrome.tabs.create(Object.assign({}, props, { windowId: opener.windowId, index: opener.index + 1, openerTabId: opener.id }));
    } catch (_) {
      /* the app's window is gone: open it wherever the browser likes */
    }
  }
  return chrome.tabs.create(props);
}

function waitForTabReady(job, tabId) {
  return new Promise((resolve, reject) => {
    let done = false;
    const finish = (fn, value) => {
      if (done) return;
      done = true;
      clearTimeout(timer);
      chrome.tabs.onUpdated.removeListener(onUpdated);
      chrome.tabs.onRemoved.removeListener(onRemoved);
      job.abort.signal.removeEventListener("abort", onAbort);
      fn(value);
    };
    const check = async () => {
      try {
        const tab = await chrome.tabs.get(tabId);
        if (tab.status === "complete" && /^https?:/i.test(tab.url || "")) finish(resolve, tab);
      } catch (_) {
        finish(reject, new UserError("The Reddit tab was closed."));
      }
    };
    const onUpdated = (id, info) => {
      if (id === tabId && info.status === "complete") check();
    };
    const onRemoved = (id) => {
      if (id === tabId) finish(reject, new UserError("The Reddit tab was closed before the capture started."));
    };
    const onAbort = () => finish(reject, new UserError(TEXT.cancelled));
    const timer = setTimeout(() => finish(reject, new UserError("Reddit took too long to load the thread. Try again.")), TAB_LOAD_TIMEOUT_MS);
    chrome.tabs.onUpdated.addListener(onUpdated);
    chrome.tabs.onRemoved.addListener(onRemoved);
    job.abort.signal.addEventListener("abort", onAbort);
    if (job.abort.signal.aborted) onAbort();
    else check();
  });
}

/** The final tab URL must be a thread on a reddit.com origin the extension can script. */
function assertCapturableUrl(url) {
  let parsed;
  try {
    parsed = new URL(url);
  } catch (_) {
    throw new UserError("The Reddit tab didn't finish loading a page.");
  }
  if (parsed.protocol !== "https:" || !CAPTURABLE_HOST_RE.test(parsed.hostname)) {
    throw new UserError("The link opened " + parsed.hostname + ", which this extension can't read. Use a reddit.com thread link.");
  }
  if (/^\/(?:account\/)?(?:login|register)\b/i.test(parsed.pathname)) {
    throw new UserError("Reddit sent the tab to its login page. Log in to Reddit in this browser and try again.");
  }
  const target = Core.parseThreadUrl(url);
  if (!target || target.kind !== "thread") {
    throw new UserError("The link didn't lead to a Reddit thread (it ended at " + parsed.hostname + parsed.pathname + ").");
  }
  return target;
}

async function closeOpenedTab(job) {
  if (!job.openedTab || job.tabId === null) return;
  const tabId = job.tabId;
  job.openedTab = false;
  forgetOpenedTab(tabId);
  try {
    await chrome.tabs.remove(tabId);
  } catch (_) {
    /* already closed */
  }
}

// ---------------------------------------------------------------------------------------------
// Running the capture inside the Reddit tab
// ---------------------------------------------------------------------------------------------

// Runs in the Reddit tab's isolated world, so it must not use anything from this file.
function startPageRunner(jobId, options) {
  return globalThis.RedditListenerPageRunner.start(jobId, options);
}

const ERROR_PAGE_TEXT = "Reddit didn't load in the tab (the browser showed an error page).";

async function describeInjectionError(err, tabId) {
  const text = String((err && err.message) || err);
  if (/error page/i.test(text)) return ERROR_PAGE_TEXT;
  if (/cannot access|permission|host/i.test(text)) {
    // Firefox says "Missing host permission for the tab" when the tab shows one of its own error
    // pages (no connection, a certificate warning), so check the permission before blaming it.
    if (await canReadTab(tabId)) return ERROR_PAGE_TEXT;
    return "The extension isn't allowed to read reddit.com. Allow it in the browser's extension settings (site access for reddit.com), then try again.";
  }
  if (/no tab|tab was closed/i.test(text)) return "The Reddit tab was closed.";
  return "Couldn't start the capture in the Reddit tab: " + text;
}

/** Whether the extension has site access for the address the tab is on. */
async function canReadTab(tabId) {
  try {
    const tab = await chrome.tabs.get(tabId);
    const url = new URL(tab.url || "");
    if (url.protocol !== "https:" && url.protocol !== "http:") return false;
    return await chrome.permissions.contains({ origins: [url.origin + "/*"] });
  } catch (_) {
    return false;
  }
}

async function injectRunner(tabId, jobId, pageOptions) {
  try {
    await chrome.scripting.executeScript({ target: { tabId }, files: ["lib/capture-core.js", "lib/page-runner.js"] });
    await chrome.scripting.executeScript({ target: { tabId }, func: startPageRunner, args: [jobId, pageOptions] });
  } catch (err) {
    if (await tabIsLoading(tabId)) throw new PageGoneError(TEXT.pageGone); // the page moved on meanwhile
    throw new UserError(await describeInjectionError(err, tabId));
  }
}

async function tabIsLoading(tabId) {
  try {
    return (await chrome.tabs.get(tabId)).status === "loading";
  } catch (_) {
    return false;
  }
}

/**
 * Run the capture in the tab, starting again if the page goes away under it while the tab stays
 * on the same thread. Reddit sometimes first serves a blank browser-check page that reloads
 * itself into the thread, or moves the tab to the thread's full address once a page has loaded;
 * either takes the capture running in the page with it.
 */
async function captureWithRestarts(job, tabId, pageOptions) {
  for (let restarts = 0; ; restarts += 1) {
    try {
      return await captureInTab(job, tabId, pageOptions);
    } catch (err) {
      if (!(err instanceof PageGoneError) || restarts >= MAX_PAGE_RESTARTS || job.cancelled) throw err;
    }
    const tab = await waitForTabReady(job, tabId);
    checkCancelled(job);
    const target = Core.parseThreadUrl(tab.url || "");
    if (!target || target.postId !== job.postId) throw new PageGoneError(TEXT.pageGone);
    assertCapturableUrl(tab.url); // still on a reddit.com host the extension can run in
    setProgress(job, { phase: "opening", message: "Reddit reloaded the page. Starting again…" });
  }
}

/** Inject the runner and collect its result. Resolves with the bundle as a JSON Blob. */
function captureInTab(job, tabId, pageOptions) {
  return new Promise((resolve, reject) => {
    const page = { tabId, port: null, chunks: [], expected: 0, summary: null, lastSeen: Date.now(), settled: false };
    const connectTimer = setTimeout(() => {
      if (!page.port) settle(reject, new UserError("The capture didn't start in the Reddit tab. Reload the tab and try again."));
    }, PAGE_CONNECT_TIMEOUT_MS);
    const watchdog = setInterval(() => {
      if (Date.now() - page.lastSeen > PAGE_SILENCE_TIMEOUT_MS) settle(reject, new UserError("The Reddit tab stopped responding during the capture."));
    }, 10 * 1000);
    const onAbort = () => settle(reject, new UserError(TEXT.cancelled));

    function settle(fn, value) {
      if (page.settled) return;
      page.settled = true;
      clearTimeout(connectTimer);
      clearInterval(watchdog);
      job.abort.signal.removeEventListener("abort", onAbort);
      if (job.page === page) job.page = null;
      if (page.port) {
        try {
          page.port.disconnect(); // also stops a capture that is still running in the page
        } catch (_) {
          /* already disconnected */
        }
      }
      fn(value);
    }

    page.resolve = (value) => settle(resolve, value);
    page.reject = (err) => settle(reject, err);
    job.page = page;
    job.abort.signal.addEventListener("abort", onAbort);
    if (job.abort.signal.aborted) onAbort();
    else injectRunner(tabId, job.id, pageOptions).catch((err) => page.reject(err));
  });
}

function handlePagePort(port) {
  const job = jobs.get(port.name.slice(PAGE_PORT_PREFIX.length));
  const page = job && job.page;
  const sender = port.sender || {};
  if (!page || page.port || !sender.tab || sender.tab.id !== page.tabId || (sender.frameId || 0) !== 0) {
    port.disconnect();
    return;
  }
  page.port = port;
  page.lastSeen = Date.now();
  port.onMessage.addListener((msg) => {
    if (page.settled || !msg || typeof msg !== "object") return;
    page.lastSeen = Date.now();
    switch (msg.type) {
      case "progress":
        setProgress(job, msg);
        break;
      case "result-start":
        page.chunks = [];
        page.expected = Number(msg.chunks) || 0;
        page.summary = msg.summary && typeof msg.summary === "object" ? msg.summary : null;
        break;
      case "result-chunk":
        if (msg.index !== page.chunks.length || typeof msg.data !== "string") {
          page.reject(new UserError("The capture data arrived out of order. Try again."));
          return;
        }
        page.chunks.push(msg.data);
        port.postMessage({ type: "ack", index: msg.index });
        break;
      case "result-end": {
        if (page.chunks.length !== page.expected) {
          page.reject(new UserError("The capture data arrived incomplete. Try again."));
          return;
        }
        const blob = new Blob(page.chunks, { type: "application/json" });
        page.chunks = [];
        if (page.summary) setProgress(job, { comments: page.summary.comments, requests: page.summary.requests });
        page.resolve(blob);
        break;
      }
      case "error": {
        const err = new UserError(msg.code === "cancelled" ? TEXT.cancelled : String(msg.error || "The capture failed."));
        if (typeof msg.code === "string") err.code = msg.code; // "refused" lets the app offer a visible capture
        page.reject(err);
        break;
      }
      default:
        break; // heartbeat
    }
  });
  port.onDisconnect.addListener(() => {
    void chrome.runtime.lastError;
    page.reject(new PageGoneError(TEXT.pageGone));
  });
}

// ---------------------------------------------------------------------------------------------
// Talking to the Listener app
// ---------------------------------------------------------------------------------------------

async function fetchWithTimeout(url, init, timeoutMs, outerSignal) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  const onAbort = () => controller.abort();
  if (outerSignal) {
    if (outerSignal.aborted) controller.abort();
    else outerSignal.addEventListener("abort", onAbort, { once: true });
  }
  try {
    return await fetch(url, Object.assign({}, init, { signal: controller.signal }));
  } finally {
    clearTimeout(timer);
    if (outerSignal) outerSignal.removeEventListener("abort", onAbort);
  }
}

async function errorDetail(res) {
  try {
    const text = await res.text();
    try {
      const json = JSON.parse(text);
      const detail = json && (json.detail || json.error || json.message);
      if (detail) return (typeof detail === "string" ? detail : JSON.stringify(detail)).slice(0, 200);
    } catch (_) {
      /* not JSON */
    }
    return text.replace(/\s+/g, " ").trim().slice(0, 200);
  } catch (_) {
    return "";
  }
}

function safeHttpUrl(value, base) {
  if (typeof value !== "string" || !value) return null;
  try {
    const url = new URL(value, base + "/");
    return url.protocol === "http:" || url.protocol === "https:" ? url.href : null;
  } catch (_) {
    return null;
  }
}

async function uploadCapture(settings, blob, signal) {
  let res;
  try {
    res = await fetchWithTimeout(
      settings.backendUrl + "/api/captures",
      {
        method: "POST",
        headers: { Authorization: "Bearer " + settings.deviceToken, "Content-Type": "application/json" },
        body: blob,
        credentials: "omit",
        cache: "no-store",
      },
      UPLOAD_TIMEOUT_MS,
      signal
    );
  } catch (_) {
    if (signal && signal.aborted) throw new UserError(TEXT.cancelled);
    throw new UserError("Couldn't reach the Listener app at " + settings.backendUrl + ". Is it running?");
  }
  if (res.status === 401) {
    throw new UserError("The Listener app rejected the device token. Copy it again from the app's Settings page into the extension.");
  }
  if (res.status === 413) {
    throw new UserError("The Listener app says this capture is too large. Choose a lower “Max comments” setting and try again.");
  }
  if (!res.ok) {
    const detail = await errorDetail(res);
    throw new UserError("The Listener app couldn't save the capture (HTTP " + res.status + (detail ? ": " + detail : "") + ").");
  }
  let data = null;
  try {
    data = await res.json();
  } catch (_) {
    /* handled below */
  }
  const id = data && data.snapshot_id;
  const snapshotId = typeof id === "string" || typeof id === "number" ? String(id) : null;
  const preflightUrl = data ? safeHttpUrl(data.preflight_url, settings.backendUrl) : null;
  if (!snapshotId || !preflightUrl) {
    throw new UserError("The Listener app's reply didn't include the snapshot link (snapshot_id and preflight_url).");
  }
  return {
    snapshotId,
    preflightUrl,
    threadId: data.thread_id === undefined ? null : data.thread_id,
    title: typeof data.title === "string" ? data.title : null,
    commentCount: Number.isFinite(data.comment_count) ? data.comment_count : null,
  };
}

async function readJson(url, headers) {
  const res = await fetchWithTimeout(url, { headers: headers || {}, credentials: "omit", cache: "no-store" }, CHECK_TIMEOUT_MS);
  let json = null;
  try {
    json = await res.json();
  } catch (_) {
    /* not JSON */
  }
  return { res, json };
}

/** "Test connection": GET /api/ping, then GET /api/whoami with the device token. */
async function testConnection() {
  const settings = await loadSettings();
  const base = settings.backendUrl;
  if (Settings.needsOptionalPermission(base)) {
    const allowed = await chrome.permissions.contains({ origins: [Settings.hostPermissionPattern(base)] });
    if (!allowed) {
      return { ok: false, message: "The extension isn't allowed to contact " + Settings.originOf(base) + " yet. Click Save and allow access when the browser asks." };
    }
  }
  let ping;
  try {
    ping = await readJson(base + "/api/ping");
  } catch (_) {
    return { ok: false, message: "Couldn't reach " + base + ". Is the Listener app running there?" };
  }
  if (!ping.res.ok) {
    return { ok: false, message: base + " answered with HTTP " + ping.res.status + ". Is that the Listener app's address?" };
  }
  if (!ping.json || ping.json.app !== "reddit-listener") {
    return { ok: false, message: base + " answered, but it isn't the Listener app." };
  }
  const name = "the Listener app" + (typeof ping.json.version === "string" && ping.json.version ? " (version " + ping.json.version + ")" : "");
  if (!settings.deviceToken) {
    return { ok: false, message: "Found " + name + ". Now paste the device token from the app's Settings page." };
  }
  let who;
  try {
    who = await readJson(base + "/api/whoami", { Authorization: "Bearer " + settings.deviceToken });
  } catch (_) {
    return { ok: false, message: "Found " + name + ", but checking the device token failed (network error)." };
  }
  if (who.res.status === 401) {
    return { ok: false, message: "Found " + name + ", but it rejected the device token. Copy the token again from the app's Settings page." };
  }
  if (!who.res.ok || !who.json || who.json.ok !== true) {
    return { ok: false, message: "Found " + name + ", but checking the device token failed (HTTP " + who.res.status + ")." };
  }
  return { ok: true, message: "Connected to " + name + ". The device token works." };
}

// ---------------------------------------------------------------------------------------------
// Last results (so the popup can show "Open in Listener" after it was closed)
// ---------------------------------------------------------------------------------------------

function rememberResult(job, result) {
  if (!session || !job.postId) return;
  const entry = {
    ok: Boolean(result.ok),
    snapshotId: result.snapshotId || null,
    preflightUrl: result.preflightUrl || null,
    title: result.title || null,
    commentCount: Number.isFinite(result.commentCount) ? result.commentCount : null,
    error: result.error || null,
    at: Date.now(),
  };
  quiet(session.set({ ["last:" + job.postId]: entry }));
}

async function lastResultFor(url) {
  const target = Core.parseThreadUrl(url || "");
  if (!session || !target || !target.postId) return null;
  try {
    const key = "last:" + target.postId;
    const stored = await session.get(key);
    return stored[key] || null;
  } catch (_) {
    return null;
  }
}

function findJobForTab(tabId, url) {
  const target = Core.parseThreadUrl(url || "");
  for (const job of jobs.values()) {
    if (job.finished) continue;
    if (job.reuseTabId === tabId || job.tabId === tabId) return job;
    if (target && target.postId && job.postId === target.postId) return job;
  }
  return null;
}

// ---------------------------------------------------------------------------------------------
// Ports: popup, bridge, page runner
// ---------------------------------------------------------------------------------------------

function handlePopupPort(port) {
  if (!isExtensionPage(port.sender)) {
    port.disconnect();
    return;
  }
  port.onMessage.addListener(async (msg) => {
    if (!msg || typeof msg !== "object") return;
    try {
      if (msg.type === "watch") {
        const job = findJobForTab(msg.tabId, msg.url);
        if (job) subscribe(job, port);
        port.postMessage({ type: "state", job: job ? snapshot(job) : null, last: job ? null : await lastResultFor(msg.url) });
      } else if (msg.type === "capture") {
        const job = createJob({ requestedUrl: String(msg.url || ""), options: {}, reuseTabId: msg.tabId });
        subscribe(job, port);
        port.postMessage(progressMessage(job));
      } else if (msg.type === "cancel") {
        cancelJob(jobs.get(msg.jobId));
      }
    } catch (err) {
      try {
        port.postMessage({ type: "result", ok: false, error: errorText(err) });
      } catch (_) {
        /* popup closed */
      }
    }
  });
  port.onDisconnect.addListener(() => unsubscribe(port));
}

/** The top frame of a reddit.com tab (where onpage.js runs). */
function isRedditTabPage(sender) {
  if (!sender || !sender.tab || (sender.frameId || 0) !== 0) return false;
  try {
    const url = new URL(sender.url || sender.tab.url || "");
    return url.protocol === "https:" && CAPTURABLE_HOST_RE.test(url.hostname);
  } catch (_) {
    return false;
  }
}

/** The "Digest this thread" button: capture the tab the button is in. */
function handleOnPagePort(port) {
  const sender = port.sender || {};
  if (!isRedditTabPage(sender)) {
    port.disconnect();
    return;
  }
  port.onMessage.addListener(async (msg) => {
    if (!msg || typeof msg !== "object") return;
    try {
      if (msg.type === "digest") {
        const settings = await loadSettings();
        if (!Settings.isConfigured(settings)) throw new UserError(TEXT.notConfigured);
        // The tab's own address, not anything the page says.
        const tab = await chrome.tabs.get(sender.tab.id);
        const job = createJob({ requestedUrl: String(tab.url || ""), options: {}, reuseTabId: tab.id, openerTab: tab });
        job.openWhenDone = true;
        subscribe(job, port);
        port.postMessage(progressMessage(job));
      } else if (msg.type === "cancel") {
        cancelJob(findJobForTab(sender.tab.id, sender.tab.url));
      }
    } catch (err) {
      try {
        port.postMessage({ type: "result", ok: false, error: errorText(err) });
      } catch (_) {
        /* the page went away */
      }
    }
  });
  port.onDisconnect.addListener(() => {
    void chrome.runtime.lastError;
    unsubscribe(port);
  });
}

function handleBridgePort(port) {
  const sender = port.sender || {};
  let handled = false;
  port.onMessage.addListener(async (msg) => {
    if (handled || !msg || typeof msg !== "object" || msg.type !== "capture") return;
    handled = true;
    try {
      const settings = await loadSettings();
      // The bridge checked this too; check again here, where it can't be bypassed.
      if (!isBackendPage(sender, settings)) throw new UserError(TEXT.notMatching);
      if (!Settings.isConfigured(settings)) throw new UserError(TEXT.notConfigured);
      const job = createJob({ requestedUrl: String(msg.url || ""), options: sanitizeRequestOptions(msg.options), openerTab: sender.tab });
      subscribe(job, port);
      port.postMessage(progressMessage(job));
    } catch (err) {
      try {
        port.postMessage({ type: "result", ok: false, error: errorText(err) });
      } catch (_) {
        /* page closed */
      }
    }
  });
  port.onDisconnect.addListener(() => {
    void chrome.runtime.lastError;
    unsubscribe(port); // the capture keeps going; its result is still uploaded to the app
  });
}

chrome.runtime.onConnect.addListener((port) => {
  if (!port.sender || port.sender.id !== chrome.runtime.id) {
    port.disconnect();
    return;
  }
  if (port.name === "popup") handlePopupPort(port);
  else if (port.name === "bridge-capture") handleBridgePort(port);
  else if (port.name === "onpage") handleOnPagePort(port);
  else if (port.name.startsWith(PAGE_PORT_PREFIX)) handlePagePort(port);
  else port.disconnect();
});

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (!message || typeof message !== "object" || !sender || sender.id !== chrome.runtime.id) return false;
  if (message.type === "bridge-ping") {
    loadSettings().then(
      (settings) => sendResponse({ version: VERSION, configured: Settings.isConfigured(settings), backendMatches: isBackendPage(sender, settings) }),
      () => sendResponse(null)
    );
    return true;
  }
  if (message.type === "onpage-config" && isRedditTabPage(sender)) {
    loadSettings().then(
      (settings) => sendResponse({ enabled: settings.onPageButton !== false, configured: Settings.isConfigured(settings) }),
      () => sendResponse(null)
    );
    return true;
  }
  if (message.type === "test-connection" && isExtensionPage(sender)) {
    testConnection().then(sendResponse, (err) => sendResponse({ ok: false, message: errorText(err) }));
    return true;
  }
  return false;
});

// ---------------------------------------------------------------------------------------------
// The bridge on a custom (non-localhost) backend origin
// ---------------------------------------------------------------------------------------------

let bridgeSync = Promise.resolve();

/** Register bridge.js for the configured backend when it isn't covered by the manifest. */
function syncBridgeRegistration() {
  bridgeSync = bridgeSync.then(doSyncBridgeRegistration, doSyncBridgeRegistration);
  return bridgeSync;
}

async function doSyncBridgeRegistration() {
  try {
    const settings = await loadSettings();
    const pattern = Settings.needsOptionalPermission(settings.backendUrl) ? Settings.hostPermissionPattern(settings.backendUrl) : null;
    const allowed = pattern ? await chrome.permissions.contains({ origins: [pattern] }) : false;
    const existing = await chrome.scripting.getRegisteredContentScripts({ ids: [CUSTOM_BRIDGE_ID] });
    const current = existing && existing[0];
    if (!allowed) {
      if (current) await chrome.scripting.unregisterContentScripts({ ids: [CUSTOM_BRIDGE_ID] });
      return;
    }
    if (current && current.matches && current.matches.length === 1 && current.matches[0] === pattern) return;
    if (current) await chrome.scripting.unregisterContentScripts({ ids: [CUSTOM_BRIDGE_ID] });
    await chrome.scripting.registerContentScripts([
      { id: CUSTOM_BRIDGE_ID, matches: [pattern], js: ["bridge.js"], runAt: "document_start", allFrames: false, persistAcrossSessions: true },
    ]);
    await injectBridgeIntoOpenTabs(settings.backendUrl);
  } catch (err) {
    console.warn("Forum Listener: couldn't update the bridge content script", err);
  }
}

/** Already-open app tabs don't get content scripts until reloaded; give them the bridge now. */
async function injectBridgeIntoOpenTabs(backendUrl) {
  const origin = Settings.originOf(backendUrl);
  const pattern = Settings.hostPermissionPattern(backendUrl);
  if (!origin || !pattern) return;
  let tabs = [];
  try {
    tabs = await chrome.tabs.query({ url: pattern });
  } catch (_) {
    return;
  }
  for (const tab of tabs) {
    if (Settings.originOf(tab.url || "") !== origin) continue;
    quiet(chrome.scripting.executeScript({ target: { tabId: tab.id }, files: ["bridge.js"] }));
  }
}

chrome.runtime.onInstalled.addListener(() => {
  syncBridgeRegistration()
    .then(loadSettings)
    .then((settings) => injectBridgeIntoOpenTabs(settings.backendUrl))
    .catch(() => {});
});
chrome.runtime.onStartup.addListener(() => syncBridgeRegistration());
chrome.permissions.onAdded.addListener(() => syncBridgeRegistration());
chrome.permissions.onRemoved.addListener(() => syncBridgeRegistration());
chrome.storage.onChanged.addListener((changes, area) => {
  if (area !== "local" || !changes[Settings.STORAGE_KEY]) return;
  const before = (changes[Settings.STORAGE_KEY].oldValue || {}).backendUrl;
  const after = (changes[Settings.STORAGE_KEY].newValue || {}).backendUrl;
  if (before === after) return;
  syncBridgeRegistration()
    .then(() => (after ? injectBridgeIntoOpenTabs(after) : null))
    .catch(() => {});
});
