package app.redditlistener.capture

import android.content.Context
import android.net.Uri
import android.os.Handler
import android.os.Looper
import android.webkit.WebView
import androidx.webkit.JavaScriptReplyProxy
import androidx.webkit.WebViewCompat
import androidx.webkit.WebViewFeature
import app.redditlistener.AppContainer
import app.redditlistener.BuildConfig
import app.redditlistener.core.RedditUrls
import app.redditlistener.data.api.ApiException
import app.redditlistener.data.api.CaptureResult
import java.io.File
import java.io.FileOutputStream
import java.io.OutputStreamWriter
import java.util.UUID
import java.util.concurrent.Executors
import java.util.zip.GZIPOutputStream
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive

sealed interface CaptureState {
    data object Idle : CaptureState
    data class Running(val url: String, val comments: Int, val message: String, val uploading: Boolean = false) : CaptureState
    data class Saved(val result: CaptureResult) : CaptureState
    data class Failed(val message: String, val refused: Boolean = false, val cancelled: Boolean = false) : CaptureState
}

/**
 * Captures the thread on screen in the in-app browser, the way the extension captures a tab: the
 * shared capture core runs in the page with your Reddit session, and the bundle streams back
 * through a WebMessageListener that only reddit.com main frames can reach. Chunks are written,
 * off the UI thread, straight into a gzip file, which is then uploaded to the server.
 */
class BrowserCapture(private val context: Context, private val container: AppContainer) {
    private val _state = MutableStateFlow<CaptureState>(CaptureState.Idle)
    val state: StateFlow<CaptureState> = _state.asStateFlow()

    private val io = Executors.newSingleThreadExecutor()
    private val main = Handler(Looper.getMainLooper())
    private var active: Active? = null

    private class Active(val id: String, val url: String, val file: File, val writer: BundleWriter) {
        val postId: String? = RedditUrls.parse(url)?.postId
        var reply: JavaScriptReplyProxy? = null
        var uploading = false
        var lastHeardAt = System.currentTimeMillis()
    }

    private val scripts by lazy {
        fun asset(name: String) = context.assets.open("capture/$name").bufferedReader().use { it.readText() }
        Scripts(asset("start.js"), asset("capture-core.js"), asset("android-runner.js"))
    }

    private class Scripts(val template: String, val core: String, val runner: String)

    val busy: Boolean get() = active != null

