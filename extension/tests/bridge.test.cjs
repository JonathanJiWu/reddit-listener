"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const Bridge = require("../bridge.js");

const ORIGIN = "http://localhost:8000";

function fakeWindow(origin) {
  const posted = [];
  const listeners = new Set();
  const win = {
    location: { origin: origin || ORIGIN, href: (origin || ORIGIN) + "/" },
    postMessage(data, targetOrigin) {
      posted.push({ data, targetOrigin });
    },
    addEventListener(type, fn) {
      if (type === "message") listeners.add(fn);
    },
    removeEventListener(type, fn) {
      if (type === "message") listeners.delete(fn);
    },
  };
  return { win, posted, listeners };
}

function fakePort(name) {
  const onMessage = [];
  const onDisconnect = [];
  const port = {
    name,
    sent: [],
    disconnected: false,
    onMessage: { addListener: (fn) => onMessage.push(fn) },
    onDisconnect: { addListener: (fn) => onDisconnect.push(fn) },
    postMessage(message) {
      port.sent.push(message);
    },
    disconnect() {
      port.disconnected = true;
    },
    emit(message) {
      for (const fn of onMessage) fn(message);
    },
    drop() {
      for (const fn of onDisconnect) fn();
    },
  };
  return port;
}

/** status: the background's answer to "bridge-ping", or an Error for runtime.lastError. */
function fakeRuntime(status) {
  const runtime = {
    id: "extension-id",
    lastError: undefined,
    pings: 0,
    ports: [],
    sendMessage(message, callback) {
      assert.deepEqual(message, { type: "bridge-ping" });
      runtime.pings += 1;
      setImmediate(() => {
        if (status instanceof Error) {
          runtime.lastError = status;
          callback(undefined);
          runtime.lastError = undefined;
        } else {
          callback(status);
        }
      });
    },
    connect({ name }) {
      const port = fakePort(name);
      runtime.ports.push(port);
      return port;
    },
  };
  return runtime;
}

const READY = { version: "0.1.0", configured: true, backendMatches: true };

function setup(status, origin) {
  const w = fakeWindow(origin);
  const runtime = fakeRuntime(status === undefined ? READY : status);
  const bridge = Bridge.createBridge({ win: w.win, runtime });
  const send = (data, overrides) => bridge.onMessage(Object.assign({ source: w.win, origin: w.win.location.origin, data }, overrides));
  return { w, runtime, bridge, send, replies: () => w.posted.map((p) => p.data) };
}

const tick = () => new Promise((resolve) => setImmediate(resolve));

function app(data) {
  return Object.assign({ source: "reddit-listener-app" }, data);
}

test("readAppMessage: only this window, this origin and the app's source tag", () => {
  const { win } = fakeWindow();
  const ok = (data, extra) => Bridge.readAppMessage(Object.assign({ source: win, origin: ORIGIN, data }, extra), win);

  assert.deepEqual(ok(app({ type: "ping", requestId: "r1" })), { type: "ping", requestId: "r1" });
  assert.deepEqual(ok(app({ type: "ping", requestId: 7 })), { type: "ping", requestId: 7 });

  assert.equal(ok(app({ type: "ping", requestId: "r1" }), { source: {} }), null, "another window (e.g. an iframe)");
  assert.equal(ok(app({ type: "ping", requestId: "r1" }), { source: null }), null);
  assert.equal(ok(app({ type: "ping", requestId: "r1" }), { origin: "http://localhost:3000" }), null, "another origin");
  assert.equal(ok(app({ type: "ping", requestId: "r1" }), { origin: "null" }), null);
  assert.equal(ok({ type: "ping", requestId: "r1" }), null, "no source tag");
  assert.equal(ok({ source: "reddit-listener-extension", type: "pong", requestId: "r1" }), null, "the bridge's own replies");
  assert.equal(ok(app({ type: "ping" })), null, "no requestId");
  assert.equal(ok(app({ type: "ping", requestId: "" })), null);
  assert.equal(ok(app({ type: "ping", requestId: { id: 1 } })), null);
  assert.equal(ok(app({ type: "explode", requestId: "r1" })), null, "unknown type");
  assert.equal(ok("a string"), null);
  assert.equal(ok(null), null);
  assert.equal(Bridge.readAppMessage(null, win), null);
});

