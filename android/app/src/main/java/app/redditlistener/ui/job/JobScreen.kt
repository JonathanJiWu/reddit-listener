package app.redditlistener.ui.job

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material3.Button
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.dp
import androidx.lifecycle.ViewModel
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewModelScope
import app.redditlistener.AppContainer
import app.redditlistener.data.api.ApiException
import app.redditlistener.data.api.Job
import app.redditlistener.data.api.JobEvent
import app.redditlistener.data.api.LogLine
import app.redditlistener.ui.common.Load
import app.redditlistener.ui.common.LoadContent
import app.redditlistener.ui.common.LocalSnackbar
import app.redditlistener.ui.common.Notice
import app.redditlistener.ui.common.SectionTitle
import app.redditlistener.ui.common.Tone
import app.redditlistener.ui.common.containerViewModel
import app.redditlistener.ui.common.friendly
import app.redditlistener.ui.common.load
import app.redditlistener.ui.common.readingWidth
import app.redditlistener.ui.home.costLabel
import app.redditlistener.ui.home.jobLabel
import app.redditlistener.ui.theme.LocalTones
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job as CoroutineJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

class JobViewModel(private val container: AppContainer, private val jobId: String) : ViewModel() {
    private val _job = MutableStateFlow<Load<Job>>(Load.Loading)
    val job: StateFlow<Load<Job>> = _job.asStateFlow()
    private val _logs = MutableStateFlow<List<LogLine>>(emptyList())
    val logs: StateFlow<List<LogLine>> = _logs.asStateFlow()
    private val _connection = MutableStateFlow<String?>(null)
    /** Set while the live updates are interrupted. */
    val connection: StateFlow<String?> = _connection.asStateFlow()
    private var following: CoroutineJob? = null

    init {
        refresh()
    }

    fun refresh() {
        viewModelScope.launch {
            val detail = load { container.api.job(jobId) }
            when (detail) {
                is Load.Ready -> {
                    _job.value = Load.Ready(detail.value.job)
                    _logs.value = detail.value.logs
                    if (!detail.value.job.finished) follow()
                }
                is Load.Failed -> _job.value = detail
                Load.Loading -> Unit
            }
        }
    }

