/*
 * Reddit Listener capture extension: settings and Listener-app address helpers.
 *
 * Shared by background.js (importScripts), popup.js (<script>) and the Node tests (require).
 * Loaded as a classic script it defines `RedditListenerSettings`; under CommonJS it exports it.
 */
(function (root, factory) {
  "use strict";
  const api = factory();
  if (typeof module === "object" && module && module.exports) module.exports = api;
  else root.RedditListenerSettings = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  const STORAGE_KEY = "settings";
  const DEFAULT_BACKEND_URL = "http://localhost:8000";
  const DEFAULT_MAX_COMMENTS = 2000;
  const MAX_COMMENT_CHOICES = [500, 2000, 5000, null]; // null = unlimited
  const DEFAULT_DELAY_MS = 1000;
  const MIN_DELAY_MS = 500;
  const MAX_DELAY_MS = 60000;
  const MODES = ["full", "visible"];
  const SORTS = ["confidence", "top", "new", "old", "controversial", "qa"];

  const DEFAULTS = Object.freeze({
    backendUrl: DEFAULT_BACKEND_URL,
    deviceToken: "",
    maxComments: DEFAULT_MAX_COMMENTS,
    mode: "full",
    delayMs: DEFAULT_DELAY_MS,
    onPageButton: true,
  });

  /**
   * Validate and normalize the Listener app address the user typed.
   * Returns { ok: true, url, origin } (url = origin + optional path, no trailing slash)
   * or { ok: false, error }.
   */
  function parseBackendUrl(input) {
    let text = String(input === undefined || input === null ? "" : input).trim();
    if (!text) return { ok: false, error: "Enter the Listener app's address, for example http://localhost:8000." };
    if (!/^[a-z][a-z0-9+.-]*:\/\//i.test(text)) text = "http://" + text; // "localhost:8000"
    let url;
    try {
      url = new URL(text);
    } catch (_) {
      return { ok: false, error: "That doesn't look like a web address." };
    }
    if (url.protocol !== "http:" && url.protocol !== "https:") {
      return { ok: false, error: "Use an http:// or https:// address." };
    }
    if (url.username || url.password) {
      return { ok: false, error: "Leave the user name and password out of the address." };
    }
    const path = url.pathname.replace(/\/+$/, "");
    return { ok: true, url: url.origin + path, origin: url.origin };
  }

  function originOf(value) {
    if (typeof value !== "string" || !value) return null;
    try {
      const url = new URL(value);
      return url.protocol === "http:" || url.protocol === "https:" ? url.origin : null;
    } catch (_) {
      return null;
    }
  }

  /** True when a page origin is exactly the configured backend's origin (scheme, host and port). */
  function backendMatches(pageOrigin, backendUrl) {
    const page = originOf(pageOrigin);
    const backend = originOf(backendUrl);
    return Boolean(page && backend && page === backend);
  }

  /** http://localhost[:port] and http://127.0.0.1[:port] are covered by the manifest itself. */
  function isBuiltInOrigin(origin) {
    return typeof origin === "string" && /^http:\/\/(?:localhost|127\.0\.0\.1)(?::\d+)?$/.test(origin);
  }

  /**
   * The host permission to request for a custom backend. Match patterns carry no port:
   * Chrome then matches every port, and Firefox doesn't support ports in patterns at all.
   */
  function hostPermissionPattern(backendUrl) {
    const origin = originOf(backendUrl);
    if (!origin) return null;
    const url = new URL(origin);
    return url.protocol + "//" + url.hostname + "/*";
  }

  function needsOptionalPermission(backendUrl) {
    const origin = originOf(backendUrl);
    return Boolean(origin) && !isBuiltInOrigin(origin);
  }

  /** 500 | 2000 | 5000 | null (unlimited) | any positive integer; anything else -> fallback. */
  function normalizeMaxComments(value, fallback) {
    const otherwise = fallback === undefined ? DEFAULT_MAX_COMMENTS : fallback;
    if (value === null || value === Infinity || value === "unlimited") return null;
    if (value === undefined || value === "") return otherwise;
    const n = Number(value);
    return Number.isFinite(n) && n >= 1 ? Math.floor(n) : otherwise;
  }

  function normalizeDelay(value) {
    if (value === undefined || value === null || value === "") return DEFAULT_DELAY_MS;
    const n = Number(value);
    if (!Number.isFinite(n)) return DEFAULT_DELAY_MS;
    return Math.min(MAX_DELAY_MS, Math.max(MIN_DELAY_MS, Math.round(n)));
  }

  function normalizeSort(value) {
    if (value === "best") return "confidence";
    return SORTS.includes(value) ? value : "confidence";
  }

  /** Stored settings with defaults filled in and limits enforced. */
  function normalizeSettings(raw) {
    const s = raw && typeof raw === "object" ? raw : {};
    const backend = parseBackendUrl(s.backendUrl === undefined ? DEFAULT_BACKEND_URL : s.backendUrl);
    return {
      backendUrl: backend.ok ? backend.url : DEFAULT_BACKEND_URL,
      deviceToken: typeof s.deviceToken === "string" ? s.deviceToken.trim() : "",
      maxComments: normalizeMaxComments(s.maxComments, DEFAULT_MAX_COMMENTS),
      mode: MODES.includes(s.mode) ? s.mode : "full",
      delayMs: normalizeDelay(s.delayMs),
      onPageButton: s.onPageButton !== false,
    };
  }

  function isConfigured(settings) {
    return Boolean(settings && settings.deviceToken && originOf(settings.backendUrl));
  }

  /**
   * Options for one capture: the request (from the app or popup) may choose maxComments, mode
   * and sort; the request delay always comes from the user's settings.
   */
  function captureOptions(settings, requested) {
    const s = normalizeSettings(settings);
    const r = requested && typeof requested === "object" ? requested : {};
    return {
      maxComments: Object.prototype.hasOwnProperty.call(r, "maxComments") ? normalizeMaxComments(r.maxComments, s.maxComments) : s.maxComments,
      mode: MODES.includes(r.mode) ? r.mode : s.mode,
      delayMs: s.delayMs,
      sort: normalizeSort(r.sort),
    };
  }

  function maxCommentsLabel(value) {
    return value === null ? "unlimited" : Number(value).toLocaleString("en-US");
  }

  return {
    STORAGE_KEY,
    DEFAULTS,
    DEFAULT_BACKEND_URL,
    DEFAULT_MAX_COMMENTS,
    MAX_COMMENT_CHOICES,
    DEFAULT_DELAY_MS,
    MIN_DELAY_MS,
    MAX_DELAY_MS,
    MODES,
    parseBackendUrl,
    originOf,
    backendMatches,
    isBuiltInOrigin,
    hostPermissionPattern,
    needsOptionalPermission,
    normalizeMaxComments,
    normalizeDelay,
    normalizeSort,
    normalizeSettings,
    isConfigured,
    captureOptions,
    maxCommentsLabel,
  };
});
