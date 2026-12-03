package app.redditlistener.ui.snapshot

import android.Manifest
import android.os.Build
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material3.AssistChip
import androidx.compose.material3.BottomAppBar
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.lifecycle.ViewModel
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewModelScope
import app.redditlistener.AppContainer
import app.redditlistener.core.Format
import app.redditlistener.data.api.ApiException
import app.redditlistener.data.api.Choice
import app.redditlistener.data.api.DigestOptions
import app.redditlistener.data.api.Estimate
import app.redditlistener.data.api.Job
import app.redditlistener.data.api.Snapshot
import app.redditlistener.ui.common.ChoiceList
import app.redditlistener.ui.common.LoadContent
import app.redditlistener.ui.common.Load
import app.redditlistener.ui.common.LocalContainer
import app.redditlistener.ui.common.LocalSnackbar
import app.redditlistener.ui.common.Notice
import app.redditlistener.ui.common.SwitchRow
import app.redditlistener.ui.common.Tone
import app.redditlistener.ui.common.containerViewModel
import app.redditlistener.ui.common.friendly
import app.redditlistener.ui.common.load
import app.redditlistener.ui.common.readingWidth
import kotlinx.coroutines.FlowPreview
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.flow.debounce
import kotlinx.coroutines.flow.drop
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

class PreflightViewModel(private val container: AppContainer, private val snapshotId: String) : ViewModel() {
    private val _snapshot = MutableStateFlow<Load<Snapshot>>(Load.Loading)
    val snapshot: StateFlow<Load<Snapshot>> = _snapshot.asStateFlow()
    private val _options = MutableStateFlow(DigestOptions())
    val options: StateFlow<DigestOptions> = _options.asStateFlow()
    private val _estimate = MutableStateFlow<Estimate?>(null)
    val estimate: StateFlow<Estimate?> = _estimate.asStateFlow()
    private val _estimating = MutableStateFlow(false)
    val estimating: StateFlow<Boolean> = _estimating.asStateFlow()
    private val _starting = MutableStateFlow(false)
    val starting: StateFlow<Boolean> = _starting.asStateFlow()

    init {
        refresh()
        @OptIn(FlowPreview::class)
        viewModelScope.launch {
            _options.drop(1).debounce(400).collectLatest { options ->
                if (!valid(options)) return@collectLatest
                _estimating.value = true
                try {
                    _estimate.value = container.api.estimate(snapshotId, options)
                } catch (_: ApiException) {
                    // Keep the last estimate; the server checks again when the digest starts.
                } finally {
                    _estimating.value = false
                }
            }
        }
    }

    fun refresh() {
        viewModelScope.launch {
            val result = load { container.api.snapshot(snapshotId) }
            _snapshot.value = result
            (result as? Load.Ready)?.value?.let {
                _options.value = it.options
                _estimate.value = it.estimate
            }
        }
    }

    fun update(change: (DigestOptions) -> DigestOptions) = _options.update(change)

    fun valid(options: DigestOptions = _options.value) = options.maxComments in 50..100_000

    fun start(onStarted: (Job) -> Unit, onError: (String) -> Unit) {
        if (_starting.value || !valid()) return
        _starting.value = true
        viewModelScope.launch {
            try {
                val o = _options.value
                val job = container.api.startDigest(snapshotId, o.copy(focus = o.focus?.trim()?.ifEmpty { null }))
                container.jobWatcher.watch(job)
                onStarted(job)
            } catch (e: ApiException) {
                onError(e.friendly())
            } finally {
                _starting.value = false
            }
        }
    }
}

