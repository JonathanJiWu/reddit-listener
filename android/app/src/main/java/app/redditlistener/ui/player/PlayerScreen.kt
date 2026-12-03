package app.redditlistener.ui.player

import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Bedtime
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Download
import androidx.compose.material.icons.filled.DownloadDone
import androidx.compose.material.icons.filled.MoreVert
import androidx.compose.material.icons.filled.Pause
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.outlined.ErrorOutline
import androidx.compose.material.icons.outlined.Forward
import androidx.compose.material.icons.outlined.Replay
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilledIconButton
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.ListItem
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.PrimaryTabRow
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Slider
import androidx.compose.material3.Surface
import androidx.compose.material3.Tab
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.input.pointer.PointerEventPass
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.LinkAnnotation
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.TextLinkStyles
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.BaselineShift
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.text.withLink
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.em
import androidx.compose.ui.unit.sp
import androidx.lifecycle.ViewModel
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewModelScope
import app.redditlistener.AppContainer
import app.redditlistener.core.Format
import app.redditlistener.data.AppSettings
import app.redditlistener.data.DownloadState
import app.redditlistener.data.api.Episode
import app.redditlistener.data.api.Paragraph
import app.redditlistener.data.api.Source
import app.redditlistener.playback.NowPlaying
import app.redditlistener.ui.common.Load
import app.redditlistener.ui.common.LoadContent
import app.redditlistener.ui.common.LocalContainer
import app.redditlistener.ui.common.LocalSnackbar
import app.redditlistener.ui.common.Notice
import app.redditlistener.ui.common.Tone
import app.redditlistener.ui.common.containerViewModel
import app.redditlistener.ui.common.friendly
import app.redditlistener.ui.common.load
import app.redditlistener.ui.common.readingWidth
import app.redditlistener.ui.digest.SourceSheet
import app.redditlistener.ui.theme.LocalTones
import app.redditlistener.ui.theme.ReadingStyle
import java.util.Locale
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.launch

class PlayerViewModel(
    private val container: AppContainer,
    private val episodeId: String,
    private val autoplay: Boolean,
    private val subtitle: String,
) : ViewModel() {
    private val _episode = MutableStateFlow<Load<Episode>>(Load.Loading)
    val episode: StateFlow<Load<Episode>> = _episode.asStateFlow()
    private val _offline = MutableStateFlow(false)
    /** Showing the copy saved on the phone because the server can't be reached. */
    val offline: StateFlow<Boolean> = _offline.asStateFlow()
    private val _messages = MutableSharedFlow<String>(extraBufferCapacity = 4)
    val messages: SharedFlow<String> = _messages
    val download: StateFlow<DownloadState> = container.downloads.state(episodeId)
        .stateIn(viewModelScope, SharingStarted.WhileSubscribed(5000), DownloadState.None)
    private var autoplayed = false

    init {
        refresh()
    }

    fun refresh() {
        viewModelScope.launch {
            var result = load { container.api.episode(episodeId) }
            val failed = result as? Load.Failed
            val local = if (failed?.unreachable == true) container.downloads.localEpisode(episodeId) else null
            if (local != null) result = Load.Ready(local)
            _offline.value = local != null
            // A failed refresh keeps what's on screen.
            if (result is Load.Ready || _episode.value !is Load.Ready) _episode.value = result
            val ep = result.valueOrNull
            if (autoplay && !autoplayed && ep != null) {
                autoplayed = true
                play(ep)
            }
        }
    }

    /** Plays [ep] where you left off, or from [fromS] (a chapter or a sentence you tapped). */
    fun play(ep: Episode, fromS: Double? = null) {
        viewModelScope.launch {
            try {
                container.player.play(ep, subtitle.ifBlank { "Reddit Listener" })
                if (fromS != null) container.player.seekTo((fromS * 1000).toLong())
            } catch (e: Exception) {
                _messages.tryEmit("Can't play this episode: ${e.friendly()}")
            }
        }
    }

    fun download() = container.downloads.enqueue(episodeId)
    fun cancelDownload() = container.downloads.cancel(episodeId)
    fun deleteDownload() = container.downloads.delete(episodeId)
}

