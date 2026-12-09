"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const Core = require("../lib/capture-core.js");
const { parseHTML } = require("./helpers/mini-dom.cjs");
const { NEW_REDDIT, OLD_REDDIT } = require("./helpers/pages.cjs");

const PAGE_URL = "https://www.reddit.com/r/test/comments/abc123/a_test_thread/";
const BUNDLE_KEYS = [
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
];
const at = (iso) => Date.parse(iso) / 1000;

function commentsOf(bundle) {
  const out = [];
  const visit = (children) => {
    for (const child of children) {
      out.push(child.data);
      if (child.data.replies) visit(child.data.replies.data.children);
    }
  };
  visit(bundle.listings[0][1].data.children);
  return out;
}

function capture(html, pageUrl, extra) {
  const url = pageUrl || PAGE_URL;
  return Core.captureVisible(Object.assign({ document: parseHTML(html, url), pageUrl: url, version: "0.1.0", now: () => Date.parse("2026-12-02T19:30:00.250Z") }, extra));
}

test("visible mode (new Reddit): one synthetic listing in Reddit's shape, mode visible, no more_children", () => {
  const bundle = capture(NEW_REDDIT, PAGE_URL, { maxComments: 500 });
  assert.deepEqual(Object.keys(bundle), BUNDLE_KEYS);
  assert.equal(bundle.format, "reddit-listener.capture.v1");
  assert.equal(bundle.source, "browser_extension");
  assert.equal(bundle.captured_at, "2026-12-02T19:30:00Z");
  assert.equal(bundle.url, PAGE_URL);
  assert.equal(bundle.requested_url, PAGE_URL);
  assert.equal(bundle.post_id, "abc123");
  assert.equal(bundle.focus_comment_id, null);
  assert.equal(bundle.sort, "confidence");
  assert.deepEqual(bundle.more_children, []);
  assert.deepEqual(bundle.unexpanded, []);
  assert.deepEqual(bundle.stats, { requests: 0, budget_hit: false, max_comments: 500, elapsed_ms: 0, errors: [] });
  assert.deepEqual(bundle.client, { name: "reddit-listener-extension", version: "0.1.0", mode: "visible" });

  assert.equal(bundle.listings.length, 1);
  const [postListing, commentListing] = bundle.listings[0];
  assert.equal(postListing.kind, "Listing");
  assert.equal(commentListing.kind, "Listing");
  const post = postListing.data.children[0];
  assert.equal(post.kind, "t3");
  assert.deepEqual(
    {
      id: post.data.id,
      name: post.data.name,
      title: post.data.title,
      author: post.data.author,
      subreddit: post.data.subreddit,
      selftext: post.data.selftext,
      score: post.data.score,
      num_comments: post.data.num_comments,
      created_utc: post.data.created_utc,
      permalink: post.data.permalink,
      is_self: post.data.is_self,
    },
    {
      id: "abc123",
      name: "t3_abc123",
      title: "A test thread",
      author: "op_user",
      subreddit: "test",
      selftext: "What do you *think*?",
      score: 1000,
      num_comments: 42,
      created_utc: at("2025-12-02T18:00:00Z"),
      permalink: "/r/test/comments/abc123/a_test_thread/",
      is_self: true,
    }
  );

  // Top level: c1, c4, c5; c2 nested under c1 and c3 under c2.
  assert.deepEqual(commentListing.data.children.map((c) => c.data.id), ["c1", "c4", "c5"]);
  const c1 = commentListing.data.children[0];
  assert.deepEqual(c1.data.replies.data.children.map((c) => c.data.id), ["c2"]);
  assert.deepEqual(c1.data.replies.data.children[0].data.replies.data.children.map((c) => c.data.id), ["c3"]);

  const byId = Object.fromEntries(commentsOf(bundle).map((c) => [c.id, c]));
  for (const c of Object.values(byId)) {
    for (const field of ["id", "parent_id", "author", "body", "score", "depth", "created_utc"]) assert.ok(field in c, c.id + " has " + field);
    assert.equal(c.name, "t1_" + c.id);
    assert.equal(c.link_id, "t3_abc123");
  }
  assert.deepEqual(
    Object.fromEntries(Object.values(byId).map((c) => [c.id, [c.parent_id, c.depth, c.author, c.score, c.created_utc]])),
    {
      c1: ["t3_abc123", 0, "alice", 50, at("2025-12-02T18:05:00Z")],
      c2: ["t1_c1", 1, "op_user", 10, at("2025-12-02T18:10:00Z")],
      c3: ["t1_c2", 2, "carol", null, null],
      c4: ["t3_abc123", 0, "[deleted]", 1, null],
      c5: ["t3_abc123", 0, "mod_user", 5, null],
    }
  );
  assert.equal(byId.c1.body, "First paragraph with a [link](https://www.reddit.com/r/other/).\n\nSecond & last.");
  assert.equal(byId.c2.body, "> quoted\n\nreply **bold**");
  assert.equal(byId.c3.body, "- one\n- two\n\n```\nx = 1\n  y = 2\n```");
  assert.equal(byId.c4.body, "[deleted]");
  assert.equal(byId.c2.is_submitter, true);
  assert.equal(byId.c1.is_submitter, false);
  assert.equal(byId.c3.score_hidden, true);
  assert.equal(byId.c5.stickied, true);
  assert.equal(byId.c5.distinguished, "moderator");
  assert.equal(Core.summarizeBundle(bundle).comments, 5);
  assert.deepEqual(JSON.parse(JSON.stringify(bundle)), bundle);
});

