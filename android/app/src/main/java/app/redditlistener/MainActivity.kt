package app.redditlistener

import android.content.Intent
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Surface
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.remember
import app.redditlistener.ui.Launch
import app.redditlistener.ui.ListenerRoot
import app.redditlistener.ui.browse.BrowserController
import app.redditlistener.ui.common.LocalContainer
import app.redditlistener.ui.common.LocalSnackbar
import app.redditlistener.ui.theme.ListenerTheme
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update

/**
 * The only activity. It owns the built-in browser's WebView (so a page and a capture survive
 * switching screens) and turns what the app was opened with into [Launch]es for the screens.
 */
class MainActivity : ComponentActivity() {
    private lateinit var browser: BrowserController
    private val launches = MutableStateFlow<List<Launch>>(emptyList())

    override fun onCreate(savedInstanceState: Bundle?) {
        enableEdgeToEdge()
        super.onCreate(savedInstanceState)
        val container = (application as ListenerApp).container
        browser = BrowserController(this, container)
        browser.restoreState(savedInstanceState)
        // After a restart the intent was already handled.
        if (savedInstanceState == null) handle(intent)
        setContent {
            ListenerTheme {
                val snackbar = remember { SnackbarHostState() }
                CompositionLocalProvider(LocalContainer provides container, LocalSnackbar provides snackbar) {
                    Surface(color = MaterialTheme.colorScheme.background) {
                        ListenerRoot(browser, launches)
                    }
                }
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handle(intent)
    }

    private fun handle(intent: Intent?) {
        val launch = Launch.from(intent) ?: return
        launches.update { it + launch }
    }

    override fun onStart() {
        super.onStart()
        browser.onStart()
    }

    override fun onStop() {
        browser.onStop()
        super.onStop()
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        browser.saveState(outState)
    }

    override fun onDestroy() {
        browser.destroy()
        super.onDestroy()
    }

    companion object {
        /** A screen to open, from a notification: "job:ID", "digest:ID", "episode:ID" or "player". */
        const val EXTRA_ROUTE = "app.redditlistener.ROUTE"
    }
}
