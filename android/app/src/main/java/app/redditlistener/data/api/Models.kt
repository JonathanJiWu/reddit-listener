@file:OptIn(ExperimentalSerializationApi::class)

package app.redditlistener.data.api

import kotlinx.serialization.ExperimentalSerializationApi
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonNamingStrategy
import kotlinx.serialization.json.JsonObject

/*
 * The JSON shapes of API v1 (listener/web/api.py and listener/web/presenters.py). Property names
 * are the JSON keys in camelCase; the snake_case naming strategy maps them. The unit tests decode
 * every file in contracts/api/ with unknown keys *rejected*, so a field the server adds shows up
 * here as a failing test rather than as a feature the phone silently lacks.
 */

/** How the app reads and writes API JSON (unknown keys are ignored at run time). */
val ApiJson: Json = Json {
    namingStrategy = JsonNamingStrategy.SnakeCase
    ignoreUnknownKeys = true
    explicitNulls = false
    coerceInputValues = true
    encodeDefaults = true
}

@Serializable
data class ErrorBody(val detail: String = "")

// ------------------------------------------------------------------ server and devices
@Serializable
data class ServerInfo(
    val app: String = "",
    val version: String = "",
    val api: Int = 0,
    val serverUrl: String = "",
    val pairingOpen: Boolean = false,
)

@Serializable
data class Device(
    val id: String,
    val name: String,
    val platform: String,
    val createdAt: String? = null,
    val lastSeenAt: String? = null,
    val current: Boolean = false,
)

@Serializable
data class PairRequest(val code: String, val name: String, val platform: String = "android")

@Serializable
data class PairedServer(val version: String = "", val api: Int = 0, val url: String = "")

@Serializable
data class PairResponse(val token: String, val device: Device, val server: PairedServer)

@Serializable
data class DeviceList(val devices: List<Device> = emptyList())

@Serializable
data class MeResponse(val device: Device)

// ------------------------------------------------------------------------------ browse
@Serializable
data class RecentThread(val id: String, val title: String, val subreddit: String? = null, val url: String? = null)

@Serializable
data class BrowseStart(
    val favorites: List<String> = emptyList(),
    val suggestions: List<String> = emptyList(),
    val recent: List<RecentThread> = emptyList(),
)

@Serializable
data class FavoritesBody(val favorites: List<String>)

// ------------------------------------------------------------------- links and captures
@Serializable
data class LinkBody(val url: String)

@Serializable
data class ThreadRef(val id: String, val title: String, val subreddit: String? = null)

@Serializable
data class SnapshotRef(val id: String, val capturedAt: String? = null, val commentCount: Int? = null)

@Serializable
data class LinkCheck(
    val kind: String,
    val postId: String? = null,
    val commentId: String? = null,
    val subreddit: String? = null,
    val url: String,
    val needsBrowser: Boolean = false,
    val sort: String? = null,
    val thread: ThreadRef? = null,
    val snapshots: List<SnapshotRef> = emptyList(),
    val digests: List<LibraryItem> = emptyList(),
)

@Serializable
data class CaptureResult(
    val snapshotId: String,
    val threadId: String,
    val title: String,
    val subreddit: String? = null,
    val commentCount: Int = 0,
    val reportedCount: Int? = null,
    val duplicate: Boolean = false,
    val warnings: List<String> = emptyList(),
    val webPath: String? = null,
)

// --------------------------------------------------------------------------- snapshots
@Serializable
data class DigestOptions(
    val length: String = "standard",
    val style: String = "narrator",
    val names: String = "main",
    val coverage: String = "top",
    val reviewGate: String = "auto_hold",
    val maxComments: Int = 2000,
    val focus: String? = null,
    val economy: Boolean = false,
    val makeAudio: Boolean = true,
)

@Serializable
data class Choice(val value: String, val label: String, val hint: String = "")

@Serializable
data class Estimate(
    val engine: String = "",
    val usd: Double = 0.0,
    val lowUsd: Double = 0.0,
    val highUsd: Double = 0.0,
    val inputTokens: Long = 0,
    val outputTokens: Long = 0,
    val minutes: Double = 0.0,
    val audioMinutes: Double = 0.0,
    val totalLabel: String = "",
    val chunks: Int = 0,
    val commentsSelected: Int = 0,
    val commentsNoise: Int = 0,
    val commentsSkipped: Int = 0,
    val threadType: String? = null,
    val overLimit: Boolean = false,
)