/**
 * The step before a digest is made (the web app's preflight page): what was captured, the
 * options, and what it will cost and take.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun PreflightScreen(
    snapshotId: String,
    onStarted: (Job) -> Unit,
    onDigest: (String) -> Unit,
    onOpenThread: (String) -> Unit,
    onBack: () -> Unit,
    vm: PreflightViewModel = containerViewModel { PreflightViewModel(it, snapshotId) },
) {
    val snapshot by vm.snapshot.collectAsStateWithLifecycle()
    val options by vm.options.collectAsStateWithLifecycle()
    val estimate by vm.estimate.collectAsStateWithLifecycle()
    val estimating by vm.estimating.collectAsStateWithLifecycle()
    val starting by vm.starting.collectAsStateWithLifecycle()
    val snackbar = LocalSnackbar.current
    val scope = rememberCoroutineScope()
    val container = LocalContainer.current

    // Ask for notifications the first time a digest starts, so you hear when it's ready.
    val notifications = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { }
    val start = {
        if (Build.VERSION.SDK_INT >= 33 && !container.prefs.settings.value.notificationsAsked) {
            scope.launch { container.prefs.update { it.copy(notificationsAsked = true) } }
            notifications.launch(Manifest.permission.POST_NOTIFICATIONS)
        }
        vm.start(onStarted) { message -> scope.launch { snackbar.showSnackbar(message) } }
    }

    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text("Make a digest") },
                navigationIcon = { IconButton(onClick = onBack) { Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back") } },
            )
        },
        bottomBar = {
            if (snapshot is Load.Ready) {
                BottomAppBar {
                    Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp), verticalAlignment = Alignment.CenterVertically) {
                        Column(Modifier.weight(1f)) {
                            estimate?.let { e ->
                                Text(costText(e), style = MaterialTheme.typography.titleMedium)
                                Text(e.totalLabel.ifBlank { Format.minutes(e.minutes * 60) }, style = MaterialTheme.typography.bodySmall)
                            }
                        }
                        Button(onClick = start, enabled = !starting && vm.valid(options)) {
                            if (starting) CircularProgressIndicator(Modifier.height(18.dp).width(18.dp), strokeWidth = 2.dp)
                            else Text("Make the digest")
                        }
                    }
                }
            }
        },
    ) { padding ->
        LoadContent(snapshot, onRetry = vm::refresh, modifier = Modifier.padding(padding)) { snap ->
            BoxWithConstraints(Modifier.fillMaxSize().padding(padding).imePadding()) {
                val wide = maxWidth >= 840.dp
                val scroll = rememberScrollState()
                if (wide) {
                    Row(Modifier.fillMaxSize().readingWidth(1100).padding(16.dp), horizontalArrangement = Arrangement.spacedBy(24.dp)) {
                        Column(Modifier.weight(1.4f).verticalScroll(scroll)) {
                            Header(snap, onOpenThread, onDigest)
                            Options(snap, options, vm::update)
                        }
                        Box(Modifier.weight(1f)) { EstimateCard(estimate, estimating, snap) }
                    }
                } else {
                    Column(Modifier.fillMaxSize().verticalScroll(scroll).readingWidth().padding(16.dp)) {
                        Header(snap, onOpenThread, onDigest)
                        EstimateCard(estimate, estimating, snap)
                        Options(snap, options, vm::update)
                    }
                }
            }
        }
    }
}

fun costText(e: Estimate): String = when {
    e.engine == "heuristic" -> "Free"
    e.highUsd > e.lowUsd + 0.005 -> "${Format.usd(e.lowUsd)}–${Format.usd(e.highUsd)}"
    else -> Format.usd(e.usd)
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun Header(snap: Snapshot, onOpenThread: (String) -> Unit, onDigest: (String) -> Unit) {
    val post = snap.post
    val cov = snap.coverage
    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
        Text(
            listOfNotNull(post.subreddit?.let { "r/$it" }, Format.epoch(post.createdUtc).takeIf { it.isNotEmpty() }?.let { "posted $it" },
                post.author?.let { "by u/$it" }).joinToString(" · "),
            style = MaterialTheme.typography.labelLarge,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        Text(post.title, style = MaterialTheme.typography.headlineSmall)
        Text(
            buildString {
                append("Captured ").append(Format.date(snap.capturedAt)).append(" · ").append(Format.plural(cov.captured, "comment"))
                if (cov.reported != null && cov.reported > cov.captured) append(" of ").append(Format.count(cov.reported)).append(" that Reddit reports")
            },
            style = MaterialTheme.typography.bodyMedium,
        )
        TextButton(onClick = { onOpenThread(snap.url) }, contentPadding = androidx.compose.foundation.layout.PaddingValues(0.dp)) {
            Text("Open on Reddit")
        }
        val warnings = buildList {
            if (cov.mode == "visible") add("This capture has only the comments that were visible on the page.")
            if (cov.unexpandedComments > 0) add("About ${Format.count(cov.unexpandedComments)} replies were not loaded (hidden behind “more replies”).")
            if (cov.partial && cov.unexpandedComments == 0) add("The capture is incomplete.")
            addAll(snap.notes.take(5))
        }
        if (warnings.isNotEmpty()) {
            Notice(Tone.Warning) { warnings.forEach { Text("• $it", style = MaterialTheme.typography.bodyMedium) } }
        }
        snap.previous?.let { prev ->
            Notice(Tone.Info) {
                Text(
                    "Captured before on ${Format.date(prev.capturedAt)}" +
                        (prev.commentCount?.let { " (${Format.plural(it, "comment")})" } ?: "") +
                        ". The digest will include a “What's new” section.",
                )
            }
        }
        if (snap.digests.isNotEmpty()) {
            Text("Digests of this capture:", style = MaterialTheme.typography.bodyMedium)
            FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                snap.digests.forEach { d -> AssistChip(onClick = { onDigest(d.id) }, label = { Text(Format.date(d.createdAt).ifEmpty { d.id }) }) }
            }
        }
        Spacer(Modifier.height(8.dp))
    }
}

@Composable
private fun Options(snap: Snapshot, options: DigestOptions, update: ((DigestOptions) -> DigestOptions) -> Unit) {
    fun choices(key: String): List<Choice> = snap.choices[key].orEmpty()
    Column(verticalArrangement = Arrangement.spacedBy(4.dp), modifier = Modifier.padding(top = 8.dp)) {
        Group("Length") { ChoiceList(choices("length"), options.length, { v -> update { it.copy(length = v) } }) }
        Group("Voices") { ChoiceList(choices("style"), options.style, { v -> update { it.copy(style = v) } }) }
        Group("Saying usernames aloud") {
            ChoiceList(choices("names"), options.names, { v -> update { it.copy(names = v) } })
            Hint("The written digest always shows usernames with links.")
        }
        Group("Which comments") {
            ChoiceList(choices("coverage"), options.coverage, { v -> update { it.copy(coverage = v) } })
            MaxComments(options.maxComments) { n -> update { it.copy(maxComments = n) } }
        }
        Group("Focus (optional)") {
            OutlinedTextField(
                value = options.focus.orEmpty(),
                onValueChange = { text -> update { it.copy(focus = text.take(500)) } },
                placeholder = { Text("e.g. “the legal side” or “what people with kids said”") },
                modifier = Modifier.fillMaxWidth(),
            )
        }
        Group("Before the audio") {
            ChoiceList(choices("review_gate"), options.reviewGate, { v -> update { it.copy(reviewGate = v) } })
            SwitchRow("Make an audio episode", options.makeAudio, onChange = { on -> update { it.copy(makeAudio = on) } })
            if (snap.engine != "heuristic") {
                SwitchRow(
                    "Economy",
                    options.economy,
                    onChange = { on -> update { it.copy(economy = on) } },
                    hint = "About half price for the reading step, but it can take up to an hour.",
                )
            }
        }
    }
}

@Composable
private fun MaxComments(value: Int, onChange: (Int) -> Unit) {
    var text by remember(value) { mutableStateOf(value.toString()) }
    val number = text.toIntOrNull()
    OutlinedTextField(
        value = text,
        onValueChange = { t ->
            text = t.filter { it.isDigit() }.take(6)
            text.toIntOrNull()?.let(onChange)
        },
        label = { Text("Up to this many comments") },
        isError = number == null || number !in 50..100_000,
        supportingText = { Text("Top-scoring first, keeping reply chains whole (50 to 100,000)") },
        singleLine = true,
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
        modifier = Modifier.fillMaxWidth().padding(top = 4.dp),
    )
}

@Composable
private fun EstimateCard(estimate: Estimate?, estimating: Boolean, snap: Snapshot) {
    Card(
        Modifier.fillMaxWidth().padding(vertical = 8.dp),
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceContainerHigh),
    ) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("Estimate", style = MaterialTheme.typography.titleMedium, modifier = Modifier.weight(1f))
                if (estimating) CircularProgressIndicator(Modifier.height(16.dp).width(16.dp), strokeWidth = 2.dp)
            }
            if (estimate == null) {
                Text("Working it out…")
                return@Column
            }
            Text(costText(estimate), style = MaterialTheme.typography.headlineMedium)
            if (estimate.engine == "heuristic") {
                Hint("Offline mode: no AI model, so the digest quotes commenters instead of summarizing them.")
            } else {
                Hint("Claude API usage, billed to your key. Limit per digest: ${Format.usd(snap.maxCostUsd)}.")
                if (estimate.overLimit) {
                    Notice(Tone.Warning) { Text("This may hit your cost limit; choose fewer comments or raise the limit in Settings.") }
                }
            }
            HorizontalDivider()
            Fact("Comments read", Format.count(estimate.commentsSelected))
            Fact("Left out", "${Format.count(estimate.commentsSkipped)} by the limit, ${Format.count(estimate.commentsNoise)} as noise")
            Fact("Takes", estimate.totalLabel)
            Fact("Thread type", (estimate.threadType ?: "discussion").replace('_', ' '))
        }
    }
}

@Composable
private fun Fact(label: String, value: String) {
    Row {
        Text(label, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.weight(1f))
        Text(value, style = MaterialTheme.typography.bodyMedium)
    }
}

@Composable
private fun Group(title: String, content: @Composable () -> Unit) {
    Text(title, style = MaterialTheme.typography.titleSmall, modifier = Modifier.padding(top = 12.dp, bottom = 2.dp))
    content()
}

@Composable
private fun Hint(text: String) {
    Text(text, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
}