    /** Live progress and log lines over server-sent events; polls if the stream keeps failing. */
    private fun follow() {
        if (following?.isActive == true) return
        following = viewModelScope.launch {
            try {
                container.jobEvents.follow(jobId).collect { event ->
                    _connection.value = null
                    when (event) {
                        is JobEvent.Log -> _logs.update { lines -> if (lines.any { it.id == event.line.id }) lines else lines + event.line }
                        is JobEvent.State -> _job.value = Load.Ready(event.job)
                        JobEvent.End -> Unit
                    }
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: ApiException) {
                _connection.value = "Live updates stopped (${e.friendly()}). Checking every few seconds instead."
                poll()
            }
        }
    }

    private suspend fun poll() {
        while (true) {
            delay(4000)
            val after = _logs.value.lastOrNull()?.id ?: 0
            try {
                val detail = container.api.job(jobId, after)
                _job.value = Load.Ready(detail.job)
                _logs.update { it + detail.logs.filter { line -> line.id > after } }
                if (detail.job.finished) return
            } catch (_: ApiException) {
                // Try again on the next tick.
            }
        }
    }

    fun cancel(onError: (String) -> Unit) = act(onError) { container.api.cancelJob(jobId) }

    fun retry(onRetried: (Job) -> Unit, onError: (String) -> Unit) = act(onError) {
        container.api.retryJob(jobId).also { job ->
            container.jobWatcher.watch(job)
            onRetried(job)
        }
    }

    private fun act(onError: (String) -> Unit, block: suspend () -> Job) {
        viewModelScope.launch {
            try {
                val job = block()
                if (job.id == jobId) {
                    _job.value = Load.Ready(job)
                    if (!job.finished) follow()
                }
            } catch (e: ApiException) {
                onError(e.friendly())
            }
        }
    }
}

/** A digest, audio or rewrite being made: progress, what happened, and where it leads. */
@OptIn(ExperimentalMaterial3Api::class, ExperimentalLayoutApi::class)
@Composable
fun JobScreen(
    jobId: String,
    onDone: (Job) -> Unit,
    onDigest: (String) -> Unit,
    onRetried: (Job) -> Unit,
    onBack: () -> Unit,
    vm: JobViewModel = containerViewModel { JobViewModel(it, jobId) },
) {
    val job by vm.job.collectAsStateWithLifecycle()
    val logs by vm.logs.collectAsStateWithLifecycle()
    val connection by vm.connection.collectAsStateWithLifecycle()
    val snackbar = LocalSnackbar.current
    val scope = rememberCoroutineScope()
    val onError: (String) -> Unit = { message -> scope.launch { snackbar.showSnackbar(message) } }
    val list = rememberLazyListState()

    // Done while you watch: go on to the digest or the episode.
    val current = job.valueOrNull
    var wasRunning by rememberSaveable { mutableStateOf(false) }
    LaunchedEffect(current?.status) {
        if (current == null) return@LaunchedEffect
        if (!current.finished) wasRunning = true
        if (current.succeeded && wasRunning) onDone(current)
    }
    // Follow the newest log line (items: the header, the log title, then the lines).
    LaunchedEffect(logs.size) { if (logs.isNotEmpty()) list.animateScrollToItem(logs.size + 1) }

    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text(current?.let { jobLabel(it.kind) } ?: "Job") },
                navigationIcon = { IconButton(onClick = onBack) { Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back") } },
            )
        },
    ) { padding ->
        LoadContent(job, onRetry = vm::refresh, modifier = Modifier.padding(padding)) { j ->
            LazyColumn(
                Modifier.fillMaxSize().padding(padding).readingWidth(),
                state = list,
                contentPadding = PaddingValues(16.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                item {
                    Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                        Text(j.title ?: jobLabel(j.kind), style = MaterialTheme.typography.headlineSmall)
                        LinearProgressIndicator(progress = { j.progress.toFloat() }, modifier = Modifier.fillMaxWidth())
                        Text(
                            buildString {
                                append(statusLabel(j.status))
                                val text = j.error ?: j.message
                                if (text.isNotBlank()) append(" · ").append(text)
                                costLabel(j.costUsd).takeIf { it.isNotEmpty() }?.let { append(" · ").append(it) }
                            },
                            style = MaterialTheme.typography.bodyLarge,
                            color = if (j.failed) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurface,
                        )
                        connection?.let { Notice(Tone.Warning) { Text(it) } }
                        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            if (j.status == "queued" || j.status == "running") {
                                OutlinedButton(onClick = { vm.cancel(onError) }) { Text("Cancel") }
                            }
                            if (j.failed || j.cancelled) {
                                Button(onClick = { vm.retry(onRetried, onError) }) { Text("Try again") }
                            }
                            if (j.succeeded) Button(onClick = { onDone(j) }) { Text("Continue") }
                            val digestId = j.digestId ?: j.target?.digestId
                            if (digestId != null && !j.succeeded) OutlinedButton(onClick = { onDigest(digestId) }) { Text("Open the digest") }
                        }
                        if (j.failed || j.cancelled) {
                            Text(
                                "Finished steps are reused, so trying again is quick and doesn't pay twice.",
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                        if (!j.finished) {
                            Text(
                                "You can leave this screen: the server keeps working, and the app tells you when it's done.",
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                    }
                }
                item { SectionTitle("What happened") }
                items(logs, key = { it.id }) { line -> LogRow(line) }
            }
        }
    }
}

fun statusLabel(status: String) = when (status) {
    "queued" -> "Waiting"
    "running" -> "Working"
    "done" -> "Done"
    "failed" -> "Failed"
    "cancelled" -> "Cancelled"
    else -> status.replaceFirstChar { it.uppercase() }
}

@Composable
private fun LogRow(line: LogLine) {
    val tones = LocalTones.current
    val color = when (line.level) {
        "error" -> MaterialTheme.colorScheme.error
        "warning" -> tones.warning
        else -> MaterialTheme.colorScheme.onSurface
    }
    Row {
        Text(
            line.ts.drop(11).take(8),
            style = MaterialTheme.typography.bodySmall.copy(fontFamily = FontFamily.Monospace),
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.width(72.dp),
        )
        Text(line.message, style = MaterialTheme.typography.bodyMedium, color = color, modifier = Modifier.weight(1f))
    }
}
