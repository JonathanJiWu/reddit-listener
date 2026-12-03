package app.redditlistener.ui

import android.app.Application
import android.content.ComponentName
import android.content.Context
import android.graphics.Bitmap
import androidx.activity.ComponentActivity
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.LocalRippleConfiguration
import androidx.compose.material3.SnackbarHostState
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.remember
import androidx.compose.ui.graphics.asAndroidBitmap
import androidx.compose.ui.test.captureToImage
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isSelectable
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onAllNodesWithContentDescription
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onRoot
import androidx.compose.ui.test.performClick
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.work.Configuration
import androidx.work.testing.SynchronousExecutor
import androidx.work.testing.WorkManagerTestInitHelper
import app.redditlistener.AppContainer
import app.redditlistener.data.session.Pairing
import app.redditlistener.playback.PlaybackService
import app.redditlistener.ui.browse.BrowserController
import app.redditlistener.ui.common.LocalContainer
import app.redditlistener.ui.common.LocalSnackbar
import app.redditlistener.ui.theme.ListenerTheme
import java.io.File
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.runBlocking
import mockwebserver3.MockWebServer
import org.junit.After
import org.junit.Assume.assumeTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * Renders the main screens to PNG files, to look at the layouts without a phone: a phone in light
 * and dark, and a tablet in landscape. Skipped unless LISTENER_SCREENS names a folder:
 *
 *     LISTENER_SCREENS=/tmp/screens ./gradlew testDebugUnitTest --tests '*ScreenTourTest*'
 */
@RunWith(AndroidJUnit4::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@OptIn(ExperimentalMaterial3Api::class)
class ScreenTourTest {
    @get:Rule val compose = createAndroidComposeRule<ComponentActivity>()

    private val out: File? = System.getProperty("listener.screens")?.let(::File)
    private val server = MockWebServer()
    private val launches = MutableStateFlow<List<Launch>>(emptyList())
    private lateinit var container: AppContainer

    private val title = "Should I pay off my 4% car loan early or invest the money?"
    private val digest = DigestRoute("dg_ihm4k763ca")
    private val player = PlayerRoute("ep_2s7miw7bgm", subtitle = "r/personalfinance")

    @Before
    fun setUp() {
        assumeTrue("Set LISTENER_SCREENS to a folder to render the screens", out != null)
        out!!.mkdirs()
        val context = ApplicationProvider.getApplicationContext<Context>()
        WorkManagerTestInitHelper.initializeTestWorkManager(context, Configuration.Builder().setExecutor(SynchronousExecutor()).build())
        server.dispatcher = FixtureServer()
        server.start()
        shadowOf(context as Application).declareComponentUnbindable(ComponentName(context, PlaybackService::class.java))
        container = AppContainer(context, PlainBox())
        runBlocking { container.session.clear() }
    }

    @After
    fun tearDown() {
        runCatching { server.close() }
    }

    private fun show(paired: Boolean = true, start: Launch? = null) {
        if (paired) runBlocking { container.session.save(Pairing(server.url("/").toString(), "tok-123", "dv_gua6uqftcy", "Pixel 9", "0.1.0")) }
        if (start != null) launches.value = listOf(start)
        val browser = BrowserController(compose.activity, container)
        compose.setContent {
            val snackbar = remember { SnackbarHostState() }
            CompositionLocalProvider(LocalContainer provides container, LocalSnackbar provides snackbar) {
                ListenerTheme {
                    // Without ripples. A tap's ripple fades out on an animation of the platform's that
                    // Robolectric doesn't run, so each tapped tab would keep a gray highlight.
                    CompositionLocalProvider(LocalRippleConfiguration provides null) { ListenerRoot(browser, launches) }
                }
            }
        }
    }

    private fun waitFor(text: String, substring: Boolean = false) {
        compose.waitUntil(timeoutMillis = 10_000) {
            compose.onAllNodesWithText(text, substring = substring).fetchSemanticsNodes().isNotEmpty()
        }
    }

    private fun tab(label: String) = compose.onNode(hasText(label) and isSelectable()).performClick()

    private fun shoot(name: String) {
        // Let animations finish, so the picture shows where they settle.
        compose.mainClock.advanceTimeBy(1_000)
        compose.waitForIdle()
        val image = compose.onRoot().captureToImage().asAndroidBitmap()
        File(out, "$name.png").outputStream().use { image.compress(Bitmap.CompressFormat.PNG, 100, it) }
    }

    // ---------------------------------------------------------------------------------- phone
    @Test
    @Config(qualifiers = "w411dp-h891dp-xxhdpi")
    fun `phone pairing`() {
        show(paired = false)
        waitFor("Server address")
        shoot("phone-1-pair")
    }

    @Test
    @Config(qualifiers = "w411dp-h891dp-xxhdpi")
    fun `phone home, browse, library and settings`() {
        show()
        waitFor(title)
        shoot("phone-2-home")
        tab("Browse")
        waitFor("Your subreddits", substring = true)
        shoot("phone-3-browse")
        tab("Library")
        compose.waitUntil(10_000) { compose.onAllNodesWithContentDescription("Play").fetchSemanticsNodes().isNotEmpty() }
        shoot("phone-4-library")
        tab("Settings")
        waitFor("This phone")
        shoot("phone-5-settings")
    }

    @Test
    @Config(qualifiers = "w411dp-h891dp-xxhdpi")
    fun `phone preflight`() {
        show(start = Launch.Open(SnapshotRoute("sn_f69e0feb93e3b0d9")))
        waitFor("Make the digest")
        shoot("phone-6-preflight")
    }

    @Test
    @Config(qualifiers = "w411dp-h891dp-xxhdpi")
    fun `phone job`() {
        show(start = Launch.Open(JobRoute("job_umxz2tnpeu")))
        waitFor("What happened")
        shoot("phone-7-job")
    }

    @Test
    @Config(qualifiers = "w411dp-h891dp-xxhdpi")
    fun `phone digest`() {
        show(start = Launch.Open(digest))
        waitFor("In short")
        shoot("phone-8-digest")
        tab("Script")
        shoot("phone-9-script")
    }

    @Test
    @Config(qualifiers = "w411dp-h891dp-xxhdpi")
    fun `phone player`() {
        show(start = Launch.Open(player))
        waitFor("This is an automatically generated digest", substring = true)
        shoot("phone-10-player")
    }

    // ----------------------------------------------------------------------------------- dark
    @Test
    @Config(qualifiers = "w411dp-h891dp-night-xxhdpi")
    fun `dark home, digest and player`() {
        show()
        waitFor(title)
        shoot("dark-1-home")
        launches.value = listOf(Launch.Open(digest))
        waitFor("In short")
        shoot("dark-2-digest")
        launches.value = listOf(Launch.Open(player))
        waitFor("This is an automatically generated digest", substring = true)
        shoot("dark-3-player")
    }

    // --------------------------------------------------------------------------------- tablet
    @Test
    @Config(qualifiers = "w1280dp-h800dp-land-mdpi")
    fun `tablet home, digest and player`() {
        show()
        waitFor(title)
        shoot("tablet-1-home")
        launches.value = listOf(Launch.Open(digest))
        waitFor("In short")
        shoot("tablet-2-digest")
        launches.value = listOf(Launch.Open(player))
        waitFor("This is an automatically generated digest", substring = true)
        shoot("tablet-3-player")
    }
}
