package app.redditlistener.data.api

import java.io.File
import java.io.IOException
import java.net.ConnectException
import java.net.SocketTimeoutException
import java.net.UnknownHostException
import kotlin.coroutines.resumeWithException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext
import kotlinx.serialization.KSerializer
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.serializer
import okhttp3.Call
import okhttp3.Callback
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody
import okhttp3.RequestBody.Companion.asRequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response

/** Where the paired server is, and this phone's token for it. */
data class Credentials(val baseUrl: HttpUrl, val token: String)

/**
 * An API call that failed. [message] is ready to show: the server's own `detail`, or what went
 * wrong reaching it. [status] is the HTTP status, or 0 when the server couldn't be reached.
 */
class ApiException(val status: Int, message: String, val body: String? = null) : IOException(message) {
    val unreachable: Boolean get() = status == 0
}

/** An edit is saved, or the digest moved on elsewhere first (HTTP 409). */
sealed interface EditOutcome {
    data class Saved(val response: EditResponse) : EditOutcome
    data class Conflict(val conflict: EditConflict) : EditOutcome
}

/**
 * API v1 of the Listener server (listener/web/api.py): one suspend function per endpoint.
 *
 * [credentials] is read on every call, so pairing or unpairing takes effect at once; a 401 calls
 * [onUnauthorized] (the device was removed on the server) before the error is thrown.
 */
