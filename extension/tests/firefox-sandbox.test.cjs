"use strict";
/*
 * The content scripts as Firefox runs them.
 *
 * In Chrome a content script's global object is the window. In Firefox it is a sandbox whose
 * prototype is the window: `window.foo` and plain `foo` still reach the page's window, but
 * `globalThis` is the sandbox, so `globalThis !== window`. Here each script runs in a `vm`
 * context built the same way, and must still work.
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const Core = require("../lib/capture-core.js");

const ROOT = path.join(__dirname, "..");
const ORIGIN = "http://localhost:8000";
const THREAD = "https://www.reddit.com/r/explainlikeimfive/comments/abc123/eli5_why_is_the_sky_blue/";

const tick = () => new Promise((resolve) => setImmediate(resolve));
// Objects made inside the vm context have that context's Object.prototype, which strict
// deepEqual counts as a difference; compare their JSON instead.
const plain = (value) => JSON.parse(JSON.stringify(value));

function fakeWindow(href) {
  const listeners = {};
  const posted = [];
  const win = {
    location: { href, origin: new URL(href).origin },
    document: {},
    postMessage(data, targetOrigin) {
      posted.push({ data, targetOrigin });
    },
    addEventListener(type, fn) {
      (listeners[type] = listeners[type] || []).push(fn);
    },
    removeEventListener(type, fn) {
      listeners[type] = (listeners[type] || []).filter((f) => f !== fn);
    },
    setTimeout: (fn, ms) => setTimeout(fn, ms),
    setInterval: () => 0,
  };
  win.window = win;
  win.top = win;
  return { win, listeners, posted };
}

/** Run `file` the way Firefox does: in a sandbox whose prototype is `win`, with `extras` on it. */
function runInFirefoxSandbox(file, win, extras) {
  const sandbox = Object.assign(Object.create(win), extras);
  const context = vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(path.join(ROOT, file), "utf8"), context, { filename: file });
  return { sandbox, context, globalThis: vm.runInContext("globalThis", context) };
}

test("the test sandbox behaves like Firefox's: window is reachable but isn't globalThis", () => {
  const { win } = fakeWindow(ORIGIN + "/capture");
  const { context } = runInFirefoxSandbox("lib/settings.js", win, {});
  assert.equal(vm.runInContext("window", context), win);
  assert.equal(vm.runInContext("location.href", context), ORIGIN + "/capture");
  assert.equal(vm.runInContext("globalThis === window", context), false);
});

test("bridge.js in a Firefox sandbox listens on the page's window and answers its ping", async () => {
  const { win, listeners, posted } = fakeWindow(ORIGIN + "/capture");
  const runtime = {
    id: "extension-id",
    lastError: undefined,
    sendMessage(message, callback) {
      assert.deepEqual(plain(message), { type: "bridge-ping" });
      setImmediate(() => callback({ version: "0.3.0", configured: true, backendMatches: true }));
    },
    connect() {
      throw new Error("not used");
    },
  };
  runInFirefoxSandbox("bridge.js", win, { chrome: { runtime } });

  assert.ok(Object.prototype.hasOwnProperty.call(win, "__redditListenerBridge"), "installed on the window");
  assert.equal((listeners.message || []).length, 1);

  // The page posts from its window; the event's source is that window, not the sandbox.
  const data = { source: "reddit-listener-app", type: "ping", requestId: "r1" };
  listeners.message[0]({ source: win, origin: ORIGIN, data });
  await tick();
  await tick();

  assert.equal(posted.length, 1, "the ping was answered");
  assert.deepEqual(plain(posted[0]), {
    data: { source: "reddit-listener-extension", type: "pong", requestId: "r1", version: "0.3.0", configured: true, backendMatches: true },
    targetOrigin: ORIGIN,
  });
});

function onpageRuntime() {
  const runtime = {
    id: "extension-id",
    lastError: undefined,
    asked: [],
    sendMessage(message, callback) {
      runtime.asked.push(message);
      callback({ enabled: false }); // keep the test to the install checks, without a DOM
    },
    connect() {
      throw new Error("not used");
    },
  };
  return runtime;
}

test("onpage.js in a Firefox sandbox treats the top window as the top frame", () => {
  const { win } = fakeWindow(THREAD);
  const runtime = onpageRuntime();
  const { sandbox } = runInFirefoxSandbox("onpage.js", win, { chrome: { runtime }, RedditListenerCapture: Core });

  assert.deepEqual(plain(runtime.asked), [{ type: "onpage-config" }], "it got past the top-frame check");
  assert.equal(sandbox.RedditListenerOnPage, true);
});

test("onpage.js in a Firefox sandbox stays out of frames", () => {
  const { win } = fakeWindow(THREAD);
  win.top = fakeWindow("https://www.reddit.com/").win;
  const runtime = onpageRuntime();
  runInFirefoxSandbox("onpage.js", win, { chrome: { runtime }, RedditListenerCapture: Core });

  assert.deepEqual(runtime.asked, []);
});

test("onpage install() with Chrome's globals: the window is the global", () => {
  const OnPage = require("../onpage.js");
  const top = fakeWindow(THREAD).win;
  top.chrome = { runtime: onpageRuntime() };
  top.RedditListenerCapture = Core;
  OnPage.install(top);
  assert.deepEqual(top.chrome.runtime.asked, [{ type: "onpage-config" }]);
  assert.equal(top.RedditListenerOnPage, true);
  OnPage.install(top);
  assert.equal(top.chrome.runtime.asked.length, 1, "a second run does nothing");

  const framed = fakeWindow(THREAD).win;
  framed.top = top;
  framed.chrome = { runtime: onpageRuntime() };
  framed.RedditListenerCapture = Core;
  OnPage.install(framed);
  assert.deepEqual(framed.chrome.runtime.asked, [], "not in a frame");
});
