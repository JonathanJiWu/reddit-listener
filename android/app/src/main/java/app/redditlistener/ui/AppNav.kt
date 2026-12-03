package app.redditlistener.ui

import android.content.Intent
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.consumeWindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.LibraryBooks
import androidx.compose.material.icons.automirrored.outlined.LibraryBooks
import androidx.compose.material.icons.filled.Explore
import androidx.compose.material.icons.filled.Home
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material.icons.outlined.Explore
import androidx.compose.material.icons.outlined.Home
import androidx.compose.material.icons.outlined.Settings
import androidx.compose.material3.Icon
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.NavigationRail
import androidx.compose.material3.NavigationRailItem
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarDuration
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarResult
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.navigation.NavDestination
import androidx.navigation.NavDestination.Companion.hasRoute
import androidx.navigation.NavGraph.Companion.findStartDestination
import androidx.navigation.NavHostController
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.currentBackStackEntryAsState
import androidx.navigation.compose.rememberNavController
import androidx.navigation.toRoute
import app.redditlistener.MainActivity
import app.redditlistener.capture.CaptureState
import app.redditlistener.core.Format
import app.redditlistener.data.api.EpisodeSummary
import app.redditlistener.data.api.Job
import app.redditlistener.data.session.PairingLink
import app.redditlistener.ui.browse.BrowseScreen
import app.redditlistener.ui.browse.BrowserController
import app.redditlistener.ui.common.LocalContainer
import app.redditlistener.ui.common.LocalSnackbar
import app.redditlistener.ui.digest.DigestNav
import app.redditlistener.ui.digest.DigestScreen
import app.redditlistener.ui.home.HomeScreen
import app.redditlistener.ui.home.LinkScreen
import app.redditlistener.ui.home.extractLink
import app.redditlistener.ui.job.JobScreen
import app.redditlistener.ui.library.LibraryScreen
import app.redditlistener.ui.pair.PairScreen
import app.redditlistener.ui.player.MiniPlayer
import app.redditlistener.ui.player.PlayerScreen
import app.redditlistener.ui.settings.SettingsScreen
import app.redditlistener.ui.snapshot.PreflightScreen
import kotlin.reflect.KClass
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.serialization.Serializable

// The screens. Each matches a page of the web app (named in its comment).
@Serializable data object HomeRoute // "/"
@Serializable data object BrowseRoute // "/browse", with the built-in browser instead of the extension
@Serializable data object LibraryRoute // "/library"
@Serializable data object SettingsRoute // "/settings"
@Serializable data class LinkRoute(val url: String) // "/threads/check"
@Serializable data class SnapshotRoute(val id: String) // "/snapshots/{id}"
@Serializable data class JobRoute(val id: String) // "/jobs/{id}"
@Serializable data class DigestRoute(val id: String, val version: Int = 0) // "/digests/{id}" and "?version="
@Serializable data class PlayerRoute(val episodeId: String, val autoplay: Boolean = false, val subtitle: String = "") // "/digests/{id}/listen"
@Serializable data class PairRoute(val server: String, val code: String) // the QR code on "/settings/pair"

private enum class Tab(val route: Any, val label: String, val icon: ImageVector, val selectedIcon: ImageVector) {
    Home(HomeRoute, "Home", Icons.Outlined.Home, Icons.Filled.Home),
    Browse(BrowseRoute, "Browse", Icons.Outlined.Explore, Icons.Filled.Explore),
    Library(LibraryRoute, "Library", Icons.AutoMirrored.Outlined.LibraryBooks, Icons.AutoMirrored.Filled.LibraryBooks),
    Settings(SettingsRoute, "Settings", Icons.Outlined.Settings, Icons.Filled.Settings),
}

/** Something the app was opened for: a shared link, the pairing QR code, a notification. */
sealed interface Launch {
    data class Link(val url: String) : Launch
    data class Pair(val link: PairingLink) : Launch
    data class Open(val route: Any) : Launch
    /** The playback notification: show what's playing. */
    data object NowPlaying : Launch

