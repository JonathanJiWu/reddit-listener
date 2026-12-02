"use strict";
/*
 * A fake Reddit for the capture tests: builders for Reddit's raw JSON shapes and an injected
 * fetch/sleep/now trio with a virtual clock. No network, no real timers.
 */

const POST_ID = "abc123";
const SUB = "test";
const SLUG = "a_test_thread";
const PERMALINK = "/r/" + SUB + "/comments/" + POST_ID + "/" + SLUG + "/";
const THREAD_URL = "https://www.reddit.com" + PERMALINK;
const T0 = 1764700000; // 2025-12-02, epoch seconds

function listing(children) {
  return { kind: "Listing", data: { after: null, before: null, dist: children.length, modhash: "", geo_filter: "", children } };
}

function post(overrides) {
  return {
    kind: "t3",
    data: Object.assign(
      {
        id: POST_ID,
        name: "t3_" + POST_ID,
        subreddit: SUB,
        title: "A test thread",
        author: "op_user",
        selftext: "What do you think?",
        score: 1000,
        num_comments: 42,
        created_utc: T0,
        permalink: PERMALINK,
        url: THREAD_URL,
        is_self: true,
      },
      overrides
    ),
  };
}

/** A t1 comment. `replies` is a list of t1/more things (nested as a Listing, like Reddit). */
function comment(id, opts) {
  const o = opts || {};
  const replies = o.replies || [];
  return {
    kind: "t1",
    data: {
      id,
      name: "t1_" + id,
      parent_id: o.parent || "t3_" + POST_ID,
      link_id: "t3_" + POST_ID,
      author: o.author || "user_" + id,
      body: o.body || "Comment " + id,
      score: o.score === undefined ? 1 : o.score,
      created_utc: T0 + 60,
      edited: false,
      depth: o.depth || 0,
      is_submitter: false,
      distinguished: null,
      stickied: false,
      score_hidden: false,
      collapsed: false,
      permalink: PERMALINK + id + "/",
      replies: replies.length ? listing(replies) : "",
    },
  };
}

/** A "more" stub. */
function more(parent, children, opts) {
  const o = opts || {};
  const id = o.id || (children[0] || "_");
  return {
    kind: "more",
    data: { count: o.count === undefined ? children.length : o.count, name: "t1_" + id, id, parent_id: parent, depth: o.depth || 0, children },
  };
}

/** A "continue this thread" stub: count 0, no children, id "_". */
function continueThread(parent, depth) {
  return more(parent, [], { id: "_", count: 0, depth });
}

function thread(comments, postOverrides) {
  return [listing([post(postOverrides)]), listing(comments)];
}

function moreChildrenBody(things) {
  return { json: { errors: [], data: { things } } };
}

function ids(prefix, n, start) {
  return Array.from({ length: n }, (_, i) => prefix + (i + (start || 0)));
}

function respond(body, opts) {
  const o = opts || {};
  return { status: o.status === undefined ? 200 : o.status, headers: o.headers || {}, body };
}

function toResponse(spec, url) {
  const text = typeof spec.body === "string" ? spec.body : JSON.stringify(spec.body === undefined ? null : spec.body);
  const headers = {};
  for (const [k, v] of Object.entries(spec.headers || {})) headers[k.toLowerCase()] = String(v);
  return {
    status: spec.status,
    ok: spec.status >= 200 && spec.status < 300,
    url: spec.url || url,
    redirected: Boolean(spec.redirected),
    headers: { get: (name) => (Object.prototype.hasOwnProperty.call(headers, name.toLowerCase()) ? headers[name.toLowerCase()] : null) },
    text: async () => text,
  };
}

/**
 * handler(url: URL, call: { url, at, n }) -> respond(...) | undefined (404)
 * Returns { fetch, sleep, now, calls, sleeps, clock, moreIds() }.
 */
function createFakeReddit(handler, opts) {
  const o = opts || {};
  const latency = o.latencyMs === undefined ? 50 : o.latencyMs;
  const clock = { t: o.start === undefined ? T0 * 1000 + 3600 * 1000 : o.start };
  const calls = [];
  const sleeps = [];
  const fake = {
    calls,
    sleeps,
    clock,
    now: () => clock.t,
    sleep: async (ms, signal) => {
      sleeps.push(ms);
      clock.t += ms;
      if (o.onSleep) o.onSleep(ms, signal);
    },
    fetch: async (url, init) => {
      if (init && init.signal && init.signal.aborted) {
        const err = new Error("The operation was aborted.");
        err.name = "AbortError";
        throw err;
      }
      const call = { url, at: clock.t, n: calls.length + 1, init };
      calls.push(call);
      clock.t += latency;
      const spec = handler(new URL(url), call);
      if (spec instanceof Error) throw spec;
      return toResponse(spec || respond({ message: "Not Found", error: 404 }, { status: 404 }), url);
    },
    /** The ids requested by each morechildren call, in order. */
    moreIds: () =>
      calls
        .map((c) => new URL(c.url))
        .filter((u) => u.pathname === "/api/morechildren.json")
        .map((u) => u.searchParams.get("children").split(",")),
  };
  return fake;
}

/** A morechildren handler that returns a flat t1 for every requested id. */
function flatComments(parentOf, scoreOf, depthOf) {
  return (url) => {
    const requested = url.searchParams.get("children").split(",");
    return respond(
      moreChildrenBody(
        requested.map((id) =>
          comment(id, {
            parent: parentOf ? parentOf(id) : "t3_" + POST_ID,
            score: scoreOf ? scoreOf(id) : 1,
            depth: depthOf ? depthOf(id) : 0,
          })
        )
      )
    );
  };
}

module.exports = {
  POST_ID,
  SUB,
  SLUG,
  PERMALINK,
  THREAD_URL,
  T0,
  listing,
  post,
  comment,
  more,
  continueThread,
  thread,
  moreChildrenBody,
  ids,
  respond,
  createFakeReddit,
  flatComments,
};
