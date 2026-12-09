"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const Core = require("../lib/capture-core.js");
const F = require("./helpers/fake-reddit.cjs");

const THREAD_JSON = "/comments/" + F.POST_ID + ".json";
const MORE_JSON = "/api/morechildren.json";

function capture(fake, extra) {
  return Core.captureThread(
    Object.assign({ fetch: fake.fetch, sleep: fake.sleep, now: fake.now, requestedUrl: F.THREAD_URL, version: "0.1.0" }, extra)
  );
}

/** Serve `initial` for the thread and `onMore` for morechildren. */
function server(initial, onMore, extra) {
  return F.createFakeReddit((url, call) => {
    if (url.pathname === THREAD_JSON) return F.respond(initial);
    if (url.pathname === MORE_JSON && onMore) return onMore(url, call);
    return undefined;
  }, extra);
}

test("initial fetch: one request to the spec's endpoint; the raw response is listings[0]", async () => {
  const body = F.thread([
    F.comment("c1", { score: 10 }),
    F.comment("c2", { score: 5, replies: [F.comment("c3", { parent: "t1_c2", depth: 1 })] }),
  ]);
  const fake = server(body);
  const startedAt = fake.now();
  const bundle = await capture(fake);

  assert.equal(fake.calls.length, 1);
  assert.equal(fake.calls[0].url, "https://www.reddit.com/comments/abc123.json?raw_json=1&limit=500&sort=confidence");
  assert.equal(fake.calls[0].init.credentials, "include");
  assert.deepEqual(bundle.listings, [body]);
  assert.deepEqual(bundle.more_children, []);
  assert.deepEqual(bundle.unexpanded, []);
  assert.equal(bundle.format, "reddit-listener.capture.v1");
  assert.equal(bundle.source, "browser_extension");
  assert.equal(bundle.captured_at, new Date(startedAt).toISOString().replace(/\.\d{3}Z$/, "Z"));
  assert.match(bundle.captured_at, /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$/);
  assert.equal(bundle.url, F.THREAD_URL);
  assert.equal(bundle.requested_url, F.THREAD_URL);
  assert.equal(bundle.post_id, "abc123");
  assert.equal(bundle.focus_comment_id, null);
  assert.equal(bundle.sort, "confidence");
  assert.deepEqual(bundle.stats, { requests: 1, budget_hit: false, max_comments: 2000, elapsed_ms: 50, errors: [] });
  assert.deepEqual(bundle.client, { name: "reddit-listener-extension", version: "0.1.0", mode: "full" });
  assert.deepEqual(Core.summarizeBundle(bundle), {
    postId: "abc123",
    comments: 3,
    requests: 1,
    budgetHit: false,
    unexpandedComments: 0,
    mode: "full",
  });
});

test("the bundle has exactly the spec's fields, in order, and survives a JSON round trip", async () => {
  const initial = F.thread([F.comment("c1"), F.more("t3_abc123", F.ids("m", 300), { count: 300 })]);
  const fake = server(initial, F.flatComments());
  const bundle = await capture(fake, { maxComments: 150 });

  assert.deepEqual(Object.keys(bundle), [
    "format",
    "source",
    "captured_at",
    "url",
    "requested_url",
    "post_id",
    "focus_comment_id",
    "sort",
    "listings",
    "more_children",
    "unexpanded",
    "stats",
    "client",
  ]);
  assert.deepEqual(Object.keys(bundle.stats), ["requests", "budget_hit", "max_comments", "elapsed_ms", "errors"]);
  assert.deepEqual(Object.keys(bundle.client), ["name", "version", "mode"]);
  assert.ok(bundle.unexpanded.length > 0);
  for (const entry of bundle.unexpanded) assert.deepEqual(Object.keys(entry), ["parent_id", "count", "children", "depth"]);
  for (const res of bundle.listings) {
    assert.ok(Array.isArray(res) && res.length === 2, "each listing is Reddit's [post_listing, comment_listing]");
  }
  for (const res of bundle.more_children) assert.deepEqual(Object.keys(res), ["json"]);
  assert.deepEqual(JSON.parse(JSON.stringify(bundle)), bundle);
});