test("readAppMessage: capture requests are validated", () => {
  const { win } = fakeWindow();
  const read = (data) => Bridge.readAppMessage({ source: win, origin: ORIGIN, data: app(Object.assign({ type: "capture", requestId: "c1" }, data)) }, win);
  const url = "https://www.reddit.com/r/sub/comments/abc123/slug/";

  assert.deepEqual(read({ url: "  " + url + " ", options: { maxComments: 2000, mode: "full" } }), {
    type: "capture",
    requestId: "c1",
    url,
    options: { maxComments: 2000, mode: "full" },
  });
  assert.deepEqual(read({ url }).options, {});
  assert.deepEqual(read({ url, options: { maxComments: null, mode: "visible", sort: "top", extra: 1 } }).options, { maxComments: null, mode: "visible", sort: "top" });
  assert.deepEqual(read({ url, options: { maxComments: "unlimited" } }).options, { maxComments: null });

  assert.equal(read({}).error, Bridge.MESSAGES.noUrl);
  assert.equal(read({ url: "" }).error, Bridge.MESSAGES.noUrl);
  assert.equal(read({ url: 42 }).error, Bridge.MESSAGES.noUrl);
  assert.equal(read({ url: "https://x/" + "a".repeat(5000) }).error, Bridge.MESSAGES.noUrl);
  assert.equal(read({ url, options: "fast" }).error, Bridge.MESSAGES.badOptions);
  assert.equal(read({ url, options: [1] }).error, Bridge.MESSAGES.badOptions);
  assert.equal(read({ url, options: { maxComments: 0 } }).error, Bridge.MESSAGES.badMaxComments);
  assert.equal(read({ url, options: { maxComments: 12.5 } }).error, Bridge.MESSAGES.badMaxComments);
  assert.equal(read({ url, options: { maxComments: "2000" } }).error, Bridge.MESSAGES.badMaxComments);
  assert.equal(read({ url, options: { mode: "turbo" } }).error, Bridge.MESSAGES.badMode);
});

test("ping gets a pong with version, configured and backendMatches, posted to this origin only", async () => {
  const s = setup({ version: "0.1.0", configured: false, backendMatches: true });
  s.send(app({ type: "ping", requestId: "p1" }));
  await tick();
  assert.equal(s.w.posted.length, 1);
  assert.equal(s.w.posted[0].targetOrigin, ORIGIN);
  assert.deepEqual(s.w.posted[0].data, {
    source: "reddit-listener-extension",
    type: "pong",
    requestId: "p1",
    version: "0.1.0",
    configured: false,
    backendMatches: true,
  });
});

test("ping stays unanswered when the background can't be reached", async () => {
  const s = setup(new Error("Could not establish connection. Receiving end does not exist."));
  s.send(app({ type: "ping", requestId: "p1" }));
  await tick();
  assert.deepEqual(s.w.posted, []);
});

test("messages that fail validation are ignored without asking the background", async () => {
  const s = setup();
  s.send(app({ type: "ping", requestId: "p1" }), { origin: "http://evil.example" });
  s.send(app({ type: "capture", requestId: "c1", url: "https://www.reddit.com/comments/abc123" }), { source: {} });
  s.send({ type: "ping", requestId: "p2" });
  await tick();
  assert.equal(s.runtime.pings, 0);
  assert.deepEqual(s.w.posted, []);
});

test("capture is refused unless this page is the configured backend", async () => {
  const s = setup({ version: "0.1.0", configured: true, backendMatches: false });
  s.send(app({ type: "capture", requestId: "c1", url: "https://www.reddit.com/comments/abc123" }));
  await tick();
  assert.equal(s.runtime.ports.length, 0, "nothing forwarded");
  assert.deepEqual(s.replies(), [
    { source: "reddit-listener-extension", type: "capture-result", requestId: "c1", ok: false, error: Bridge.MESSAGES.notMatching(ORIGIN) },
  ]);
  assert.match(s.replies()[0].error, /http:\/\/localhost:8000/);
});

test("capture is refused while the extension has no device token", async () => {
  const s = setup({ version: "0.1.0", configured: false, backendMatches: true });
  s.send(app({ type: "capture", requestId: "c1", url: "https://www.reddit.com/comments/abc123" }));
  await tick();
  assert.equal(s.runtime.ports.length, 0);
  assert.equal(s.replies()[0].ok, false);
  assert.equal(s.replies()[0].error, Bridge.MESSAGES.notConfigured);
});

test("a malformed capture request is answered with an error and never forwarded", async () => {
  const s = setup();
  s.send(app({ type: "capture", requestId: "c1", url: "https://www.reddit.com/comments/abc123", options: { mode: "turbo" } }));
  await tick();
  assert.equal(s.runtime.pings, 0);
  assert.equal(s.runtime.ports.length, 0);
  assert.deepEqual(s.replies(), [{ source: "reddit-listener-extension", type: "capture-result", requestId: "c1", ok: false, error: Bridge.MESSAGES.badMode }]);
});

test("capture is forwarded to the background; progress and the result are relayed with the requestId", async () => {
  const s = setup();
  const url = "https://www.reddit.com/r/sub/s/AbC123";
  s.send(app({ type: "capture", requestId: "c1", url, options: { maxComments: 500, mode: "full" } }));
  await tick();
  assert.equal(s.runtime.ports.length, 1);
  const port = s.runtime.ports[0];
  assert.equal(port.name, "bridge-capture");
  assert.deepEqual(port.sent, [{ type: "capture", url, options: { maxComments: 500, mode: "full" } }]);

  port.emit({ type: "progress", jobId: "j1", phase: "expanding", comments: 120, requests: 3, message: "Loaded 120 comments…" });
  port.emit({ type: "progress", phase: "warp", comments: NaN, requests: "3", message: 5 });
  port.emit({ type: "result", ok: true, snapshotId: "snap_1", preflightUrl: "http://localhost:8000/snapshots/snap_1/preflight" });
  port.emit({ type: "progress", phase: "uploading", comments: 1, requests: 1, message: "late" }); // after the result: dropped

  assert.deepEqual(s.replies(), [
    { source: "reddit-listener-extension", type: "capture-progress", requestId: "c1", phase: "expanding", comments: 120, requests: 3, message: "Loaded 120 comments…" },
    { source: "reddit-listener-extension", type: "capture-progress", requestId: "c1", phase: "opening", comments: 0, requests: 0, message: "" },
    {
      source: "reddit-listener-extension",
      type: "capture-result",
      requestId: "c1",
      ok: true,
      snapshotId: "snap_1",
      preflightUrl: "http://localhost:8000/snapshots/snap_1/preflight",
    },
  ]);
  assert.ok(s.w.posted.every((p) => p.targetOrigin === ORIGIN));
  assert.equal(port.disconnected, true, "the bridge hangs up after the result");
});

