"use strict";
/*
 * The Android in-app browser's capture runner (android/app/src/main/assets/capture/android-runner.js)
 * driving the shared capture core against the extension's fake Reddit.
 *
 *   node --test android/app/src/test/js/android-runner.test.cjs
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");

const ROOT = path.join(__dirname, "..", "..", "..", "..", "..");
const Core = require(path.join(ROOT, "extension", "lib", "capture-core.js"));
const F = require(path.join(ROOT, "extension", "tests", "helpers", "fake-reddit.cjs"));
const Runner = require(path.join(ROOT, "android", "app", "src", "main", "assets", "capture", "android-runner.js"));

/** The app's side of the WebMessageListener: records messages and can answer. */
function fakeBridge({ autoAck = true } = {}) {
  const listeners = new Set();
  const sent = [];
  const bridge = {
    sent,
    postMessage(text) {
      assert.equal(typeof text, "string");
      const msg = JSON.parse(text);
      sent.push(msg);
      if (autoAck && msg.type === "result-chunk") {
        setImmediate(() => bridge.reply({ captureId: msg.captureId, type: "ack", index: msg.index }));
      }
      if (bridge.onPost) bridge.onPost(msg);
    },
    addEventListener(type, fn) {
      if (type === "message") listeners.add(fn);
    },
    removeEventListener(type, fn) {
      if (type === "message") listeners.delete(fn);
    },
    reply(obj) {
      for (const fn of [...listeners]) fn({ data: JSON.stringify(obj) });
    },
    get listeners() {
      return listeners.size;
    },
  };
  return bridge;
}

function envFor(fake, bridge) {
  return {
    Core,
    bridge,
    fetch: fake.fetch,
    now: fake.now,
    setTimeout: (fn) => setImmediate(fn), // no real waiting between requests in tests
    clearTimeout: (t) => clearImmediate(t),
    setInterval: () => 0,
    clearInterval: () => {},
    document: null,
    location: { href: F.THREAD_URL, origin: "https://www.reddit.com" },
  };
}

function threadServer(comments, status) {
  return F.createFakeReddit((url) => {
    if (url.pathname === "/comments/" + F.POST_ID + ".json") {
      return status ? F.respond({ message: "Forbidden" }, { status }) : F.respond(F.thread(comments));
    }
    return undefined;
  });
}

function reassemble(messages) {
  const start = messages.find((m) => m.type === "result-start");
  const chunks = messages.filter((m) => m.type === "result-chunk").sort((a, b) => a.index - b.index);
  assert.ok(start, "no result-start");
  assert.equal(chunks.length, start.chunks);
  const json = chunks.map((c) => c.data).join("");
  assert.equal(json.length, start.length);
  return JSON.parse(json);
}

test("a capture streams progress, then the bundle in acknowledged chunks, labelled as the Android app", async () => {
  // Long comments, so the bundle needs more than one chunk.
  const comments = F.ids("c", 260).map((id, i) => F.comment(id, { score: 300 - i, body: "word ".repeat(600) }));
  const bridge = fakeBridge();
  const runner = Runner.createRunner(envFor(threadServer(comments), bridge));
  await runner.start({ captureId: "cap-1", requestedUrl: F.THREAD_URL, maxComments: 2000, delayMs: 500, version: "1.2.3" });

  const types = bridge.sent.map((m) => m.type);
  assert.ok(types.includes("progress"));
  assert.equal(types.at(-1), "result-end");
  assert.ok(bridge.sent.every((m) => m.captureId === "cap-1"));
  assert.ok(bridge.sent.filter((m) => m.type === "result-chunk").length >= 2);
  for (const m of bridge.sent.filter((x) => x.type === "result-chunk")) assert.ok(m.data.length <= Runner.CHUNK_CHARS);

  const bundle = reassemble(bridge.sent);
  assert.equal(bundle.format, Core.FORMAT);
  assert.equal(bundle.source, "android_app");
  assert.deepEqual(bundle.client, { name: "reddit-listener-android", version: "1.2.3", mode: "full" });
  assert.equal(bundle.requested_url, F.THREAD_URL);
  assert.equal(bridge.listeners, 0, "the runner stops listening when it is done");
  assert.equal(runner.running, false);
});

test("the next chunk waits for the app's ack, and acks for another capture don't count", async () => {
  const comments = F.ids("c", 260).map((id) => F.comment(id, { body: "word ".repeat(600) }));
  const bridge = fakeBridge({ autoAck: false });
  const runner = Runner.createRunner(envFor(threadServer(comments), bridge));
  const done = runner.start({ captureId: "cap-2", requestedUrl: F.THREAD_URL });
  const chunkCount = () => bridge.sent.filter((m) => m.type === "result-chunk").length;

  await new Promise((resolve) => (bridge.onPost = (m) => m.type === "result-chunk" && resolve()));
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(chunkCount(), 1, "only the first chunk is sent before an ack");
  bridge.reply({ captureId: "someone-else", type: "ack", index: 0 });
  bridge.reply({ type: "ack", index: 0 });
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(chunkCount(), 1);

  bridge.onPost = (m) => m.type === "result-chunk" && setImmediate(() => bridge.reply({ captureId: "cap-2", type: "ack", index: m.index }));
  bridge.reply({ captureId: "cap-2", type: "ack", index: 0 });
  await done;
  assert.equal(bridge.sent.at(-1).type, "result-end");
  reassemble(bridge.sent);
});

