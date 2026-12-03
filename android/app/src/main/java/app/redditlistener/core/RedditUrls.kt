package app.redditlistener.core

/**
 * Reddit thread links, recognized exactly as the server (listener/reddit/urls.py) and the capture
 * code (extension/lib/capture-core.js) recognize them. All three are tested against
 * contracts/reddit-urls.json and contracts/browse-targets.json.
 */
object RedditUrls {
    data class Link(
        val kind: Kind,
        val postId: String?,
        val commentId: String?,
        val subreddit: String?,
        /** The canonical https://www.reddit.com/... address, or the share link itself. */
        val url: String,
        /** /s/ share links can only be resolved by opening them in a browser. */
        val needsBrowser: Boolean = false,
        val sort: String? = null,
    ) {
        enum class Kind { THREAD, COMMENT, SHARE, SHORT }

        /** Where the thread itself lives (without the comment), when the id is known. */
        val threadUrl: String?
            get() = postId?.let { "https://www.reddit.com/" + (subreddit?.let { s -> "r/$s/" } ?: "") + "comments/$it/" }
    }

    data class BrowseTarget(val kind: Kind, val url: String) {
        enum class Kind { HOME, THREAD, SHARE, SUBREDDIT, USER, PAGE, SEARCH }
    }

    private val REDDIT_HOST = Regex("^(?:(?:www|old|new|np|m|i|amp|sh)\\.)?reddit\\.com$")
    private val SHORT_HOST = Regex("^(?:www\\.)?redd\\.it$")
    private val ID = Regex("^[a-z0-9]{1,13}$")
    private val SCHEME = Regex("^[a-z][a-z0-9+.-]*:", RegexOption.IGNORE_CASE)
    private val SUBREDDIT = Regex("^/?r/([A-Za-z0-9][A-Za-z0-9_]{1,20})/?$", RegexOption.IGNORE_CASE)
    private val USER = Regex("^/?(?:u|user)/([A-Za-z0-9_-]{3,20})/?$", RegexOption.IGNORE_CASE)
    private val JSON_SUFFIX = Regex("\\.json$", RegexOption.IGNORE_CASE)
    private val PROFILE_PREFIXES = setOf("r", "u", "user")
    private val KEPT_HOSTS = setOf("www.reddit.com", "old.reddit.com", "new.reddit.com", "np.reddit.com")

    /** The parts of a URL, split the way Python's urllib.parse.urlsplit splits them. */
    internal data class Parts(val scheme: String, val netloc: String, val path: String, val query: String) {
        val hostname: String?
            get() {
                val hostinfo = netloc.substringAfterLast('@')
                val host = if ('[' in hostinfo) hostinfo.substringAfter('[').substringBefore(']')
                else hostinfo.substringBefore(':')
                return host.lowercase().ifEmpty { null }
            }

        /** The port is malformed (not digits, or out of range): such a URL is rejected. */
        val badPort: Boolean
            get() {
                val hostinfo = netloc.substringAfterLast('@')
                val afterHost = if ('[' in hostinfo) hostinfo.substringAfter(']', "") else hostinfo
                if (':' !in afterHost) return false
                val port = afterHost.substringAfter(':')
                if (port.isEmpty()) return false
                if (!port.all { it in '0'..'9' }) return true
                return port.toBigInteger() > 65535.toBigInteger()
            }
    }

    internal fun split(text: String): Parts {
        var rest = text.filterNot { it == '\t' || it == '\r' || it == '\n' }
        var scheme = ""
        val colon = rest.indexOf(':')
        if (colon > 0 && SCHEME.containsMatchIn(rest.substring(0, colon + 1))) {
            scheme = rest.substring(0, colon).lowercase()
            rest = rest.substring(colon + 1)
        }
        var netloc = ""
        if (rest.startsWith("//")) {
            val end = rest.indexOfAny(charArrayOf('/', '?', '#'), 2).let { if (it < 0) rest.length else it }
            netloc = rest.substring(2, end)
            rest = rest.substring(end)
        }
        rest = rest.substringBefore('#')
        val path = rest.substringBefore('?')
        val query = if ('?' in rest) rest.substringAfter('?') else ""
        return Parts(scheme, netloc, path, query)
    }

    private fun toUrl(raw: String): Parts? {
        var text = raw.trim().trim('<', '>', '"', '\'')
        if (text.isEmpty()) return null
        text = when {
            text.startsWith("//") -> "https:$text"
            !SCHEME.containsMatchIn(text) -> "https://$text"
            else -> text
        }
        val parts = split(text)
        if (('[' in parts.netloc) != (']' in parts.netloc)) return null // "Invalid IPv6 URL"
        if (parts.badPort) return null
        if (parts.scheme != "http" && parts.scheme != "https") return null
        if (parts.hostname == null) return null
        return parts
    }

