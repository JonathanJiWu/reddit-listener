package app.redditlistener.ui.library

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.outlined.CheckCircle
import androidx.compose.material.icons.outlined.DownloadDone
import androidx.compose.material.icons.outlined.Search
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilledTonalIconButton
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.ListItem
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.ViewModel
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewModelScope
import app.redditlistener.AppContainer
import app.redditlistener.core.Format
import app.redditlistener.data.api.Episode
import app.redditlistener.data.api.EpisodeSummary
import app.redditlistener.data.api.LibraryItem
import app.redditlistener.ui.common.Badge
import app.redditlistener.ui.common.EmptyState
import app.redditlistener.ui.common.ErrorState
import app.redditlistener.ui.common.Load
import app.redditlistener.ui.common.Notice
import app.redditlistener.ui.common.Tone
import app.redditlistener.ui.common.containerViewModel
import app.redditlistener.ui.common.load
import app.redditlistener.ui.common.readingWidth
import app.redditlistener.ui.theme.LocalTones
import kotlinx.coroutines.FlowPreview
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.flow.debounce
import kotlinx.coroutines.flow.drop
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.launch

class LibraryViewModel(private val container: AppContainer) : ViewModel() {
    private val _query = MutableStateFlow("")
    val query: StateFlow<String> = _query.asStateFlow()
    private val _items = MutableStateFlow<Load<List<LibraryItem>>>(Load.Loading)
    val items: StateFlow<Load<List<LibraryItem>>> = _items.asStateFlow()
    private val _refreshing = MutableStateFlow(false)
    val refreshing: StateFlow<Boolean> = _refreshing.asStateFlow()
    private val _downloadedOnly = MutableStateFlow(false)
    val downloadedOnly: StateFlow<Boolean> = _downloadedOnly.asStateFlow()

    val downloaded: StateFlow<Set<String>> = container.downloads.downloadedIds
        .stateIn(viewModelScope, SharingStarted.WhileSubscribed(5000), emptySet())

    /** Episodes on the phone, for when the server can't be reached. */
    fun offlineEpisodes(): List<Episode> = container.downloads.all()

    init {
        refresh()
        @OptIn(FlowPreview::class)
        viewModelScope.launch { _query.drop(1).debounce(350).collectLatest { refresh() } }
    }

    fun setQuery(text: String) {
        _query.value = text
    }

    fun setDownloadedOnly(on: Boolean) {
        _downloadedOnly.value = on
    }

