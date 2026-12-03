package app.redditlistener.ui

import android.app.Application
import android.content.ComponentName
import android.content.Context
import androidx.activity.ComponentActivity
import androidx.compose.material3.SnackbarHostState
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.remember
import androidx.compose.ui.test.hasAnyAncestor
import androidx.compose.ui.test.hasClickAction
import androidx.compose.ui.test.hasScrollAction
import androidx.compose.ui.test.hasScrollToIndexAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isDialog
import androidx.compose.ui.test.isSelectable
import androidx.compose.ui.test.isSelected
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onAllNodesWithContentDescription
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onFirst
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performFirstLinkClick
import androidx.compose.ui.test.performScrollToNode
import androidx.compose.ui.test.performTextInput
import androidx.compose.ui.test.performTextReplacement
import androidx.compose.ui.text.LinkAnnotation
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.work.Configuration
import androidx.work.testing.SynchronousExecutor
import androidx.work.testing.WorkManagerTestInitHelper
import app.redditlistener.AppContainer
import app.redditlistener.Contracts
import app.redditlistener.data.api.ApiJson
import app.redditlistener.data.api.Episode
import app.redditlistener.data.session.Pairing
import app.redditlistener.data.session.SecretBox
import app.redditlistener.playback.PlaybackService
import app.redditlistener.ui.browse.BrowserController
import app.redditlistener.ui.common.LocalContainer
import app.redditlistener.ui.common.LocalSnackbar
import app.redditlistener.ui.theme.ListenerTheme
import java.util.concurrent.CopyOnWriteArrayList
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.runBlocking
import mockwebserver3.Dispatcher
import mockwebserver3.MockResponse
import mockwebserver3.MockWebServer
import mockwebserver3.RecordedRequest
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config

/** Robolectric has no Android Keystore; the token is kept as is. */
internal class PlainBox : SecretBox {
    override fun seal(plain: ByteArray) = plain
    override fun open(sealed: ByteArray) = sealed
}

/** A Listener server that answers with the API fixtures the server's own tests write (contracts/api). */
internal class FixtureServer : Dispatcher() {
    val requests = CopyOnWriteArrayList<RecordedRequest>()

    /** The phone was removed on the server: every signed-in request is refused. */
    @Volatile var revoked = false

    /** The digest changed on another device first: edits are refused with the digest as it is now. */
    @Volatile var editConflict = false

    override fun dispatch(request: RecordedRequest): MockResponse {
        requests += request
        val path = request.url.encodedPath.removePrefix("/api/v1/")
        val method = request.method
        if (revoked && request.headers["Authorization"] != null) return json(401, Contracts.text("api/error.json"))
        val (code, fixture) = when (method to path) {
            "GET" to "info" -> 200 to "info"
            "POST" to "pair" -> 201 to "pair"
            "POST" to "unpair" -> return MockResponse.Builder().code(204).build()
            "GET" to "jobs" -> 200 to "jobs"
            "GET" to "library" -> 200 to "library"
            "GET" to "settings" -> 200 to "settings"
            "GET" to "devices" -> 200 to "devices"
            "GET" to "browse" -> 200 to "browse"
            "POST" to "links" -> 200 to "link"
            else -> when {
                method == "GET" && path.matches(Regex("jobs/[^/]+")) -> 200 to "job"
                method == "GET" && path.matches(Regex("digests/[^/]+/versions")) -> 200 to "versions"
                method == "GET" && path.matches(Regex("digests/[^/]+")) -> 200 to "digest"
                method == "POST" && path.matches(Regex("digests/[^/]+/edits")) -> if (editConflict) 409 to "conflict" else 200 to "edit"
                method == "GET" && path.matches(Regex("episodes/[^/]+/progress")) -> 200 to "progress"
                method == "GET" && path.matches(Regex("episodes/[^/]+")) -> 200 to "episode"
                method == "GET" && path.matches(Regex("snapshots/[^/]+")) -> 200 to "snapshot"
                method == "POST" && path.matches(Regex("snapshots/[^/]+/estimate")) -> 200 to "estimate"
                method == "POST" && path.matches(Regex("snapshots/[^/]+/digests")) -> 202 to "job_queued"
                else -> 404 to null
            }
        }
        return json(code, fixture?.let { Contracts.text("api/$it.json") } ?: """{"detail": "Not found."}""")
    }

    private fun json(code: Int, body: String) =
        MockResponse.Builder().code(code).setHeader("Content-Type", "application/json").body(body).build()

    fun find(method: String, path: String): RecordedRequest? =
        requests.firstOrNull { it.method == method && it.url.encodedPath == "/api/v1/$path" }
}

/**
 * The app's screens and navigation, run against a fake server: the closest thing to using the app
 * that runs without a phone. Each flow is one a person goes through in the web app too.
 */
@RunWith(AndroidJUnit4::class)
@Config(qualifiers = "w411dp-h891dp-xxhdpi")
class AppFlowTest {
    @get:Rule val compose = createAndroidComposeRule<ComponentActivity>()

