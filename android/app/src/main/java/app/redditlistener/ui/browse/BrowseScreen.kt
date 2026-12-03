package app.redditlistener.ui.browse

import android.view.ViewGroup
import android.widget.FrameLayout
import android.content.ClipData
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowForward
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Headphones
import androidx.compose.material.icons.filled.MoreVert
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.Star
import androidx.compose.material.icons.outlined.Home
import androidx.compose.material.icons.outlined.StarOutline
import androidx.compose.material3.AssistChip
import androidx.compose.material3.Button
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.ExtendedFloatingActionButton
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.InputChip
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.ListItem
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TextField
import androidx.compose.material3.TextFieldDefaults
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.platform.ClipEntry
import androidx.compose.ui.platform.LocalClipboard
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.text.TextRange
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.TextFieldValue
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.lifecycle.ViewModel
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewModelScope
import app.redditlistener.AppContainer
import app.redditlistener.capture.CaptureState
import app.redditlistener.core.Format
import app.redditlistener.core.RedditUrls
import app.redditlistener.data.api.BrowseStart
import app.redditlistener.ui.common.Load
import app.redditlistener.ui.common.LocalSnackbar
import app.redditlistener.ui.common.Notice
import app.redditlistener.ui.common.Panel
import app.redditlistener.ui.common.SectionTitle
import app.redditlistener.ui.common.Tone
import app.redditlistener.ui.common.containerViewModel
import app.redditlistener.ui.common.friendly
import app.redditlistener.ui.common.load
import app.redditlistener.ui.common.openExternal
import app.redditlistener.ui.common.readingWidth
import app.redditlistener.ui.common.shareText
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch

class BrowseViewModel(private val container: AppContainer) : ViewModel() {
    private val _start = MutableStateFlow<Load<BrowseStart>>(Load.Loading)
    val start: StateFlow<Load<BrowseStart>> = _start.asStateFlow()

    init {
        refresh()
    }

    fun refresh() {
        viewModelScope.launch { _start.value = load { container.api.browse() } }
    }

    fun favorites(): List<String> = _start.value.valueOrNull?.favorites.orEmpty()

    /** Adds or removes [name] from your subreddits (shared with the web app's Browse page). */
    suspend fun setFavorite(name: String, on: Boolean): String? {
        val clean = cleanSubreddit(name) ?: return "That isn't a subreddit name."
        val current = favorites()
        val next = if (on) (current.filterNot { it.equals(clean, true) } + clean) else current.filterNot { it.equals(clean, true) }
        return try {
            _start.value = Load.Ready(container.api.setFavorites(next))
            null
        } catch (e: Exception) {
            e.friendly()
        }
    }

    companion object {
        private val NAME = Regex("^[A-Za-z0-9][A-Za-z0-9_]{1,20}$")

        fun cleanSubreddit(raw: String): String? {
            val name = raw.trim().removePrefix("/").removePrefix("r/").removePrefix("R/").trim('/')
            return name.takeIf { NAME.matches(it) }
        }

        /** "https://www.reddit.com/r/AskHistorians/top/" → "AskHistorians". */
        fun subredditOf(url: String?): String? =
            url?.let { Regex("^https?://[^/]*reddit\\.com/r/([A-Za-z0-9_]{2,21})(?:/|$|\\?)").find(it)?.groupValues?.get(1) }
    }
}