/**
 * The episode: controls, chapters, and the transcript, which follows the audio (tap a sentence to
 * jump there, or a citation to see who said it).
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun PlayerScreen(
    episodeId: String,
    autoplay: Boolean,
    subtitle: String,
    onBack: () -> Unit,
    onDigest: (String) -> Unit,
    onOpenReddit: (String) -> Unit,
    vm: PlayerViewModel = containerViewModel(key = "player-$episodeId") { PlayerViewModel(it, episodeId, autoplay, subtitle) },
) {
    val container = LocalContainer.current
    val state by vm.episode.collectAsStateWithLifecycle()
    val offline by vm.offline.collectAsStateWithLifecycle()
    val download by vm.download.collectAsStateWithLifecycle()
    val now by container.player.state.collectAsStateWithLifecycle()
    val settings by container.prefs.settings.collectAsStateWithLifecycle()
    val snackbar = LocalSnackbar.current
    var source by remember { mutableStateOf<Source?>(null) }
    LaunchedEffect(Unit) { vm.messages.collect { snackbar.showSnackbar(it) } }

    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text("Listen") },
                navigationIcon = { IconButton(onClick = onBack) { Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back") } },
                actions = {
                    DownloadButton(download, onDownload = vm::download, onCancel = vm::cancelDownload, onDelete = vm::deleteDownload)
                    val ep = state.valueOrNull
                    if (ep != null) {
                        var open by remember { mutableStateOf(false) }
                        Box {
                            IconButton(onClick = { open = true }) { Icon(Icons.Filled.MoreVert, contentDescription = "More") }
                            DropdownMenu(expanded = open, onDismissRequest = { open = false }) {
                                DropdownMenuItem(text = { Text("Open the digest") }, onClick = { open = false; onDigest(ep.digestId) })
                            }
                        }
                    }
                },
            )
        },
    ) { padding ->
        LoadContent(state, onRetry = vm::refresh, modifier = Modifier.padding(padding)) { ep ->
            // The player's state, when it's this episode that's loaded.
            val mine = now?.takeIf { it.episodeId == ep.id }
            val seek: (Double) -> Unit = { s -> if (mine != null) container.player.seekTo((s * 1000).toLong()) else vm.play(ep, s) }
            BoxWithConstraints(Modifier.fillMaxSize().padding(padding)) {
                val wide = maxWidth >= 840.dp
                val controls = @Composable {
                    Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                        if (offline) Notice(Tone.Info) { Text("Playing the copy on this phone: the server can't be reached.") }
                        if (ep.stale) {
                            Notice(Tone.Info) { Text("The digest changed after this episode was made. Make new audio from the digest to hear the changes.") }
                        }
                        Text(ep.title, style = MaterialTheme.typography.headlineSmall)
                        Text(
                            listOfNotNull(
                                subtitle.ifBlank { null },
                                Format.minutes(ep.durationS),
                                ep.voices.joinToString(" & ") { it.label.ifBlank { it.voice } }.ifBlank { null },
                            ).joinToString(" · "),
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                        Controls(ep, mine, settings, onPlay = { vm.play(ep) })
                    }
                }
                if (wide) {
                    Row(Modifier.fillMaxSize()) {
                        Box(Modifier.weight(1f)) { controls() }
                        Box(Modifier.weight(1.2f)) { EpisodeText(ep, mine, onSeek = seek, onSource = { source = it }) }
                    }
                } else {
                    Column(Modifier.fillMaxSize()) {
                        Box(Modifier.readingWidth()) { controls() }
                        Box(Modifier.weight(1f)) { EpisodeText(ep, mine, onSeek = seek, onSource = { source = it }) }
                    }
                }
            }
        }
    }
    source?.let { SourceSheet(it, onOpen = onOpenReddit, onDismiss = { source = null }) }
}

@Composable
private fun DownloadButton(state: DownloadState, onDownload: () -> Unit, onCancel: () -> Unit, onDelete: () -> Unit) {
    when (state) {
        DownloadState.None -> IconButton(onClick = onDownload) { Icon(Icons.Filled.Download, contentDescription = "Download for offline listening") }
        is DownloadState.Running -> IconButton(onClick = onCancel) {
            Box(contentAlignment = Alignment.Center) {
                val fraction = state.fraction
                if (fraction != null) CircularProgressIndicator(progress = { fraction }, modifier = Modifier.size(26.dp), strokeWidth = 2.5.dp)
                else CircularProgressIndicator(Modifier.size(26.dp), strokeWidth = 2.5.dp)
                Icon(Icons.Filled.Close, contentDescription = "Cancel the download", modifier = Modifier.size(14.dp))
            }
        }
        DownloadState.Done -> Box {
            var menu by remember { mutableStateOf(false) }
            IconButton(onClick = { menu = true }) {
                Icon(Icons.Filled.DownloadDone, contentDescription = "Downloaded", tint = MaterialTheme.colorScheme.primary)
            }
            DropdownMenu(expanded = menu, onDismissRequest = { menu = false }) {
                DropdownMenuItem(text = { Text("Remove the download") }, onClick = { menu = false; onDelete() })
            }
        }
        is DownloadState.Failed -> IconButton(onClick = onDownload) {
            Icon(Icons.Outlined.ErrorOutline, contentDescription = "Download failed: ${state.message} Try again.", tint = MaterialTheme.colorScheme.error)
        }
    }
}

@Composable
private fun Controls(ep: Episode, now: NowPlaying?, settings: AppSettings, onPlay: () -> Unit) {
    val player = LocalContainer.current.player
    if (now == null) {
        Row(Modifier.fillMaxWidth().padding(vertical = 8.dp), horizontalArrangement = Arrangement.Center) {
            FilledIconButton(onClick = onPlay, modifier = Modifier.size(72.dp)) {
                Icon(Icons.Filled.PlayArrow, contentDescription = "Play", modifier = Modifier.size(40.dp))
            }
        }
        if (ep.positionS > 5 && !ep.finished) {
            Text(
                "Picks up at ${Format.clock(ep.positionS)}",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                textAlign = TextAlign.Center,
                modifier = Modifier.fillMaxWidth(),
            )
        }
        return
    }
    now.error?.let { Notice(Tone.Error) { Text(it) } }
    val duration = (now.durationMs.takeIf { it > 0 } ?: (ep.durationS * 1000).toLong()).coerceAtLeast(1)
    var dragging by remember { mutableStateOf<Float?>(null) }
    val position = dragging ?: (now.positionMs.toFloat() / duration).coerceIn(0f, 1f)
    Slider(
        value = position,
        onValueChange = { dragging = it },
        onValueChangeFinished = {
            dragging?.let { player.seekTo((it * duration).toLong()) }
            dragging = null
        },
        modifier = Modifier.semantics { contentDescription = "Position" },
    )
    Row {
        Text(Format.clock(position * duration / 1000.0), style = MaterialTheme.typography.labelMedium)
        Spacer(Modifier.weight(1f))
        Text("-" + Format.clock((1 - position) * duration / 1000.0), style = MaterialTheme.typography.labelMedium)
    }
    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceEvenly, verticalAlignment = Alignment.CenterVertically) {
        SkipButton(back = true, seconds = settings.skipBackS) { player.skip(-settings.skipBackS * 1000L) }
        FilledIconButton(onClick = { player.toggle() }, modifier = Modifier.size(72.dp)) {
            if (now.buffering) {
                CircularProgressIndicator(Modifier.size(32.dp), strokeWidth = 3.dp, color = MaterialTheme.colorScheme.onPrimary)
            } else {
                Icon(
                    if (now.isPlaying) Icons.Filled.Pause else Icons.Filled.PlayArrow,
                    contentDescription = if (now.isPlaying) "Pause" else "Play",
                    modifier = Modifier.size(40.dp),
                )
            }
        }
        SkipButton(back = false, seconds = settings.skipForwardS) { player.skip(settings.skipForwardS * 1000L) }
    }
    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
        SpeedButton(now.speed) { player.setSpeed(it) }
        SleepButton(now) { minutes, endOfChapter -> player.setSleep(minutes, endOfChapter) }
    }
}

@Composable
private fun SkipButton(back: Boolean, seconds: Int, onClick: () -> Unit) {
    IconButton(onClick = onClick, modifier = Modifier.size(56.dp)) {
        Box(contentAlignment = Alignment.Center) {
            Icon(
                if (back) Icons.Outlined.Replay else Icons.Outlined.Forward,
                contentDescription = if (back) "Back $seconds seconds" else "Forward $seconds seconds",
                modifier = Modifier.size(40.dp),
            )
            Text("$seconds", fontSize = 10.sp, fontWeight = FontWeight.Bold, modifier = Modifier.padding(top = 3.dp))
        }
    }
}

@Composable
private fun SpeedButton(speed: Float, onSpeed: (Float) -> Unit) {
    var open by remember { mutableStateOf(false) }
    Box {
        TextButton(onClick = { open = true }) { Text("Speed ${speedLabel(speed)}") }
        DropdownMenu(expanded = open, onDismissRequest = { open = false }) {
            AppSettings.SPEEDS.forEach { s ->
                DropdownMenuItem(
                    text = { Text(speedLabel(s), fontWeight = if (s == speed) FontWeight.Bold else FontWeight.Normal) },
                    onClick = { open = false; onSpeed(s) },
                )
            }
        }
    }
}

/** 1.0 → "1×", 1.5 → "1.5×", 1.75 → "1.75×". */
fun speedLabel(speed: Float): String = "%.2f".format(Locale.US, speed).trimEnd('0').trimEnd('.') + "×"