    companion object {
        fun from(intent: Intent?): Launch? {
            intent ?: return null
            if (intent.action == Intent.ACTION_SEND) {
                return intent.getStringExtra(Intent.EXTRA_TEXT)?.let(::extractLink)?.let(::Link)
            }
            if (intent.action == Intent.ACTION_VIEW && intent.data?.scheme == PairingLink.SCHEME) {
                return PairingLink.parse(intent.dataString)?.let(::Pair)
            }
            val route = intent.getStringExtra(MainActivity.EXTRA_ROUTE) ?: return null
            return route(route)
        }

        /** The routes notifications carry: "job:ID", "digest:ID", "episode:ID" and "player". */
        fun route(text: String): Launch? {
            val kind = text.substringBefore(':')
            val id = text.substringAfter(':', "")
            return when {
                kind == "player" -> NowPlaying
                id.isBlank() -> null
                kind == "job" -> Open(JobRoute(id))
                kind == "digest" -> Open(DigestRoute(id))
                kind == "episode" -> Open(PlayerRoute(id))
                else -> null
            }
        }
    }
}

/**
 * The whole app: pairing until this phone is paired, then the screens with the navigation bar (a
 * rail on tablets and in landscape) and the mini player above it.
 */
@Composable
fun ListenerRoot(browser: BrowserController, launches: MutableStateFlow<List<Launch>>) {
    val container = LocalContainer.current
    val pairing by container.session.pairing.collectAsStateWithLifecycle()
    val signedOut by container.session.signedOutReason.collectAsStateWithLifecycle()
    val pending by launches.collectAsStateWithLifecycle()
    val paired = pairing
    if (paired == null) {
        // A scanned or tapped pairing link fills in the form; other launches wait until paired.
        var prefill by remember { mutableStateOf<PairingLink?>(null) }
        LaunchedEffect(pending) {
            val pairs = pending.filterIsInstance<Launch.Pair>()
            if (pairs.isNotEmpty()) {
                prefill = pairs.last().link
                launches.update { list -> list.filterNot { it is Launch.Pair } }
            }
        }
        PairScreen(prefill = prefill, signedOutReason = signedOut, replacing = false, onPaired = {}, onBack = null)
    } else {
        // A new pairing (another server) starts the screens afresh.
        key(paired.serverUrl, paired.deviceId) { MainShell(browser, launches) }
    }
}