test("visible mode (old Reddit): .thing.comment elements, nesting from the page structure", () => {
  const url = "https://old.reddit.com/r/test/comments/abc123/a_test_thread/";
  const bundle = capture(OLD_REDDIT, url);
  assert.deepEqual(Object.keys(bundle), BUNDLE_KEYS);
  assert.equal(bundle.client.mode, "visible");
  assert.equal(bundle.url, PAGE_URL, "canonical URL on www.reddit.com");
  assert.equal(bundle.stats.max_comments, 2000);
  const post = bundle.listings[0][0].data.children[0].data;
  assert.equal(post.title, "A test thread");
  assert.equal(post.selftext, "What do you *think*?");
  assert.equal(post.created_utc, 1764698400);
  assert.equal(post.score, 1000);
  assert.equal(post.url, "https://www.reddit.com/r/test/comments/abc123/a_test_thread/");

  const comments = commentsOf(bundle);
  assert.deepEqual(comments.map((c) => c.id), ["c1", "c2", "c4", "c5"], "the 'load more' stub is not a comment");
  const byId = Object.fromEntries(comments.map((c) => [c.id, c]));
  assert.deepEqual([byId.c1.parent_id, byId.c1.depth, byId.c1.score, byId.c1.created_utc], ["t3_abc123", 0, 50, at("2025-12-02T18:05:00Z")]);
  assert.equal(byId.c1.edited, at("2025-12-02T18:20:00Z"));
  assert.equal(byId.c1.body, "First!");
  assert.deepEqual([byId.c2.parent_id, byId.c2.depth, byId.c2.score, byId.c2.score_hidden, byId.c2.is_submitter], ["t1_c1", 1, null, true, true]);
  assert.equal(byId.c2.body, "Thanks https://example.com/x");
  assert.equal(byId.c2.edited, false);
  assert.deepEqual([byId.c4.author, byId.c4.body], ["[deleted]", "[deleted]"]);
  assert.deepEqual([byId.c5.distinguished, byId.c5.stickied, byId.c5.score], ["moderator", true, 5]);
});

test("visible mode: comment permalink pages set focus_comment_id; the page's ?sort= is recorded", () => {
  const focus = capture(NEW_REDDIT, "https://www.reddit.com/r/test/comments/abc123/comment/c2/?sort=top");
  assert.equal(focus.focus_comment_id, "c2");
  assert.equal(focus.sort, "top");
  assert.equal(focus.url, PAGE_URL);

  const shared = capture(NEW_REDDIT, PAGE_URL + "?sort=new", { requestedUrl: "https://www.reddit.com/r/test/s/AbC123" });
  assert.equal(shared.requested_url, "https://www.reddit.com/r/test/s/AbC123");
  assert.equal(shared.post_id, "abc123");
  assert.equal(shared.sort, "new");
});

