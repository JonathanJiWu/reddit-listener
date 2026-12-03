package app.redditlistener.ui.digest

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.LinkAnnotation
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.TextLinkStyles
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.BaselineShift
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.text.withLink
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.em
import app.redditlistener.core.Format
import app.redditlistener.data.api.Cite
import app.redditlistener.data.api.Point
import app.redditlistener.data.api.PointQuote
import app.redditlistener.data.api.Sentence
import app.redditlistener.data.api.Source
import app.redditlistener.ui.common.Badge
import app.redditlistener.ui.theme.LocalTones
import app.redditlistener.ui.theme.ReadingStyle

/** What tapping text does: a sentence (to edit it or see its checks) or a citation. */
class TextActions(
    val editable: Boolean,
    val editMode: Boolean,
    val onSentence: (Sentence) -> Unit,
    val onCite: (Cite) -> Unit,
)

/** The worst check result on a sentence: "error", "warning" or null. */
fun worst(s: Sentence): String? = s.severity ?: s.flags.map { it.severity }.minByOrNull { if (it == "error") 0 else if (it == "warning") 1 else 2 }
    ?.takeIf { it == "error" || it == "warning" }

/**
 * Sentences as one paragraph. Citations are superscript numbers you can tap; sentences that
 * failed a check are highlighted; in edit mode every sentence is a tap target.
 */
@Composable
fun SentenceText(sentences: List<Sentence>, actions: TextActions, style: TextStyle = ReadingStyle, modifier: Modifier = Modifier) {
    val tones = LocalTones.current
    val scheme = MaterialTheme.colorScheme
    val current by rememberUpdatedState(actions)
    val text = remember(sentences, actions.editMode, scheme, tones) {
        buildAnnotatedString {
            sentences.forEachIndexed { i, s ->
                if (i > 0) append(' ')
                val severity = worst(s)
                val highlight = when (severity) {
                    "error" -> SpanStyle(background = scheme.errorContainer)
                    "warning" -> SpanStyle(background = tones.warningContainer)
                    else -> null
                }
                val tappable = actions.editMode || severity != null
                if (tappable) {
                    val linkStyle = (highlight ?: SpanStyle()).merge(
                        if (actions.editMode) SpanStyle(textDecoration = TextDecoration.Underline, color = scheme.onSurface) else SpanStyle(),
                    )
                    withLink(LinkAnnotation.Clickable("s:${s.id}", TextLinkStyles(style = linkStyle)) { current.onSentence(s) }) {
                        append(s.text)
                    }
                } else if (highlight != null) {
                    withStyle(highlight) { append(s.text) }
                } else {
                    append(s.text)
                }
                for (cite in s.cites) {
                    withLink(
                        LinkAnnotation.Clickable(
                            "c:${cite.sourceId}",
                            TextLinkStyles(
                                style = SpanStyle(
                                    color = scheme.primary,
                                    fontSize = 0.68.em,
                                    baselineShift = BaselineShift.Superscript,
                                    fontWeight = FontWeight.SemiBold,
                                ),
                            ),
                        ) { current.onCite(cite) },
                    ) { append(" ${cite.n}") }
                }
            }
        }
    }
    Text(text, style = style, modifier = modifier)
}