    private val server = MockWebServer()
    private val fixtures = FixtureServer()
    private val launches = MutableStateFlow<List<Launch>>(emptyList())
    private lateinit var container: AppContainer

    private val title = "Should I pay off my 4% car loan early or invest the money?"

    @Before
    fun setUp() {
        val context = ApplicationProvider.getApplicationContext<Context>()
        WorkManagerTestInitHelper.initializeTestWorkManager(context, Configuration.Builder().setExecutor(SynchronousExecutor()).build())
        server.dispatcher = fixtures
        server.start()
        // Robolectric can't run the playback service; the app then says it can't play.
        shadowOf(context as Application).declareComponentUnbindable(ComponentName(context, PlaybackService::class.java))
        container = AppContainer(context, PlainBox())
        runBlocking { container.session.clear() }
    }

    @After
    fun tearDown() {
        runCatching { server.close() }
    }

    private fun pair() = runBlocking {
        container.session.save(Pairing(server.url("/").toString(), "tok-123", "dv_gua6uqftcy", "Pixel 9", "0.1.0"))
    }

    private fun show() {
        val browser = BrowserController(compose.activity, container)
        compose.setContent {
            val snackbar = remember { SnackbarHostState() }
            CompositionLocalProvider(LocalContainer provides container, LocalSnackbar provides snackbar) {
                ListenerTheme { ListenerRoot(browser, launches) }
            }
        }
    }

    private fun waitFor(text: String, substring: Boolean = false) {
        compose.waitUntil(timeoutMillis = 10_000) {
            compose.onAllNodesWithText(text, substring = substring).fetchSemanticsNodes().isNotEmpty()
        }
    }

    /** A tab: of the navigation bar or of a screen. */
    private fun tab(label: String) = compose.onNode(hasText(label) and isSelectable()).performClick()

    private fun back() = compose.runOnUiThread { compose.activity.onBackPressedDispatcher.onBackPressed() }

    private fun scrollTo(text: String) {
        compose.onAllNodes(hasScrollAction()).onFirst().performScrollToNode(hasText(text, substring = true))
    }

    /** Scrolls a screen's list (lazy, so its items off screen don't exist yet) to some text. */
    private fun scrollList(text: String) {
        compose.onAllNodes(hasScrollToIndexAction()).onFirst().performScrollToNode(hasText(text, substring = true))
    }

    private val digestId = "dg_ihm4k763ca"

    /** Opens the digest in edit mode and taps its first sentence, as a person fixing it would. */
    private fun editFirstSentence() {
        launches.value = listOf(Launch.Open(DigestRoute(digestId)))
        show()
        waitFor("In short")
        scrollList("Edit mode: tap any sentence")
        compose.onNodeWithText("Edit mode: tap any sentence to change or delete it").performClick()
        scrollList("OP asks")
        compose.onAllNodesWithText("OP asks", substring = true).onFirst()
            .performFirstLinkClick { (it.item as? LinkAnnotation.Clickable)?.tag == "s:d1" }
        waitFor("Edit sentence")
    }

    private fun editRequest(): String =
        fixtures.requests.first { it.method == "POST" && it.url.encodedPath == "/api/v1/digests/$digestId/edits" }.body!!.utf8()

    @Test
    fun `pairing with the address and code from the pairing page opens the library`() {
        show()
        waitFor("Server address")
        compose.onNodeWithText("Server address").performTextInput(server.url("/").toString())
        compose.onNodeWithText("Pairing code").performTextInput("1234 5678")
        compose.onNode(hasText("Pair") and hasClickAction()).performClick()

        waitFor("Recent digests")
        waitFor(title)
        val pair = fixtures.find("POST", "pair")!!
        val body = pair.body!!.utf8()
        assertTrue(body, body.contains("\"code\":\"12345678\"") && body.contains("\"platform\":\"android\""))
        // The token from the server is what the app sends from now on.
        assertEquals("Bearer Z2d3iOc3pReqjnQs1SZGK-yeHZDM1syQqK8WXqMbvCs", fixtures.find("GET", "library")!!.headers["Authorization"])
    }

    @Test
    fun `from home to a digest, its tabs, the library and the player`() {
        pair()
        show()
        waitFor(title)
        compose.onAllNodesWithText(title).onFirst().performClick()

        // The digest: summary first, then the script, the sources and the history.
        waitFor("In short")
        tab("Script")
        tab("Sources")
        tab("History")
        waitFor("Version 3")
        back()

        tab("Library")
        waitFor("Search titles and subreddits")
        compose.waitUntil(10_000) { compose.onAllNodesWithContentDescription("Play").fetchSemanticsNodes().isNotEmpty() }
        compose.onAllNodesWithContentDescription("Play").onFirst().performClick()

        // The player: the transcript follows the audio, and the chapters are a tab away.
        waitFor("Listen")
        waitFor("This is an automatically generated digest", substring = true)
        tab("Chapters")
        waitFor("Wrap-up")
        back()
        waitFor("Search titles and subreddits")
    }

