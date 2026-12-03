package app.redditlistener.ui.browse

import android.annotation.SuppressLint
import android.graphics.Bitmap
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.view.ViewGroup
import android.webkit.CookieManager
import android.webkit.RenderProcessGoneDetail
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.activity.ComponentActivity
import app.redditlistener.AppContainer
import app.redditlistener.BuildConfig
import app.redditlistener.capture.BrowserCapture
import app.redditlistener.core.RedditUrls
import app.redditlistener.ui.common.openExternal
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update

/** What the browser screen shows around the page. */
data class BrowserState(
    val url: String? = null,
    val title: String = "",
    val progress: Int = 0,
    val loading: Boolean = false,
    val canGoBack: Boolean = false,
    val canGoForward: Boolean = false,
    /** The start page (favorites, recent threads) instead of the web page. */
    val showStart: Boolean = true,
    val error: String? = null,
    /** A link was shared or pasted: capture the thread as soon as it has loaded. */
    val autoCapture: Boolean = false,
    /** A one-off message for the screen ("This link didn't open a thread"). */
    val notice: String? = null,
)

/**
 * The in-app Reddit browser: one WebView for the activity, so the page, its history and your
 * Reddit login survive switching tabs. Reddit pages stay in it; other sites open in a Custom Tab.
 * Its [capture] reads the thread on screen the way the extension reads a tab.
 */
class BrowserController(private val activity: ComponentActivity, container: AppContainer) {
    private val _state = MutableStateFlow(BrowserState())
    val state: StateFlow<BrowserState> = _state.asStateFlow()

    val capture = BrowserCapture(activity.applicationContext, container)

    private val _webView = MutableStateFlow<WebView?>(null)
    /** The current WebView (a new one replaces it if its renderer crashes). */
    val webView: StateFlow<WebView?> = _webView.asStateFlow()

    /** False on a WebView too old for the capture bridge (Android System WebView before ~2020). */
    var captureSupported = true
        private set

    private var restored: Bundle? = null
    private val main = Handler(Looper.getMainLooper())

    /** The WebView, created on first use (the app doesn't pay for one until you browse). */
    fun view(): WebView = _webView.value ?: create().also { _webView.value = it }

    fun open(url: String, autoCapture: Boolean = false) {
        val web = view()
        // The address bar shows where you're going straight away.
        if (web.url != url) _state.update { it.copy(url = url) }
        _state.update { it.copy(showStart = false, error = null, notice = null, autoCapture = autoCapture) }
        if (autoCapture && web.url == url && !_state.value.loading && RedditUrls.isCapturable(url)) {
            // Already showing this thread: capture it now.
            _state.update { it.copy(autoCapture = false) }
            capture.start(web)
        } else {
            web.loadUrl(url)
        }
    }

    /** What you typed in the address bar: a link, a subreddit, a user, or words to search for. */
    fun go(input: String) = open(RedditUrls.browseTarget(input).url)

    fun back(): Boolean {
        val web = _webView.value
        return when {
            _state.value.showStart -> false
            web != null && web.canGoBack() -> {
                web.goBack()
                true
            }
            else -> {
                showStart()
                true
            }
        }
    }

    fun forward() {
        _webView.value?.takeIf { it.canGoForward() }?.goForward()
    }

    fun reload() {
        _state.update { it.copy(error = null) }
        val web = _webView.value
        if (web != null) web.reload() else _state.value.url?.let { open(it) }
    }

    fun stopLoading() {
        _webView.value?.stopLoading()
    }

    fun showStart() = _state.update { it.copy(showStart = true, autoCapture = false) }

    /** Back to the page after looking at the start page. */
    fun showPage() {
        if (_webView.value?.url != null) _state.update { it.copy(showStart = false) }
    }

    fun clearNotice() = _state.update { it.copy(notice = null) }

    fun startCapture(mode: String? = null) {
        val web = _webView.value ?: return
        capture.start(web, mode)
    }

    fun onStop() {
        // Keep a capture running in the background; otherwise let the page rest (videos, timers).
        if (!capture.busy) _webView.value?.onPause()
    }

    fun onStart() {
        _webView.value?.onResume()
    }

    fun saveState(out: Bundle) {
        val web = _webView.value ?: return
        val bundle = Bundle()
        web.saveState(bundle)
        out.putBundle(STATE_KEY, bundle)
        out.putBoolean(SHOW_START_KEY, _state.value.showStart)
    }