@OptIn(ExperimentalMaterial3Api::class, ExperimentalLayoutApi::class)
@Composable
fun BrowseScreen(browser: BrowserController, vm: BrowseViewModel = containerViewModel { BrowseViewModel(it) }) {
    val state by browser.state.collectAsStateWithLifecycle()
    val capture by browser.capture.state.collectAsStateWithLifecycle()
    val start by vm.start.collectAsStateWithLifecycle()
    val snackbar = LocalSnackbar.current
    val scope = rememberCoroutineScope()
    val context = LocalContext.current

    BackHandler(enabled = !state.showStart) { browser.back() }

    LaunchedEffect(state.notice) {
        state.notice?.let {
            snackbar.showSnackbar(it)
            browser.clearNotice()
        }
    }
    LaunchedEffect(capture) {
        if ((capture as? CaptureState.Failed)?.cancelled == true) {
            browser.capture.reset()
            // Not in this effect: the reset restarts it, which would take the message away at once.
            scope.launch { snackbar.showSnackbar("Capture cancelled.") }
        }
    }

    val subreddit = if (state.showStart) null else BrowseViewModel.subredditOf(state.url)
    val isFavorite = subreddit != null && vm.favorites().any { it.equals(subreddit, ignoreCase = true) }
    val capturable = !state.showStart && RedditUrls.isCapturable(state.url)
    val idle = capture is CaptureState.Idle || capture is CaptureState.Saved

    Scaffold(
        topBar = {
            TopAppBar(
                navigationIcon = {
                    IconButton(onClick = { if (state.showStart) browser.showPage() else browser.showStart() }) {
                        Icon(Icons.Outlined.Home, contentDescription = if (state.showStart) "Back to the page" else "Start page")
                    }
                },
                title = {
                    AddressBar(
                        url = if (state.showStart) null else state.url,
                        onGo = { browser.go(it) },
                    )
                },
                actions = {
                    if (!state.showStart) {
                        if (state.loading) {
                            IconButton(onClick = { browser.stopLoading() }) { Icon(Icons.Filled.Close, contentDescription = "Stop loading") }
                        } else {
                            IconButton(onClick = { browser.reload() }) { Icon(Icons.Filled.Refresh, contentDescription = "Reload") }
                        }
                    }
                    BrowserMenu(
                        state = state,
                        subreddit = subreddit,
                        isFavorite = isFavorite,
                        onForward = { browser.forward() },
                        onFavorite = {
                            scope.launch {
                                val error = vm.setFavorite(subreddit!!, !isFavorite)
                                snackbar.showSnackbar(error ?: if (isFavorite) "Removed r/$subreddit from your subreddits." else "Added r/$subreddit to your subreddits.")
                            }
                        },
                        onLogin = { browser.open(LOGIN_URL) },
                        onOpenOutside = { state.url?.let { openExternal(context, it) } },
                        onShare = { state.url?.let { shareText(context, it, state.title) } },
                    )
                },
            )
        },
        floatingActionButton = {
            if (capturable && idle && !state.loading && browser.captureSupported) {
                ExtendedFloatingActionButton(
                    onClick = { browser.startCapture() },
                    icon = { Icon(Icons.Filled.Headphones, contentDescription = null) },
                    text = { Text("Digest this thread") },
                )
            }
        },
    ) { padding ->
        Box(Modifier.fillMaxSize().padding(padding)) {
            if (state.showStart) {
                StartPage(
                    start = start,
                    onOpen = { browser.open(it) },
                    onRetry = { vm.refresh() },
                    onAddFavorite = { name ->
                        scope.launch { vm.setFavorite(name, true)?.let { snackbar.showSnackbar(it) } }
                    },
                    onRemoveFavorite = { name ->
                        scope.launch { vm.setFavorite(name, false)?.let { snackbar.showSnackbar(it) } }
                    },
                    captureSupported = browser.captureSupported,
                )
            } else {
                WebPage(browser)
                if (state.loading) {
                    LinearProgressIndicator(progress = { state.progress / 100f }, modifier = Modifier.fillMaxWidth().align(Alignment.TopCenter))
                }
                state.error?.let { error ->
                    Notice(Tone.Error, Modifier.align(Alignment.TopCenter).padding(12.dp)) {
                        Text(error)
                        TextButton(onClick = { browser.reload() }) { Text("Reload") }
                    }
                }
            }
            CapturePanel(
                capture = capture,
                onCancel = { browser.capture.cancel() },
                onRetry = {
                    browser.capture.reset()
                    browser.startCapture()
                },
                onRetryVisible = {
                    browser.capture.reset()
                    browser.startCapture(mode = "visible")
                },
                onLogin = {
                    browser.capture.reset()
                    browser.open(LOGIN_URL)
                },
                onDismiss = { browser.capture.reset() },
                modifier = Modifier.align(Alignment.BottomCenter).padding(12.dp),
            )
        }
    }
}

private const val LOGIN_URL = "https://www.reddit.com/login/"

@Composable
private fun AddressBar(url: String?, onGo: (String) -> Unit) {
    val focus = LocalFocusManager.current
    var focused by remember { mutableStateOf(false) }
    var field by remember { mutableStateOf(TextFieldValue("")) }
    val shown = url?.removePrefix("https://")?.removePrefix("http://")?.removeSuffix("/").orEmpty()
    LaunchedEffect(url, focused) {
        if (!focused) field = TextFieldValue(shown)
    }
    TextField(
        value = field,
        onValueChange = { field = it },
        modifier = Modifier
            .fillMaxWidth()
            .height(52.dp)
            .onFocusChanged { f ->
                if (f.isFocused && !focused) field = TextFieldValue(url ?: "", selection = TextRange(0, (url ?: "").length))
                focused = f.isFocused
            },
        placeholder = { Text("Search Reddit or type r/name", maxLines = 1, overflow = TextOverflow.Ellipsis) },
        singleLine = true,
        textStyle = MaterialTheme.typography.bodyMedium,
        shape = RoundedCornerShape(26.dp),
        colors = TextFieldDefaults.colors(
            focusedIndicatorColor = androidx.compose.ui.graphics.Color.Transparent,
            unfocusedIndicatorColor = androidx.compose.ui.graphics.Color.Transparent,
        ),
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri, imeAction = ImeAction.Go, autoCorrectEnabled = false),
        keyboardActions = KeyboardActions(onGo = {
            val text = field.text
            focus.clearFocus()
            if (text.isNotBlank()) onGo(text)
        }),
    )
}