@Composable
private fun MainShell(browser: BrowserController, launches: MutableStateFlow<List<Launch>>) {
    val container = LocalContainer.current
    val snackbar = LocalSnackbar.current
    val nav = rememberNavController()
    val entry by nav.currentBackStackEntryAsState()
    val destination = entry?.destination
    val now by container.player.state.collectAsStateWithLifecycle()

    val currentTab = Tab.entries.firstOrNull { destination.isAt(it.route::class) }
    var lastTab by rememberSaveable { mutableStateOf(Tab.Home) }
    LaunchedEffect(currentTab) { if (currentTab != null) lastTab = currentTab }
    val onPlayer = destination.isAt(PlayerRoute::class)
    val onPair = destination.isAt(PairRoute::class)

    val go = remember(nav) { Navigator(nav, browser) }
    // The NavHost sets its graph when the Scaffold lays out its content, after this runs the
    // first time: navigating before that would crash (an app opened from a share or a notification).
    val ready = entry != null

    // Launches: shared links, notifications, pairing links, one at a time.
    LaunchedEffect(ready) {
        if (!ready) return@LaunchedEffect
        launches.collect { list ->
            val launch = list.firstOrNull() ?: return@collect
            when (launch) {
                is Launch.Link -> nav.navigate(LinkRoute(launch.url))
                is Launch.Pair -> nav.navigate(PairRoute(launch.link.server, launch.link.code))
                is Launch.Open -> nav.navigate(launch.route)
                Launch.NowPlaying -> {
                    val playing = try {
                        container.player.controller()
                        container.player.state.value
                    } catch (e: CancellationException) {
                        throw e
                    } catch (_: Exception) {
                        null // the player can't be reached; stay where we are
                    }
                    playing?.let { go.player(it.episodeId, it.subtitle) }
                }
            }
            launches.update { it - launch }
        }
    }

    // A capture from the built-in browser was saved: on to its digest options.
    LaunchedEffect(ready) {
        if (!ready) return@LaunchedEffect
        browser.capture.state.collect { state ->
            val result = (state as? CaptureState.Saved)?.result ?: return@collect
            browser.capture.reset()
            val text = if (result.duplicate) "Nothing new since your last capture of this thread."
            else "Captured ${Format.plural(result.commentCount, "comment")}."
            if (nav.currentDestination.isAt(BrowseRoute::class)) {
                nav.navigate(SnapshotRoute(result.snapshotId))
                launch { snackbar.showSnackbar(text) }
            } else {
                // You went elsewhere while it captured: say so, and offer to go on.
                launch {
                    val choice = snackbar.showSnackbar(text, actionLabel = "Open", duration = SnackbarDuration.Long)
                    if (choice == SnackbarResult.ActionPerformed) nav.navigate(SnapshotRoute(result.snapshotId))
                }
            }
        }
    }

    val wide = LocalConfiguration.current.screenWidthDp >= 600
    val showBar = !wide && !onPlayer && !onPair
    val selected = currentTab ?: lastTab
    Row(Modifier.fillMaxSize()) {
        if (wide && !onPair) {
            NavigationRail {
                Tab.entries.forEach { tab ->
                    NavigationRailItem(
                        selected = tab == selected,
                        onClick = { go.tab(tab) },
                        icon = { Icon(if (tab == selected) tab.selectedIcon else tab.icon, contentDescription = null) },
                        label = { Text(tab.label) },
                    )
                }
            }
        }
        Scaffold(
            modifier = Modifier.weight(1f),
            bottomBar = {
                Column(if (showBar) Modifier else Modifier.navigationBarsPadding()) {
                    val playing = now
                    if (playing != null && !onPlayer && !onPair) {
                        MiniPlayer(playing, onOpen = { go.player(playing.episodeId, playing.subtitle) })
                    }
                    if (showBar) {
                        NavigationBar {
                            Tab.entries.forEach { tab ->
                                NavigationBarItem(
                                    selected = tab == selected,
                                    onClick = { go.tab(tab) },
                                    icon = { Icon(if (tab == selected) tab.selectedIcon else tab.icon, contentDescription = null) },
                                    label = { Text(tab.label) },
                                )
                            }
                        }
                    }
                }
            },
            snackbarHost = { SnackbarHost(snackbar) },
            contentWindowInsets = WindowInsets(0, 0, 0, 0),
        ) { inner ->
            NavHost(nav, startDestination = HomeRoute, modifier = Modifier.padding(inner).consumeWindowInsets(inner)) {
                composable<HomeRoute> {
                    HomeScreen(
                        onLink = { nav.navigate(LinkRoute(it)) },
                        onBrowse = { go.tab(Tab.Browse) },
                        onJob = { nav.navigate(JobRoute(it)) },
                        onDigest = go::digest,
                        onPlay = go::play,
                        onLibrary = { go.tab(Tab.Library) },
                    )
                }
                composable<BrowseRoute> { BrowseScreen(browser) }
                composable<LibraryRoute> { LibraryScreen(onOpenDigest = go::digest, onPlay = go::play) }
                composable<SettingsRoute> { SettingsScreen(onJob = { nav.navigate(JobRoute(it.id)) }) }
                composable<LinkRoute> { e ->
                    val route = e.toRoute<LinkRoute>()
                    LinkScreen(
                        url = route.url,
                        onCapture = go::capture,
                        onSnapshot = { nav.navigate(SnapshotRoute(it)) },
                        onDigest = go::digest,
                        onBack = { nav.popBackStack() },
                    )
                }
                composable<SnapshotRoute> { e ->
                    val route = e.toRoute<SnapshotRoute>()
                    PreflightScreen(
                        snapshotId = route.id,
                        // The options screen is done once the digest is under way.
                        onStarted = { job -> nav.navigate(JobRoute(job.id)) { popUpTo<SnapshotRoute> { inclusive = true } } },
                        onDigest = go::digest,
                        onOpenThread = go::reddit,
                        onBack = { nav.popBackStack() },
                    )
                }
                composable<JobRoute> { e ->
                    val route = e.toRoute<JobRoute>()
                    JobScreen(
                        jobId = route.id,
                        onDone = go::jobDone,
                        onDigest = go::digest,
                        onRetried = { job -> nav.navigate(JobRoute(job.id)) { popUpTo<JobRoute> { inclusive = true } } },
                        onBack = { nav.popBackStack() },
                    )
                }
                composable<DigestRoute> { e ->
                    val route = e.toRoute<DigestRoute>()
                    DigestScreen(
                        digestId = route.id,
                        version = route.version,
                        nav = DigestNav(
                            back = { nav.popBackStack() },
                            job = { job -> nav.navigate(JobRoute(job.id)) },
                            listen = go::play,
                            version = { v -> nav.navigate(DigestRoute(route.id, v)) },
                            current = { go.backTo(DigestRoute(route.id)) },
                            snapshot = { id -> nav.navigate(SnapshotRoute(id)) },
                            openReddit = go::reddit,
                            deleted = { go.leaveDigest(route.id) },
                        ),
                    )
                }
                composable<PlayerRoute> { e ->
                    val route = e.toRoute<PlayerRoute>()
                    PlayerScreen(
                        episodeId = route.episodeId,
                        autoplay = route.autoplay,
                        subtitle = route.subtitle,
                        onBack = { nav.popBackStack() },
                        onDigest = { id -> go.backTo(DigestRoute(id)) },
                        onOpenReddit = go::reddit,
                    )
                }
                composable<PairRoute> { e ->
                    val route = e.toRoute<PairRoute>()
                    // Pairing with another server: once paired, the screens start afresh (see ListenerRoot).
                    PairScreen(
                        prefill = PairingLink(route.server, route.code),
                        signedOutReason = null,
                        replacing = true,
                        onPaired = {},
                        onBack = { nav.popBackStack() },
                    )
                }
            }
        }
    }
}