    /** Adds the message bridge to [webView]; false if this WebView is too old to support it. */
    fun install(webView: WebView): Boolean {
        if (!WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER)) return false
        WebViewCompat.addWebMessageListener(webView, CaptureProtocol.BRIDGE, ALLOWED_ORIGINS) { _, message, origin, isMainFrame, reply ->
            onMessage(message.data, origin, isMainFrame, reply)
        }
        return true
    }

    /** Captures the thread [webView] shows. [mode] overrides the capture mode from Settings. */
    fun start(webView: WebView, mode: String? = null) {
        if (active != null) return
        val url = webView.url
        if (!RedditUrls.isCapturable(url)) {
            _state.value = CaptureState.Failed("Open a thread first: this page isn't a Reddit thread.")
            return
        }
        val settings = container.prefs.settings.value
        val id = UUID.randomUUID().toString()
        val file = File(context.cacheDir, "capture-$id.json.gz")
        val writer = BundleWriter(OutputStreamWriter(GZIPOutputStream(FileOutputStream(file), 64 * 1024), Charsets.UTF_8))
        val current = Active(id, url!!, file, writer)
        active = current
        _state.value = CaptureState.Running(url, 0, "Starting…")
        watch(current)
        val options = CaptureOptions(id, url, mode ?: settings.captureMode, settings.maxComments, settings.delayMs, BuildConfig.VERSION_NAME)
        val s = scripts
        webView.evaluateJavascript(CaptureProtocol.startScript(s.template, s.core, s.runner, options)) { result ->
            if (result?.contains("started") != true) {
                fail(current, "The capture couldn't start on this page. Reload it and try again.")
            }
        }
    }

    fun cancel() {
        val current = active ?: return
        if (current.uploading) return
        try {
            current.reply?.postMessage(CaptureProtocol.cancel(current.id))
        } catch (_: RuntimeException) {
            // The page is already gone; nothing to tell.
        }
        fail(current, "Capture cancelled.", cancelled = true)
    }

    /** The page is gone (its renderer crashed): end the capture without talking to it. */
    fun abandon(message: String) {
        val current = active ?: return
        if (!current.uploading) fail(current, message)
    }

    /**
     * The WebView moved on. A new page ([fullLoad]) ends the script doing the capture, and so ends
     * the capture; the page changing its own address (Reddit does, e.g. adding tracking
     * parameters) only matters if it now shows another thread.
     */
    fun onNavigation(url: String?, fullLoad: Boolean) {
        val current = active ?: return
        if (current.uploading) return
        val samePost = current.postId != null && RedditUrls.parse(url)?.postId == current.postId
        if (fullLoad || !samePost) fail(current, "The page changed before the capture finished. Try again.")
    }

    /** The runner reports at least every 15 seconds (a heartbeat); silence means the page is gone. */
    private fun watch(current: Active) {
        main.postDelayed({
            if (active !== current || current.uploading) return@postDelayed
            if (System.currentTimeMillis() - current.lastHeardAt > SILENCE_MS) {
                fail(current, "The page stopped responding during the capture. Reload it and try again.")
            } else {
                watch(current)
            }
        }, WATCH_MS)
    }

    /** The screen has shown the result. */
    fun reset() {
        if (active == null) _state.value = CaptureState.Idle
    }

    private fun onMessage(data: String?, origin: Uri, isMainFrame: Boolean, reply: JavaScriptReplyProxy) {
        if (data == null || !isMainFrame || origin.scheme != "https" || !RedditUrls.isRedditPage(origin.toString())) return
        val current = active
        val message = current?.let { CaptureProtocol.parse(data, it.id) }
        if (current == null || message == null) {
            // A runner whose capture is over (cancelled, or the app moved on): tell it to stop.
            staleCaptureId(data)?.let { reply.postMessage(CaptureProtocol.cancel(it)) }
            return
        }
        current.reply = reply
        current.lastHeardAt = System.currentTimeMillis()
        when (message) {
            is RunnerMessage.Progress -> if (!current.uploading) {
                _state.value = CaptureState.Running(current.url, message.comments, message.message.ifBlank { "Capturing…" })
            }
            RunnerMessage.Heartbeat -> Unit
            is RunnerMessage.ResultStart -> io.execute { guarded(current) { current.writer.start(message) } }
            is RunnerMessage.ResultChunk -> io.execute {
                guarded(current) {
                    current.writer.chunk(message)
                    main.post { if (active === current) reply.postMessage(CaptureProtocol.ack(current.id, message.index)) }
                }
            }
            RunnerMessage.ResultEnd -> io.execute {
                guarded(current) {
                    current.writer.finish()
                    main.post { upload(current) }
                }
            }
            is RunnerMessage.Failure -> fail(
                current,
                message.error,
                refused = message.code == "refused" || message.error.contains("refused", ignoreCase = true),
                cancelled = message.code == "cancelled",
            )
        }
    }

    private inline fun guarded(current: Active, block: () -> Unit) {
        try {
            block()
        } catch (e: BundleError) {
            main.post { fail(current, e.message ?: "The capture arrived damaged.") }
        } catch (e: java.io.IOException) {
            main.post { fail(current, "Couldn't save the capture on this phone: ${e.message}") }
        }
    }

    private fun upload(current: Active) {
        if (active !== current) return
        current.uploading = true
        _state.value = CaptureState.Running(current.url, (state.value as? CaptureState.Running)?.comments ?: 0,
            "Sending to the Listener server…", uploading = true)
        container.scope.launch {
            try {
                val result = container.api.uploadCapture(current.file, gzipped = true)
                _state.value = CaptureState.Saved(result)
            } catch (e: ApiException) {
                _state.value = CaptureState.Failed(e.message ?: "The upload failed.")
            } finally {
                current.file.delete()
                if (active === current) active = null
            }
        }
    }

    private fun fail(current: Active, message: String, refused: Boolean = false, cancelled: Boolean = false) {
        if (active !== current) return
        active = null
        io.execute {
            try {
                current.writer.finish()
            } catch (_: Exception) {
                // Incomplete, as expected: the file is deleted either way.
            }
            current.file.delete()
        }
        _state.value = CaptureState.Failed(message, refused = refused, cancelled = cancelled)
    }

    private fun staleCaptureId(data: String): String? = runCatching {
        Json.parseToJsonElement(data).jsonObject["captureId"]?.jsonPrimitive?.content
    }.getOrNull()

    companion object {
        val ALLOWED_ORIGINS = setOf("https://reddit.com", "https://*.reddit.com")
        private const val WATCH_MS = 10_000L
        private const val SILENCE_MS = 50_000L
    }
}