@Composable
private fun BrowserMenu(
    state: BrowserState,
    subreddit: String?,
    isFavorite: Boolean,
    onForward: () -> Unit,
    onFavorite: () -> Unit,
    onLogin: () -> Unit,
    onOpenOutside: () -> Unit,
    onShare: () -> Unit,
) {
    var open by remember { mutableStateOf(false) }
    val clipboard = LocalClipboard.current
    val scope = rememberCoroutineScope()
    IconButton(onClick = { open = true }) { Icon(Icons.Filled.MoreVert, contentDescription = "More") }
    DropdownMenu(expanded = open, onDismissRequest = { open = false }) {
        if (!state.showStart) {
            DropdownMenuItem(
                text = { Text("Forward") },
                leadingIcon = { Icon(Icons.AutoMirrored.Filled.ArrowForward, contentDescription = null) },
                enabled = state.canGoForward,
                onClick = { open = false; onForward() },
            )
        }
        if (subreddit != null) {
            DropdownMenuItem(
                text = { Text(if (isFavorite) "Remove r/$subreddit from your subreddits" else "Add r/$subreddit to your subreddits") },
                leadingIcon = { Icon(if (isFavorite) Icons.Filled.Star else Icons.Outlined.StarOutline, contentDescription = null) },
                onClick = { open = false; onFavorite() },
            )
        }
        DropdownMenuItem(text = { Text("Log in to Reddit") }, onClick = { open = false; onLogin() })
        if (!state.showStart && state.url != null) {
            DropdownMenuItem(text = { Text("Copy link") }, onClick = {
                open = false
                scope.launch { clipboard.setClipEntry(ClipEntry(ClipData.newPlainText("Link", state.url))) }
            })
            DropdownMenuItem(text = { Text("Share link") }, onClick = { open = false; onShare() })
            DropdownMenuItem(text = { Text("Open in another browser") }, onClick = { open = false; onOpenOutside() })
        }
    }
}

