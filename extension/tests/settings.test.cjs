"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const Settings = require("../lib/settings.js");

test("parseBackendUrl normalizes the Listener app address", () => {
  assert.deepEqual(Settings.parseBackendUrl("http://localhost:8000"), { ok: true, url: "http://localhost:8000", origin: "http://localhost:8000" });
  assert.deepEqual(Settings.parseBackendUrl("  http://localhost:8000/  "), { ok: true, url: "http://localhost:8000", origin: "http://localhost:8000" });
  assert.deepEqual(Settings.parseBackendUrl("localhost:8000"), { ok: true, url: "http://localhost:8000", origin: "http://localhost:8000" });
  assert.deepEqual(Settings.parseBackendUrl("127.0.0.1:9000"), { ok: true, url: "http://127.0.0.1:9000", origin: "http://127.0.0.1:9000" });
  assert.deepEqual(Settings.parseBackendUrl("https://listener.example.com/app/"), {
    ok: true,
    url: "https://listener.example.com/app",
    origin: "https://listener.example.com",
  });
  for (const bad of ["", "   ", null, undefined, "ftp://localhost:8000", "http://user:secret@localhost:8000", "http://exa mple.com"]) {
    const parsed = Settings.parseBackendUrl(bad);
    assert.equal(parsed.ok, false, String(bad));
    assert.equal(typeof parsed.error, "string");
  }
});

test("backendMatches compares the exact origin: scheme, host and port", () => {
  const backend = "http://localhost:8000";
  assert.equal(Settings.backendMatches("http://localhost:8000", backend), true);
  assert.equal(Settings.backendMatches("http://localhost:8000", "http://localhost:8000/app"), true);
  assert.equal(Settings.backendMatches("http://localhost:8001", backend), false);
  assert.equal(Settings.backendMatches("http://127.0.0.1:8000", backend), false); // same machine, different origin
  assert.equal(Settings.backendMatches("https://localhost:8000", backend), false);
  assert.equal(Settings.backendMatches("http://localhost", backend), false);
  assert.equal(Settings.backendMatches("http://localhost", "http://localhost:80"), true); // default port
  assert.equal(Settings.backendMatches("null", backend), false);
  assert.equal(Settings.backendMatches(null, backend), false);
  assert.equal(Settings.backendMatches("http://localhost:8000", ""), false);
});

test("built-in origins, optional permissions and the permission pattern", () => {
  assert.equal(Settings.isBuiltInOrigin("http://localhost:8000"), true);
  assert.equal(Settings.isBuiltInOrigin("http://localhost"), true);
  assert.equal(Settings.isBuiltInOrigin("http://127.0.0.1:5173"), true);
  assert.equal(Settings.isBuiltInOrigin("https://localhost:8000"), false);
  assert.equal(Settings.isBuiltInOrigin("http://localhost.evil.example"), false);

  assert.equal(Settings.needsOptionalPermission("http://localhost:8000"), false);
  assert.equal(Settings.needsOptionalPermission("http://127.0.0.1:8000"), false);
  assert.equal(Settings.needsOptionalPermission("https://localhost:8000"), true);
  assert.equal(Settings.needsOptionalPermission("http://192.168.1.20:8000"), true);
  assert.equal(Settings.needsOptionalPermission("not a url"), false);

  // No port in the pattern: Chrome then matches every port; Firefox doesn't allow ports at all.
  assert.equal(Settings.hostPermissionPattern("https://listener.example.com:8443/app"), "https://listener.example.com/*");
  assert.equal(Settings.hostPermissionPattern("http://192.168.1.20:8000"), "http://192.168.1.20/*");
  assert.equal(Settings.hostPermissionPattern("nope"), null);
});