    /** A Reddit thread link's parts, or null if [raw] isn't a link to a Reddit thread. */
    fun parse(raw: String?): Link? {
        val parts = toUrl(raw ?: return null) ?: return null
        val host = parts.hostname ?: return null
        val segments = parts.path.ifEmpty { "/" }.split('/').filter { it.isNotEmpty() }.toMutableList()
        if (segments.isNotEmpty()) segments[segments.lastIndex] = segments.last().replace(JSON_SUFFIX, "")
        val query = parts.query.split('&').filter { it.isNotEmpty() }
            .associate { pair -> if ('=' in pair) pair.substringBefore('=') to pair.substringAfter('=') else pair to "" }
        val sort = query["sort"]?.ifEmpty { null }

        if (SHORT_HOST.matches(host)) {
            val pid = segments.firstOrNull()?.lowercase().orEmpty()
            if (segments.size != 1 || !ID.matches(pid)) return null
            return Link(Link.Kind.SHORT, pid, null, null, "https://www.reddit.com/comments/$pid/", sort = sort)
        }
        if (!REDDIT_HOST.matches(host)) return null

        // /r/{sub}/s/{code} and /u/{name}/s/{code}: share links.
        if (segments.size >= 4 && segments[0].lowercase() in PROFILE_PREFIXES && segments[2] == "s" && segments[3].isNotEmpty()) {
            val subreddit = if (segments[0].lowercase() == "r") segments[1] else null
            return Link(Link.Kind.SHARE, null, null, subreddit, "https://www.reddit.com/" + segments.joinToString("/"),
                needsBrowser = true)
        }
        if (segments.size >= 2 && segments[0].lowercase() == "gallery") {
            val pid = segments[1].lowercase()
            if (!ID.matches(pid)) return null
            return Link(Link.Kind.THREAD, pid, null, null, "https://www.reddit.com/comments/$pid/", sort = sort)
        }

        var subreddit: String? = null
        val rest: List<String> = when {
            segments.size >= 2 && segments[0].lowercase() == "comments" -> segments.drop(1)
            segments.size >= 4 && segments[0].lowercase() in PROFILE_PREFIXES && segments[2].lowercase() == "comments" -> {
                if (segments[0].lowercase() == "r") subreddit = segments[1]
                segments.drop(3)
            }
            else -> return null
        }
        val postId = rest[0].lowercase()
        if (!ID.matches(postId)) return null
        // After the id: [], [slug], [slug, comment], ["comment", comment], [slug, "comment", comment], ["_", comment].
        val after = rest.drop(1)
        val marker = after.indexOfFirst { it.lowercase() == "comment" }
        val candidate = if (marker >= 0) after.getOrNull(marker + 1) else after.getOrNull(1)
        val commentId = candidate?.lowercase()?.takeIf { ID.matches(it) }
        val canonical = "https://www.reddit.com/" + (subreddit?.let { "r/$it/" } ?: "") + "comments/$postId/"
        return if (commentId != null) {
            Link(Link.Kind.COMMENT, postId, commentId, subreddit, "${canonical}_/$commentId/", sort = sort)
        } else {
            Link(Link.Kind.THREAD, postId, null, subreddit, canonical, sort = sort)
        }
    }

    /** A thread or comment page that can be captured (share links resolve to one when opened). */
    fun isCapturable(url: String?): Boolean = parse(url)?.let { !it.needsBrowser && it.postId != null } ?: false

    /** Whether the in-app browser keeps this address (any Reddit page) instead of handing it to another app. */
    fun isRedditPage(url: String?): Boolean {
        val parts = toUrl(url ?: return false) ?: return false
        val host = parts.hostname ?: return false
        return REDDIT_HOST.matches(host) || SHORT_HOST.matches(host)
    }

    /** Where the address bar takes you: a thread, r/name, u/name, any Reddit page, or a search. */
    fun browseTarget(raw: String?): BrowseTarget {
        val text = (raw ?: "").split { it.isWhitespace() }.filter { it.isNotEmpty() }.joinToString(" ")
        if (text.isEmpty()) return BrowseTarget(BrowseTarget.Kind.HOME, "https://www.reddit.com/")
        parse(text)?.let { link ->
            return BrowseTarget(if (link.needsBrowser) BrowseTarget.Kind.SHARE else BrowseTarget.Kind.THREAD, link.url)
        }
        SUBREDDIT.matchEntire(text)?.let {
            return BrowseTarget(BrowseTarget.Kind.SUBREDDIT, "https://www.reddit.com/r/${it.groupValues[1]}/")
        }
        USER.matchEntire(text)?.let {
            return BrowseTarget(BrowseTarget.Kind.USER, "https://www.reddit.com/user/${it.groupValues[1]}/")
        }
        if (' ' !in text && '.' in text) {
            val parts = toUrl(text)
            val host = parts?.hostname.orEmpty()
            if (parts != null && REDDIT_HOST.matches(host)) {
                val kept = if (host in KEPT_HOSTS) host else "www.reddit.com"
                val query = if (parts.query.isNotEmpty()) "?${parts.query}" else ""
                return BrowseTarget(BrowseTarget.Kind.PAGE, "https://$kept${parts.path.ifEmpty { "/" }}$query")
            }
        }
        return BrowseTarget(BrowseTarget.Kind.SEARCH, "https://www.reddit.com/search/?q=" + quotePlus(text))
    }

    /** Python's urllib.parse.quote_plus: letters, digits and _.-~ stay, spaces become +. */
    internal fun quotePlus(text: String): String = buildString {
        for (byte in text.toByteArray(Charsets.UTF_8)) {
            val c = byte.toInt() and 0xff
            when {
                c == ' '.code -> append('+')
                c in 'a'.code..'z'.code || c in 'A'.code..'Z'.code || c in '0'.code..'9'.code ||
                    c == '_'.code || c == '.'.code || c == '-'.code || c == '~'.code -> append(c.toChar())
                else -> append('%').append("0123456789ABCDEF"[c shr 4]).append("0123456789ABCDEF"[c and 15])
            }
        }
    }

    private fun String.split(isSeparator: (Char) -> Boolean): List<String> {
        val out = mutableListOf<String>()
        val current = StringBuilder()
        for (ch in this) {
            if (isSeparator(ch)) {
                out += current.toString()
                current.clear()
            } else {
                current.append(ch)
            }
        }
        out += current.toString()
        return out
    }
}
