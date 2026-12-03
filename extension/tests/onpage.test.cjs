"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const Core = require("../lib/capture-core.js");
const OnPage = require("../onpage.js");

function harness(startHref) {
  let href = startHref;
  const shown = [];
  const states = [];
  const ports = [];
  const timers = [];
  const view = {
    visible: false,
    show() { this.visible = true; shown.push("show"); },
    hide() { this.visible = false; shown.push("hide"); },
    set(state) { states.push(state); },
  };
  function connect() {
    const port = {
      sent: [],
      listeners: [],
      disconnectListeners: [],
      onMessage: { addListener: (fn) => port.listeners.push(fn) },
      onDisconnect: { addListener: (fn) => port.disconnectListeners.push(fn) },
      postMessage: (msg) => port.sent.push(msg),
      disconnect: () => { port.closed = true; },
      deliver: (msg) => port.listeners.forEach((fn) => fn(msg)),
      drop: () => port.disconnectListeners.forEach((fn) => fn()),
    };
    ports.push(port);
    return port;
  }
  const controller = OnPage.createController({
    href: () => href, connect, Core, view, setTimeout: (fn, ms) => { timers.push({ fn, ms }); return timers.length; },
  });
  return { controller, view, states, ports, timers, shown, go: (url) => { href = url; controller.check(); } };
}

test("the button shows only on thread pages and follows Reddit's in-page navigation", () => {
  const h = harness("https://www.reddit.com/r/sub/");
  h.controller.check();
  assert.equal(h.view.visible, false);
  h.go("https://www.reddit.com/r/sub/comments/abc123/slug/");
  assert.equal(h.view.visible, true);
  assert.equal(h.states.at(-1).label, "Digest this thread");
  h.go("https://www.reddit.com/r/sub/comments/abc123/slug/?sort=top");  // same thread: nothing changes
  assert.deepEqual(h.shown, ["show"]);
  h.go("https://www.reddit.com/user/someone/");
  assert.equal(h.view.visible, false);
  h.go("https://www.reddit.com/r/sub/s/AbCdEf123");  // a share link the tab hasn't resolved yet
  assert.equal(h.view.visible, false);
});

test("pressing it captures this tab, shows progress, then the result", () => {
  const h = harness("https://old.reddit.com/r/sub/comments/abc123/slug/");
  h.controller.check();
  h.controller.digest();
  assert.equal(h.ports.length, 1);
  assert.deepEqual(h.ports[0].sent, [{ type: "digest" }]);
  assert.equal(h.states.at(-1).busy, true);
  h.controller.digest();  // a second press while busy does nothing
  assert.equal(h.ports.length, 1);
  h.ports[0].deliver({ type: "progress", phase: "expanding", comments: 1234, message: "Loading replies…" });
  assert.equal(h.states.at(-1).label, "Capturing… 1,234 comments");
  h.ports[0].deliver({ type: "progress", phase: "uploading", comments: 1234 });
  assert.equal(h.states.at(-1).label, "Sending to the Listener…");
  h.ports[0].deliver({ type: "result", ok: true, commentCount: 1234 });
  assert.equal(h.states.at(-1).tone, "ok");
  assert.match(h.states.at(-1).message, /^Saved \(1,234 comments\)\. Opening the Listener app/);
  assert.equal(h.controller.busy, false);
  assert.equal(h.ports[0].closed, true);
  h.timers.at(-1).fn();
  assert.equal(h.states.at(-1).label, "Digest again");
});

test("errors are shown with a retry, and a dropped connection is reported", () => {
  const h = harness("https://www.reddit.com/comments/abc123/");
  h.controller.check();
  h.controller.digest();
  h.ports[0].deliver({ type: "result", ok: false, error: "Reddit refused the request — are you logged in?" });
  assert.deepEqual(
    { label: h.states.at(-1).label, tone: h.states.at(-1).tone, message: h.states.at(-1).message },
    { label: "Try again", tone: "error", message: "Reddit refused the request — are you logged in?" }
  );
  h.controller.digest();
  h.ports[1].drop();
  assert.equal(h.states.at(-1).message, OnPage.TEXT.noAnswer);
  assert.equal(h.controller.busy, false);
});

test("stop sends a cancel; hiding keeps the button away from that thread only", () => {
  const h = harness("https://www.reddit.com/r/sub/comments/abc123/slug/");
  h.controller.check();
  h.controller.digest();
  h.controller.cancel();
  assert.deepEqual(h.ports[0].sent, [{ type: "digest" }, { type: "cancel" }]);
  h.controller.dismiss();
  assert.equal(h.view.visible, false);
  h.go("https://www.reddit.com/r/sub/comments/zzz999/other/");
  assert.equal(h.view.visible, true);
  h.go("https://www.reddit.com/r/sub/comments/abc123/slug/");
  assert.equal(h.view.visible, false);
});

test("the manifest loads the button on Reddit pages after capture-core", () => {
  const manifest = require("../manifest.json");
  const entry = manifest.content_scripts.find((c) => c.js.includes("onpage.js"));
  assert.ok(entry);
  assert.deepEqual(entry.js, ["lib/capture-core.js", "onpage.js"]);
  assert.ok(entry.matches.every((m) => /^https:\/\/(?:(?:www|old|new|np)\.)?reddit\.com\/\*$/.test(m)));
  assert.equal(entry.all_frames, false);
});
