package app.redditlistener.ui.digest

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyListScope
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.MoreVert
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.outlined.Share
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.ListItem
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.PrimaryTabRow
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Tab
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LifecycleEventEffect
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import app.redditlistener.core.Format
import app.redditlistener.data.api.Digest
import app.redditlistener.data.api.DigestVersion
import app.redditlistener.data.api.EpisodeSummary
import app.redditlistener.data.api.Job
import app.redditlistener.data.api.Section
import app.redditlistener.data.api.Sentence
import app.redditlistener.data.api.Source
import app.redditlistener.ui.common.Badge
import app.redditlistener.ui.common.ConfirmDialog
import app.redditlistener.ui.common.EmptyState
import app.redditlistener.ui.common.ErrorState
import app.redditlistener.ui.common.Load
import app.redditlistener.ui.common.LoadContent
import app.redditlistener.ui.common.LocalSnackbar
import app.redditlistener.ui.common.Notice
import app.redditlistener.ui.common.SwitchRow
import app.redditlistener.ui.common.Tone
import app.redditlistener.ui.common.containerViewModel
import app.redditlistener.ui.common.openExternal
import app.redditlistener.ui.common.readingWidth
import app.redditlistener.ui.common.shareText
import app.redditlistener.ui.home.jobLabel
import app.redditlistener.ui.theme.LocalTones
import app.redditlistener.ui.theme.ReadingStyle
import kotlinx.coroutines.delay

private val TABS = listOf("Digest", "Script", "Sources", "History")

/** Everything the digest screen can lead to. */
class DigestNav(
    val back: () -> Unit,
    val job: (Job) -> Unit,
    val listen: (EpisodeSummary, String) -> Unit,
    val version: (Int) -> Unit,
    val current: () -> Unit,
    val snapshot: (String) -> Unit,
    val openReddit: (String) -> Unit,
    val deleted: () -> Unit,
)