/** Where the screens' buttons lead, shared by the screens. */
private class Navigator(private val nav: NavHostController, private val browser: BrowserController) {
    fun tab(tab: Tab) {
        nav.navigate(tab.route) {
            popUpTo(nav.graph.findStartDestination().id) { saveState = true }
            launchSingleTop = true
            restoreState = true
        }
    }

    fun digest(id: String) = nav.navigate(DigestRoute(id))

    fun play(episode: EpisodeSummary, subtitle: String) = nav.navigate(PlayerRoute(episode.id, autoplay = true, subtitle = subtitle))

    fun player(episodeId: String, subtitle: String) = nav.navigate(PlayerRoute(episodeId, subtitle = subtitle)) { launchSingleTop = true }

    /** Opens a Reddit page in the built-in browser. */
    fun reddit(url: String) {
        browser.open(url)
        tab(Tab.Browse)
    }

    /** Captures a thread in the built-in browser ([replace]: instead of the screen showing). */
    fun capture(url: String, replace: Boolean) {
        if (replace) nav.popBackStack()
        browser.open(url, autoCapture = true)
        tab(Tab.Browse)
    }

    /** Goes back to [route] if it's the screen underneath, else opens it in place of this one. */
    fun backTo(route: DigestRoute) {
        val previous = nav.previousBackStackEntry
        if (previous != null && previous.destination.isAt(DigestRoute::class) && previous.toRoute<DigestRoute>() == route) {
            nav.popBackStack()
        } else {
            val current = nav.currentBackStackEntry
            nav.navigate(route) {
                if (current != null && current.destination.isAt(DigestRoute::class)) popUpTo<DigestRoute> { inclusive = true }
            }
        }
    }

    /** After deleting a digest: leave every screen of it (its versions included). */
    fun leaveDigest(id: String) {
        while (true) {
            val current = nav.currentBackStackEntry ?: return
            val isIt = current.destination.isAt(DigestRoute::class) && current.toRoute<DigestRoute>().id == id
            if (!isIt || !nav.popBackStack()) return
        }
    }

    /** A job finished while you watched: on to what it made, like the web app's job page. */
    fun jobDone(job: Job) {
        val target = job.target
        val digestId = target?.digestId ?: job.digestId
        val next: Any? = when {
            target?.type == "voices" -> null
            target?.type == "episode" && target.episodeId != null -> PlayerRoute(target.episodeId)
            digestId != null -> DigestRoute(digestId)
            else -> null
        }
        when {
            next == null -> nav.popBackStack()
            // A rewrite started from the digest: back to it (it refreshes itself).
            next is DigestRoute && nav.previousBackStackEntry?.let { it.destination.isAt(DigestRoute::class) && it.toRoute<DigestRoute>() == next } == true ->
                nav.popBackStack()
            else -> nav.navigate(next) { popUpTo<JobRoute> { inclusive = true } }
        }
    }
}

private fun NavDestination?.isAt(route: KClass<*>): Boolean = this?.hasRoute(route) == true