test("normalizeSettings fills defaults and enforces limits", () => {
  assert.deepEqual(Settings.normalizeSettings(undefined), {
    backendUrl: "http://localhost:8000",
    deviceToken: "",
    maxComments: 2000,
    mode: "full",
    delayMs: 1000,
    onPageButton: true,
  });
  assert.deepEqual(
    Settings.normalizeSettings({ backendUrl: "localhost:9000/", deviceToken: "  tok  ", maxComments: null, mode: "visible", delayMs: 100 }),
    { backendUrl: "http://localhost:9000", deviceToken: "tok", maxComments: null, mode: "visible", delayMs: 500, onPageButton: true }
  );
  assert.deepEqual(
    Settings.normalizeSettings({ backendUrl: "ftp://x", deviceToken: 42, maxComments: "lots", mode: "turbo", delayMs: 10 ** 9 }),
    { backendUrl: "http://localhost:8000", deviceToken: "", maxComments: 2000, mode: "full", delayMs: 60000, onPageButton: true }
  );
  assert.equal(Settings.normalizeSettings({ maxComments: "5000" }).maxComments, 5000);
  assert.equal(Settings.normalizeSettings({ maxComments: "unlimited" }).maxComments, null);
  assert.equal(Settings.normalizeSettings({ delayMs: "1500" }).delayMs, 1500);
  assert.equal(Settings.normalizeSettings({ onPageButton: false }).onPageButton, false);
  assert.equal(Settings.normalizeSettings({ onPageButton: "no" }).onPageButton, true);
});

test("isConfigured needs a device token and a valid address", () => {
  assert.equal(Settings.isConfigured(Settings.normalizeSettings({})), false);
  assert.equal(Settings.isConfigured(Settings.normalizeSettings({ deviceToken: "abc" })), true);
  assert.equal(Settings.isConfigured({ backendUrl: "nope", deviceToken: "abc" }), false);
  assert.equal(Settings.isConfigured(null), false);
});

test("captureOptions: the request may choose maxComments, mode and sort; the delay always comes from settings", () => {
  const settings = { backendUrl: "http://localhost:8000", deviceToken: "t", maxComments: 500, mode: "full", delayMs: 2000 };
  assert.deepEqual(Settings.captureOptions(settings, undefined), { maxComments: 500, mode: "full", delayMs: 2000, sort: "confidence" });
  assert.deepEqual(Settings.captureOptions(settings, { maxComments: 5000, mode: "visible", sort: "top", delayMs: 1 }), {
    maxComments: 5000,
    mode: "visible",
    delayMs: 2000,
    sort: "top",
  });
  assert.equal(Settings.captureOptions(settings, { maxComments: null }).maxComments, null);
  assert.equal(Settings.captureOptions(settings, { maxComments: "bogus" }).maxComments, 500);
  assert.equal(Settings.captureOptions(settings, { mode: "bogus" }).mode, "full");
  assert.equal(Settings.captureOptions(settings, { sort: "best" }).sort, "confidence");
  assert.equal(Settings.captureOptions(settings, { sort: "random" }).sort, "confidence");
});

test("small helpers", () => {
  assert.equal(Settings.originOf("http://localhost:8000/settings?x=1"), "http://localhost:8000");
  assert.equal(Settings.originOf("chrome-extension://abcdef/popup.html"), null);
  assert.equal(Settings.originOf(""), null);
  assert.equal(Settings.maxCommentsLabel(null), "unlimited");
  assert.equal(Settings.maxCommentsLabel(2000), "2,000");
  assert.deepEqual(Settings.MAX_COMMENT_CHOICES, [500, 2000, 5000, null]);
  assert.equal(Settings.normalizeDelay(undefined), 1000);
  assert.equal(Settings.normalizeDelay(499), 500);
  assert.equal(Settings.normalizeDelay(1234.4), 1234);
  assert.equal(Settings.normalizeDelay("abc"), 1000);
  assert.equal(Settings.normalizeMaxComments(0), 2000);
  assert.equal(Settings.normalizeMaxComments(-5, 500), 500);
  assert.equal(Settings.normalizeMaxComments(1234.9), 1234);
  assert.equal(Settings.normalizeMaxComments(Infinity), null);
});