class ListenerApi(
    private val client: OkHttpClient,
    private val credentials: () -> Credentials?,
    private val onUnauthorized: (String) -> Unit = {},
) {
    private val jsonType = "application/json; charset=utf-8".toMediaType()

    // ------------------------------------------------------------------- pairing
    /** Unauthenticated: is there a Listener server at [baseUrl]? */
    suspend fun info(baseUrl: HttpUrl): ServerInfo =
        decode(execute(Request.Builder().url(baseUrl.api("info")).build(), base = baseUrl, authenticated = false))

    suspend fun pair(baseUrl: HttpUrl, request: PairRequest): PairResponse {
        val http = Request.Builder().url(baseUrl.api("pair")).post(body(request)).build()
        return decode(execute(http, base = baseUrl, authenticated = false))
    }

    suspend fun me(): MeResponse = get("me")
    suspend fun unpair() = send("unpair", "POST", ByteArray(0).toRequestBody(null))
    suspend fun devices(): DeviceList = get("devices")
    suspend fun removeDevice(id: String) = send("devices/$id", "DELETE")

    // -------------------------------------------------------------------- browse
    suspend fun browse(): BrowseStart = get("browse")
    suspend fun setFavorites(names: List<String>): BrowseStart = call("browse/favorites", "PUT", body(FavoritesBody(names)))

    // ------------------------------------------------------- links and captures
    suspend fun checkLink(url: String): LinkCheck = call("links", "POST", body(LinkBody(url)))

    /** Uploads a capture bundle; [gzipped] files are sent with Content-Encoding: gzip. */
    suspend fun uploadCapture(file: File, gzipped: Boolean): CaptureResult {
        val creds = requireCredentials()
        val request = Request.Builder().url(creds.baseUrl.api("captures"))
            .post(file.asRequestBody(jsonType))
            .apply { if (gzipped) header("Content-Encoding", "gzip") }
            .build()
        return decode(execute(request, base = creds.baseUrl))
    }

    suspend fun snapshot(id: String): Snapshot = get("snapshots/$id")
    suspend fun estimate(snapshotId: String, options: DigestOptions): Estimate =
        call("snapshots/$snapshotId/estimate", "POST", body(OptionsBody(options)))

    suspend fun startDigest(snapshotId: String, options: DigestOptions): Job =
        call<JobEnvelope>("snapshots/$snapshotId/digests", "POST", body(OptionsBody(options))).job

    suspend fun deleteThread(threadId: String) = send("threads/$threadId", "DELETE")

    // ---------------------------------------------------------------------- jobs
    suspend fun jobs(active: Boolean = false, limit: Int = 30): List<Job> =
        get<JobList>("jobs", "active" to active.toString(), "limit" to limit.toString()).jobs

    suspend fun job(id: String, after: Long = 0): JobDetail = get("jobs/$id", "after" to after.toString())
    suspend fun cancelJob(id: String): Job = call<JobEnvelope>("jobs/$id/cancel", "POST", emptyJson()).job
    suspend fun retryJob(id: String): Job = call<JobEnvelope>("jobs/$id/retry", "POST", emptyJson()).job

    /** The request for a job's server-sent events (see [JobEvents]). */
    fun jobEventsRequest(id: String, lastEventId: String?): Request {
        val creds = requireCredentialsNow()
        return Request.Builder().url(creds.baseUrl.api("jobs/$id/events"))
            .header("Authorization", "Bearer ${creds.token}")
            .header("Accept", "text/event-stream")
            .apply { if (lastEventId != null) header("Last-Event-ID", lastEventId) }
            .build()
    }

    // ------------------------------------------------------------------- library
    suspend fun library(query: String = ""): Library = get("library", "q" to query)

    // ------------------------------------------------------------------- digests
    suspend fun digest(id: String, version: Int? = null): Digest =
        get("digests/$id", *listOfNotNull(version?.let { "version" to it.toString() }).toTypedArray())

    suspend fun edit(id: String, request: EditRequest): EditOutcome {
        val creds = requireCredentials()
        val http = Request.Builder().url(creds.baseUrl.api("digests/$id/edits")).post(body(request)).build()
        return try {
            EditOutcome.Saved(decode(execute(http, base = creds.baseUrl)))
        } catch (e: ApiException) {
            if (e.status != 409 || e.body == null) throw e
            EditOutcome.Conflict(ApiJson.decodeFromString(EditConflict.serializer(), e.body))
        }
    }

    suspend fun rewrite(id: String, sectionId: String, instruction: String): Job =
        call<JobEnvelope>("digests/$id/rewrite", "POST", body(RewriteRequest(sectionId, instruction))).job

    suspend fun rebuildScript(id: String): Job = call<JobEnvelope>("digests/$id/script", "POST", emptyJson()).job
    suspend fun makeAudio(id: String, approve: Boolean): Job =
        call<JobEnvelope>("digests/$id/audio", "POST", body(AudioRequest(approve))).job

    suspend fun versions(id: String): List<DigestVersion> = get<VersionList>("digests/$id/versions").versions
    suspend fun restore(id: String, version: Int): Digest =
        call<DigestEnvelope>("digests/$id/restore", "POST", body(RestoreRequest(version))).digest

    suspend fun deleteDigest(id: String) = send("digests/$id", "DELETE")

    suspend fun exportMarkdown(id: String, version: Int? = null): String {
        val creds = requireCredentials()
        val url = creds.baseUrl.api("digests/$id/export.md").newBuilder()
            .apply { if (version != null) addQueryParameter("version", version.toString()) }.build()
        return execute(Request.Builder().url(url).build(), base = creds.baseUrl)
    }

    // ------------------------------------------------------------------ episodes
    suspend fun episode(id: String): Episode = get("episodes/$id")
    suspend fun progress(id: String): Progress = get("episodes/$id/progress")
    suspend fun saveProgress(id: String, positionS: Double, finished: Boolean): Progress =
        call("episodes/$id/progress", "PUT", body(ProgressBody(positionS, finished)))

    suspend fun setInFeed(id: String, inFeed: Boolean): EpisodeSummary = call("episodes/$id/feed", "POST", body(FeedBody(inFeed)))
    suspend fun deleteEpisode(id: String) = send("episodes/$id", "DELETE")

    /** The MP3's address (the app's HTTP client adds the token, for streaming and downloads). */
    fun audioUrl(episodeId: String): HttpUrl = requireCredentialsNow().baseUrl.api("episodes/$episodeId/audio")

    // ------------------------------------------------------------------ settings
    suspend fun settings(): ServerSettings = get("settings")
    suspend fun updateSettings(values: JsonObject): ServerSettings =
        call("settings", "PATCH", ApiJson.encodeToString(JsonElement.serializer(), values).toRequestBody(jsonType))

    suspend fun installVoiceModel(quality: String): Job =
        call<JobEnvelope>("settings/voice-model", "POST", body(VoiceModelRequest(quality))).job

    /** A few seconds of [voice] as WAV, to try it before choosing it. */
    suspend fun voicePreview(voice: String, speed: Double, engine: String = ""): ByteArray {
        val creds = requireCredentials()
        val url = creds.baseUrl.api("settings/voice-preview").newBuilder()
            .addQueryParameter("voice", voice)
            .addQueryParameter("speed", speed.toString())
            .apply { if (engine.isNotEmpty()) addQueryParameter("engine", engine) }
            .build()
        return executeBytes(Request.Builder().url(url).build(), base = creds.baseUrl)
    }

    /** A page of the web app on the paired server, e.g. a digest's `web_path`. */
    fun webUrl(path: String): String? = credentials()?.baseUrl?.resolve(path)?.toString()

    // ------------------------------------------------------------------- plumbing
    private suspend inline fun <reified T> get(path: String, vararg query: Pair<String, String>): T {
        val creds = requireCredentials()
        val url = creds.baseUrl.api(path).newBuilder().apply {
            for ((k, v) in query) if (v.isNotEmpty()) addQueryParameter(k, v)
        }.build()
        return decode(execute(Request.Builder().url(url).build(), base = creds.baseUrl))
    }

    private suspend inline fun <reified T> call(path: String, method: String, body: RequestBody): T {
        val creds = requireCredentials()
        return decode(execute(Request.Builder().url(creds.baseUrl.api(path)).method(method, body).build(), base = creds.baseUrl))
    }

    private suspend fun send(path: String, method: String, body: RequestBody? = null) {
        val creds = requireCredentials()
        execute(Request.Builder().url(creds.baseUrl.api(path)).method(method, body).build(), base = creds.baseUrl)
    }

    private inline fun <reified T> body(value: T): RequestBody =
        ApiJson.encodeToString(serializer<T>(), value).toRequestBody(jsonType)

    private fun emptyJson(): RequestBody = "{}".toRequestBody(jsonType)

    private inline fun <reified T> decode(text: String): T = decode(serializer<T>(), text)

    private fun <T> decode(serializer: KSerializer<T>, text: String): T = try {
        ApiJson.decodeFromString(serializer, text)
    } catch (e: IllegalArgumentException) {
        throw ApiException(-1, "The server sent an answer this app doesn't understand. Are the app and the server " +
            "the same version?", text)
    }

    private fun requireCredentialsNow(): Credentials =
        credentials() ?: throw ApiException(401, "This phone isn't paired with a Listener server yet.")

    private suspend fun requireCredentials(): Credentials = requireCredentialsNow()

    /** Sends the request (with the token unless [authenticated] is false) and returns the body text. */
    private suspend fun execute(request: Request, base: HttpUrl, authenticated: Boolean = true): String =
        executeBytes(request, base, authenticated).decodeToString()

    private suspend fun executeBytes(request: Request, base: HttpUrl, authenticated: Boolean = true): ByteArray {
        val authed = if (authenticated) {
            request.newBuilder().header("Authorization", "Bearer ${requireCredentialsNow().token}").build()
        } else request
        val response = try {
            client.newCall(authed).await()
        } catch (e: IOException) {
            throw unreachable(base, e)
        }
        return withContext(Dispatchers.IO) {
            response.use {
                val bytes = try {
                    it.body.bytes()
                } catch (e: IOException) {
                    throw unreachable(base, e)
                }
                if (!it.isSuccessful) {
                    val text = bytes.decodeToString()
                    val detail = runCatching { ApiJson.decodeFromString(ErrorBody.serializer(), text).detail }.getOrNull()
                        ?.takeIf { d -> d.isNotBlank() }
                        ?: "The server answered ${it.code}${it.message.takeIf { m -> m.isNotBlank() }?.let { m -> " ($m)" } ?: ""}."
                    if (it.code == 401 && authenticated) onUnauthorized(detail)
                    throw ApiException(it.code, detail, text)
                }
                bytes
            }
        }
    }

    companion object {
        private val SCHEME_PREFIX = Regex("^[a-zA-Z][a-zA-Z0-9+.-]*://")

        /** A server address as typed by a person: "192.168.1.20:8000" → http://192.168.1.20:8000/. */
        fun parseServerUrl(raw: String): HttpUrl? {
            var text = raw.trim()
            if (text.isEmpty()) return null
            if (!SCHEME_PREFIX.containsMatchIn(text)) text = "http://$text"
            val url = text.toHttpUrlOrNull() ?: return null
            if (url.host.isEmpty()) return null
            // Keep a path prefix (a server behind a reverse proxy at /listener) but drop the rest.
            val path = url.encodedPath.trimEnd('/')
            return url.newBuilder().query(null).fragment(null).encodedPath("$path/").build()
        }

        fun unreachable(base: HttpUrl, e: IOException): ApiException {
            val where = base.toString().trimEnd('/')
            val message = when (e) {
                is UnknownHostException -> "Can't find $where. Check the address in Settings."
                is ConnectException -> "Can't reach the Listener server at $where. Is it running, and is this " +
                    "phone on the same network (Wi-Fi or Tailscale)?"
                is SocketTimeoutException -> "The Listener server at $where took too long to answer."
                else -> "Lost the connection to the Listener server at $where (${e.message ?: e.javaClass.simpleName})."
            }
            return ApiException(0, message)
        }
    }
}

/** API paths hang off the server's base address, which may include a path prefix. */
internal fun HttpUrl.api(path: String): HttpUrl = resolve("api/v1/$path")!!

/** Runs the call on OkHttp's dispatcher and cancels it if the coroutine is cancelled. */
suspend fun Call.await(): Response = suspendCancellableCoroutine { continuation ->
    continuation.invokeOnCancellation { cancel() }
    enqueue(object : Callback {
        override fun onFailure(call: Call, e: IOException) {
            if (continuation.isActive) continuation.resumeWithException(e)
        }

        override fun onResponse(call: Call, response: Response) {
            continuation.resume(response) { _, value, _ -> value.close() }
        }
    })
}
