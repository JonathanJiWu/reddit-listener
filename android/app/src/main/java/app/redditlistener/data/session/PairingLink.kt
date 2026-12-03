package app.redditlistener.data.session

import okhttp3.HttpUrl.Companion.toHttpUrlOrNull

/** What the server's pairing QR code holds: redditlistener://pair?server=…&code=… */
data class PairingLink(val server: String, val code: String) {
    companion object {
        const val SCHEME = "redditlistener"

        /** The link's server and code, or null if [raw] isn't a pairing link. */
        fun parse(raw: String?): PairingLink? {
            val text = raw?.trim() ?: return null
            if (!text.startsWith("$SCHEME://", ignoreCase = true)) return null
            // Reuse OkHttp's URL parser for the query: only the scheme differs from http.
            val url = ("http://" + text.substringAfter("://")).toHttpUrlOrNull() ?: return null
            if (url.host != "pair") return null
            val server = url.queryParameter("server")?.trim().orEmpty()
            val code = cleanCode(url.queryParameter("code"))
            if (server.isEmpty() || code.length != CODE_LENGTH) return null
            return PairingLink(server, code)
        }

        const val CODE_LENGTH = 8

        /** The digits of a code as typed or read ("1234 5678" → "12345678"). */
        fun cleanCode(raw: String?): String = raw.orEmpty().filter { it in '0'..'9' }
    }
}