    fun refresh(pulled: Boolean = false) {
        viewModelScope.launch {
            if (pulled) _refreshing.value = true
            val result = load { container.api.library(_query.value.trim()).items }
            // Keep the list on a failed refresh; show the error only when there's nothing to show.
            if (result is Load.Ready || _items.value !is Load.Ready) _items.value = result
            _refreshing.value = false
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun LibraryScreen(
    onOpenDigest: (String) -> Unit,
    onPlay: (EpisodeSummary, String) -> Unit,
    vm: LibraryViewModel = containerViewModel { LibraryViewModel(it) },
) {
    val items by vm.items.collectAsStateWithLifecycle()
    val query by vm.query.collectAsStateWithLifecycle()
    val refreshing by vm.refreshing.collectAsStateWithLifecycle()
    val downloaded by vm.downloaded.collectAsStateWithLifecycle()
    val downloadedOnly by vm.downloadedOnly.collectAsStateWithLifecycle()

    Scaffold(topBar = { TopAppBar(title = { Text("Library") }) }) { padding ->
        PullToRefreshBox(isRefreshing = refreshing, onRefresh = { vm.refresh(pulled = true) }, modifier = Modifier.padding(padding).fillMaxSize()) {
            LazyColumn(Modifier.fillMaxSize().readingWidth(), contentPadding = androidx.compose.foundation.layout.PaddingValues(bottom = 24.dp)) {
                item {
                    Column(Modifier.padding(horizontal = 16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        OutlinedTextField(
                            value = query,
                            onValueChange = vm::setQuery,
                            placeholder = { Text("Search titles and subreddits") },
                            leadingIcon = { Icon(Icons.Outlined.Search, contentDescription = null) },
                            singleLine = true,
                            modifier = Modifier.fillMaxWidth(),
                            keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                        )
                        FilterChip(
                            selected = downloadedOnly,
                            onClick = { vm.setDownloadedOnly(!downloadedOnly) },
                            label = { Text("Downloaded") },
                            leadingIcon = { Icon(Icons.Outlined.DownloadDone, contentDescription = null) },
                        )
                    }
                }
                when (val state = items) {
                    Load.Loading -> item { LinearProgressIndicator(Modifier.fillMaxWidth().padding(16.dp)) }
                    is Load.Failed -> {
                        val offline = vm.offlineEpisodes()
                        if (state.unreachable && offline.isNotEmpty()) {
                            item {
                                Notice(Tone.Warning, Modifier.padding(16.dp)) {
                                    Text("Can't reach the server, so here are the episodes downloaded to this phone. ${state.message}")
                                }
                            }
                            items(offline, key = { it.id }) { ep ->
                                EpisodeRow(ep.summary(), onClick = { onPlay(ep.summary(), "") })
                            }
                        } else {
                            item { ErrorState(state.message, onRetry = { vm.refresh() }) }
                        }
                    }
                    is Load.Ready -> {
                        val shown = if (downloadedOnly) state.value.filter { it.episode?.id in downloaded } else state.value
                        if (shown.isEmpty()) {
                            item {
                                EmptyState(
                                    when {
                                        downloadedOnly -> "Nothing downloaded yet. Open an episode and tap Download to listen offline."
                                        query.isNotBlank() -> "Nothing matches “${query.trim()}”."
                                        else -> "Your library is empty. Digests you make show up here, on the phone and on the web."
                                    },
                                )
                            }
                        }
                        items(shown, key = { it.id }) { item ->
                            LibraryRow(
                                item,
                                downloaded = item.episode?.id in downloaded,
                                onClick = { onOpenDigest(item.id) },
                                onPlay = item.episode?.let { ep -> { onPlay(ep, subtitle(item)) } },
                            )
                        }
                    }
                }
            }
        }
    }
}

fun subtitle(item: LibraryItem): String = item.subreddit?.let { "r/$it" } ?: "Reddit Listener"

/** One digest: its title, where it's from, and its episode if it has one. Home uses it too. */
@Composable
fun LibraryRow(item: LibraryItem, downloaded: Boolean, onClick: () -> Unit, onPlay: (() -> Unit)?) {
    val tones = LocalTones.current
    ListItem(
        onClick = onClick,
        overlineContent = if (item.status == "review") {
            { Badge("Waiting for your review", color = tones.warningContainer) }
        } else {
            null
        },
        supportingContent = {
            Column {
                Text(
                    listOfNotNull(
                        item.subreddit?.let { "r/$it" },
                        Format.ago(item.updatedAt ?: item.createdAt).takeIf { it.isNotEmpty() },
                        item.commentCount?.let { Format.plural(it, "comment") },
                    ).joinToString(" · "),
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                item.episode?.let { EpisodeProgress(it, downloaded) }
            }
        },
        trailingContent = if (onPlay != null) {
            {
                FilledTonalIconButton(onClick = onPlay) { Icon(Icons.Filled.PlayArrow, contentDescription = "Play") }
            }
        } else {
            null
        },
    ) { Text(item.title, maxLines = 2, overflow = TextOverflow.Ellipsis) }
}

@Composable
private fun EpisodeRow(episode: EpisodeSummary, onClick: () -> Unit) {
    ListItem(
        onClick = onClick,
        supportingContent = { EpisodeProgress(episode, downloaded = true) },
        trailingContent = { Icon(Icons.Filled.PlayArrow, contentDescription = "Play") },
    ) { Text(episode.title, maxLines = 2, overflow = TextOverflow.Ellipsis) }
}

/** "12 min · 4 min left" or "Played", plus a progress line; a tick when it's on the phone. */
@Composable
fun EpisodeProgress(episode: EpisodeSummary, downloaded: Boolean) {
    val fraction = remember(episode) {
        if (episode.durationS > 0) (episode.positionS / episode.durationS).toFloat().coerceIn(0f, 1f) else 0f
    }
    Column(Modifier.padding(top = 4.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            Text(
                buildString {
                    append(Format.minutes(episode.durationS))
                    when {
                        episode.finished -> append(" · Played")
                        episode.positionS > 5 -> append(" · ").append(Format.minutes(episode.durationS - episode.positionS)).append(" left")
                    }
                },
                style = MaterialTheme.typography.bodySmall,
            )
            if (episode.finished) Icon(Icons.Outlined.CheckCircle, contentDescription = null, modifier = Modifier.padding(0.dp))
            if (downloaded) {
                Icon(Icons.Outlined.DownloadDone, contentDescription = "Downloaded", tint = MaterialTheme.colorScheme.primary)
            }
        }
        if (!episode.finished && fraction > 0f) {
            LinearProgressIndicator(progress = { fraction }, modifier = Modifier.fillMaxWidth(0.6f))
        }
    }
}
