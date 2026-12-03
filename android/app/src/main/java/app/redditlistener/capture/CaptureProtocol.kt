package app.redditlistener.capture

import java.io.Writer
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.int
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.long
import kotlinx.serialization.json.put

/** A message from the capture runner (assets/capture/android-runner.js) in the page. */
sealed interface RunnerMessage {
    data class Progress(val phase: String, val comments: Int, val requests: Int, val message: String) : RunnerMessage
    data object Heartbeat : RunnerMessage
    data class ResultStart(val chunks: Int, val length: Long) : RunnerMessage
    data class ResultChunk(val index: Int, val data: String) : RunnerMessage
    data object ResultEnd : RunnerMessage
    data class Failure(val error: String, val code: String?) : RunnerMessage
}

/** Options for one capture, as the runner's start() takes them. */
data class CaptureOptions(
    val captureId: String,
    val requestedUrl: String,
    val mode: String,
    /** 0: no cap. */
    val maxComments: Int,
    val delayMs: Int,
    val version: String,
)

object CaptureProtocol {
    private val json = Json { ignoreUnknownKeys = true }

    /** The message, or null if it isn't for [captureId] or isn't one of the runner's messages. */
    fun parse(text: String, captureId: String): RunnerMessage? {
        val obj = runCatching { json.parseToJsonElement(text).jsonObject }.getOrNull() ?: return null
        if (obj.str("captureId") != captureId) return null
        return runCatching {
            when (obj.str("type")) {
                "progress" -> RunnerMessage.Progress(
                    phase = obj.str("phase").orEmpty(),
                    comments = obj["comments"]?.jsonPrimitive?.intOrNull ?: 0,
                    requests = obj["requests"]?.jsonPrimitive?.intOrNull ?: 0,
                    message = obj.str("message").orEmpty(),
                )
                "heartbeat" -> RunnerMessage.Heartbeat
                "result-start" -> RunnerMessage.ResultStart(obj.getValue("chunks").jsonPrimitive.int, obj.getValue("length").jsonPrimitive.long)
                "result-chunk" -> RunnerMessage.ResultChunk(obj.getValue("index").jsonPrimitive.int, obj.str("data") ?: return null)
                "result-end" -> RunnerMessage.ResultEnd
                "error" -> RunnerMessage.Failure(obj.str("error") ?: "The capture failed.", obj.str("code"))
                else -> null
            }
        }.getOrNull()
    }

    fun ack(captureId: String, index: Int): String = buildJsonObject {
        put("captureId", captureId)
        put("type", "ack")
        put("index", index)
    }.toString()

    fun cancel(captureId: String): String = buildJsonObject {
        put("captureId", captureId)
        put("type", "cancel")
    }.toString()

    fun optionsJson(options: CaptureOptions): String = buildJsonObject {
        put("captureId", options.captureId)
        put("requestedUrl", options.requestedUrl)
        put("mode", options.mode)
        put("maxComments", if (options.maxComments > 0) JsonPrimitive(options.maxComments) else JsonNull)
        put("delayMs", options.delayMs)
        put("version", options.version)
    }.toString()

    /**
     * The script the WebView evaluates: the capture core and the runner, each in a private scope
     * (their `globalThis` is a local object, so nothing is added to Reddit's page), then start().
     * It evaluates to "started", or "no-bridge" if the page has no RedditListenerBridge.
     */
    fun startScript(core: String, runner: String, options: CaptureOptions): String = """
        (function () {
          "use strict";
          if (!window.$BRIDGE) return "no-bridge";
          var scope = {};
          (function (globalThis, module) {
        $core
          })(scope, undefined);
          (function (globalThis, module) {
        $runner
          })(scope, undefined);
          var runner = scope.RedditListenerAndroid.createRunner({
            Core: scope.RedditListenerCapture,
            bridge: window.$BRIDGE,
            fetch: function (url, init) { return window.fetch(url, init); },
            setTimeout: function (fn, ms) { return window.setTimeout(fn, ms); },
            clearTimeout: function (t) { window.clearTimeout(t); },
            setInterval: function (fn, ms) { return window.setInterval(fn, ms); },
            clearInterval: function (t) { window.clearInterval(t); },
            now: function () { return Date.now(); },
            document: document,
            location: window.location
          });
          runner.start(${optionsJson(options)});
          return "started";
        })();
    """.trimIndent()

    const val BRIDGE = "RedditListenerBridge"

    private fun JsonObject.str(key: String): String? = (get(key) as? JsonElement)?.let {
        if (it is JsonNull) null else it.jsonPrimitive.contentOrNull
    }
}

/** A problem with the chunks the runner sent (out of order, wrong count or length). */
class BundleError(message: String) : Exception(message)

/**
 * Writes a bundle as its chunks arrive, checking them against `result-start`: the chunks must come
 * in order and add up to the announced length.
 */
class BundleWriter(private val out: Writer) {
    private var expectedChunks = -1
    private var expectedLength = -1L
    private var nextIndex = 0
    private var written = 0L

    fun start(message: RunnerMessage.ResultStart) {
        if (expectedChunks >= 0) throw BundleError("The capture started twice.")
        if (message.chunks < 1 || message.length < 0) throw BundleError("The capture announced an empty result.")
        expectedChunks = message.chunks
        expectedLength = message.length
    }

    fun chunk(message: RunnerMessage.ResultChunk) {
        if (expectedChunks < 0) throw BundleError("A part of the capture arrived before its start.")
        if (message.index != nextIndex) throw BundleError("Part ${message.index + 1} of the capture arrived out of order.")
        if (message.index >= expectedChunks) throw BundleError("The capture sent more parts than it announced.")
        written += message.data.length
        if (written > expectedLength) throw BundleError("The capture is longer than it announced.")
        out.write(message.data)
        nextIndex += 1
    }

    /** Closes the output; throws if anything is missing. */
    fun finish() {
        out.close()
        if (nextIndex != expectedChunks || written != expectedLength) {
            throw BundleError("The capture arrived incomplete ($nextIndex of $expectedChunks parts).")
        }
    }
}