@Composable
private fun WebPage(browser: BrowserController) {
    val web by browser.webView.collectAsStateWithLifecycle()
    // A new WebView (after a renderer crash) needs a new AndroidView.
    key(web) {
        AndroidView(
            factory = { context ->
                FrameLayout(context).apply {
                    val view = browser.view()
                    (view.parent as? ViewGroup)?.removeView(view)
                    addView(view, FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))
                }
            },
            onRelease = { frame -> frame.removeAllViews() },
            modifier = Modifier.fillMaxSize(),
        )
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun StartPage(
    start: Load<BrowseStart>,
    onOpen: (String) -> Unit,
    onRetry: () -> Unit,
    onAddFavorite: (String) -> Unit,
    onRemoveFavorite: (String) -> Unit,
    captureSupported: Boolean,
) {
    val data = start.valueOrNull
    LazyColumn(Modifier.fillMaxSize().readingWidth(), contentPadding = androidx.compose.foundation.layout.PaddingValues(16.dp)) {
        item {
            Text("Browse Reddit", style = MaterialTheme.typography.headlineSmall)
            Spacer(Modifier.height(6.dp))
            Text(
                "Find a thread on Reddit, then tap Digest this thread on its page. You don't need to copy any links.",
                style = MaterialTheme.typography.bodyLarge,
            )
            Spacer(Modifier.height(12.dp))
            if (!captureSupported) {
                Notice(Tone.Warning) {
                    Text("This phone's Android System WebView is too old to capture threads. Update it (and Chrome) from the Play Store, then restart the app.")
                }
                Spacer(Modifier.height(12.dp))
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Button(onClick = { onOpen("https://www.reddit.com/") }) { Text("Front page") }
                OutlinedButton(onClick = { onOpen("https://www.reddit.com/r/popular/") }) { Text("Popular") }
            }
            Spacer(Modifier.height(8.dp))
            Text(
                "Logged out, you can read public threads, but Reddit usually refuses the requests a full capture makes. " +
                    "Log in with your Reddit username and password (signing in with Google or Apple doesn't work inside apps).",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            TextButton(onClick = { onOpen(LOGIN_URL) }) { Text("Log in to Reddit") }
        }
        if (start is Load.Failed) {
            item {
                Notice(Tone.Warning) {
                    Text("Your subreddits and captured threads aren't available: ${start.message}")
                    TextButton(onClick = onRetry) { Text("Try again") }
                }
            }
        }
        item {
            SectionTitle("Your subreddits")
            val favorites = data?.favorites.orEmpty()
            if (favorites.isEmpty()) {
                Text(
                    "Add the subreddits you read most. They show up on the web app's Browse page too.",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            } else {
                FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    for (name in favorites) {
                        InputChip(
                            selected = false,
                            onClick = { onOpen("https://www.reddit.com/r/$name/") },
                            label = { Text("r/$name") },
                            trailingIcon = {
                                IconButton(onClick = { onRemoveFavorite(name) }, modifier = Modifier.width(24.dp)) {
                                    Icon(Icons.Filled.Close, contentDescription = "Remove r/$name")
                                }
                            },
                        )
                    }
                }
            }
            AddFavorite(onAddFavorite, enabled = data != null)
            val suggestions = data?.suggestions.orEmpty()
            if (suggestions.isNotEmpty()) {
                Spacer(Modifier.height(8.dp))
                Text("Ideas", style = MaterialTheme.typography.labelLarge)
                FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    for (name in suggestions) {
                        AssistChip(onClick = { onOpen("https://www.reddit.com/r/$name/") }, label = { Text("r/$name") })
                    }
                }
            }
        }
        val recent = data?.recent.orEmpty()
        if (recent.isNotEmpty()) {
            item { SectionTitle("Threads you've captured") }
            items(recent, key = { it.id }) { thread ->
                ListItem(
                    onClick = { thread.url?.let(onOpen) },
                    enabled = thread.url != null,
                    supportingContent = { Text("r/${thread.subreddit.orEmpty()} · open it to capture its newest comments") },
                ) { Text(thread.title, maxLines = 2, overflow = TextOverflow.Ellipsis) }
            }
        }
    }
}

@Composable
private fun AddFavorite(onAdd: (String) -> Unit, enabled: Boolean) {
    var name by rememberSaveable { mutableStateOf("") }
    Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(top = 8.dp)) {
        OutlinedTextField(
            value = name,
            onValueChange = { name = it.take(24) },
            placeholder = { Text("r/name") },
            singleLine = true,
            modifier = Modifier.weight(1f),
            keyboardOptions = KeyboardOptions(imeAction = ImeAction.Done, autoCorrectEnabled = false),
            keyboardActions = KeyboardActions(onDone = {
                if (name.isNotBlank()) {
                    onAdd(name)
                    name = ""
                }
            }),
        )
        Spacer(Modifier.width(8.dp))
        OutlinedButton(onClick = { onAdd(name); name = "" }, enabled = enabled && name.isNotBlank()) { Text("Add") }
    }
}

/** The capture's progress, or what went wrong, over the page. */
@Composable
private fun CapturePanel(
    capture: CaptureState,
    onCancel: () -> Unit,
    onRetry: () -> Unit,
    onRetryVisible: () -> Unit,
    onLogin: () -> Unit,
    onDismiss: () -> Unit,
    modifier: Modifier = Modifier,
) {
    when (capture) {
        is CaptureState.Running -> Panel(modifier.readingWidth(560)) {
            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(if (capture.uploading) "Sending the capture…" else "Capturing the thread…", style = MaterialTheme.typography.titleMedium)
                Text(
                    buildString {
                        append(capture.message)
                        if (capture.comments > 0 && !capture.message.contains(Format.count(capture.comments))) {
                            append(" · ").append(Format.plural(capture.comments, "comment"))
                        }
                    },
                    style = MaterialTheme.typography.bodyMedium,
                )
                LinearProgressIndicator(Modifier.fillMaxWidth())
                if (!capture.uploading) {
                    Text(
                        "Comments are read one page at a time, at Reddit's pace. Big threads take a few minutes; you can use other apps meanwhile.",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    TextButton(onClick = onCancel, modifier = Modifier.align(Alignment.End)) { Text("Cancel") }
                }
            }
        }
        is CaptureState.Failed -> if (!capture.cancelled) {
            Panel(modifier.readingWidth(560)) {
                Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("The capture didn't work", style = MaterialTheme.typography.titleMedium)
                    Text(capture.message, style = MaterialTheme.typography.bodyMedium)
                    if (capture.refused) {
                        Text(
                            "Logging in to Reddit in this browser usually helps. Or capture only the comments shown on the page.",
                            style = MaterialTheme.typography.bodySmall,
                        )
                    }
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.align(Alignment.End)) {
                        TextButton(onClick = onDismiss) { Text("Close") }
                        if (capture.refused) {
                            TextButton(onClick = onRetryVisible) { Text("Capture what's shown") }
                            TextButton(onClick = onLogin) { Text("Log in") }
                        }
                        Button(onClick = onRetry) { Text("Try again") }
                    }
                }
            }
        }
        else -> Unit
    }
}