@Serializable
data class Post(
    val id: String,
    val title: String,
    val subreddit: String? = null,
    val author: String? = null,
    val createdUtc: Double? = null,
    val score: Int? = null,
    val numComments: Int? = null,
    val flair: String? = null,
    val isSelf: Boolean = true,
    val domain: String? = null,
    val nsfw: Boolean = false,
    val locked: Boolean = false,
    val archived: Boolean = false,
    val text: String = "",
)

@Serializable
data class Coverage(
    val captured: Int = 0,
    val reported: Int? = null,
    val withContent: Int = 0,
    val deleted: Int = 0,
    val removed: Int = 0,
    val unexpandedComments: Int = 0,
    val mode: String = "full",
    val partial: Boolean = false,
    val focusCommentId: String? = null,
)

@Serializable
data class DigestRef(val id: String, val createdAt: String? = null, val status: String = "")

@Serializable
data class Snapshot(
    val id: String,
    val threadId: String,
    val url: String,
    val capturedAt: String,
    val source: String = "",
    val post: Post,
    val coverage: Coverage,
    val notes: List<String> = emptyList(),
    val previous: SnapshotRef? = null,
    val digests: List<DigestRef> = emptyList(),
    val options: DigestOptions = DigestOptions(),
    val choices: Map<String, List<Choice>> = emptyMap(),
    val engine: String = "",
    val maxCostUsd: Double = 0.0,
    val estimate: Estimate = Estimate(),
    val webPath: String? = null,
)

@Serializable
data class OptionsBody(val options: DigestOptions)

// -------------------------------------------------------------------------------- jobs
@Serializable
data class JobTarget(
    val type: String,
    val digestId: String? = null,
    val episodeId: String? = null,
    val sectionId: String? = null,
)

@Serializable
data class Job(
    val id: String,
    val kind: String,
    val status: String,
    val stage: String? = null,
    val progress: Double = 0.0,
    val message: String = "",
    val error: String? = null,
    val costUsd: Double = 0.0,
    val digestId: String? = null,
    val result: JsonObject = JsonObject(emptyMap()),
    val finished: Boolean = false,
    val target: JobTarget? = null,
    val redirect: String? = null,
    val title: String? = null,
) {
    val failed: Boolean get() = status == "failed"
    val cancelled: Boolean get() = status == "cancelled"
    val succeeded: Boolean get() = status == "done"
}

@Serializable
data class LogLine(
    val id: Long,
    val ts: String = "",
    val level: String = "info",
    val stage: String? = null,
    val message: String = "",
)

@Serializable
data class JobEnvelope(val job: Job)

@Serializable
data class JobDetail(val job: Job, val logs: List<LogLine> = emptyList())

@Serializable
data class JobList(val jobs: List<Job> = emptyList())

// ----------------------------------------------------------------------------- library
@Serializable
data class EpisodeSummary(
    val id: String,
    val digestId: String,
    val digestVersion: Int = 1,
    val title: String = "",
    val durationS: Double = 0.0,
    val sizeBytes: Long = 0,
    val mime: String = "audio/mpeg",
    val createdAt: String? = null,
    val inFeed: Boolean = false,
    val audioPath: String = "",
    val positionS: Double = 0.0,
    val finished: Boolean = false,
)

@Serializable
data class LibraryItem(
    val id: String,
    val title: String,
    val subreddit: String? = null,
    val status: String = "ready",
    val threadId: String,
    val threadUrl: String? = null,
    val snapshotId: String,
    val capturedAt: String? = null,
    val commentCount: Int? = null,
    val currentVersion: Int = 1,
    val createdAt: String? = null,
    val updatedAt: String? = null,
    val episode: EpisodeSummary? = null,
)

@Serializable
data class Library(val items: List<LibraryItem> = emptyList(), val activeJobs: Int = 0)

// ----------------------------------------------------------------------------- digests
@Serializable
data class Cite(val sourceId: String, val n: Int)

@Serializable
data class Flag(val code: String = "", val severity: String = "warning", val message: String = "", val source: String? = null)

@Serializable
data class Sentence(
    val id: String,
    /** What to show: names filled in. */
    val text: String,
    /** What to edit: the stored text with its {{who:…}} placeholders. */
    val raw: String = "",
    val cites: List<Cite> = emptyList(),
    val flags: List<Flag> = emptyList(),
    val severity: String? = null,
    val edited: Boolean = false,
    val generated: Boolean = false,
    val signpost: Boolean = false,
    val verdict: String? = null,
)

@Serializable
data class Position(
    val id: String,
    val label: String,
    val countPhrase: String = "",
    val authors: Int = 0,
    val minority: Boolean = false,
)

