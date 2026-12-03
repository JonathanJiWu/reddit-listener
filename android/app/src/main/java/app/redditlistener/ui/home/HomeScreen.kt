package app.redditlistener.ui.home

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.ContentPaste
import androidx.compose.material.icons.outlined.Explore
import androidx.compose.material3.Button
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.ListItem
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalClipboard
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.ViewModel
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewModelScope
import app.redditlistener.AppContainer
import app.redditlistener.core.Format
import app.redditlistener.data.api.EpisodeSummary
import app.redditlistener.data.api.Job
import app.redditlistener.data.api.LibraryItem
import app.redditlistener.ui.common.EmptyState
import app.redditlistener.ui.common.ErrorState
import app.redditlistener.ui.common.Load
import app.redditlistener.ui.common.Panel
import app.redditlistener.ui.common.SectionTitle
import app.redditlistener.ui.common.containerViewModel
import app.redditlistener.ui.common.load
import app.redditlistener.ui.common.readingWidth
import app.redditlistener.ui.library.LibraryRow
import app.redditlistener.ui.library.subtitle
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.launch

data class HomeData(val active: List<Job>, val failed: List<Job>, val recent: List<LibraryItem>)

class HomeViewModel(private val container: AppContainer) : ViewModel() {
    private val _data = MutableStateFlow<Load<HomeData>>(Load.Loading)
    val data: StateFlow<Load<HomeData>> = _data.asStateFlow()
    private val _refreshing = MutableStateFlow(false)
    val refreshing: StateFlow<Boolean> = _refreshing.asStateFlow()
    val downloaded: StateFlow<Set<String>> = container.downloads.downloadedIds
        .stateIn(viewModelScope, SharingStarted.WhileSubscribed(5000), emptySet())

    fun refresh(pulled: Boolean = false) {
        viewModelScope.launch {
            if (pulled) _refreshing.value = true
            val result = load {
                // Both requests at once. Their own scope, so a failure (server unreachable, phone
                // removed) ends up in load's catch instead of failing the view model's scope.
                coroutineScope {
                    val jobs = async { container.api.jobs(limit = 12) }
                    val library = async { container.api.library() }
                    val all = jobs.await()
                    HomeData(
                        active = all.filter { it.status == "queued" || it.status == "running" },
                        failed = all.filter { it.failed }.take(3),
                        recent = library.await().items.take(6),
                    )
                }
            }
            if (result is Load.Ready || _data.value !is Load.Ready) _data.value = result
            _refreshing.value = false
        }
    }
}

