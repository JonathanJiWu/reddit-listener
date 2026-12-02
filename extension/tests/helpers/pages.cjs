"use strict";
/* Reddit thread pages for the visible-mode tests (see mini-dom.cjs for the parser). */

// Shaped like the new-Reddit (shreddit) markup: custom elements with the data in attributes.
const NEW_REDDIT = `<!doctype html>
<html><head><title>A test thread : r/test</title></head><body>
<shreddit-app><main>
<shreddit-post id="t3_abc123" permalink="/r/test/comments/abc123/a_test_thread/"
    content-href="https://www.reddit.com/r/test/comments/abc123/a_test_thread/" comment-count="42"
    created-timestamp="2025-12-02T18:00:00.000000+0000" post-title="A test thread" post-type="text"
    score="1000" author="op_user" subreddit-prefixed-name="r/test" domain="self.test">
  <h1 slot="title" id="post-title-t3_abc123">A test thread</h1>
  <div slot="text-body"><div class="md"><p>What do you <em>think</em>?</p></div></div>
  <button>Share</button>
</shreddit-post>
<shreddit-comment-tree>
  <!--?lit$1234$-->
  <shreddit-comment thingid="t1_c1" depth="0" author="alice" score="50" permalink="/r/test/comments/abc123/comment/c1/" postid="t3_abc123">
    <div slot="commentMeta"><faceplate-timeago ts="2025-12-02T18:05:00.000Z"><time datetime="2025-12-02T18:05:00.000Z">1 hr. ago</time></faceplate-timeago></div>
    <div slot="comment" id="t1_c1-comment-rtjson-content">
      <p>First paragraph with a <a href="/r/other/">link</a>.</p>
      <p>Second &amp; last.</p>
    </div>
    <shreddit-comment thingid="t1_c2" depth="1" parentid="t1_c1" author="op_user" score="10" permalink="/r/test/comments/abc123/comment/c2/">
      <div slot="commentMeta"><faceplate-timeago ts="2025-12-02T18:10:00.000Z"></faceplate-timeago></div>
      <div slot="comment"><blockquote><p>quoted</p></blockquote><p>reply <strong>bold</strong></p></div>
      <shreddit-comment thingid="t1_c3" depth="2" parentid="t1_c2" author="carol" permalink="/r/test/comments/abc123/comment/c3/">
        <div slot="comment"><ul><li>one</li><li>two</li></ul><pre><code>x = 1
  y = 2</code></pre></div>
      </shreddit-comment>
    </shreddit-comment>
  </shreddit-comment>
  <shreddit-comment thingid="t1_c4" depth="0" author="[deleted]" score="1" permalink="/r/test/comments/abc123/comment/c4/"></shreddit-comment>
  <shreddit-comment thingid="t1_c5" depth="0" author="mod_user" score="5" stickied distinguished="moderator">
    <div slot="comment"><p>Please be civil.</p></div>
  </shreddit-comment>
</shreddit-comment-tree>
</main></shreddit-app>
</body></html>`;

// Shaped like old.reddit.com: .thing elements with data-* attributes, replies nested in .child.
const OLD_REDDIT = `<html><body><div class="content" role="main">
<div id="siteTable" class="sitetable linklisting">
  <div class=" thing id-t3_abc123 odd link self" data-fullname="t3_abc123" data-author="op_user" data-subreddit="test"
      data-score="1000" data-comments-count="42" data-timestamp="1764698400000"
      data-permalink="/r/test/comments/abc123/a_test_thread/" data-url="/r/test/comments/abc123/a_test_thread/">
    <div class="entry unvoted">
      <p class="title"><a class="title may-blank" href="/r/test/comments/abc123/a_test_thread/">A test thread</a></p>
      <div class="expando"><form class="usertext"><div class="usertext-body may-blank-within md-container"><div class="md"><p>What do you <em>think</em>?</p></div></div></form></div>
    </div>
  </div>
</div>
<div class="commentarea"><div class="sitetable nestedlisting">
  <div class=" thing id-t1_c1 noncollapsed comment" data-fullname="t1_c1" data-author="alice" data-permalink="/r/test/comments/abc123/a_test_thread/c1/">
    <div class="entry unvoted">
      <p class="tagline">
        <a href="https://old.reddit.com/user/alice" class="author may-blank">alice</a>
        <span class="score dislikes" title="49">49 points</span><span class="score unvoted" title="50">50 points</span><span class="score likes" title="51">51 points</span>
        <time title="Tue Dec 2 18:05:00 2025 UTC" datetime="2025-12-02T18:05:00+00:00" class="live-timestamp">1 hour ago</time>
        <time class="edited-timestamp" title="last edited" datetime="2025-12-02T18:20:00+00:00">*</time>
      </p>
      <form class="usertext"><div class="usertext-body may-blank-within md-container"><div class="md"><p>First!</p></div></div></form>
    </div>
    <div class="child"><div class="sitetable listing">
      <div class=" thing id-t1_c2 noncollapsed comment" data-fullname="t1_c2" data-author="op_user" data-permalink="/r/test/comments/abc123/a_test_thread/c2/">
        <div class="entry unvoted">
          <p class="tagline"><a class="author submitter may-blank">op_user</a><span class="score-hidden">[score hidden]</span><time datetime="2025-12-02T18:10:00+00:00" class="live-timestamp">1 hour ago</time></p>
          <form class="usertext"><div class="usertext-body"><div class="md"><p>Thanks <a href="https://example.com/x">https://example.com/x</a></p></div></div></form>
        </div>
      </div>
      <div class=" thing id-t1_more1 morechildren" data-fullname="t1_more1"><div class="entry"><span class="morecomments"><a>load more comments (12 replies)</a></span></div></div>
    </div></div>
  </div>
  <div class=" thing id-t1_c4 noncollapsed deleted comment" data-fullname="t1_c4">
    <div class="entry unvoted"><p class="tagline"><span class="author">[deleted]</span></p></div>
  </div>
  <div class=" thing id-t1_c5 stickied comment" data-fullname="t1_c5" data-author="mod_user">
    <div class="entry"><p class="tagline"><a class="author moderator">mod_user</a><span class="score unvoted" title="5">5 points</span></p>
      <form class="usertext"><div class="usertext-body"><div class="md"><p>Please be civil.</p></div></div></form></div>
  </div>
</div></div>
</div></body></html>`;

module.exports = { NEW_REDDIT, OLD_REDDIT };