@Serializable
data class PointQuote(
    val sourceId: String,
    val n: Int? = null,
    val text: String? = null,
    val who: String = "",
    val url: String? = null,
    val score: Int? = null,
)

@Serializable
data class Point(
    val id: String,
    val kind: String,
    val kindLabel: String = "",
    val relation: String = "main",
    val relationLabel: String = "",
    val position: Position? = null,
    val sentences: List<Sentence> = emptyList(),
    val quote: PointQuote? = null,
    val subPoints: List<Point> = emptyList(),
)

@Serializable
data class Section(
    val id: String,
    val kind: String,
    val title: String,
    val intro: List<Sentence> = emptyList(),
    val points: List<Point> = emptyList(),
    val statsLine: String? = null,
    val confidence: String? = null,
    val locked: Boolean = false,
    val hidden: Boolean = false,
)

@Serializable
data class ScriptSegment(
    val id: String,
    val speaker: String = "narrator",
    val speakerLabel: String = "",
    val sentences: List<Sentence> = emptyList(),
)

@Serializable
data class ScriptChapter(
    val id: String,
    val title: String = "",
    val sectionIds: List<String> = emptyList(),
    val generated: Boolean = false,
    val segments: List<ScriptSegment> = emptyList(),
)

@Serializable
data class Script(
    val style: String = "narrator",
    val stale: Boolean = false,
    val wordCount: Int? = null,
    val targetWords: Int? = null,
    val minutes: Int = 0,
    val chapters: List<ScriptChapter> = emptyList(),
)

@Serializable
data class Source(
    val n: Int,
    val id: String,
    val commentId: String? = null,
    val who: String = "",
    val authorKey: String? = null,
    val isOp: Boolean = false,
    val kind: String? = null,
    val kindLabel: String = "",
    val summary: String? = null,
    val quote: String? = null,
    val excerpt: String? = null,
    val score: Int? = null,
    val url: String? = null,
    val createdUtc: Double? = null,
    val depth: Int? = null,
    val expertise: String? = null,
    val evidence: String? = null,
)

@Serializable
data class FlaggedSentence(
    val location: String,
    val locationLabel: String = "",
    val inScript: Boolean = false,
    val sentenceId: String,
    val severity: String? = null,
    val text: String = "",
    val messages: List<String> = emptyList(),
)

@Serializable
data class Checks(
    val summary: String = "",
    val judge: String? = null,
    val sentencesChecked: Int = 0,
    val errors: Int = 0,
    val warnings: Int = 0,
    val unsupported: Int = 0,
    val revised: Int = 0,
    val dropped: Int = 0,
    val holdAudio: Boolean = false,
    val wholeDigest: List<Flag> = emptyList(),
    val flagged: List<FlaggedSentence> = emptyList(),
)

@Serializable
data class DigestThread(
    val postId: String,
    val title: String,
    val subreddit: String? = null,
    val url: String? = null,
    val author: String? = null,
    val createdUtc: Double? = null,
    val capturedAt: String? = null,
    val numComments: Int? = null,
    val flair: String? = null,
    val nsfw: Boolean = false,
    val locked: Boolean = false,
    val archived: Boolean = false,
)

@Serializable
data class Digest(
    val id: String,
    val title: String,
    /** "ready", or "review" when the audio waits for you to approve it. */
    val status: String,
    val version: Int,
    val currentVersion: Int,
    val readOnly: Boolean = false,
    val createdAt: String? = null,
    val updatedAt: String? = null,
    val snapshotId: String,
    val thread: DigestThread,
    val engine: String = "",
    val aiWritten: Boolean = false,
    val threadType: String? = null,
    val question: String? = null,
    val coverageNote: String? = null,
    val contentNotes: List<String> = emptyList(),
    val options: DigestOptions = DigestOptions(),
    val tldr: List<Sentence> = emptyList(),
    val tally: String? = null,
    val sections: List<Section> = emptyList(),
    val script: Script? = null,
    val sources: List<Source> = emptyList(),
    val checks: Checks? = null,
    val costUsd: Double = 0.0,
    val newContributions: Int = 0,
    val episode: EpisodeSummary? = null,
    val episodeStale: Boolean = false,
    val activeJob: Job? = null,
    val newerSnapshot: SnapshotRef? = null,
    val webPath: String? = null,
) {
    val heldForReview: Boolean get() = status == "review"
}

@Serializable
data class EditRequest(
    val action: String,
    val sentenceId: String? = null,
    val sectionId: String? = null,
    val text: String? = null,
    /** The version the edit was made on; the server answers 409 if the digest has moved on. */
    val baseVersion: Int? = null,
)