test("visible mode: a page without a thread is an error", () => {
  assert.throws(() => capture("<html><body><p>Nothing here</p></body></html>"), (err) => err instanceof Core.CaptureError && /Couldn't find a Reddit thread/.test(err.message));
  // Reddit's block pages say why there's no thread.
  for (const page of ["<html><body><h1>Prove your humanity</h1><p>Complete the challenge below.</p></body></html>",
    "<html><body><p>You've been blocked by network security.</p></body></html>"]) {
    assert.throws(() => capture(page), (err) => err.code === "visible_failed" && err.message === Core.BLOCKED_MESSAGE);
  }
  assert.throws(() => Core.captureVisible({ pageUrl: PAGE_URL }), Core.CaptureError);
});

test("buildVisibleListing: nesting by parent_id, orphans at the top, duplicates dropped", () => {
  const [postListing, commentListing] = Core.buildVisibleListing({ id: "abc123", title: "T", score: "1,234" }, [
    { id: "a", parent_id: "t3_abc123", author: "x", body: "A", score: 3, depth: 0, created_utc: "2025-12-02T18:00:00Z" },
    { id: "b", parent_id: "t1_a", author: "y", body: "B", score: null, depth: 1, created_utc: 1764698400 },
    { id: "a", parent_id: "t3_abc123", author: "dupe", body: "again", depth: 0 },
    { id: "c", parent_id: "t1_zzz", body: "parent not on the page", depth: 4 },
    { id: "d", parent_id: "garbage", depth: 0 },
  ]);
  assert.equal(postListing.data.children[0].data.score, 1234);
  assert.equal(postListing.data.children[0].data.created_utc, null);
  const roots = commentListing.data.children.map((c) => c.data);
  assert.deepEqual(roots.map((c) => [c.id, c.parent_id]), [["a", "t3_abc123"], ["c", "t1_zzz"], ["d", "t3_abc123"]]);
  assert.equal(roots[0].author, "x");
  assert.equal(roots[0].created_utc, at("2025-12-02T18:00:00Z"));
  assert.equal(roots[0].replies.data.children[0].data.id, "b");
  assert.equal(roots[0].replies.data.children[0].data.created_utc, 1764698400);
  assert.equal(roots[1].author, "[deleted]");
  assert.equal(roots[2].replies, "");
});

test("parseTimestamp understands Reddit's timestamp formats", () => {
  assert.equal(Core.parseTimestamp("2025-12-02T18:00:00.000000+0000"), at("2025-12-02T18:00:00Z"));
  assert.equal(Core.parseTimestamp("2025-12-02T18:00:00+00:00"), at("2025-12-02T18:00:00Z"));
  assert.equal(Core.parseTimestamp("2025-12-02T18:00:00.123Z"), at("2025-12-02T18:00:00Z"));
  assert.equal(Core.parseTimestamp("1764698400000"), 1764698400);
  assert.equal(Core.parseTimestamp(1764698400), 1764698400);
  assert.equal(Core.parseTimestamp(""), null);
  assert.equal(Core.parseTimestamp("yesterday"), null);
});

test("htmlToMarkdown: Reddit-flavoured markdown from rendered comment HTML", () => {
  const md = (html) => Core.htmlToMarkdown(parseHTML("<div>" + html + "</div>").querySelector("div"), "https://www.reddit.com");
  assert.equal(md("<p>a <code>b()</code> <del>c</del> <sup>d</sup></p>"), "a `b()` ~~c~~ ^(d)");
  assert.equal(md("<h2>Title</h2><hr><ol><li>one</li><li><p>two</p></li></ol>"), "## Title\n\n---\n\n1. one\n2. two");
  assert.equal(md('<p>line one<br>line two</p><p><span class="md-spoiler-text">secret</span></p>'), "line one\nline two\n\n>!secret!<");
  assert.equal(md('<p><a href="#top">anchor</a> <a href="javascript:alert(1)">bad</a> <a href="/u/someone">u/someone</a></p>'), "anchor bad [u/someone](https://www.reddit.com/u/someone)");
  assert.equal(md('<p><img alt="emote" src="x.png"> <script>alert(1)</script><button>Reply</button></p>'), "emote");
  assert.equal(md("<table><thead><tr><th>A</th><th>B</th></tr></thead><tbody><tr><td>1</td><td>2</td></tr></tbody></table>"), "A | B\n--- | ---\n1 | 2");
  assert.equal(md("<pre><code>  indented\n\n\n  kept</code></pre>"), "```\n  indented\n\n\n  kept\n```");
  assert.equal(md("<blockquote><p>one</p><p>two</p></blockquote>"), "> one\n>\n> two");
  assert.equal(Core.htmlToMarkdown(null), "");
});
