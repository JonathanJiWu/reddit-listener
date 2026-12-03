package app.redditlistener.data.api

import app.redditlistener.Contracts
import java.io.File
import java.util.zip.GZIPInputStream
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.runBlocking
import mockwebserver3.MockResponse
import mockwebserver3.MockWebServer
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.OkHttpClient
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class ListenerApiTest {
    @get:Rule val tmp = TemporaryFolder()
    private lateinit var server: MockWebServer
    private val client = OkHttpClient()
    private var unauthorized: String? = null
    private lateinit var api: ListenerApi

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()
        // A server behind a reverse proxy at /listener/, to check that paths keep the prefix.
        val base = server.url("/listener/")
        api = ListenerApi(client, { Credentials(base, "tok-123") }, onUnauthorized = { unauthorized = it })
    }

    @After
    fun tearDown() = server.close()

    private fun json(code: Int, body: String) =
        MockResponse.Builder().code(code).setHeader("Content-Type", "application/json").body(body).build()

    @Test
    fun `calls carry the device token and decode the shared fixtures`() = runBlocking {
        server.enqueue(json(200, Contracts.text("api/library.json")))
        val library = api.library("car loan")
        assertEquals(1, library.items.size)
        assertEquals("ep_2s7miw7bgm", library.items.single().episode?.id)
        val request = server.takeRequest()
        assertEquals("GET", request.method)
        assertEquals("/listener/api/v1/library", request.url.encodedPath)
        assertEquals("car loan", request.url.queryParameter("q"))
        assertEquals("Bearer tok-123", request.headers["Authorization"])
    }

    @Test
    fun `errors show the server's own detail`() = runBlocking {
        server.enqueue(json(422, """{"detail": "That doesn't look like a link to a Reddit thread."}"""))
        try {
            api.checkLink("hello")
            fail("expected an error")
        } catch (e: ApiException) {
            assertEquals(422, e.status)
            assertEquals("That doesn't look like a link to a Reddit thread.", e.message)
        }
        server.enqueue(MockResponse.Builder().code(502).body("<html>bad gateway</html>").build())
        try {
            api.library()
            fail("expected an error")
        } catch (e: ApiException) {
            assertEquals(502, e.status)
            assertTrue(e.message!!.startsWith("The server answered 502"))
        }
    }

    @Test
    fun `a removed device is told to pair again`() = runBlocking {
        server.enqueue(json(401, Contracts.text("api/error.json")))
        try {
            api.me()
            fail("expected an error")
        } catch (e: ApiException) {
            assertEquals(401, e.status)
        }
        assertTrue(unauthorized!!.contains("isn't paired"))
    }

    @Test
    fun `an edit on an old version comes back as a conflict with the current digest`() = runBlocking {
        server.enqueue(json(409, Contracts.text("api/conflict.json")))
        val outcome = api.edit("dg_1", EditRequest("edit_sentence", sentenceId = "d3", text = "x", baseVersion = 1))
        outcome as EditOutcome.Conflict
        assertTrue(outcome.conflict.detail.isNotBlank())
        val body = server.takeRequest().body!!.utf8()
        assertTrue(body.contains("\"base_version\":1"))

        server.enqueue(json(200, Contracts.text("api/edit.json")))
        val saved = api.edit("dg_1", EditRequest("delete_sentence", sentenceId = "d3", baseVersion = 2))
        saved as EditOutcome.Saved
        assertTrue(saved.response.checked)
    }

    @Test
    fun `captures upload gzip with its content encoding`() = runBlocking {
        val file = File(tmp.root, "bundle.json.gz")
        java.util.zip.GZIPOutputStream(file.outputStream()).use { it.write("""{"format":"x"}""".toByteArray()) }
        server.enqueue(json(201, Contracts.text("api/capture.json")))
        val result = api.uploadCapture(file, gzipped = true)
        assertEquals("sn_f69e0feb93e3b0d9", result.snapshotId)
        val request = server.takeRequest()
        assertEquals("gzip", request.headers["Content-Encoding"])
        val text = GZIPInputStream(request.body!!.toByteArray().inputStream()).readBytes().decodeToString()
        assertEquals("""{"format":"x"}""", text)
    }

    @Test
    fun `an unreachable server says so plainly`() = runBlocking {
        val dead = MockWebServer().apply { start() }
        val base = dead.url("/")
        dead.close()
        val offline = ListenerApi(client, { Credentials(base, "t") })
        try {
            offline.library()
            fail("expected an error")
        } catch (e: ApiException) {
            assertTrue(e.unreachable)
            assertTrue(e.message!!, e.message!!.contains("Can't reach"))
        }
    }

    @Test
    fun `pairing needs no token`() = runBlocking {
        server.enqueue(json(201, Contracts.text("api/pair.json")))
        val base = server.url("/")
        val paired = ListenerApi(client, { null }).pair(base, PairRequest("12345678", "Pixel 9"))
        assertEquals("dv_gua6uqftcy", paired.device.id)
        val request = server.takeRequest()
        assertNull(request.headers["Authorization"])
        assertEquals("/api/v1/pair", request.url.encodedPath)
        assertTrue(request.body!!.utf8().contains("\"platform\":\"android\""))
    }

    @Test
    fun `server addresses as people type them`() {
        assertEquals("http://192.168.1.20:8000/", ListenerApi.parseServerUrl("192.168.1.20:8000").toString())
        assertEquals("http://192.168.1.20:8000/", ListenerApi.parseServerUrl(" http://192.168.1.20:8000/ ").toString())
        assertEquals("https://home.example.net/listener/", ListenerApi.parseServerUrl("https://home.example.net/listener?x=1").toString())
        assertEquals("http://laptop.tail1234.ts.net:8000/", ListenerApi.parseServerUrl("laptop.tail1234.ts.net:8000").toString())
        assertNull(ListenerApi.parseServerUrl(""))
        assertNull(ListenerApi.parseServerUrl("http://"))
        assertEquals("http://h:1/api/v1/jobs/j1", "http://h:1/".toHttpUrl().api("jobs/j1").toString())
    }

    @Test
    fun `job events are parsed and resumed from the last event id`() = runBlocking {
        val all = Contracts.text("api/job_events.txt")
        // The first connection drops after log line 3; the second resumes after it.
        val cut = all.indexOf("id: 4\n")
        server.enqueue(MockResponse.Builder().setHeader("Content-Type", "text/event-stream")
            .body("retry: 500\n\n" + all.substring(0, cut)).build())
        server.enqueue(MockResponse.Builder().setHeader("Content-Type", "text/event-stream")
            .body(all.substring(cut)).build())

        val events = JobEvents(api, client).follow("job_1").toList()
        val logs = events.filterIsInstance<JobEvent.Log>().map { it.line.id }
        assertEquals((1L..12L).toList(), logs)
        val state = events.filterIsInstance<JobEvent.State>().single().job
        assertTrue(state.finished)
        assertEquals(JobEvent.End, events.last())

        assertNull(server.takeRequest().headers["Last-Event-ID"])
        assertEquals("3", server.takeRequest().headers["Last-Event-ID"])
    }

    @Test
    fun `the event parser follows the format`() {
        val seen = mutableListOf<SseEvent>()
        val parser = SseParser { seen += it }
        Contracts.text("api/job_events.txt").lines().forEach(parser::line)
        assertEquals(14, seen.size)
        assertEquals(2000L, parser.retryMs)
        assertEquals("12", parser.lastEventId)
        assertEquals("end", seen.last().event)

        seen.clear()
        listOf(": keep-alive", "", "data: one", "data:two", "", "event: x", "id", "data", "").forEach(parser::line)
        assertEquals(listOf(SseEvent("12", "message", "one\ntwo"), SseEvent("", "x", "")), seen)
    }
}