test("more stubs: highest-value first (parent score, then depth; top level ranks like the post), <=100 ids per call", async () => {
  const initial = F.thread(
    [
      F.comment("c1", {
        score: 50,
        replies: [F.comment("c1a", { parent: "t1_c1", depth: 1, score: 5 }), F.more("t1_c1", ["x1", "x2", "x3"], { depth: 1 })],
      }),
      F.comment("c2", { score: 300, replies: [F.more("t1_c2", F.ids("y", 120, 1), { depth: 1 })] }),
      F.comment("c3", {
        score: 120,
        replies: [F.comment("c3a", { parent: "t1_c3", depth: 1, score: 300, replies: [F.more("t1_c3a", ["w1", "w2"], { depth: 2 })] })],
      }),
      F.more("t3_abc123", F.ids("z", 150, 1), { count: 400, depth: 0 }),
    ],
    { score: 900 }
  );
  const parentOf = (id) => ({ z: "t3_abc123", y: "t1_c2", w: "t1_c3a", x: "t1_c1" })[id[0]];
  const fake = server(initial, F.flatComments(parentOf));
  const bundle = await capture(fake);

  const batches = fake.moreIds();
  assert.deepEqual(
    batches.map((b) => b.length),
    [100, 100, 75]
  );
  for (const batch of batches) assert.ok(batch.length <= 100);
  // Post (900) > c2 (300, depth 1) > c3a (300, depth 2) > c1 (50).
  assert.deepEqual(batches.flat(), [...F.ids("z", 150, 1), ...F.ids("y", 120, 1), "w1", "w2", "x1", "x2", "x3"]);
  assert.equal(
    fake.calls[1].url,
    "https://www.reddit.com/api/morechildren.json?api_type=json&raw_json=1&link_id=t3_abc123&children=" +
      F.ids("z", 100, 1).join(",") +
      "&sort=confidence&limit_children=false"
  );
  assert.equal(bundle.more_children.length, 3);
  assert.equal(bundle.stats.requests, 4);
  assert.deepEqual(bundle.unexpanded, []);
  assert.equal(Core.summarizeBundle(bundle).comments, 5 + 150 + 120 + 2 + 3);
});

test("stubs found in morechildren responses are ranked with the rest", async () => {
  const initial = F.thread([F.comment("c1", { score: 10, replies: [F.more("t1_c1", F.ids("a", 150, 1), { depth: 1 })] }), F.more("t3_abc123", ["b1"])], {
    score: 100,
  });
  const fake = server(initial, (url) => {
    const requested = url.searchParams.get("children").split(",");
    const things = [];
    for (const id of requested) {
      if (id === "b1") {
        things.push(F.comment("b1", { score: 500 }));
        things.push(F.more("t1_b1", ["d1", "d2"], { depth: 1 }));
      } else {
        things.push(F.comment(id, { parent: id[0] === "d" ? "t1_b1" : "t1_c1", depth: 1 }));
      }
    }
    return F.respond(F.moreChildrenBody(things));
  });
  await capture(fake);

  const batches = fake.moreIds();
  assert.deepEqual(batches[0], ["b1", ...F.ids("a", 99, 1)]);
  // b1 (score 500) arrived in the first response; its stub outranks the rest of c1's (score 10).
  assert.deepEqual(batches[1], ["d1", "d2", ...F.ids("a", 51, 100)]);
  assert.equal(batches.length, 2);
});

test("continue-this-thread stubs are fetched from the comment's permalink, with depths shifted back", async () => {
  const initial = F.thread([
    F.comment("c1", {
      score: 5,
      replies: [
        F.comment("c2", {
          parent: "t1_c1",
          depth: 1,
          replies: [F.comment("c3", { parent: "t1_c2", depth: 2, replies: [F.continueThread("t1_c3", 3)] })],
        }),
      ],
    }),
  ]);
  const deeper = F.thread([
    F.comment("c3", {
      parent: "t1_c2",
      depth: 0,
      replies: [F.comment("c4", { parent: "t1_c3", depth: 1, replies: [F.more("t1_c4", ["c5"], { depth: 2 })] })],
    }),
  ]);
  const fake = F.createFakeReddit((url) => {
    if (url.pathname === THREAD_JSON) return F.respond(initial);
    if (url.pathname === "/comments/abc123/_/c3.json") return F.respond(deeper);
    return undefined;
  });
  const bundle = await capture(fake, { maxRequests: 2 });

  assert.equal(fake.calls[1].url, "https://www.reddit.com/comments/abc123/_/c3.json?raw_json=1&limit=500&sort=confidence");
  assert.equal(bundle.listings.length, 2);
  assert.deepEqual(bundle.listings[1], deeper);
  // The stub under c4 sits at depth 2 of the permalink listing, i.e. depth 4 in the thread.
  assert.deepEqual(bundle.unexpanded, [{ parent_id: "t1_c4", count: 1, children: ["c5"], depth: 4 }]);
  assert.equal(bundle.stats.budget_hit, true);
  assert.equal(bundle.stats.requests, 2);
});