@Composable
private fun SleepButton(now: NowPlaying, onSleep: (Long, Boolean) -> Unit) {
    var open by remember { mutableStateOf(false) }
    // Refreshed with the player's ticks while it plays.
    val left = if (now.sleepAtWallMs > 0) ((now.sleepAtWallMs - System.currentTimeMillis()) / 60_000.0).coerceAtLeast(0.0) else null
    Box {
        TextButton(onClick = { open = true }) {
            Icon(Icons.Filled.Bedtime, contentDescription = null, modifier = Modifier.size(18.dp))
            Spacer(Modifier.width(6.dp))
            Text(
                when {
                    now.sleepEndOfChapter -> "Sleep: end of chapter"
                    left != null -> "Sleep in ${kotlin.math.ceil(left).toInt()} min"
                    else -> "Sleep timer"
                },
            )
        }
        DropdownMenu(expanded = open, onDismissRequest = { open = false }) {
            DropdownMenuItem(text = { Text("Off") }, onClick = { open = false; onSleep(0, false) })
            listOf(5L, 15L, 30L, 45L, 60L).forEach { m ->
                DropdownMenuItem(text = { Text("In $m minutes") }, onClick = { open = false; onSleep(m, false) })
            }
            DropdownMenuItem(text = { Text("At the end of this chapter") }, onClick = { open = false; onSleep(0, true) })
        }
    }
}