    @Test
    fun `settings show this phone, its devices and the server's settings`() {
        pair()
        show()
        waitFor("Reddit Listener")
        tab("Settings")
        waitFor("This phone")
        waitFor("this phone")
        scrollTo("Capturing threads")
        compose.onNode(hasText("Visible") and isSelectable()).performClick()
        // Saved on the phone, and shown as chosen.
        compose.waitUntil(5_000) { compose.onAllNodes(hasText("Visible") and isSelected()).fetchSemanticsNodes().isNotEmpty() }
        assertEquals("visible", container.prefs.settings.value.captureMode)
        scrollTo("Who writes the digest")
        scrollTo("Speech engine")
        scrollTo("Podcast feed")
        scrollTo("API cost so far")
    }

    @Test
    fun `a shared link checks the thread, then captures it in the built-in browser`() {
        pair()
        launches.value = listOf(Launch.Link("https://www.reddit.com/r/personalfinance/comments/pf1/"))
        show()
        // Never captured before, so it goes straight to the browser to capture it.
        waitFor("www.reddit.com/r/personalfinance/comments/pf1")
        assertTrue(fixtures.find("POST", "links")!!.body!!.utf8().contains("comments/pf1"))
    }

    @Test
    fun `a notification opens its job, and the job leads to its digest`() {
        pair()
        show()
        waitFor(title)
        launches.update { it + Launch.route("job:job_umxz2tnpeu")!! }
        waitFor("What happened")
        compose.onNode(hasText("Continue") and hasClickAction()).performClick()
        waitFor("In short")
    }

    @Test
    fun `the digest options estimate, start the digest and show its progress`() {
        pair()
        launches.value = listOf(Launch.Open(SnapshotRoute("sn_f69e0feb93e3b0d9")))
        show()
        waitFor("Make a digest")
        waitFor("Make the digest")
        compose.onNode(hasText("Make the digest") and hasClickAction()).performClick()
        waitFor("What happened")
        val start = fixtures.find("POST", "snapshots/sn_f69e0feb93e3b0d9/digests")!!
        assertTrue(start.body!!.utf8().contains("\"options\""))
    }

    @Test
    fun `editing a sentence before making the audio saves a new version`() {
        pair()
        editFirstSentence()
        compose.onNodeWithText("Text").performTextReplacement("{{who:OP}} asks whether to pay off a 4% car loan early or invest.")
        compose.onNode(hasText("Save") and hasClickAction()).performClick()

        waitFor("Saved · version 2 · checked again")
        compose.waitUntil(5_000) { compose.onAllNodesWithText("Edit sentence").fetchSemanticsNodes().isEmpty() }
        val body = editRequest()
        assertTrue(body, body.contains("\"action\":\"edit_sentence\"") && body.contains("\"sentence_id\":\"d1\""))
        // Made on version 1, so the server can refuse it if the digest moved on elsewhere.
        assertTrue(body, body.contains("\"base_version\":1"))
        assertTrue(body, body.contains("pay off a 4% car loan early or invest."))
    }

    @Test
    fun `an edit made on an out-of-date digest shows the digest as it is now`() {
        fixtures.editConflict = true
        pair()
        editFirstSentence()
        compose.onNode(hasText("Delete sentence") and hasClickAction()).performClick()

        waitFor("The digest changed on another device", substring = true)
        assertTrue(editRequest().contains("\"action\":\"delete_sentence\""))
    }

    @Test
    fun `unpairing in settings goes back to the pairing screen`() {
        pair()
        show()
        waitFor("Reddit Listener")
        tab("Settings")
        compose.onNode(hasText("Unpair") and hasClickAction()).performClick()
        waitFor("Unpair this phone?")
        compose.onNode(hasText("Unpair") and hasClickAction() and hasAnyAncestor(isDialog())).performClick()

        waitFor("Server address")
        assertTrue(fixtures.find("POST", "unpair") != null)
        assertEquals(null, container.session.pairing.value)
    }

    @Test
    fun `offline, home says why and the library offers the downloaded episodes`() {
        pair()
        // An episode downloaded earlier; then the server goes away.
        val episode = ApiJson.decodeFromString(Episode.serializer(), Contracts.text("api/episode.json"))
        container.downloads.saveEpisode(episode)
        container.downloads.audioFile(episode.id).writeBytes(ByteArray(64))
        server.close()
        show()

        waitFor("Can't reach the Listener server", substring = true)
        waitFor("Try again")
        tab("Library")
        waitFor("here are the episodes downloaded to this phone", substring = true)
        compose.onAllNodesWithText(episode.title).onFirst().performClick()
        // The player works from the copy on the phone.
        waitFor("Transcript")
    }

    @Test
    fun `a phone removed on the server is unpaired and told why`() {
        pair()
        fixtures.revoked = true
        show()
        waitFor("This phone was unpaired", substring = true)
        waitFor("Server address")
        waitFor("Pair it again from Settings → Phones", substring = true)
        assertEquals(null, container.session.pairing.value)
    }
}
