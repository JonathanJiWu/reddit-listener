package app.redditlistener.data.api

import java.io.IOException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.flow.flowOn
import okhttp3.OkHttpClient

/** One server-sent event, as dispatched by [SseParser]. */
data class SseEvent(val id: String?, val event: String, val data: String)

/**
 * The text/event-stream format (WHATWG), line by line. Blank lines dispatch an event; `id`
 * persists across events as the last event id; `retry` sets the reconnect delay.
 */
class SseParser(private val onEvent: (SseEvent) -> Unit) {
    var lastEventId: String? = null
        private set
    var retryMs: Long? = null
        private set
    private var event = ""
    private val data = StringBuilder()
    private var hasData = false

    fun line(raw: String) {
        val line = raw.removeSuffix("\r")
        if (line.isEmpty()) {
            dispatch()
            return
        }
        if (line.startsWith(":")) return // a comment (keep-alive)
        val colon = line.indexOf(':')
        val field = if (colon < 0) line else line.substring(0, colon)
        var value = if (colon < 0) "" else line.substring(colon + 1)
        if (value.startsWith(" ")) value = value.substring(1)
        when (field) {
            "event" -> event = value
            "data" -> {
                if (hasData) data.append('\n')
                data.append(value)
                hasData = true
            }
            "id" -> if ('\u0000' !in value) lastEventId = value
            "retry" -> value.toLongOrNull()?.let { retryMs = it }
        }
    }

    private fun dispatch() {
        if (hasData) onEvent(SseEvent(lastEventId, event.ifEmpty { "message" }, data.toString()))
        event = ""
        data.setLength(0)
        hasData = false
    }
}

/** What happens to a job, as the app sees it. */
sealed interface JobEvent {
    data class Log(val line: LogLine) : JobEvent
    data class State(val job: Job) : JobEvent
    data object End : JobEvent
}

/** Turns the server's events into [JobEvent]s (unknown events are skipped). */
fun SseEvent.toJobEvent(): JobEvent? = when (event) {
    "log" -> JobEvent.Log(ApiJson.decodeFromString(LogLine.serializer(), data))
    "job" -> JobEvent.State(ApiJson.decodeFromString(Job.serializer(), data))
    "end" -> JobEvent.End
    else -> null
}

/**
 * Follows a job through `GET /api/v1/jobs/{id}/events`, reconnecting with Last-Event-ID (so no
 * log line is repeated or lost) until the server sends `end`. Gives up after [maxFailures]
 * connection failures in a row.
 */
class JobEvents(private val api: ListenerApi, private val client: OkHttpClient, private val maxFailures: Int = 8) {
    fun follow(jobId: String): Flow<JobEvent> = flow {
        var lastId: String? = null
        var failures = 0
        var retryMs = 2000L
        while (true) {
            currentCoroutineContext().ensureActive()
            var ended = false
            try {
                client.newCall(api.jobEventsRequest(jobId, lastId)).await().use { response ->
                    if (!response.isSuccessful) {
                        val text = runCatching { response.body.string() }.getOrDefault("")
                        val detail = runCatching { ApiJson.decodeFromString(ErrorBody.serializer(), text).detail }.getOrNull()
                        throw ApiException(response.code, detail?.ifBlank { null } ?: "The server answered ${response.code}.", text)
                    }
                    val pending = ArrayList<JobEvent>()
                    val parser = SseParser { event -> event.toJobEvent()?.let(pending::add) }
                    val source = response.body.source()
                    while (!ended) {
                        val line = source.readUtf8Line() ?: break
                        parser.line(line)
                        failures = 0
                        lastId = parser.lastEventId ?: lastId
                        parser.retryMs?.let { retryMs = it.coerceIn(500, 30_000) }
                        for (event in pending) {
                            emit(event)
                            if (event == JobEvent.End) ended = true
                        }
                        pending.clear()
                    }
                }
            } catch (e: ApiException) {
                throw e
            } catch (e: IOException) {
                failures += 1
                if (failures >= maxFailures) throw ApiException(0, "Lost the connection to the server while following the job.")
            }
            if (ended) return@flow
            delay(retryMs)
        }
    }.flowOn(Dispatchers.IO)
}