/** The transcript (following the audio) and the chapters, in tabs. */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun EpisodeText(ep: Episode, now: NowPlaying?, onSeek: (Double) -> Unit, onSource: (Source) -> Unit) {
    var tab by rememberSaveable { mutableIntStateOf(0) }
    Column(Modifier.fillMaxSize()) {
        PrimaryTabRow(selectedTabIndex = tab) {
            Tab(selected = tab == 0, onClick = { tab = 0 }, text = { Text("Transcript") })
            Tab(selected = tab == 1, onClick = { tab = 1 }, text = { Text("Chapters") })
        }
        if (tab == 0) Transcript(ep, now, onSeek, onSource) else Chapters(ep, now, onSeek)
    }
}

@Composable
private fun Chapters(ep: Episode, now: NowPlaying?, onSeek: (Double) -> Unit) {
    val positionS = (now?.positionMs ?: -1) / 1000.0
    if (ep.chapters.isEmpty()) {
        Text("This episode has no chapters.", modifier = Modifier.padding(16.dp))
        return
    }
    LazyColumn(Modifier.fillMaxSize().readingWidth(), contentPadding = PaddingValues(vertical = 8.dp)) {
        itemsIndexed(ep.chapters) { i, chapter ->
            val end = chapter.end ?: ep.chapters.getOrNull(i + 1)?.start ?: ep.durationS
            val current = positionS >= chapter.start && positionS < end
            ListItem(
                onClick = { onSeek(chapter.start) },
                leadingContent = { Text(Format.clock(chapter.start), style = MaterialTheme.typography.labelLarge) },
                supportingContent = { Text(Format.minutes(end - chapter.start)) },
            ) {
                Text(
                    chapter.title,
                    fontWeight = if (current) FontWeight.Bold else FontWeight.Normal,
                    color = if (current) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurface,
                )
            }
        }
    }
}

