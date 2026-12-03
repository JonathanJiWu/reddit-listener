"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const Core = require("../lib/capture-core.js");
const VECTORS = require("../../contracts/reddit-urls.json");

function pick(parsed) {
  return parsed && { kind: parsed.kind, postId: parsed.postId, commentId: parsed.commentId, subreddit: parsed.subreddit };
}

test("parseThreadUrl: thread links on every Reddit host, with tracking parameters ignored", () => {
  const cases = [
    ["https://www.reddit.com/r/sub/comments/abc123/some_slug/", "abc123", null, "sub"],
    ["https://www.reddit.com/r/sub/comments/abc123/some_slug/?utm_source=share&utm_medium=web2x&context=3", "abc123", null, "sub"],
    ["https://www.reddit.com/r/sub/comments/abc123/some_slug/?share_id=Qx1&utm_content=2#comments", "abc123", null, "sub"],
    ["https://old.reddit.com/r/sub/comments/abc123/some_slug/def456/?context=3", "abc123", "def456", "sub"],
    ["https://new.reddit.com/r/sub/comments/abc123/", "abc123", null, "sub"],
    ["https://np.reddit.com/r/sub/comments/abc123/some_slug/def456", "abc123", "def456", "sub"],
    ["https://m.reddit.com/r/sub/comments/abc123/some_slug/?utm_source=ios_app", "abc123", null, "sub"],
    ["https://reddit.com/comments/abc123", "abc123", null, null],
    ["http://www.reddit.com/comments/abc123/", "abc123", null, null],
    ["reddit.com/comments/abc123/_/def456", "abc123", "def456", null],
    ["www.reddit.com/r/sub/comments/abc123/slug", "abc123", null, "sub"],
    ["https://www.reddit.com/r/sub/comments/abc123/comment/def456/", "abc123", "def456", "sub"],
    ["https://www.reddit.com/r/sub/comments/abc123/some_slug/comment/def456/", "abc123", "def456", "sub"],
    ["https://www.reddit.com/r/Sub/comments/ABC123/Some_Slug/DEF456/", "abc123", "def456", "Sub"],
    ["https://www.reddit.com/r/sub/comments/abc123/some_slug.json", "abc123", null, "sub"],
    ["https://www.reddit.com/comments/abc123.json?raw_json=1", "abc123", null, null],
    ["https://www.reddit.com/user/someone/comments/abc123/my_post/", "abc123", null, null],
    ["https://www.reddit.com/u/someone/comments/abc123/my_post/", "abc123", null, null],
    ["https://www.reddit.com/gallery/abc123", "abc123", null, null],
    ["https://redd.it/abc123", "abc123", null, null],
    ["redd.it/abc123", "abc123", null, null],
  ];
  for (const [url, postId, commentId, subreddit] of cases) {
    assert.deepEqual(pick(Core.parseThreadUrl(url)), { kind: "thread", postId, commentId, subreddit }, url);
    assert.equal(Core.needsTabResolution(url), false, url);
  }
  assert.equal(Core.parseThreadUrl("https://redd.it/abc123").shortLink, true);
});

test("parseThreadUrl: /s/ share links are recognized as needing the browser to resolve them", () => {
  for (const url of ["https://www.reddit.com/r/sub/s/AbCdEf123", "https://reddit.com/r/sub/s/AbCdEf123?utm_source=share", "https://www.reddit.com/u/someone/s/Zz9"]) {
    const parsed = Core.parseThreadUrl(url);
    assert.equal(parsed.kind, "share", url);
    assert.equal(parsed.needsResolution, true, url);
    assert.equal(parsed.postId, null, url);
    assert.equal(Core.needsTabResolution(url), true, url);
  }
  assert.equal(Core.parseThreadUrl("https://www.reddit.com/r/sub/s/AbCdEf123").code, "AbCdEf123");
});

test("parseThreadUrl: rejects anything that isn't a thread", () => {
  for (const url of [
    "",
    "   ",
    "not a url",
    "javascript:alert(1)",
    "ftp://reddit.com/comments/abc123",
    "https://example.com/r/sub/comments/abc123/slug/",
    "https://www.reddit.com.evil.example/r/sub/comments/abc123/",
    "https://evilreddit.com/r/sub/comments/abc123/",
    "https://www.reddit.com/",
    "https://www.reddit.com/r/sub/",
    "https://www.reddit.com/r/sub/comments/",
    "https://www.reddit.com/user/someone/comments/",
    "https://www.reddit.com/r/sub/comments/not-an-id!/",
    "https://redd.it/",
    "https://redd.it/abc123/extra",
    null,
    42,
  ]) {
    assert.equal(Core.parseThreadUrl(url), null, String(url));
  }
});