@Serializable
data class EditResponse(val checked: Boolean = false, val digest: Digest)

/** The 409 body of an edit made on an old version: the message, and the digest as it is now. */
@Serializable
data class EditConflict(val detail: String = "", val digest: Digest)

@Serializable
data class RewriteRequest(val sectionId: String, val instruction: String = "")

@Serializable
data class AudioRequest(val approve: Boolean = false)

@Serializable
data class DigestVersion(
    val version: Int,
    val editedBy: String = "",
    val note: String? = null,
    val createdAt: String? = null,
    val current: Boolean = false,
)

@Serializable
data class VersionList(val versions: List<DigestVersion> = emptyList())

@Serializable
data class RestoreRequest(val version: Int)

@Serializable
data class DigestEnvelope(val digest: Digest)

// ---------------------------------------------------------------------------- episodes
@Serializable
data class Voice(val speaker: String, val voice: String, val label: String = "")

@Serializable
data class Chapter(val id: String? = null, val title: String = "", val start: Double = 0.0, val end: Double? = null)

@Serializable
data class TimedSentence(
    val id: String? = null,
    val text: String,
    val start: Double = 0.0,
    val end: Double = 0.0,
    val chapterId: String? = null,
    val segmentId: String? = null,
    val speaker: String? = null,
    val cites: List<Cite> = emptyList(),
)

@Serializable
data class Paragraph(
    val segmentId: String? = null,
    val speaker: String? = null,
    val speakerLabel: String = "",
    val sentences: List<TimedSentence> = emptyList(),
)

@Serializable
data class TranscriptChapter(
    val id: String? = null,
    val title: String = "",
    val start: Double = 0.0,
    val end: Double? = null,
    val paragraphs: List<Paragraph> = emptyList(),
)

@Serializable
data class Episode(
    val id: String,
    val digestId: String,
    val digestVersion: Int = 1,
    val title: String = "",
    val durationS: Double = 0.0,
    val sizeBytes: Long = 0,
    val mime: String = "audio/mpeg",
    val createdAt: String? = null,
    val inFeed: Boolean = false,
    val audioPath: String = "",
    val positionS: Double = 0.0,
    val finished: Boolean = false,
    val description: String = "",
    val engine: String? = null,
    val voices: List<Voice> = emptyList(),
    val loudnessLufs: Double? = null,
    val stale: Boolean = false,
    val chapters: List<Chapter> = emptyList(),
    val transcript: List<TranscriptChapter> = emptyList(),
    val sources: List<Source> = emptyList(),
    val vttPath: String? = null,
) {
    fun summary() = EpisodeSummary(id, digestId, digestVersion, title, durationS, sizeBytes, mime, createdAt, inFeed,
        audioPath, positionS, finished)
}

@Serializable
data class Progress(
    val episodeId: String,
    val positionS: Double = 0.0,
    val durationS: Double? = null,
    val finished: Boolean = false,
    val device: String? = null,
    val updatedAt: String? = null,
)

@Serializable
data class ProgressBody(val positionS: Double, val finished: Boolean = false)

@Serializable
data class FeedBody(val inFeed: Boolean)

// ---------------------------------------------------------------------------- settings
@Serializable
data class TtsEngine(val name: String, val available: Boolean = false, val auto: Boolean = false, val detail: String = "")

@Serializable
data class VoiceChoice(val name: String, val label: String = "")

@Serializable
data class VoiceModel(val ready: Boolean = false, val quality: String? = null, val qualities: List<String> = emptyList())

@Serializable
data class Costs(val calls: Int = 0, val inputTokens: Long = 0, val outputTokens: Long = 0, val usd: Double = 0.0)

@Serializable
data class ServerSettings(
    val llm: String = "auto",
    val llmEngine: String = "",
    val hasApiKey: Boolean = false,
    val tts: String = "auto",
    val ttsEngine: String = "",
    val engines: List<TtsEngine> = emptyList(),
    val voice: String = "",
    val voiceB: String = "",
    val voices: List<VoiceChoice> = emptyList(),
    val speed: Double = 1.0,
    val maxCostUsd: Double = 0.0,
    val voiceModel: VoiceModel = VoiceModel(),
    val voiceModelJob: Job? = null,
    val feedUrl: String = "",
    val serverUrl: String = "",
    val costs: Costs = Costs(),
    val version: String = "",
)

@Serializable
data class VoiceModelRequest(val quality: String = "standard")