test("cancel from the app stops the capture with the cancelled code", async () => {
  const comments = [F.comment("c1"), F.comment("c2", { replies: [F.more("t1_c2", ["x1", "x2"], { count: 2 })] })];
  const fake = F.createFakeReddit((url) => {
    if (url.pathname === "/comments/" + F.POST_ID + ".json") return F.respond(F.thread(comments));
    if (url.pathname === "/api/morechildren.json") return F.respond(F.moreChildrenBody([F.comment("x1"), F.comment("x2")]));
    return undefined;
  });
  const bridge = fakeBridge();
  bridge.onPost = (m) => {
    if (m.type === "progress") bridge.reply({ captureId: "cap-3", type: "cancel" });
  };
  const runner = Runner.createRunner(envFor(fake, bridge));
  await runner.start({ captureId: "cap-3", requestedUrl: F.THREAD_URL });
  const last = bridge.sent.at(-1);
  assert.equal(last.type, "error");
  assert.equal(last.code, "cancelled");
  assert.equal(last.error, Core.CANCELLED_MESSAGE);
  assert.equal(bridge.listeners, 0);
});

test("a refusal from Reddit comes back as the capture core's message", async () => {
  const bridge = fakeBridge();
  const runner = Runner.createRunner(envFor(threadServer([], 403), bridge));
  await runner.start({ captureId: "cap-4", requestedUrl: F.THREAD_URL });
  const last = bridge.sent.at(-1);
  assert.equal(last.type, "error");
  assert.equal(last.error, Core.REFUSED_MESSAGE);
});

/** start.js filled in the way CaptureProtocol.startScript does (each text inserted as is). */
function startScript(options) {
  const fs = require("node:fs");
  const assets = path.join(ROOT, "android", "app", "src", "main", "assets", "capture");
  const texts = {
    CORE: fs.readFileSync(path.join(ROOT, "extension", "lib", "capture-core.js"), "utf8"),
    RUNNER: fs.readFileSync(path.join(assets, "android-runner.js"), "utf8"),
    OPTIONS: JSON.stringify(options),
  };
  return fs.readFileSync(path.join(assets, "start.js"), "utf8").replace(/\/\*@(CORE|RUNNER|OPTIONS)@\*\//g, (_, name) => texts[name]);
}

test("the start script runs the capture inside the page without adding globals to it", async () => {
  const vm = require("node:vm");
  const comments = F.ids("c", 40).map((id) => F.comment(id, { body: "word ".repeat(50) }));
  const fake = threadServer(comments);
  const bridge = fakeBridge();
  const done = new Promise((resolve) => (bridge.onPost = (m) => (m.type === "result-end" || m.type === "error") && resolve()));
  const page = {
    // What a browser page has beyond the JavaScript built-ins, as far as the core and runner use it.
    URL,
    AbortController,
    RedditListenerBridge: bridge,
    fetch: fake.fetch,
    setTimeout: (fn) => setImmediate(fn),
    clearTimeout: (t) => clearImmediate(t),
    setInterval: () => 0,
    clearInterval: () => {},
    document: null,
    location: { href: F.THREAD_URL, origin: "https://www.reddit.com" },
  };
  page.window = page;
  const before = Object.keys(page).sort();
  const context = vm.createContext(page);

  const result = vm.runInContext(startScript({ captureId: "cap-page", requestedUrl: F.THREAD_URL, mode: "full", maxComments: null, delayMs: 500, version: "9.9.9" }), context);
  assert.equal(result, "started");
  await done;
  assert.equal(bridge.sent.at(-1).type, "result-end", JSON.stringify(bridge.sent.at(-1)));
  const bundle = reassemble(bridge.sent);
  assert.equal(bundle.source, "android_app");
  assert.equal(bundle.client.version, "9.9.9");
  assert.deepEqual(Object.keys(page).sort(), before, "nothing was added to the page's globals");
  assert.equal(vm.runInContext("typeof RedditListenerCapture + typeof RedditListenerAndroid", context), "undefinedundefined");
});

test("the start script does nothing on a page without the bridge", () => {
  const vm = require("node:vm");
  const page = {};
  page.window = page;
  assert.equal(vm.runInContext(startScript({ captureId: "x" }), vm.createContext(page)), "no-bridge");
});

test("starting a new capture stops the one before it", async () => {
  const comments = F.ids("c", 260).map((id) => F.comment(id, { body: "word ".repeat(600) }));
  const bridge = fakeBridge({ autoAck: false });
  const runner = Runner.createRunner(envFor(threadServer(comments), bridge));
  const first = runner.start({ captureId: "old", requestedUrl: F.THREAD_URL });
  await new Promise((resolve) => (bridge.onPost = (m) => m.type === "result-chunk" && resolve()));
  bridge.onPost = (m) => m.type === "result-chunk" && setImmediate(() => bridge.reply({ captureId: m.captureId, type: "ack", index: m.index }));
  const second = runner.start({ captureId: "new", requestedUrl: F.THREAD_URL });
  await Promise.all([first, second]);
  assert.ok(!bridge.sent.some((m) => m.captureId === "old" && m.type === "result-end"));
  assert.equal(bridge.sent.at(-1).captureId, "new");
  assert.equal(bridge.sent.at(-1).type, "result-end");
  assert.equal(bridge.listeners, 0);
});