test("a continue-thread subtree keeps expanding when the budget allows", async () => {
  const initial = F.thread([F.comment("c1", { replies: [F.continueThread("t1_c1", 1)] })]);
  const deeper = F.thread([F.comment("c1", { replies: [F.comment("c2", { parent: "t1_c1", depth: 1, replies: [F.more("t1_c2", ["c3"], { depth: 2 })] })] })]);
  const fake = F.createFakeReddit((url) => {
    if (url.pathname === THREAD_JSON) return F.respond(initial);
    if (url.pathname === "/comments/abc123/_/c1.json") return F.respond(deeper);
    if (url.pathname === MORE_JSON) return F.flatComments(() => "t1_c2", null, () => 2)(url);
    return undefined;
  });
  const bundle = await capture(fake);
  assert.deepEqual(fake.moreIds(), [["c3"]]);
  assert.equal(bundle.listings.length, 2);
  assert.equal(bundle.more_children.length, 1);
  assert.deepEqual(bundle.unexpanded, []);
  assert.equal(Core.summarizeBundle(bundle).comments, 3);
});

test("HTTP 429 with Retry-After: waits that long, then retries and succeeds", async () => {
  const body = F.thread([F.comment("c1")]);
  let attempts = 0;
  const fake = F.createFakeReddit((url) => {
    if (url.pathname !== THREAD_JSON) return undefined;
    attempts += 1;
    return attempts === 1 ? F.respond({ message: "Too Many Requests" }, { status: 429, headers: { "Retry-After": "7" } }) : F.respond(body);
  });
  const events = [];
  const bundle = await capture(fake, { onProgress: (p) => events.push(p) });

  assert.equal(fake.calls.length, 2);
  assert.deepEqual(fake.sleeps, [7000]);
  assert.ok(fake.calls[1].at - fake.calls[0].at >= 7000);
  assert.equal(bundle.stats.requests, 2);
  assert.deepEqual(bundle.listings, [body]);
  assert.ok(events.some((e) => /429/.test(e.message) && /7 s/.test(e.message)));
});

test("HTTP 429 without Retry-After backs off 5 s, 10 s, 20 s, then gives up", async () => {
  const fake = F.createFakeReddit(() => F.respond({ message: "Too Many Requests" }, { status: 429 }));
  await assert.rejects(capture(fake), (err) => err.code === "rate_limited" && /rate-limiting/.test(err.message));
  assert.deepEqual(fake.sleeps, [5000, 10000, 20000]);
  assert.equal(fake.calls.length, 4);
});

test("rate-limited while expanding: stops early and keeps what it has", async () => {
  const initial = F.thread([F.comment("c1"), F.more("t3_abc123", ["m1", "m2"])]);
  const fake = server(initial, () => F.respond({}, { status: 429 }));
  const bundle = await capture(fake);

  assert.equal(fake.calls.length, 5); // 1 thread + 4 morechildren attempts
  assert.deepEqual(bundle.unexpanded, [{ parent_id: "t3_abc123", count: 2, children: ["m1", "m2"], depth: 0 }]);
  assert.deepEqual(bundle.stats.errors, [
    "morechildren failed for 2 ids: HTTP 429 (rate limited)",
    "Stopped expanding early because Reddit kept rate-limiting requests.",
  ]);
  assert.equal(bundle.stats.budget_hit, false);
});

