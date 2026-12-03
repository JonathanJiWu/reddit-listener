package app.redditlistener.core

import app.redditlistener.Contracts
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.boolean
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class RedditUrlsTest {
    private fun JsonObject.str(key: String): String? = get(key)?.takeUnless { it is JsonNull }?.jsonPrimitive?.contentOrNull

    @Test
    fun `accepts the shared thread links the same way as the server and the extension`() {
        val vectors = Contracts.json("reddit-urls.json")
        val accept = vectors.getValue("accept").jsonArray
        assertTrue(accept.size > 20)
        for (element in accept) {
            val case = element.jsonObject
            val url = case.str("url")!!
            val link = RedditUrls.parse(url)
            assertNotNull("should accept: $url", link)
            link!!
            assertEquals("post_id of $url", case.str("post_id"), link.postId)
            assertEquals("comment_id of $url", case.str("comment_id"), link.commentId)
            assertEquals("subreddit of $url", case.str("subreddit"), link.subreddit)
            assertEquals("share of $url", case.getValue("share").jsonPrimitive.boolean, link.needsBrowser)
        }
    }

    @Test
    fun `rejects the shared non-thread links`() {
        for (element in Contracts.json("reddit-urls.json").getValue("reject").jsonArray) {
            val url = element.jsonPrimitive.content
            assertNull("should reject: '$url'", RedditUrls.parse(url))
        }
    }

    @Test
    fun `the address bar goes where the web Browse page goes`() {
        for (element in Contracts.json("browse-targets.json").getValue("cases").jsonArray) {
            val case = element.jsonObject
            val input = case.str("input")!!
            val target = RedditUrls.browseTarget(input)
            assertEquals("kind for '$input'", case.str("kind"), target.kind.name.lowercase())
            assertEquals("url for '$input'", case.str("url"), target.url)
        }
    }

    @Test
    fun `canonical urls and capturable pages`() {
        val comment = RedditUrls.parse("https://old.reddit.com/r/Sub/comments/ABC123/slug/DEF456/?context=3")!!
        assertEquals(RedditUrls.Link.Kind.COMMENT, comment.kind)
        assertEquals("https://www.reddit.com/r/Sub/comments/abc123/_/def456/", comment.url)
        assertEquals("https://www.reddit.com/r/Sub/comments/abc123/", comment.threadUrl)
        assertTrue(RedditUrls.isCapturable("https://www.reddit.com/r/sub/comments/abc123/slug/"))
        assertFalse(RedditUrls.isCapturable("https://www.reddit.com/r/sub/s/AbCdEf123"))
        assertFalse(RedditUrls.isCapturable("https://www.reddit.com/r/sub/"))
        assertTrue(RedditUrls.isRedditPage("https://www.reddit.com/r/sub/"))
        assertTrue(RedditUrls.isRedditPage("https://redd.it/abc123"))
        assertFalse(RedditUrls.isRedditPage("https://www.reddit.com.evil.example/"))
        assertFalse(RedditUrls.isRedditPage("https://i.redd.it/picture.jpg"))
        assertEquals("top", RedditUrls.parse("https://www.reddit.com/r/s/comments/abc123/?sort=top")!!.sort)
    }

    @Test
    fun `urls split the way python splits them`() {
        assertNull(RedditUrls.parse("https://www.reddit.com:99999/comments/abc123/"))
        assertNull(RedditUrls.parse("https://www.reddit.com:8x/comments/abc123/"))
        assertNull(RedditUrls.parse("https://[www.reddit.com/comments/abc123/"))
        assertNotNull(RedditUrls.parse("https://user:pw@www.reddit.com:443/comments/abc123/"))
        assertNotNull(RedditUrls.parse("<https://www.reddit.com/comments/abc123/>"))
        assertEquals("caf%C3%A9+%2A~", RedditUrls.quotePlus("café *~"))
    }
}