/** Where to start: a link to digest, what's being made, and what you made last. */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun HomeScreen(
    onLink: (String) -> Unit,
    onBrowse: () -> Unit,
    onJob: (String) -> Unit,
    onDigest: (String) -> Unit,
    onPlay: (EpisodeSummary, String) -> Unit,
    onLibrary: () -> Unit,
    vm: HomeViewModel = containerViewModel { HomeViewModel(it) },
) {
    val data by vm.data.collectAsStateWithLifecycle()
    val refreshing by vm.refreshing.collectAsStateWithLifecycle()
    val downloaded by vm.downloaded.collectAsStateWithLifecycle()

    // Fresh on every visit, then every few seconds while something is being made (like the web page).
    LaunchedEffect(Unit) {
        while (true) {
            vm.refresh()
            delay(if (data.valueOrNull?.active?.isNotEmpty() == true) 4_000 else 30_000)
        }
    }

    Scaffold(topBar = { TopAppBar(title = { Text("Reddit Listener") }) }) { padding ->
        PullToRefreshBox(isRefreshing = refreshing, onRefresh = { vm.refresh(pulled = true) }, modifier = Modifier.padding(padding).fillMaxSize()) {
            LazyColumn(Modifier.fillMaxSize().readingWidth(), contentPadding = PaddingValues(bottom = 24.dp)) {
                item { LinkCard(onLink = onLink, onBrowse = onBrowse) }
                when (val state = data) {
                    Load.Loading -> item { LinearProgressIndicator(Modifier.fillMaxWidth().padding(16.dp)) }
                    is Load.Failed -> item { ErrorState(state.message, onRetry = { vm.refresh() }, Modifier.height(260.dp)) }
                    is Load.Ready -> {
                        val home = state.value
                        if (home.active.isNotEmpty()) {
                            item { SectionTitle("In progress", Modifier.padding(horizontal = 16.dp)) }
                            items(home.active, key = { "a-" + it.id }) { job -> JobRow(job) { onJob(job.id) } }
                        }
                        if (home.failed.isNotEmpty()) {
                            item { SectionTitle("Recently failed", Modifier.padding(horizontal = 16.dp)) }
                            items(home.failed, key = { "f-" + it.id }) { job -> JobRow(job) { onJob(job.id) } }
                        }
                        item {
                            SectionTitle("Recent digests", Modifier.padding(horizontal = 16.dp)) {
                                if (home.recent.isNotEmpty()) TextButton(onClick = onLibrary) { Text("Library") }
                            }
                        }
                        if (home.recent.isEmpty()) {
                            item { EmptyState("No digests yet. Paste a thread link above, or browse Reddit, to make your first one.") }
                        }
                        items(home.recent, key = { "d-" + it.id }) { item ->
                            LibraryRow(
                                item,
                                downloaded = item.episode?.id in downloaded,
                                onClick = { onDigest(item.id) },
                                onPlay = item.episode?.let { ep -> { onPlay(ep, subtitle(item)) } },
                            )
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun LinkCard(onLink: (String) -> Unit, onBrowse: () -> Unit) {
    var link by rememberSaveable { mutableStateOf("") }
    val clipboard = LocalClipboard.current
    val scope = rememberCoroutineScope()
    Panel(Modifier.fillMaxWidth().padding(16.dp)) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Text("Turn a Reddit thread into a digest you can listen to", style = MaterialTheme.typography.titleLarge)
            OutlinedTextField(
                value = link,
                onValueChange = { link = it },
                label = { Text("Thread link") },
                placeholder = { Text("https://www.reddit.com/r/…/comments/…") },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
                trailingIcon = {
                    IconButton(onClick = {
                        scope.launch {
                            val text = clipboard.getClipEntry()?.clipData?.takeIf { it.itemCount > 0 }?.getItemAt(0)?.text?.toString()
                            if (!text.isNullOrBlank()) link = text.trim()
                        }
                    }) { Icon(Icons.Outlined.ContentPaste, contentDescription = "Paste") }
                },
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri, imeAction = ImeAction.Go, autoCorrectEnabled = false),
                keyboardActions = KeyboardActions(onGo = { if (link.isNotBlank()) onLink(link.trim()) }),
            )
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Button(onClick = { onLink(link.trim()) }, enabled = link.isNotBlank()) { Text("Digest it") }
                OutlinedButton(onClick = onBrowse) {
                    Icon(Icons.Outlined.Explore, contentDescription = null)
                    Spacer(Modifier.padding(3.dp))
                    Text("Browse Reddit")
                }
            }
            Text(
                "Or share a thread to Reddit Listener from the Reddit app or your browser.",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}

/** The web app's words for job kinds (listener/jobs.py JOB_LABELS). */
fun jobLabel(kind: String): String = when (kind) {
    "digest" -> "Digest"
    "audio" -> "Audio"
    "section" -> "Section rewrite"
    "script" -> "Script rebuild"
    "tts_setup" -> "Voice download"
    else -> kind.replaceFirstChar { it.uppercase() }
}

@Composable
fun JobRow(job: Job, onClick: () -> Unit) {
    ListItem(
        onClick = onClick,
        overlineContent = { Text(jobLabel(job.kind)) },
        supportingContent = {
            Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Text(
                    if (job.failed) job.error ?: job.message else job.message.ifBlank { "Waiting to start…" },
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                    color = if (job.failed) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurfaceVariant,
                )
                if (!job.failed) LinearProgressIndicator(progress = { job.progress.toFloat() }, modifier = Modifier.fillMaxWidth())
            }
        },
        trailingContent = { if (!job.failed) Text("${(job.progress * 100).toInt()}%", style = MaterialTheme.typography.labelMedium) },
    ) { Text(job.title ?: jobLabel(job.kind), maxLines = 2, overflow = TextOverflow.Ellipsis) }
}

/** How a job's cost reads ("$0.42 so far"). */
fun costLabel(usd: Double): String = if (usd <= 0) "" else "${Format.usd(usd)} so far"
