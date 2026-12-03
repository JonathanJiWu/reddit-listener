package app.redditlistener.ui.home

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.ListItem
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.lifecycle.ViewModel
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewModelScope
import app.redditlistener.AppContainer
import app.redditlistener.core.Format
import app.redditlistener.core.RedditUrls
import app.redditlistener.data.api.LinkCheck
import app.redditlistener.ui.common.ErrorState
import app.redditlistener.ui.common.Load
import app.redditlistener.ui.common.SectionTitle
import app.redditlistener.ui.common.containerViewModel
import app.redditlistener.ui.common.load
import app.redditlistener.ui.common.readingWidth
import app.redditlistener.ui.library.LibraryRow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch

/** A link pulled out of shared text ("Check out this thread: https://…"). */
fun extractLink(text: String): String? = Regex("""https?://\S+""").find(text)?.value?.trimEnd('.', ',', ')', '"', '\'')
    ?: text.trim().takeIf { RedditUrls.parse(it) != null }

class LinkViewModel(private val container: AppContainer, private val url: String) : ViewModel() {
    private val _check = MutableStateFlow<Load<LinkCheck>>(Load.Loading)
    val check: StateFlow<Load<LinkCheck>> = _check.asStateFlow()

    init {
        refresh()
    }

    fun refresh() {
        viewModelScope.launch {
            _check.value = if (RedditUrls.parse(url) == null) {
                Load.Failed("That isn't a link to a Reddit thread. Copy the link from the thread's Share button and try again.")
            } else {
                load { container.api.checkLink(url) }
            }
        }
    }
}

/**
 * A pasted or shared link: if you've captured the thread before, offer what you have; otherwise go
 * straight to capturing it in the in-app browser.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun LinkScreen(
    url: String,
    onCapture: (url: String, replace: Boolean) -> Unit,
    onSnapshot: (String) -> Unit,
    onDigest: (String) -> Unit,
    onBack: () -> Unit,
    vm: LinkViewModel = containerViewModel { LinkViewModel(it, url) },
) {
    val check by vm.check.collectAsStateWithLifecycle()

    val ready = (check as? Load.Ready)?.value
    LaunchedEffect(ready) {
        if (ready != null && ready.snapshots.isEmpty() && ready.digests.isEmpty()) onCapture(ready.url, true)
    }

    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text("Thread link") },
                navigationIcon = { IconButton(onClick = onBack) { Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back") } },
            )
        },
    ) { padding ->
        when (val state = check) {
            Load.Loading -> Column(
                Modifier.fillMaxSize().padding(padding).padding(24.dp),
                verticalArrangement = Arrangement.Center,
            ) {
                CircularProgressIndicator()
                Spacer(Modifier.height(12.dp))
                Text("Checking the link…")
            }
            is Load.Failed -> ErrorState(state.message, onRetry = if (state.unreachable) vm::refresh else null, Modifier.padding(padding))
            is Load.Ready -> {
                val link = state.value
                if (link.snapshots.isEmpty() && link.digests.isEmpty()) {
                    Column(Modifier.fillMaxSize().padding(padding).padding(24.dp)) { Text("Opening the thread…") }
                } else {
                    LazyColumn(
                        Modifier.fillMaxSize().padding(padding).readingWidth(),
                        contentPadding = PaddingValues(16.dp),
                        verticalArrangement = Arrangement.spacedBy(4.dp),
                    ) {
                        item {
                            link.thread?.subreddit?.let { Text("r/$it", style = MaterialTheme.typography.labelLarge) }
                            Text(link.thread?.title ?: "This thread", style = MaterialTheme.typography.headlineSmall)
                            Spacer(Modifier.height(8.dp))
                            Text("You've captured this thread before.", style = MaterialTheme.typography.bodyLarge)
                            Spacer(Modifier.height(12.dp))
                            Button(onClick = { onCapture(link.url, false) }, modifier = Modifier.fillMaxWidth()) {
                                Text("Capture it again for the newest comments")
                            }
                        }
                        if (link.digests.isNotEmpty()) {
                            item { SectionTitle("Digests") }
                            items(link.digests, key = { it.id }) { d ->
                                LibraryRow(d, downloaded = false, onClick = { onDigest(d.id) }, onPlay = null)
                            }
                        }
                        if (link.snapshots.isNotEmpty()) {
                            item { SectionTitle("Captures") }
                            items(link.snapshots, key = { it.id }) { s ->
                                ListItem(
                                    onClick = { onSnapshot(s.id) },
                                    supportingContent = { Text("Make a new digest from this capture") },
                                ) {
                                    Text(
                                        listOfNotNull(
                                            "Captured ${Format.date(s.capturedAt)}",
                                            s.commentCount?.let { Format.plural(it, "comment") },
                                        ).joinToString(" · "),
                                    )
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}