    fun restoreState(saved: Bundle?) {
        restored = saved?.getBundle(STATE_KEY)
        if (restored != null) _state.update { it.copy(showStart = saved?.getBoolean(SHOW_START_KEY, true) ?: true) }
    }

    fun destroy() {
        _webView.value?.let {
            (it.parent as? ViewGroup)?.removeView(it)
            it.destroy()
        }
        _webView.value = null
    }

    @SuppressLint("SetJavaScriptEnabled")
    private fun create(): WebView {
        WebView.setWebContentsDebuggingEnabled(BuildConfig.DEBUG)
        val web = WebView(activity)
        with(web.settings) {
            javaScriptEnabled = true
            domStorageEnabled = true
            mediaPlaybackRequiresUserGesture = true
            setSupportMultipleWindows(false) // links that open a new window load here instead
            setSupportZoom(true)
            builtInZoomControls = true
            displayZoomControls = false
        }
        CookieManager.getInstance().setAcceptCookie(true)
        captureSupported = capture.install(web)
        web.webViewClient = Client()
        web.webChromeClient = Chrome()
        web.setDownloadListener { url, _, _, _, _ -> openExternal(activity, url) }
        restored?.let { bundle ->
            restored = null
            if (web.restoreState(bundle) != null) sync(web)
        }
        return web
    }

    private fun sync(web: WebView, url: String? = web.url) {
        _state.update {
            it.copy(
                url = url,
                title = web.title.orEmpty(),
                canGoBack = web.canGoBack(),
                canGoForward = web.canGoForward(),
            )
        }
    }

    private inner class Client : WebViewClient() {
        override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
            val url = request.url.toString()
            val scheme = request.url.scheme?.lowercase()
            if (scheme != "http" && scheme != "https") {
                // reddit:// and intent:// links would leave for the Reddit app; stay here instead.
                return true
            }
            if (RedditUrls.isRedditPage(url) || !request.isForMainFrame) return false
            openExternal(activity, url)
            return true
        }

        override fun onPageStarted(view: WebView, url: String?, favicon: Bitmap?) {
            capture.onNavigation(url, fullLoad = true)
            _state.update { it.copy(loading = true, error = null, progress = 5) }
            sync(view, url)
        }

        override fun doUpdateVisitedHistory(view: WebView, url: String?, isReload: Boolean) {
            capture.onNavigation(url, fullLoad = false)
            sync(view, url)
        }

        override fun onPageFinished(view: WebView, url: String?) {
            _state.update { it.copy(loading = false, progress = 100) }
            sync(view, url)
            val s = _state.value
            if (!s.autoCapture || s.error != null) return
            when {
                RedditUrls.isCapturable(url) -> {
                    _state.update { it.copy(autoCapture = false) }
                    // Let the page settle (Reddit swaps its address once loaded), then capture it.
                    main.postDelayed({ if (view.url != null && RedditUrls.isCapturable(view.url)) capture.start(view) }, 600)
                }
                RedditUrls.parse(url)?.needsBrowser == true -> Unit // a share link, still on its way to the thread
                else -> _state.update {
                    it.copy(autoCapture = false, notice = "This link didn't open a Reddit thread, so there's nothing to capture.")
                }
            }
        }

        override fun onReceivedError(view: WebView, request: WebResourceRequest, error: WebResourceError) {
            if (!request.isForMainFrame) return
            _state.update {
                it.copy(loading = false, autoCapture = false, error = "Couldn't load the page: ${error.description}. Check your connection and try again.")
            }
        }

        override fun onRenderProcessGone(view: WebView, detail: RenderProcessGoneDetail): Boolean {
            // The page's renderer crashed or was killed for memory: replace the WebView, keep the app.
            val url = view.url
            if (view === _webView.value) {
                capture.abandon("The page stopped working during the capture. Reload it and try again.")
                (view.parent as? ViewGroup)?.removeView(view)
                view.destroy()
                _webView.value = null
                _state.update { it.copy(loading = false, error = "The page stopped working. Reload it to try again.", url = url) }
            }
            return true
        }
    }

    private inner class Chrome : WebChromeClient() {
        override fun onProgressChanged(view: WebView, newProgress: Int) {
            _state.update { it.copy(progress = newProgress) }
        }

        override fun onReceivedTitle(view: WebView, title: String?) {
            _state.update { it.copy(title = title.orEmpty()) }
        }
    }

    private companion object {
        const val STATE_KEY = "browser"
        const val SHOW_START_KEY = "browser_show_start"
    }
}
