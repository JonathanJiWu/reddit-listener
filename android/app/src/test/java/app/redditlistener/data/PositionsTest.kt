package app.redditlistener.data

import app.redditlistener.data.api.Progress
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class PositionsTest {
    private val t = 1_764_700_000_000L // ms
    private fun server(position: Double, at: String, finished: Boolean = false) = Progress("ep", position, 600.0, finished, "web", at)

    @Test
    fun `local positions survive a round trip`() {
        val p = LocalPosition(123.5, t, finished = false, dirty = true)
        assertEquals(p, LocalPosition.decode(p.encode()))
        assertEquals(p.copy(finished = true, dirty = false), LocalPosition.decode(p.copy(finished = true, dirty = false).encode()))
        assertNull(LocalPosition.decode("1|2|3"))
        assertNull(LocalPosition.decode("x|2|0|0"))
        assertNull(LocalPosition.decode("1.0|soon|0|0"))
    }

    @Test
    fun `the newer of this phone's and the server's position wins`() {
        val local = LocalPosition(100.0, t, finished = false, dirty = false)
        // 2025-12-02T18:26:40Z is t; the server is one minute later, then one minute earlier.
        assertEquals(250.0, resumePosition(local, server(250.0, "2025-12-02T18:27:40Z"), 600.0), 0.0)
        assertEquals(100.0, resumePosition(local, server(250.0, "2025-12-02T18:25:40Z"), 600.0), 0.0)
        assertEquals(100.0, resumePosition(local, null, 600.0), 0.0)
        assertEquals(250.0, resumePosition(null, server(250.0, "2025-12-02T18:25:40Z"), 600.0), 0.0)
        // A server time that can't be read counts as oldest.
        assertEquals(100.0, resumePosition(local, server(250.0, "garbage"), 600.0), 0.0)
        assertEquals(0.0, resumePosition(null, null, 600.0), 0.0)
    }

    @Test
    fun `finished or nearly finished episodes start from the top`() {
        assertEquals(0.0, resumePosition(LocalPosition(300.0, t, finished = true, dirty = true), null, 600.0), 0.0)
        assertEquals(0.0, resumePosition(LocalPosition(596.0, t, finished = false, dirty = true), null, 600.0), 0.0)
        assertEquals(594.0, resumePosition(LocalPosition(594.0, t, finished = false, dirty = true), null, 600.0), 0.0)
        assertEquals(0.0, resumePosition(null, server(10.0, "2025-12-02T18:27:40Z", finished = true), 600.0), 0.0)
        // Duration unknown (0): no "nearly finished" rule.
        assertEquals(596.0, resumePosition(LocalPosition(596.0, t, finished = false, dirty = true), null, 0.0), 0.0)
    }
}