/** One point of a section: what kind of point it is (fact, view, advice…), its text, its quote. */
@OptIn(ExperimentalLayoutApi::class)
@Composable
fun PointView(point: Point, actions: TextActions, sources: Map<String, Source>, onSource: (Source) -> Unit, depth: Int = 0) {
    val tones = LocalTones.current
    val kindColor = when (point.kind) {
        "fact_claim", "correction" -> tones.fact
        "opinion", "verdict" -> tones.opinion
        else -> MaterialTheme.colorScheme.onSurfaceVariant
    }
    Column(Modifier.fillMaxWidth().padding(start = (depth * 16).dp, top = 10.dp)) {
        FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            val label = if (point.relation != "main" && point.relation != "answer" && point.relationLabel.isNotBlank()) {
                "${point.relationLabel} · ${point.kindLabel}"
            } else {
                point.kindLabel
            }
            Text(label.uppercase(), style = MaterialTheme.typography.labelSmall, color = kindColor, fontWeight = FontWeight.Bold)
            point.position?.let { pos ->
                if (pos.minority) Badge("Minority view", color = tones.warningContainer)
                if (pos.countPhrase.isNotBlank()) {
                    Text(pos.countPhrase, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
            }
        }
        SentenceText(point.sentences, actions)
        point.quote?.takeIf { !it.text.isNullOrBlank() }?.let { QuoteBlock(it, sources, onSource) }
        point.subPoints.forEach { PointView(it, actions, sources, onSource, depth + 1) }
    }
}

@Composable
private fun QuoteBlock(quote: PointQuote, sources: Map<String, Source>, onSource: (Source) -> Unit) {
    val source = sources[quote.sourceId]
    val bar = MaterialTheme.colorScheme.outlineVariant
    Column(
        Modifier
            .padding(top = 6.dp, start = 4.dp)
            .drawBehind { drawRect(bar, size = Size(3.dp.toPx(), size.height)) }
            .padding(start = 14.dp),
    ) {
        Text("“${quote.text}”", style = ReadingStyle.copy(fontStyle = FontStyle.Italic))
        Row {
            Text(
                buildString {
                    append("— ").append(quote.who)
                    quote.score?.let { append(" · ").append(Format.plural(it, "point")) }
                },
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            if (source != null) {
                TextButton(onClick = { onSource(source) }, contentPadding = androidx.compose.foundation.layout.PaddingValues(horizontal = 6.dp)) {
                    Text("Source ${source.n}", style = MaterialTheme.typography.labelSmall)
                }
            }
        }
    }
}

/** Who said it, where, and the comment itself: what a citation points to. */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SourceSheet(source: Source, onOpen: (String) -> Unit, onDismiss: () -> Unit) {
    ModalBottomSheet(onDismissRequest = onDismiss, sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)) {
        Column(Modifier.padding(horizontal = 20.dp).padding(bottom = 28.dp).verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Text("Source ${source.n}", style = MaterialTheme.typography.labelLarge, color = MaterialTheme.colorScheme.primary)
            Text(source.who.ifBlank { "Someone" }, style = MaterialTheme.typography.titleLarge)
            Text(
                listOfNotNull(
                    source.score?.let { Format.plural(it, "point") },
                    source.expertise?.let { "says they're $it" },
                    "original poster".takeIf { source.isOp },
                    source.kindLabel.takeIf { it.isNotBlank() },
                    Format.epoch(source.createdUtc).takeIf { it.isNotEmpty() },
                ).joinToString(" · "),
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            source.summary?.takeIf { it.isNotBlank() }?.let { Text(it, style = MaterialTheme.typography.bodyLarge) }
            val body = source.quote?.takeIf { it.isNotBlank() }?.let { "“$it”" } ?: source.excerpt
            body?.let { Text(it, style = ReadingStyle) }
            source.evidence?.takeIf { it.isNotBlank() }?.let {
                Text("Evidence: $it", style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            source.url?.let { url ->
                Button(onClick = { onDismiss(); onOpen(url) }) { Text("Open the comment on Reddit") }
            }
        }
    }
}

/**
 * A sentence's checks, and (when the digest can be edited) the fields to change or delete it.
 * The text keeps markers like {{who:u3}}, which fill in names and counts.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SentenceSheet(
    sentence: Sentence,
    editable: Boolean,
    busy: Boolean,
    onSave: (String) -> Unit,
    onDelete: () -> Unit,
    onDismiss: () -> Unit,
) {
    var text by rememberSaveable(sentence.id) { mutableStateOf(sentence.raw.ifBlank { sentence.text }) }
    val tones = LocalTones.current
    ModalBottomSheet(onDismissRequest = onDismiss, sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)) {
        Column(
            Modifier.padding(horizontal = 20.dp).padding(bottom = 28.dp).imePadding().verticalScroll(rememberScrollState()),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Text(if (editable) "Edit sentence" else "Sentence", style = MaterialTheme.typography.titleLarge)
            Text(sentence.text, style = ReadingStyle)
            for (flag in sentence.flags) {
                Row {
                    Badge(
                        if (flag.severity == "error") "Failed a check" else flag.severity.replaceFirstChar { it.uppercase() },
                        color = if (flag.severity == "error") MaterialTheme.colorScheme.errorContainer else tones.warningContainer,
                    )
                    Spacer(Modifier.width(8.dp))
                    Text(flag.message, style = MaterialTheme.typography.bodyMedium, modifier = Modifier.weight(1f))
                }
            }
            if (sentence.edited) {
                Text("You edited this sentence.", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            if (editable) {
                OutlinedTextField(
                    value = text,
                    onValueChange = { text = it.take(2000) },
                    label = { Text("Text") },
                    minLines = 3,
                    modifier = Modifier.fillMaxWidth(),
                    enabled = !busy,
                )
                Text(
                    "Markers like {{who:u3}} or {{support:P2}} fill in names and counts. Keep them, or write the words out yourself.",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Button(onClick = { onSave(text.trim()) }, enabled = !busy && text.isNotBlank()) { Text("Save") }
                    OutlinedButton(onClick = onDelete, enabled = !busy) { Text("Delete sentence", color = MaterialTheme.colorScheme.error) }
                    TextButton(onClick = onDismiss) { Text("Cancel") }
                }
            }
            Spacer(Modifier.height(8.dp))
        }
    }
}

/** For screen readers and tests: the plain text of sentences. */
fun plain(sentences: List<Sentence>): AnnotatedString = AnnotatedString(sentences.joinToString(" ") { it.text })