test("HTTP 403 or 401 stops the capture: 'Reddit refused the request — are you logged in?'", async () => {
  assert.equal(Core.REFUSED_MESSAGE, "Reddit refused the request \u2014 are you logged in?");
  for (const status of [403, 401]) {
    const fake = F.createFakeReddit(() => F.respond({ message: "Forbidden" }, { status }));
    await assert.rejects(capture(fake), (err) => err.code === "refused" && err.message === "Reddit refused the request — are you logged in?");
    assert.equal(fake.calls.length, 1);
  }
  // Also when Reddit refuses halfway through.
  const initial = F.thread([F.comment("c1"), F.more("t3_abc123", F.ids("m", 300))]);
  let more = 0;
  const fake = server(initial, (url) => {
    more += 1;
    return more === 1 ? F.flatComments()(url) : F.respond({}, { status: 403 });
  });
  await assert.rejects(capture(fake), (err) => err.message === Core.REFUSED_MESSAGE);
  assert.equal(fake.calls.length, 3);
});

test("Reddit's block page (HTTP 403 with its HTML) says so, instead of asking about the login", async () => {
  const page = "<html><body><h1>Whoa there!</h1><p>You've been blocked by network security.</p></body></html>";
  const blocked = F.createFakeReddit(() => F.respond(page, { status: 403, headers: { "Content-Type": "text/html; charset=utf-8" } }));
  await assert.rejects(capture(blocked), (err) => err.code === "refused" && err.message === Core.BLOCKED_MESSAGE);
  assert.match(Core.BLOCKED_MESSAGE, /log in and complete any check/);
  const captcha = F.createFakeReddit(() => F.respond("<p>Prove your humanity</p>", { status: 403, headers: { "content-type": "text/html" } }));
  await assert.rejects(capture(captcha), (err) => err.message === Core.BLOCKED_MESSAGE);
  // A refusal in JSON, or an HTML page without those words, stays a plain refusal.
  const json = F.createFakeReddit(() => F.respond({ message: "Forbidden", error: 403 }, { status: 403, headers: { "content-type": "application/json" } }));
  await assert.rejects(capture(json), (err) => err.code === "refused" && err.message === Core.REFUSED_MESSAGE);
  const other = F.createFakeReddit(() => F.respond("<p>Forbidden</p>", { status: 403, headers: { "content-type": "text/html" } }));
  await assert.rejects(capture(other), (err) => err.message === Core.REFUSED_MESSAGE);
});

test("a redirect to the login page counts as refused; other failures of the first fetch explain themselves", async () => {
  const login = F.createFakeReddit(() => ({ status: 200, body: "<html>log in</html>", redirected: true, url: "https://www.reddit.com/login/?dest=x" }));
  await assert.rejects(capture(login), (err) => err.message === Core.REFUSED_MESSAGE);

  const html = F.createFakeReddit(() => F.respond("<html>not json</html>"));
  await assert.rejects(capture(html), (err) => err.code === "bad_response" && /Are you logged in/.test(err.message));

  const missing = F.createFakeReddit(() => undefined);
  await assert.rejects(capture(missing), (err) => err.code === "http" && /404/.test(err.message));

  const down = F.createFakeReddit(() => new TypeError("Failed to fetch"));
  await assert.rejects(capture(down), (err) => err.code === "network");
});

test("comment budget: stops at maxComments, records leftovers in unexpanded and sets budget_hit", async () => {
  const initial = F.thread([...F.ids("c", 10).map((id) => F.comment(id)), F.more("t3_abc123", F.ids("m", 3000), { count: 3000 })]);
  const fake = server(initial, F.flatComments());
  const bundle = await capture(fake, { maxComments: 500 });

  // 10 from the first page, then 490 more: four full calls and one of 90 to land on the cap.
  assert.deepEqual(
    fake.moreIds().map((b) => b.length),
    [100, 100, 100, 100, 90]
  );
  assert.equal(bundle.stats.budget_hit, true);
  assert.equal(bundle.stats.max_comments, 500);
  assert.equal(bundle.stats.requests, 6);
  assert.equal(Core.summarizeBundle(bundle).comments, 500);
  assert.deepEqual(bundle.unexpanded, [{ parent_id: "t3_abc123", count: 2510, children: F.ids("m", 2510, 490), depth: 0 }]);
});

test("request budget: stops after maxRequests (default 150)", async () => {
  assert.equal(Core.DEFAULT_MAX_REQUESTS, 150);
  const initial = F.thread([F.comment("c1"), F.more("t3_abc123", F.ids("m", 3000), { count: 3000 })]);
  const fake = server(initial, F.flatComments());
  const bundle = await capture(fake, { maxComments: null, maxRequests: 3 });
  assert.equal(fake.calls.length, 3);
  assert.equal(bundle.stats.budget_hit, true);
  assert.equal(bundle.stats.max_comments, null);
  assert.equal(bundle.unexpanded[0].children.length, 2800);
});

