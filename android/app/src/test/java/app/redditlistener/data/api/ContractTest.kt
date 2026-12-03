package app.redditlistener.data.api

import app.redditlistener.Contracts
import kotlinx.serialization.KSerializer
import kotlinx.serialization.json.Json
import kotlinx.serialization.serializer
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Every example payload in contracts/api/ (written by the server's tests/test_api.py) decodes into
 * the app's models with unknown keys rejected: a field added on the server fails here until the
 * app knows about it.
 */
class ContractTest {
    private val strict = Json(from = ApiJson) { ignoreUnknownKeys = false }

    private val models: Map<String, KSerializer<*>> = mapOf(
        "browse.json" to serializer<BrowseStart>(),
        "capture.json" to serializer<CaptureResult>(),
        "conflict.json" to serializer<EditConflict>(),
        "devices.json" to serializer<DeviceList>(),
        "digest.json" to serializer<Digest>(),
        "edit.json" to serializer<EditResponse>(),
        "episode.json" to serializer<Episode>(),
        "error.json" to serializer<ErrorBody>(),
        "estimate.json" to serializer<Estimate>(),
        "info.json" to serializer<ServerInfo>(),
        "job.json" to serializer<JobDetail>(),
        "job_queued.json" to serializer<JobEnvelope>(),
        "jobs.json" to serializer<JobList>(),
        "library.json" to serializer<Library>(),
        "link.json" to serializer<LinkCheck>(),
        "pair.json" to serializer<PairResponse>(),
        "progress.json" to serializer<Progress>(),
        "settings.json" to serializer<ServerSettings>(),
        "snapshot.json" to serializer<Snapshot>(),
        "versions.json" to serializer<VersionList>(),
    )

    private inline fun <reified T> fixture(name: String): T = strict.decodeFromString(Contracts.text("api/$name"))

    @Test
    fun `every fixture has a model and decodes strictly`() {
        val files = java.io.File(Contracts.dir, "api").listFiles { f -> f.name.endsWith(".json") }!!.map { it.name }.sorted()
        assertEquals("a contracts/api/*.json file has no model in ContractTest", files, models.keys.sorted())
        for ((name, model) in models) {
            try {
                strict.decodeFromString(model, Contracts.text("api/$name"))
            } catch (e: Exception) {
                throw AssertionError("contracts/api/$name doesn't match the app's model: ${e.message}", e)
            }
        }
    }

    @Test
    fun `digest sentences carry display text, editable text and numbered citations`() {
        val digest = fixture<Digest>("digest.json")
        assertTrue(digest.sections.isNotEmpty())
        val sentence = digest.tldr.first()
        assertTrue(sentence.raw.contains("{{who:"))
        assertFalse(sentence.text.contains("{{"))
        val numbers = digest.sources.associate { it.id to it.n }
        val cite = sentence.cites.first()
        assertEquals(numbers[cite.sourceId], cite.n)
        assertNotNull(digest.script)
        assertEquals(digest.currentVersion, digest.version)
        assertFalse(digest.readOnly)
    }

    @Test
    fun `an edit conflict brings the current digest along`() {
        val conflict = fixture<EditConflict>("conflict.json")
        assertTrue(conflict.detail.contains("another device"))
        assertTrue(conflict.digest.currentVersion >= 1)
    }

    @Test
    fun `an episode has timed sentences inside its chapters`() {
        val episode = fixture<Episode>("episode.json")
        assertTrue(episode.durationS > 0)
        assertEquals(episode.chapters.size, episode.transcript.size)
        val sentences = episode.transcript.flatMap { c -> c.paragraphs.flatMap { it.sentences } }
        assertTrue(sentences.isNotEmpty())
        assertTrue(sentences.zipWithNext().all { (a, b) -> a.start <= b.start })
        assertTrue(episode.audioPath.startsWith("/api/v1/episodes/"))
    }

    @Test
    fun `finished jobs point at what they made`() {
        val job = fixture<JobDetail>("job.json").job
        assertTrue(job.finished && job.succeeded)
        assertEquals("digest", job.target?.type)
        assertNotNull(job.target?.episodeId)
        val queued = fixture<JobEnvelope>("job_queued.json").job
        assertFalse(queued.finished)
    }

    @Test
    fun `preflight choices cover every option`() {
        val snapshot = fixture<Snapshot>("snapshot.json")
        assertEquals(setOf("length", "style", "names", "coverage", "review_gate"), snapshot.choices.keys)
        val values = snapshot.choices.getValue("length").map { it.value }
        assertTrue(snapshot.options.length in values)
    }

    @Test
    fun `request bodies use the server's field names`() {
        val edit = ApiJson.encodeToString(EditRequest.serializer(),
            EditRequest(action = "edit_sentence", sentenceId = "d3", text = "New text", baseVersion = 2))
        assertEquals("""{"action":"edit_sentence","sentence_id":"d3","text":"New text","base_version":2}""", edit)
        val progress = ApiJson.encodeToString(ProgressBody.serializer(), ProgressBody(12.5, finished = true))
        assertEquals("""{"position_s":12.5,"finished":true}""", progress)
        val options = ApiJson.encodeToString(OptionsBody.serializer(), OptionsBody(DigestOptions(reviewGate = "always_review")))
        assertTrue(options.contains("\"review_gate\":\"always_review\""))
        assertTrue(options.contains("\"make_audio\":true"))
    }
}
