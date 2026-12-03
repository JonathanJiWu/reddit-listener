package app.redditlistener.capture

import app.redditlistener.Contracts
import java.io.File
import java.io.StringWriter
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.int
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

class CaptureProtocolTest {
    private val id = "cap-1"

    @Test
    fun `parses the runner's messages for this capture only`() {
        assertEquals(
            RunnerMessage.Progress("comments", 120, 3, "120 comments so far"),
            CaptureProtocol.parse("""{"captureId":"cap-1","type":"progress","phase":"comments","comments":120,"requests":3,"message":"120 comments so far"}""", id),
        )
        assertEquals(RunnerMessage.Heartbeat, CaptureProtocol.parse("""{"captureId":"cap-1","type":"heartbeat"}""", id))
        assertEquals(
            RunnerMessage.ResultStart(3, 1_200_000L),
            CaptureProtocol.parse("""{"captureId":"cap-1","type":"result-start","chunks":3,"length":1200000,"summary":"x"}""", id),
        )
        assertEquals(RunnerMessage.ResultChunk(0, "{\"a\""), CaptureProtocol.parse("""{"captureId":"cap-1","type":"result-chunk","index":0,"data":"{\"a\""}""", id))
        assertEquals(RunnerMessage.ResultEnd, CaptureProtocol.parse("""{"captureId":"cap-1","type":"result-end"}""", id))
        assertEquals(
            RunnerMessage.Failure("Reddit refused", "refused"),
            CaptureProtocol.parse("""{"captureId":"cap-1","type":"error","error":"Reddit refused","code":"refused"}""", id),
        )
        assertEquals(RunnerMessage.Failure("The capture failed.", null), CaptureProtocol.parse("""{"captureId":"cap-1","type":"error","code":null}""", id))

        // Another capture's messages, unknown types, broken shapes and non-JSON are all ignored.
        assertNull(CaptureProtocol.parse("""{"captureId":"other","type":"result-end"}""", id))
        assertNull(CaptureProtocol.parse("""{"type":"result-end"}""", id))
        assertNull(CaptureProtocol.parse("""{"captureId":"cap-1","type":"surprise"}""", id))
        assertNull(CaptureProtocol.parse("""{"captureId":"cap-1","type":"result-chunk","index":"zero","data":"x"}""", id))
        assertNull(CaptureProtocol.parse("""{"captureId":"cap-1","type":"result-chunk","index":0}""", id))
        assertNull(CaptureProtocol.parse("""{"captureId":"cap-1","type":"result-start","chunks":2}""", id))
        assertNull(CaptureProtocol.parse("[1,2]", id))
        assertNull(CaptureProtocol.parse("not json", id))
    }

    @Test
    fun `replies and options are the JSON the runner reads`() {
        val ack = Json.parseToJsonElement(CaptureProtocol.ack(id, 4)).jsonObject
        assertEquals("cap-1", ack.getValue("captureId").jsonPrimitive.content)
        assertEquals("ack", ack.getValue("type").jsonPrimitive.content)
        assertEquals(4, ack.getValue("index").jsonPrimitive.int)
        assertEquals("cancel", Json.parseToJsonElement(CaptureProtocol.cancel(id)).jsonObject.getValue("type").jsonPrimitive.content)

        val capped = Json.parseToJsonElement(CaptureProtocol.optionsJson(CaptureOptions(id, "https://www.reddit.com/r/a/comments/x/", "full", 2000, 1000, "0.1.0"))).jsonObject
        assertEquals(setOf("captureId", "requestedUrl", "mode", "maxComments", "delayMs", "version"), capped.keys)
        assertEquals(2000, capped.getValue("maxComments").jsonPrimitive.int)
        val uncapped = Json.parseToJsonElement(CaptureProtocol.optionsJson(CaptureOptions(id, "u", "visible", 0, 500, "0.1.0"))).jsonObject
        assertEquals(JsonNull, uncapped.getValue("maxComments"))
    }

    @Test
    fun `the start script inserts the core, runner and options as they are`() {
        val template = File(Contracts.dir, "../android/app/src/main/assets/capture/start.js").readText()
        // Text that a regex replacement would mangle ($ groups, backslashes) or mistake for a placeholder.
        val core = "var core = 'a\$1b \$& \\\\ /*@RUNNER@*/';"
        val runner = "var runner = \"\$0\";"
        val script = CaptureProtocol.startScript(template, core, runner, CaptureOptions(id, "https://www.reddit.com/x", "full", 0, 500, "1"))
        assertEquals(1, script.split(core).size - 1)
        assertEquals(1, script.split(runner).size - 1)
        assertTrue(script.contains("runner.start({\"captureId\":\"cap-1\""))
        assertFalse(Regex("""/\*@(CORE|OPTIONS)@\*/""").containsMatchIn(script))
        assertTrue(script.contains(CaptureProtocol.BRIDGE))
        assertThrows(IllegalArgumentException::class.java) { CaptureProtocol.startScript("no placeholders", core, runner, CaptureOptions(id, "u", "full", 0, 500, "1")) }
    }

    @Test
    fun `the bundle writer accepts the announced chunks in order`() {
        val out = StringWriter()
        val writer = BundleWriter(out)
        writer.start(RunnerMessage.ResultStart(2, 7))
        writer.chunk(RunnerMessage.ResultChunk(0, "{\"a\":"))
        writer.chunk(RunnerMessage.ResultChunk(1, "1}"))
        writer.finish()
        assertEquals("{\"a\":1}", out.toString())
    }

    @Test
    fun `the bundle writer refuses chunks out of order, extra, too long or missing`() {
        fun started(chunks: Int, length: Long) = BundleWriter(StringWriter()).apply { start(RunnerMessage.ResultStart(chunks, length)) }

        assertThrows(BundleError::class.java) { BundleWriter(StringWriter()).chunk(RunnerMessage.ResultChunk(0, "x")) }
        assertThrows(BundleError::class.java) { started(2, 2).chunk(RunnerMessage.ResultChunk(1, "x")) }
        assertThrows(BundleError::class.java) {
            started(1, 2).apply { chunk(RunnerMessage.ResultChunk(0, "x")) }.chunk(RunnerMessage.ResultChunk(1, "y"))
        }
        assertThrows(BundleError::class.java) { started(1, 1).chunk(RunnerMessage.ResultChunk(0, "xy")) }
        assertThrows(BundleError::class.java) { started(2, 2).apply { chunk(RunnerMessage.ResultChunk(0, "x")) }.finish() }
        assertThrows(BundleError::class.java) { started(1, 3).apply { chunk(RunnerMessage.ResultChunk(0, "x")) }.finish() }
        assertThrows(BundleError::class.java) { started(1, 1).start(RunnerMessage.ResultStart(1, 1)) }
        assertThrows(BundleError::class.java) { BundleWriter(StringWriter()).start(RunnerMessage.ResultStart(0, 0)) }
    }
}