test("no budget hit when everything fits", async () => {
  const initial = F.thread([F.comment("c1"), F.more("t3_abc123", ["m1", "m2"])]);
  const fake = server(initial, F.flatComments());
  const bundle = await capture(fake, { maxComments: null });
  assert.equal(bundle.stats.budget_hit, false);
  assert.equal(bundle.stats.max_comments, null);
  assert.deepEqual(bundle.unexpanded, []);
});

test("comment permalink: fetches /comments/{post}/_/{comment}.json and records focus_comment_id", async () => {
  const focused = F.thread([F.comment("def456", { parent: "t1_parent1", replies: [F.comment("r1", { parent: "t1_def456", depth: 1 })] })]);
  for (const requestedUrl of [
    "https://www.reddit.com/r/test/comments/abc123/a_test_thread/def456/?context=3&utm_source=share",
    "https://www.reddit.com/r/test/comments/abc123/comment/def456/",
  ]) {
    const fake = F.createFakeReddit((url) => (url.pathname === "/comments/abc123/_/def456.json" ? F.respond(focused) : undefined));
    const bundle = await capture(fake, { requestedUrl });
    assert.equal(fake.calls[0].url, "https://www.reddit.com/comments/abc123/_/def456.json?raw_json=1&limit=500&sort=confidence");
    assert.equal(bundle.focus_comment_id, "def456");
    assert.equal(bundle.post_id, "abc123");
    assert.equal(bundle.url, F.THREAD_URL);
    assert.equal(bundle.requested_url, requestedUrl);
    assert.deepEqual(bundle.listings, [focused]);
  }
});

test("share links are identified by the tab's final URL", async () => {
  const shareUrl = "https://www.reddit.com/r/test/s/AbC123xYz";
  const fake = server(F.thread([F.comment("c1")]));
  const bundle = await capture(fake, { requestedUrl: shareUrl, finalUrl: F.THREAD_URL + "?share_id=XYZ&utm_medium=android_app" });
  assert.equal(bundle.post_id, "abc123");
  assert.equal(bundle.requested_url, shareUrl);
  assert.equal(bundle.url, F.THREAD_URL);

  await assert.rejects(capture(server(F.thread([])), { requestedUrl: shareUrl }), (err) => err.code === "needs_resolution");
  await assert.rejects(capture(server(F.thread([])), { requestedUrl: "https://example.com/" }), (err) => err.code === "bad_url");
});

test("requests go to the tab's origin, e.g. old.reddit.com, with the chosen sort", async () => {
  const fake = server(F.thread([F.comment("c1")]));
  const bundle = await capture(fake, {
    baseUrl: "https://old.reddit.com",
    requestedUrl: "https://old.reddit.com/r/test/comments/abc123/a_test_thread/",
    sort: "top",
  });
  assert.equal(fake.calls[0].url, "https://old.reddit.com/comments/abc123.json?raw_json=1&limit=500&sort=top");
  assert.equal(bundle.sort, "top");
  assert.equal(bundle.url, F.THREAD_URL, "the bundle URL stays canonical (www.reddit.com)");
});

test("pacing: one request at a time, at least delayMs apart (default 1000 ms, never under 500 ms)", async () => {
  const initial = F.thread([F.comment("c1"), F.more("t3_abc123", F.ids("m", 150))]);
  const gaps = async (delayMs) => {
    const fake = server(initial, F.flatComments(), { latencyMs: 80 });
    await capture(fake, { delayMs });
    return fake.calls.slice(1).map((call, i) => call.at - (fake.calls[i].at + 80));
  };
  assert.deepEqual(await gaps(undefined), [1000, 1000]);
  assert.deepEqual(await gaps(100), [500, 500]);
  assert.deepEqual(await gaps(2500), [2500, 2500]);

  let inFlight = 0;
  let maxInFlight = 0;
  const fake = server(initial, F.flatComments());
  const fetch = async (url, init) => {
    inFlight += 1;
    maxInFlight = Math.max(maxInFlight, inFlight);
    await new Promise((resolve) => setImmediate(resolve));
    try {
      return await fake.fetch(url, init);
    } finally {
      inFlight -= 1;
    }
  };
  await Core.captureThread({ fetch, sleep: fake.sleep, now: fake.now, requestedUrl: F.THREAD_URL });
  assert.equal(maxInFlight, 1);
});