test("a failed capture is relayed as ok: false with the background's message", async () => {
  const s = setup();
  s.send(app({ type: "capture", requestId: "c1", url: "https://www.reddit.com/comments/abc123" }));
  await tick();
  s.runtime.ports[0].emit({ type: "result", ok: false, error: "Reddit refused the request — are you logged in?" });
  assert.deepEqual(s.replies(), [
    { source: "reddit-listener-extension", type: "capture-result", requestId: "c1", ok: false, error: "Reddit refused the request — are you logged in?" },
  ]);
});

test("a failure's code is relayed, so the app can offer a visible-mode capture after a refusal", async () => {
  const s = setup();
  s.send(app({ type: "capture", requestId: "c1", url: "https://www.reddit.com/comments/abc123" }));
  await tick();
  s.runtime.ports[0].emit({ type: "result", ok: false, error: "Reddit refused the request — are you logged in?", code: "refused" });
  assert.deepEqual(s.replies(), [
    { source: "reddit-listener-extension", type: "capture-result", requestId: "c1", ok: false, error: "Reddit refused the request — are you logged in?", code: "refused" },
  ]);
});

test("if the extension goes away mid-capture the page gets an error instead of waiting forever", async () => {
  const s = setup();
  s.send(app({ type: "capture", requestId: "c1", url: "https://www.reddit.com/comments/abc123" }));
  await tick();
  s.runtime.ports[0].drop();
  assert.deepEqual(s.replies(), [{ source: "reddit-listener-extension", type: "capture-result", requestId: "c1", ok: false, error: Bridge.MESSAGES.stopped }]);
});

test("capture when the background can't be reached reports that the extension isn't responding", async () => {
  const s = setup(new Error("Extension context invalidated."));
  s.send(app({ type: "capture", requestId: "c1", url: "https://www.reddit.com/comments/abc123" }));
  await tick();
  assert.deepEqual(s.replies(), [{ source: "reddit-listener-extension", type: "capture-result", requestId: "c1", ok: false, error: Bridge.MESSAGES.unavailable }]);
});

test("the same requestId twice while it is running starts one capture", async () => {
  const s = setup();
  const msg = app({ type: "capture", requestId: "c1", url: "https://www.reddit.com/comments/abc123" });
  s.send(msg);
  s.send(msg);
  await tick();
  assert.equal(s.runtime.ports.length, 1);
  s.runtime.ports[0].emit({ type: "result", ok: true, snapshotId: "s", preflightUrl: "http://localhost:8000/p" });
  s.send(msg); // finished: the id may be used again
  await tick();
  assert.equal(s.runtime.ports.length, 2);
});

test("a bridge left behind by an extension reload unhooks itself and stays silent", async () => {
  const s = setup();
  s.w.win.addEventListener("message", s.bridge.onMessage);
  assert.equal(s.w.listeners.size, 1);
  delete s.runtime.id; // what Chrome does to an orphaned content script
  s.send(app({ type: "capture", requestId: "c1", url: "https://www.reddit.com/comments/abc123" }));
  await tick();
  assert.deepEqual(s.w.posted, []);
  assert.equal(s.runtime.pings, 0);
  assert.equal(s.w.listeners.size, 0);
});

test("install() hooks one bridge per page, and replaces one from a reloaded extension", () => {
  const { win, listeners } = fakeWindow();
  const saved = globalThis.chrome;
  try {
    globalThis.chrome = { runtime: fakeRuntime(READY) };
    const first = Bridge.install(win);
    assert.ok(first);
    assert.equal(Bridge.install(win), first, "a second injection reuses the live bridge");
    assert.equal(listeners.size, 1);

    delete globalThis.chrome.runtime.id; // the old copy is orphaned...
    globalThis.chrome = { runtime: fakeRuntime(READY) }; // ...and the reloaded extension injects again
    const second = Bridge.install(win);
    assert.notEqual(second, first);
    assert.equal(listeners.size, 1);
    assert.ok(listeners.has(second.onMessage));

    globalThis.chrome = undefined;
    assert.equal(Bridge.install(fakeWindow().win), null, "no extension runtime: nothing to do");
  } finally {
    if (saved === undefined) delete globalThis.chrome;
    else globalThis.chrome = saved;
  }
});
