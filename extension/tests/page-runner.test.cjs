"use strict";
/*
 * lib/page-runner.js (the part injected into the Reddit tab), run in a vm context with a fake
 * chrome.runtime port, the fake Reddit fetch and real timers. Checks the transfer protocol the
 * background relies on: result-start, acknowledged result-chunks, result-end, and errors.
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const Core = require("../lib/capture-core.js");
const R = require("./helpers/fake-reddit.cjs");
const { parseHTML } = require("./helpers/mini-dom.cjs");
const { NEW_REDDIT } = require("./helpers/pages.cjs");

const CHUNK_CHARS = 1 << 20;
const SOURCES = ["lib/capture-core.js", "lib/page-runner.js"].map((file) => ({
  file,
  code: fs.readFileSync(path.join(__dirname, "..", file), "utf8"),
}));

/** A loaded thread page, as far as full mode looks at it: there is text on it. */
const THREAD_PAGE = { readyState: "complete", querySelector: () => null, body: { textContent: "A thread" } };

/**
 * Reddit's browser-check page: no text, one inline script. In a browser innerText leaves the
 * script out while textContent includes it. `becomeThread()` turns it into the thread page.
 */
function checkPage() {
  let isThread = false;
  return {
    readyState: "complete",
    querySelector: (selector) => (isThread && selector.includes("shreddit-app") ? {} : null),
    body: { innerText: "", textContent: "document.forms[0].submit();" },
    becomeThread() {
      isThread = true;
    },
  };
}

/** Chrome serializes extension messages as JSON; do the same so nothing leaks across realms. */
const viaJson = (message) => JSON.parse(JSON.stringify(message));

/**
 * Start the runner like background.js does (inject both files, then call start) and act as the
 * service worker's end of the port: ack every chunk, collect everything.
 */
function runInPage({ handler, options, document, pageUrl, onMessage }) {
  const reddit = R.createFakeReddit(handler || (() => undefined), { latencyMs: 0 });
  const received = [];
  const chunks = [];
  let port = null;
  let unacked = 0;
  let maxUnacked = 0;
  let settle;
  const finished = new Promise((resolve) => (settle = resolve));
  const listeners = { message: [], disconnect: [] };

  const deliver = (message) => {
    for (const fn of listeners.message) fn(message);
  };
  const hangUp = () => {
    for (const fn of listeners.disconnect) fn();
  };

  const chrome = {
    runtime: {
      lastError: undefined,
      connect({ name }) {
        port = {
          name,
          onMessage: { addListener: (fn) => listeners.message.push(fn) },
          onDisconnect: { addListener: (fn) => listeners.disconnect.push(fn) },
          postMessage(raw) {
            const message = viaJson(raw);
            received.push(message);
            if (onMessage && onMessage(message, { deliver, hangUp }) === false) return;
            if (message.type === "result-chunk") {
              assert.equal(message.index, chunks.length, "chunks arrive in order");
              chunks.push(message.data);
              unacked += 1;
              maxUnacked = Math.max(maxUnacked, unacked);
              setImmediate(() => {
                unacked -= 1;
                deliver({ type: "ack", index: message.index });
              });
            } else if (message.type === "result-end" || message.type === "error") {
              setImmediate(() => {
                hangUp(); // background.js disconnects once it has the result; stops the heartbeat
                settle();
              });
            }
          },
          disconnect() {},
        };
        return port;
      },
    },
  };

  const url = new URL(pageUrl || R.THREAD_URL);
  const context = vm.createContext({
    chrome,
    fetch: reddit.fetch,
    location: url,
    document: document || THREAD_PAGE,
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
    AbortController,
    URL,
    console,
  });
  for (const { file, code } of SOURCES) vm.runInContext(code, context, { filename: file });
  context.RedditListenerPageRunner.start("job-1", Object.assign({ requestedUrl: url.href, version: "0.1.0" }, options));

  return {
    reddit,
    received,
    finished,
    get portName() {
      return port && port.name;
    },
    async bundle() {
      await finished;
      const start = received.find((m) => m.type === "result-start");
      assert.ok(start, "result-start was sent");
      const text = await new Blob(chunks, { type: "application/json" }).text(); // what background.js does
      return { start, text, chunks, maxUnacked, json: JSON.parse(text) };
    },
  };
}

test("chunkBounds: pieces of at most `size`, never splitting a surrogate pair", async () => {
  assert.deepEqual(Core.chunkBounds("", 4), [[0, 0]]);
  assert.deepEqual(Core.chunkBounds("abcdef", 3), [[0, 3], [3, 6]]);
  assert.deepEqual(Core.chunkBounds("abcdefg", 3), [[0, 3], [3, 6], [6, 7]]);
  const text = "ab\u{1F600}cd"; // the emoji is two UTF-16 code units, at index 2 and 3
  assert.deepEqual(Core.chunkBounds(text, 3), [[0, 2], [2, 5], [5, 6]]);
  const pieces = Core.chunkBounds(text, 3).map(([s, e]) => text.slice(s, e));
  assert.equal(await new Blob(pieces).text(), text);
  // Why it matters: each piece becomes UTF-8 on its own, and a lone half turns into U+FFFD.
  assert.notEqual(await new Blob([text.slice(0, 3), text.slice(3)]).text(), text);
});