test("x-ratelimit headers: when Reddit's window is used up, the next request waits for the reset", async () => {
  const initial = F.thread([F.comment("c1"), F.more("t3_abc123", ["m1"])]);
  const fake = F.createFakeReddit((url) => {
    if (url.pathname === THREAD_JSON) return F.respond(initial, { headers: { "x-ratelimit-remaining": "0.0", "x-ratelimit-reset": "42" } });
    if (url.pathname === MORE_JSON) return F.flatComments()(url);
    return undefined;
  });
  const bundle = await capture(fake);
  assert.deepEqual(fake.sleeps, [42000]);
  assert.equal(bundle.unexpanded.length, 0);
});

test("server errors while expanding are recorded; the ids go to unexpanded and the capture goes on", async () => {
  const initial = F.thread([F.comment("c1", { score: 10, replies: [F.more("t1_c1", ["k1", "k2"], { depth: 1 })] }), F.more("t3_abc123", F.ids("m", 150))], { score: 100 });
  let calls = 0;
  const fake = server(initial, (url) => {
    calls += 1;
    if (calls === 1) return F.respond({ error: "oops" }, { status: 500 });
    return F.flatComments((id) => (id[0] === "k" ? "t1_c1" : "t3_abc123"))(url);
  });
  const bundle = await capture(fake);
  assert.deepEqual(fake.moreIds()[1], [...F.ids("m", 50, 100), "k1", "k2"]);
  assert.deepEqual(bundle.stats.errors, ["morechildren failed for 100 ids: HTTP 500"]);
  assert.deepEqual(bundle.unexpanded, [{ parent_id: "t3_abc123", count: 100, children: F.ids("m", 100), depth: 0 }]);
  assert.equal(bundle.more_children.length, 1);
});

test("three failed requests in a row stop the expansion", async () => {
  const initial = F.thread([F.comment("c1"), F.more("t3_abc123", F.ids("m", 500))]);
  const fake = server(initial, () => F.respond({}, { status: 502 }));
  const bundle = await capture(fake);
  assert.equal(fake.calls.length, 4);
  assert.equal(bundle.stats.errors.length, 4);
  assert.match(bundle.stats.errors[3], /3 failed requests in a row/);
  assert.equal(
    bundle.unexpanded.reduce((n, u) => n + u.children.length, 0),
    500
  );
});

test("cancelling stops the capture without further requests", async () => {
  const initial = F.thread([F.comment("c1"), F.more("t3_abc123", F.ids("m", 500))]);
  const controller = new AbortController();
  const fake = server(initial, (url) => {
    controller.abort();
    return F.flatComments()(url);
  });
  await assert.rejects(capture(fake, { signal: controller.signal }), (err) => err.code === "cancelled");
  assert.equal(fake.calls.length, 2);
});

test("progress: phases and running counts", async () => {
  const initial = F.thread([F.comment("c1"), F.more("t3_abc123", ["m1", "m2"])]);
  const events = [];
  await capture(server(initial, F.flatComments()), { onProgress: (p) => events.push(p) });
  assert.equal(events[0].phase, "fetching");
  assert.equal(events[0].requests, 0);
  assert.ok(events.some((e) => e.phase === "expanding"));
  const last = events[events.length - 1];
  assert.deepEqual([last.phase, last.comments, last.requests], ["expanding", 3, 2]);
  assert.match(last.message, /Captured 3 comments in 2 requests/);
  for (const e of events) assert.deepEqual(Object.keys(e), ["phase", "comments", "requests", "message"]);
});

test("captures can be labelled as coming from the Android app (and only known clients are accepted)", async () => {
  const body = F.thread([F.comment("c1")]);
  const android = await capture(server(body), { clientName: "reddit-listener-android", version: "1.0.0" });
  assert.equal(android.source, "android_app");
  assert.deepEqual(android.client, { name: "reddit-listener-android", version: "1.0.0", mode: "full" });
  const unknown = await capture(server(body), { clientName: "something-else" });
  assert.equal(unknown.source, "browser_extension");
  assert.equal(unknown.client.name, "reddit-listener-extension");
});