/**
 * A digest to read, review and edit, like the web app's digest page: the audio panel, the checks,
 * the digest itself (edit mode turns every sentence into a tap target), the listening script, the
 * sources, and the version history.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun DigestScreen(
    digestId: String,
    version: Int,
    nav: DigestNav,
    vm: DigestViewModel = containerViewModel(key = "digest-$digestId-$version") { DigestViewModel(it, digestId, version) },
) {
    val state by vm.digest.collectAsStateWithLifecycle()
    val busy by vm.busy.collectAsStateWithLifecycle()
    val snackbar = LocalSnackbar.current
    val context = LocalContext.current
    var tab by rememberSaveable { mutableIntStateOf(0) }
    var editMode by rememberSaveable { mutableStateOf(false) }
    var sheetSentence by remember { mutableStateOf<Sentence?>(null) }
    var sheetSource by remember { mutableStateOf<Source?>(null) }
    var rewriteSection by remember { mutableStateOf<Section?>(null) }
    var confirmDelete by remember { mutableStateOf(false) }

    // Fresh whenever the screen comes back (after a job, from another tab), and while a job runs.
    LifecycleEventEffect(Lifecycle.Event.ON_RESUME) { vm.refresh() }
    val digest = state.valueOrNull
    LaunchedEffect(digest?.activeJob?.id) {
        while (digest?.activeJob != null) {
            delay(5000)
            vm.refresh()
        }
    }
    LaunchedEffect(Unit) { vm.messages.collect { snackbar.showSnackbar(it) } }
    LaunchedEffect(tab) { if (tab == 3) vm.loadVersions() }

    val sources = remember(digest) { digest?.sources.orEmpty().associateBy { it.id } }
    val editable = digest != null && !digest.readOnly
    val actions = TextActions(
        editable = editable,
        editMode = editMode && editable,
        onSentence = { sheetSentence = it },
        onCite = { cite -> sources[cite.sourceId]?.let { sheetSource = it } },
    )

    Scaffold(
        topBar = {
            Column {
                TopAppBar(
                    title = { Text(digest?.thread?.title ?: "Digest", maxLines = 1, overflow = TextOverflow.Ellipsis) },
                    navigationIcon = { IconButton(onClick = nav.back) { Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back") } },
                    actions = {
                        if (digest != null) {
                            IconButton(onClick = { vm.exportMarkdown { md -> shareText(context, md, digest.thread.title) } }) {
                                Icon(Icons.Outlined.Share, contentDescription = "Share as text")
                            }
                            DigestMenu(
                                digest,
                                onWeb = { vm.webUrl(digest.webPath)?.let { openExternal(context, it) } },
                                onReddit = { digest.thread.url?.let(nav.openReddit) },
                                onDelete = { confirmDelete = true },
                            )
                        }
                    },
                )
                if (digest != null) {
                    PrimaryTabRow(selectedTabIndex = tab) {
                        TABS.forEachIndexed { i, title -> Tab(selected = tab == i, onClick = { tab = i }, text = { Text(title) }) }
                    }
                }
            }
        },
    ) { padding ->
        LoadContent(state, onRetry = vm::refresh, modifier = Modifier.padding(padding)) { d ->
            if (busy) LinearProgressIndicator(Modifier.fillMaxWidth().padding(padding))
            LazyColumn(
                Modifier.fillMaxSize().padding(padding).readingWidth(),
                contentPadding = PaddingValues(start = 16.dp, end = 16.dp, top = 12.dp, bottom = 32.dp),
            ) {
                when (tab) {
                    0 -> digestTab(d, actions, sources, editMode, { editMode = it }, vm, nav,
                        onSheet = { sheetSentence = it }, onSource = { sheetSource = it }, onRewrite = { rewriteSection = it })
                    1 -> scriptTab(d, actions, editMode, { editMode = it }, vm, nav)
                    2 -> sourcesTab(d) { sheetSource = it }
                    else -> historyTab(d, vm, nav)
                }
            }
        }
    }

    sheetSentence?.let { s ->
        // Show the sentence as it is now (after a save, the digest has a new copy of it).
        val latest = vm.sentences[s.id] ?: s
        SentenceSheet(
            sentence = latest,
            editable = editable,
            busy = busy,
            onSave = { text -> vm.edit("edit_sentence", sentenceId = s.id, text = text) { sheetSentence = null } },
            onDelete = { vm.edit("delete_sentence", sentenceId = s.id) { sheetSentence = null } },
            onDismiss = { sheetSentence = null },
        )
    }
    sheetSource?.let { SourceSheet(it, onOpen = nav.openReddit, onDismiss = { sheetSource = null }) }
    rewriteSection?.let { section ->
        RewriteDialog(section, onDismiss = { rewriteSection = null }) { instruction ->
            rewriteSection = null
            vm.rewrite(section.id, instruction, nav.job)
        }
    }
    if (confirmDelete && digest != null) {
        ConfirmDialog(
            title = "Delete this digest?",
            text = "The digest, its versions and its audio are deleted from the server. The capture of the thread is kept.",
            confirm = "Delete",
            destructive = true,
            onConfirm = { vm.delete(nav.deleted) },
            onDismiss = { confirmDelete = false },
        )
    }
}

@Composable
private fun DigestMenu(digest: Digest, onWeb: () -> Unit, onReddit: () -> Unit, onDelete: () -> Unit) {
    var open by remember { mutableStateOf(false) }
    IconButton(onClick = { open = true }) { Icon(Icons.Filled.MoreVert, contentDescription = "More") }
    DropdownMenu(expanded = open, onDismissRequest = { open = false }) {
        if (digest.thread.url != null) DropdownMenuItem(text = { Text("Open the thread on Reddit") }, onClick = { open = false; onReddit() })
        if (digest.webPath != null) DropdownMenuItem(text = { Text("Open in the web app") }, onClick = { open = false; onWeb() })
        if (!digest.readOnly) {
            DropdownMenuItem(text = { Text("Delete digest", color = MaterialTheme.colorScheme.error) }, onClick = { open = false; onDelete() })
        }
    }
}

// ------------------------------------------------------------------------------------ Digest tab
@OptIn(ExperimentalLayoutApi::class)
private fun LazyListScope.digestTab(
    d: Digest,
    actions: TextActions,
    sources: Map<String, Source>,
    editMode: Boolean,
    setEditMode: (Boolean) -> Unit,
    vm: DigestViewModel,
    nav: DigestNav,
    onSheet: (Sentence) -> Unit,
    onSource: (Source) -> Unit,
    onRewrite: (Section) -> Unit,
) {
    item { Header(d, nav) }
    item { StatusNotices(d, vm, nav) }
    if (!d.readOnly) item { AudioPanel(d, vm, nav) }
    d.checks?.let { checks ->
        item {
            Card(Modifier.fillMaxWidth().padding(vertical = 6.dp), colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceContainer)) {
                Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text("Checks", style = MaterialTheme.typography.titleMedium)
                    Text(checks.summary, style = MaterialTheme.typography.bodyMedium)
                    if (checks.flagged.isNotEmpty()) {
                        Text(
                            "${Format.plural(checks.flagged.size, "sentence")} to look at" + if (actions.editable) ". Tap one to fix or delete it." else ".",
                            style = MaterialTheme.typography.titleSmall,
                        )
                        for (f in checks.flagged) {
                            val sentence = vm.sentences[f.sentenceId]
                            ListItem(
                                onClick = { sentence?.let(onSheet) },
                                enabled = sentence != null,
                                overlineContent = { Text("${f.locationLabel.ifBlank { f.location }} · ${f.severity ?: ""}") },
                                supportingContent = { Text(f.messages.joinToString(" · "), style = MaterialTheme.typography.bodySmall) },
                            ) { Text(f.text, maxLines = 3, overflow = TextOverflow.Ellipsis) }
                        }
                    }
                    checks.wholeDigest.forEach { Text(it.message, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant) }
                }
            }
        }
    }
    if (actions.editable) {
        item { SwitchRow("Edit mode: tap any sentence to change or delete it", editMode, setEditMode) }
    }
    if (d.contentNotes.isNotEmpty()) {
        item { Notice(Tone.Info, Modifier.padding(vertical = 6.dp)) { d.contentNotes.forEach { Text(it) } } }
    }
    if (d.tldr.isNotEmpty()) {
        item {
            Card(Modifier.fillMaxWidth().padding(vertical = 8.dp), colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.primaryContainer)) {
                Column(Modifier.padding(16.dp)) {
                    Text("In short", style = MaterialTheme.typography.titleMedium)
                    Spacer(Modifier.height(6.dp))
                    SentenceText(d.tldr, actions)
                }
            }
        }
    }
    d.tally?.let { tally -> item { Text("Verdicts: $tally", style = MaterialTheme.typography.bodyMedium, modifier = Modifier.padding(vertical = 6.dp)) } }
    d.sections.forEachIndexed { index, section ->
        item(key = "sec-" + section.id) {
            SectionHeader(section, index, d.sections.size, editable = actions.editable, aiWritten = d.engine != "heuristic", vm = vm, onRewrite = onRewrite)
        }
        if (section.intro.isNotEmpty()) {
            item(key = "intro-" + section.id) {
                SentenceText(section.intro, actions, modifier = Modifier.alpha(if (section.hidden) 0.55f else 1f).padding(bottom = 4.dp))
            }
        }
        items(section.points, key = { "pt-" + section.id + "-" + it.id }) { point ->
            Column(Modifier.alpha(if (section.hidden) 0.55f else 1f)) { PointView(point, actions, sources, onSource) }
        }
    }
}

@Composable
private fun Header(d: Digest, nav: DigestNav) {
    Column(verticalArrangement = Arrangement.spacedBy(4.dp), modifier = Modifier.padding(bottom = 8.dp)) {
        Text(
            listOfNotNull(d.thread.subreddit?.let { "r/$it" }, d.coverageNote).joinToString(" · "),
            style = MaterialTheme.typography.labelLarge,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        Text(d.thread.title, style = MaterialTheme.typography.headlineSmall)
        Text(
            buildString {
                append(if (d.engine == "heuristic") "Offline digest" else "AI-written digest")
                append(" · version ").append(d.version)
                if (d.version != d.currentVersion) append(" (current is ").append(d.currentVersion).append(")")
                if (d.costUsd > 0) append(" · cost ").append(Format.usd(d.costUsd))
            },
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        d.thread.url?.let { url ->
            TextButton(onClick = { nav.openReddit(url) }, contentPadding = PaddingValues(0.dp)) { Text("Open the thread on Reddit") }
        }
    }
}

@Composable
private fun StatusNotices(d: Digest, vm: DigestViewModel, nav: DigestNav) {
    Column(verticalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.padding(bottom = 8.dp)) {
        if (d.readOnly) {
            Notice(Tone.Warning) {
                Text("You're looking at an earlier version (${d.version}).")
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Button(onClick = { vm.restore(d.version, nav.current) }) { Text("Restore this version") }
                    TextButton(onClick = nav.current) { Text("Current version") }
                }
            }
        }
        d.activeJob?.let { job ->
            Notice(Tone.Info) {
                Text("${jobLabel(job.kind)} in progress (${job.message.ifBlank { "starting" }}). Edits you make meanwhile are kept in the history.")
                TextButton(onClick = { nav.job(job) }) { Text("Follow it") }
            }
        }
        d.newerSnapshot?.let { snap ->
            Notice(Tone.Info) {
                Text("There's a newer capture of this thread from ${Format.date(snap.capturedAt)}. Make a digest of it to hear what's new.")
                TextButton(onClick = { nav.snapshot(snap.id) }) { Text("Make a digest of it") }
            }
        }
    }
}

@Composable
private fun AudioPanel(d: Digest, vm: DigestViewModel, nav: DigestNav) {
    val tones = LocalTones.current
    val subtitle = d.thread.subreddit?.let { "r/$it" } ?: "Reddit Listener"
    Card(
        Modifier.fillMaxWidth().padding(vertical = 6.dp),
        colors = CardDefaults.cardColors(containerColor = if (d.heldForReview) tones.warningContainer else MaterialTheme.colorScheme.surfaceContainer),
    ) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            val episode = d.episode
            when {
                d.heldForReview -> {
                    val errors = d.checks?.errors ?: 0
                    Text("Waiting for your review", style = MaterialTheme.typography.titleMedium)
                    Text(
                        if (errors > 0) {
                            "${Format.plural(errors, "sentence")} failed a check: fix or delete ${if (errors == 1) "it" else "them"} below, then approve."
                        } else {
                            "You asked to review digests before the audio is made."
                        },
                    )
                    Button(onClick = { vm.makeAudio(approve = true, onJob = nav.job) }) { Text("Approve and make the audio") }
                }
                episode != null -> {
                    Button(onClick = { nav.listen(episode, subtitle) }) {
                        Icon(Icons.Filled.PlayArrow, contentDescription = null)
                        Text("Listen · ${Format.minutes(episode.durationS)}")
                    }
                    if (d.episodeStale) {
                        Text("You changed the digest after this episode was made.", style = MaterialTheme.typography.bodySmall)
                        OutlinedButton(onClick = { vm.makeAudio(approve = false, onJob = nav.job) }) { Text("Make new audio") }
                    }
                }
                else -> Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("No audio yet.", modifier = Modifier.weight(1f))
                    Button(onClick = { vm.makeAudio(approve = false, onJob = nav.job) }) { Text("Make the audio") }
                }
            }
            if (d.script?.stale == true) {
                Text("The listening script is older than your edits; it's rebuilt before the next audio.", style = MaterialTheme.typography.bodySmall)
                TextButton(onClick = { vm.rebuildScript(nav.job) }, contentPadding = PaddingValues(0.dp)) { Text("Rebuild the script now") }
            }
        }
    }
}

@Composable
private fun SectionHeader(
    section: Section,
    index: Int,
    count: Int,
    editable: Boolean,
    aiWritten: Boolean,
    vm: DigestViewModel,
    onRewrite: (Section) -> Unit,
) {
    val tones = LocalTones.current
    Column(Modifier.fillMaxWidth().padding(top = 22.dp, bottom = 4.dp)) {
        HorizontalDivider(Modifier.padding(bottom = 12.dp))
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(section.title, style = MaterialTheme.typography.titleLarge, modifier = Modifier.weight(1f).alpha(if (section.hidden) 0.55f else 1f))
            if (editable) {
                var open by remember { mutableStateOf(false) }
                IconButton(onClick = { open = true }) { Icon(Icons.Filled.MoreVert, contentDescription = "Section options") }
                DropdownMenu(expanded = open, onDismissRequest = { open = false }) {
                    DropdownMenuItem(
                        text = { Text(if (section.hidden) "Show this section" else "Hide this section") },
                        onClick = { open = false; vm.edit(if (section.hidden) "show_section" else "hide_section", sectionId = section.id) },
                    )
                    DropdownMenuItem(text = { Text("Move up") }, enabled = index > 0, onClick = { open = false; vm.edit("move_up", sectionId = section.id) })
                    DropdownMenuItem(text = { Text("Move down") }, enabled = index < count - 1, onClick = { open = false; vm.edit("move_down", sectionId = section.id) })
                    if (aiWritten) DropdownMenuItem(text = { Text("Rewrite this section") }, onClick = { open = false; onRewrite(section) })
                }
            }
        }
        Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            if (section.hidden) Badge("Hidden from the audio and exports")
            if (section.confidence == "low") Badge("Low confidence", color = tones.warningContainer)
        }
        section.statsLine?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant) }
    }
}

@Composable
private fun RewriteDialog(section: Section, onDismiss: () -> Unit, onRewrite: (String) -> Unit) {
    var instruction by rememberSaveable { mutableStateOf("") }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Rewrite “${section.title}”") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("The AI writes this section again from the same comments. Your other edits are kept.")
                OutlinedTextField(
                    value = instruction,
                    onValueChange = { instruction = it.take(500) },
                    label = { Text("Optional: how should it change?") },
                    modifier = Modifier.fillMaxWidth(),
                )
            }
        },
        confirmButton = { TextButton(onClick = { onRewrite(instruction) }) { Text("Rewrite") } },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}

// ------------------------------------------------------------------------------------ Script tab
private fun LazyListScope.scriptTab(
    d: Digest,
    actions: TextActions,
    editMode: Boolean,
    setEditMode: (Boolean) -> Unit,
    vm: DigestViewModel,
    nav: DigestNav,
) {
    val script = d.script
    if (script == null) {
        item { EmptyState("There's no listening script yet.") }
        return
    }
    item {
        Text(
            buildString {
                append("This is what the audio says")
                if (script.style == "two_hosts") append(", as a conversation between two hosts")
                append(": ")
                script.wordCount?.let { append(Format.plural(it, "word")).append(", ") }
                append("about ").append(Format.plural(script.minutes, "minute")).append(".")
            },
            style = MaterialTheme.typography.bodyMedium,
        )
        if (actions.editable) {
            SwitchRow("Edit mode", editMode, setEditMode)
            TextButton(onClick = { vm.rebuildScript(nav.job) }, contentPadding = PaddingValues(0.dp)) { Text("Rebuild the script from the digest") }
        }
    }
    for (chapter in script.chapters) {
        item(key = "ch-" + chapter.id) {
            Text(chapter.title, style = MaterialTheme.typography.titleLarge, modifier = Modifier.padding(top = 20.dp, bottom = 6.dp))
        }
        items(chapter.segments, key = { "seg-" + it.id }) { segment ->
            Column(Modifier.padding(vertical = 6.dp)) {
                if (segment.speaker != "narrator") {
                    Text(
                        segment.speakerLabel.ifBlank { if (segment.speaker == "host_a") "Host A" else "Host B" },
                        style = MaterialTheme.typography.labelLarge,
                        color = MaterialTheme.colorScheme.primary,
                    )
                }
                SentenceText(segment.sentences, actions)
            }
        }
    }
}

// ----------------------------------------------------------------------------------- Sources tab
private fun LazyListScope.sourcesTab(d: Digest, onSource: (Source) -> Unit) {
    if (d.sources.isEmpty()) {
        item { EmptyState("This digest doesn't cite any comments.") }
        return
    }
    items(d.sources, key = { it.id }) { source ->
        ListItem(
            onClick = { onSource(source) },
            leadingContent = { Text("${source.n}", style = MaterialTheme.typography.titleMedium, color = MaterialTheme.colorScheme.primary) },
            supportingContent = {
                Column {
                    Text(
                        listOfNotNull(
                            source.score?.let { Format.plural(it, "point") },
                            source.expertise?.let { "says they're $it" },
                            "original poster".takeIf { source.isOp },
                        ).joinToString(" · "),
                        style = MaterialTheme.typography.bodySmall,
                    )
                    val body = source.quote?.let { "“$it”" } ?: source.excerpt
                    body?.let { Text(it, style = ReadingStyle.copy(fontSize = MaterialTheme.typography.bodyMedium.fontSize), maxLines = 4, overflow = TextOverflow.Ellipsis) }
                }
            },
        ) { Text(source.who.ifBlank { "Someone" }) }
    }
}

// ----------------------------------------------------------------------------------- History tab
@OptIn(ExperimentalLayoutApi::class)
private fun LazyListScope.historyTab(d: Digest, vm: DigestViewModel, nav: DigestNav) {
    item {
        Text(
            "Every edit is saved as a new version. Look at an earlier one, or restore it (as a new version, so nothing is lost).",
            style = MaterialTheme.typography.bodyMedium,
            modifier = Modifier.padding(bottom = 8.dp),
        )
    }
    item {
        val state by vm.versions.collectAsStateWithLifecycle()
        when (val s = state) {
            Load.Loading -> LinearProgressIndicator(Modifier.fillMaxWidth())
            is Load.Failed -> ErrorState(s.message, onRetry = vm::loadVersions, Modifier.height(200.dp))
            is Load.Ready -> Column { s.value.forEach { v -> VersionRow(v, d, vm, nav) } }
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun VersionRow(v: DigestVersion, d: Digest, vm: DigestViewModel, nav: DigestNav) {
    var confirm by remember { mutableStateOf(false) }
    ListItem(
        supportingContent = {
            Column {
                Text(
                    listOfNotNull(Format.ago(v.createdAt), if (v.editedBy == "user") "You" else "Listener", v.note).joinToString(" · "),
                    style = MaterialTheme.typography.bodySmall,
                )
                if (!v.current) {
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        TextButton(onClick = { nav.version(v.version) }) { Text("View") }
                        TextButton(onClick = { confirm = true }) { Text("Restore") }
                    }
                }
            }
        },
        trailingContent = { if (v.current || v.version == d.currentVersion) Badge("current") },
    ) { Text("Version ${v.version}") }
    if (confirm) {
        ConfirmDialog(
            title = "Restore version ${v.version}?",
            text = "It becomes the newest version; the versions after it stay in the history.",
            confirm = "Restore",
            onConfirm = { vm.restore(v.version) { vm.refresh(); vm.loadVersions() } },
            onDismiss = { confirm = false },
        )
    }
}