/** Where a sentence of the transcript is: its row in the list and its place in the paragraph. */
private data class Spot(val row: Int, val sentence: Int, val start: Double)

@Composable
private fun Transcript(ep: Episode, now: NowPlaying?, onSeek: (Double) -> Unit, onSource: (Source) -> Unit) {
    val sources = remember(ep) { ep.sources.associateBy { it.id } }
    // The list: a title per chapter, then its paragraphs.
    val rows: List<Any> = remember(ep) {
        buildList {
            ep.transcript.forEach { ch ->
                if (ch.title.isNotBlank()) add(ch.title)
                addAll(ch.paragraphs)
            }
        }
    }
    val spots = remember(rows) {
        rows.flatMapIndexed { i, row -> (row as? Paragraph)?.sentences?.mapIndexed { j, s -> Spot(i, j, s.start) }.orEmpty() }
    }
    if (spots.isEmpty()) {
        Text("This episode has no transcript.", modifier = Modifier.padding(16.dp))
        return
    }
    // The sentence being read: the last one that started (the transcript is in time order).
    val positionS = (now?.positionMs ?: -1) / 1000.0
    val playing: Spot? = if (now == null) null else {
        val found = spots.binarySearchBy(positionS) { it.start }
        spots.getOrNull(if (found >= 0) found else -found - 2)
    }
    val list = rememberLazyListState()
    var touchedAt by remember { mutableLongStateOf(0L) }
    FollowAudio(list, playing?.row, following = now?.isPlaying == true, touchedAt = touchedAt)

    LazyColumn(
        Modifier
            .fillMaxSize()
            .readingWidth()
            // Any touch pauses the following for a few seconds, so you can read back.
            .pointerInput(Unit) {
                awaitEachGesture {
                    awaitFirstDown(requireUnconsumed = false, pass = PointerEventPass.Initial)
                    touchedAt = System.currentTimeMillis()
                }
            },
        state = list,
        contentPadding = PaddingValues(16.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        itemsIndexed(rows) { i, row ->
            when (row) {
                is String -> Text(row, style = MaterialTheme.typography.titleMedium, modifier = Modifier.padding(top = 12.dp))
                is Paragraph -> TranscriptParagraph(
                    paragraph = row,
                    row = i,
                    playingSentence = if (playing?.row == i) playing.sentence else -1,
                    onSeek = onSeek,
                    onCite = { id -> sources[id]?.let(onSource) },
                )
            }
        }
    }
}

/** Keeps the sentence being read in view, unless you touched the transcript in the last few seconds. */
@Composable
private fun FollowAudio(list: LazyListState, row: Int?, following: Boolean, touchedAt: Long) {
    LaunchedEffect(row) {
        if (row != null && following && System.currentTimeMillis() - touchedAt > 6000) {
            list.animateScrollToItem((row - 1).coerceAtLeast(0))
        }
    }
}

@Composable
private fun TranscriptParagraph(paragraph: Paragraph, row: Int, playingSentence: Int, onSeek: (Double) -> Unit, onCite: (String) -> Unit) {
    val highlight = LocalTones.current.highlight
    val primary = MaterialTheme.colorScheme.primary
    val text = remember(paragraph, playingSentence, highlight, primary) {
        buildAnnotatedString {
            paragraph.sentences.forEachIndexed { j, s ->
                if (j > 0) append(' ')
                val style = if (j == playingSentence) SpanStyle(background = highlight) else SpanStyle()
                withLink(LinkAnnotation.Clickable("t:$row:$j", TextLinkStyles(style = style)) { onSeek(s.start) }) { append(s.text) }
                for (cite in s.cites) {
                    val citeStyle = SpanStyle(color = primary, fontSize = 0.68.em, baselineShift = BaselineShift.Superscript, fontWeight = FontWeight.SemiBold)
                    withLink(LinkAnnotation.Clickable("c:$row:$j:${cite.sourceId}", TextLinkStyles(style = citeStyle)) { onCite(cite.sourceId) }) {
                        append(" ${cite.n}")
                    }
                }
            }
        }
    }
    Column {
        if (paragraph.speakerLabel.isNotBlank() && paragraph.speaker != "narrator") {
            Text(paragraph.speakerLabel, style = MaterialTheme.typography.labelLarge, color = MaterialTheme.colorScheme.primary)
        }
        Text(text, style = ReadingStyle)
    }
}

/** The bar above the navigation while something plays: what it is, play/pause, and stop. */
@Composable
fun MiniPlayer(now: NowPlaying, onOpen: () -> Unit, modifier: Modifier = Modifier) {
    val player = LocalContainer.current.player
    Surface(tonalElevation = 3.dp, modifier = modifier.fillMaxWidth()) {
        Column {
            val fraction = if (now.durationMs > 0) (now.positionMs.toFloat() / now.durationMs).coerceIn(0f, 1f) else 0f
            LinearProgressIndicator(progress = { fraction }, modifier = Modifier.fillMaxWidth().height(2.dp), drawStopIndicator = {})
            Row(Modifier.padding(end = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                Column(
                    Modifier
                        .weight(1f)
                        .clickable(onClickLabel = "Open the player", onClick = onOpen)
                        .padding(start = 16.dp, top = 8.dp, bottom = 8.dp, end = 8.dp),
                ) {
                    Text(now.title, style = MaterialTheme.typography.bodyMedium, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    Text(
                        now.error ?: listOf(now.subtitle, Format.clock(now.positionMs / 1000.0) + " / " + Format.clock(now.durationMs / 1000.0))
                            .filter { it.isNotBlank() }
                            .joinToString(" · "),
                        style = MaterialTheme.typography.bodySmall,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        color = if (now.error != null) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                IconButton(onClick = { player.toggle() }) {
                    if (now.buffering) CircularProgressIndicator(Modifier.size(20.dp), strokeWidth = 2.dp)
                    else Icon(if (now.isPlaying) Icons.Filled.Pause else Icons.Filled.PlayArrow, contentDescription = if (now.isPlaying) "Pause" else "Play")
                }
                IconButton(onClick = { player.stop() }) { Icon(Icons.Filled.Close, contentDescription = "Stop and close") }
            }
        }
    }
}