test("navigableUrl: drops tracking parameters and moves m./bare reddit.com to www", () => {
  assert.equal(
    Core.navigableUrl("https://m.reddit.com/r/sub/comments/abc123/slug/?utm_source=share"),
    "https://www.reddit.com/r/sub/comments/abc123/slug/"
  );
  assert.equal(Core.navigableUrl("reddit.com/r/sub/s/AbC123?utm_medium=android_app"), "https://www.reddit.com/r/sub/s/AbC123");
  assert.equal(Core.navigableUrl("https://old.reddit.com/r/sub/comments/abc123/slug/def456/?context=3"), "https://old.reddit.com/r/sub/comments/abc123/slug/def456/");
  assert.equal(Core.navigableUrl("https://redd.it/abc123"), "https://redd.it/abc123");
  assert.equal(Core.navigableUrl("https://example.com/"), null);
});

test("endpoint URLs follow the spec exactly", () => {
  assert.equal(Core.threadPath("abc123", null, "confidence"), "/comments/abc123.json?raw_json=1&limit=500&sort=confidence");
  assert.equal(Core.threadPath("abc123", "def456", "top"), "/comments/abc123/_/def456.json?raw_json=1&limit=500&sort=top");
  assert.equal(Core.threadPath("abc123", null, "nonsense"), "/comments/abc123.json?raw_json=1&limit=500&sort=confidence");
  assert.equal(Core.threadPath("abc123", null, "best"), "/comments/abc123.json?raw_json=1&limit=500&sort=confidence");
  assert.equal(
    Core.moreChildrenPath("abc123", ["a1", "b2", "c3"], "new"),
    "/api/morechildren.json?api_type=json&raw_json=1&link_id=t3_abc123&children=a1,b2,c3&sort=new&limit_children=false"
  );
});

test("canonicalThreadUrl prefers Reddit's permalink and always uses www.reddit.com", () => {
  const target = { postId: "abc123", subreddit: "sub", slug: "slug" };
  assert.equal(Core.canonicalThreadUrl(target, "/r/sub/comments/abc123/real_slug/"), "https://www.reddit.com/r/sub/comments/abc123/real_slug/");
  assert.equal(Core.canonicalThreadUrl(target, "/r/sub/comments/abc123/real_slug"), "https://www.reddit.com/r/sub/comments/abc123/real_slug/");
  assert.equal(Core.canonicalThreadUrl(target, "https://evil.example/"), "https://www.reddit.com/r/sub/comments/abc123/slug/");
  assert.equal(Core.canonicalThreadUrl({ postId: "abc123" }, null), "https://www.reddit.com/comments/abc123/");
});

test("parseRetryAfter: seconds or an HTTP date", () => {
  const now = Date.parse("2026-12-02T12:00:00Z");
  assert.equal(Core.parseRetryAfter("7", now), 7000);
  assert.equal(Core.parseRetryAfter(" 1.5 ", now), 1500);
  assert.equal(Core.parseRetryAfter("Wed, 02 Dec 2026 12:00:30 GMT", now), 30000);
  assert.equal(Core.parseRetryAfter("Wed, 02 Dec 2026 11:00:00 GMT", now), 0);
  assert.equal(Core.parseRetryAfter(null, now), null);
  assert.equal(Core.parseRetryAfter("soon", now), null);
});

test("normalizeOptions enforces the etiquette limits", () => {
  assert.deepEqual(Core.normalizeOptions({}), { maxComments: 2000, maxRequests: 150, delayMs: 1000, sort: "confidence" });
  assert.equal(Core.normalizeOptions({ delayMs: 10 }).delayMs, 500);
  assert.equal(Core.normalizeOptions({ delayMs: "1500" }).delayMs, 1500);
  assert.equal(Core.normalizeOptions({ maxComments: null }).maxComments, null);
  assert.equal(Core.normalizeOptions({ maxComments: "unlimited" }).maxComments, null);
  assert.equal(Core.normalizeOptions({ maxComments: 5000 }).maxComments, 5000);
  assert.equal(Core.normalizeOptions({ maxComments: -3 }).maxComments, 2000);
  assert.equal(Core.normalizeOptions({ sort: "qa" }).sort, "qa");
});

test("parseThreadUrl agrees with the shared vectors (contracts/reddit-urls.json)", () => {
  for (const c of VECTORS.accept) {
    const parsed = Core.parseThreadUrl(c.url);
    assert.ok(parsed, c.url);
    assert.deepEqual(
      { post_id: parsed.postId, comment_id: parsed.commentId, subreddit: parsed.subreddit, share: parsed.kind === "share" },
      { post_id: c.post_id, comment_id: c.comment_id, subreddit: c.subreddit, share: c.share },
      c.url
    );
  }
  for (const url of VECTORS.reject) assert.equal(Core.parseThreadUrl(url), null, url);
});