test("a large capture reaches the background intact, one acknowledged chunk at a time", async () => {
  const body = "a\u{1F600}".repeat(1500); // 4,500 code units, mostly surrogate pairs
  const comments = Array.from({ length: 1000 }, (_, i) => R.comment("k" + i.toString(36), { body, score: i }));
  const run = runInPage({
    handler: (url) => (url.pathname === "/comments/abc123.json" ? R.respond(R.thread(comments)) : undefined),
    options: { mode: "full", maxComments: 2000, delayMs: 1000, sort: "confidence" },
  });
  const { start, text, chunks, maxUnacked, json } = await run.bundle();

  assert.equal(run.portName, "capture-page:job-1");
  assert.ok(chunks.length >= 4, "the bundle needed several chunks (" + chunks.length + ")");
  assert.equal(start.chunks, chunks.length);
  assert.equal(start.length, text.length);
  assert.ok(chunks.every((c) => c.length <= CHUNK_CHARS));
  assert.ok(chunks.slice(0, -1).some((c) => c.length === CHUNK_CHARS - 1), "a cut was moved off a surrogate pair");
  assert.equal(maxUnacked, 1, "the runner waits for each ack before sending the next chunk");
  assert.deepEqual(start.summary, { postId: "abc123", comments: 1000, requests: 1, budgetHit: false, unexpandedComments: 0, mode: "full" });

  assert.equal(json.post_id, "abc123");
  assert.equal(json.client.mode, "full");
  const got = json.listings[0][1].data.children;
  assert.equal(got.length, 1000);
  assert.ok(got.every((c) => c.data.body === body), "no comment text was damaged in transit");
  assert.ok(!text.includes("�"));
  assert.equal(run.reddit.calls.length, 1);
  assert.equal(new URL(run.reddit.calls[0].url).origin, "https://www.reddit.com", "same-origin request from the tab");
  assert.equal(run.reddit.calls[0].init.credentials, "include");
  assert.ok(run.received.some((m) => m.type === "progress" && m.phase === "fetching"));
  assert.ok(!run.received.some((m) => m.phase === "opening"), "a page with the thread on it is captured at once");
});

test("on Reddit's blank check page the runner waits for the thread before making any request", async () => {
  const page = checkPage();
  const run = runInPage({
    document: page,
    handler: (url) => (url.pathname === "/comments/abc123.json" ? R.respond(R.thread([R.comment("c1")])) : undefined),
    options: { mode: "full" },
  });
  await new Promise((resolve) => setTimeout(resolve, 600));
  assert.equal(run.reddit.calls.length, 0, "nothing requested from the check page");
  assert.deepEqual(run.received[0], {
    type: "progress",
    phase: "opening",
    comments: 0,
    requests: 0,
    message: "Waiting for Reddit to finish loading the thread…",
  });
  page.becomeThread();
  const { json } = await run.bundle();
  assert.equal(json.post_id, "abc123");
  assert.equal(run.reddit.calls.length, 1);
});

test("a page that never turns into the thread is captured from after the wait anyway", async () => {
  const run = runInPage({
    document: checkPage(),
    handler: () => R.respond({ message: "Forbidden", error: 403 }, { status: 403 }),
    options: { mode: "full", pageWaitMs: 300 },
  });
  await run.finished;
  assert.equal(run.reddit.calls.length, 1);
  assert.equal(run.received.find((m) => m.type === "error").code, "refused");
});

test("cancel from the background stops the capture before the next Reddit request", async () => {
  const run = runInPage({
    handler: (url) => {
      if (url.pathname === "/comments/abc123.json") return R.respond(R.thread([R.comment("c1"), R.more("t3_abc123", ["c2", "c3"])]));
      return R.flatComments()(url);
    },
    options: { mode: "full", delayMs: 500 },
    onMessage: (message, { deliver }) => {
      if (message.type === "progress" && message.phase === "expanding") deliver({ type: "cancel" });
    },
  });
  await run.finished;
  const error = run.received.find((m) => m.type === "error");
  assert.deepEqual(error, { type: "error", error: "Capture cancelled.", code: "cancelled" });
  assert.equal(run.reddit.calls.length, 1, "no morechildren request after the cancel");
  assert.ok(!run.received.some((m) => m.type === "result-start"));
});

test("Reddit refusing the request is reported with the spec's message", async () => {
  const run = runInPage({ handler: () => R.respond({ message: "Forbidden", error: 403 }, { status: 403 }), options: { mode: "full" } });
  await run.finished;
  assert.deepEqual(run.received.find((m) => m.type === "error"), { type: "error", error: "Reddit refused the request — are you logged in?", code: "refused" });
});

test("visible mode in the page: reads the rendered comments, makes no requests", async () => {
  const pageUrl = "https://www.reddit.com/r/test/comments/abc123/a_test_thread/";
  const run = runInPage({ document: parseHTML(NEW_REDDIT, pageUrl), pageUrl, options: { mode: "visible", maxComments: 500 } });
  const { json, start } = await run.bundle();
  assert.equal(run.reddit.calls.length, 0);
  assert.equal(json.client.mode, "visible");
  assert.deepEqual(json.more_children, []);
  assert.equal(start.summary.comments, 5);
  assert.ok(run.received.some((m) => m.type === "progress" && m.message === "Read 5 comments from the page."));
});
