package app.redditlistener.core

import java.time.Instant
import java.time.ZoneOffset
import org.junit.Assert.assertEquals
import org.junit.Test

class FormatTest {
    @Test
    fun clock() {
        assertEquals("0:00", Format.clock(0.0))
        assertEquals("0:00", Format.clock(-3.0))
        assertEquals("3:08", Format.clock(187.9))
        assertEquals("59:59", Format.clock(3599.0))
        assertEquals("1:02:05", Format.clock(3725.0))
    }

    @Test
    fun minutes() {
        assertEquals("under a minute", Format.minutes(40.0))
        assertEquals("3 min", Format.minutes(187.9))
        assertEquals("1 h 7 min", Format.minutes(4000.0))
    }

    @Test
    fun `counts and money`() {
        assertEquals("1,234", Format.count(1234))
        assertEquals("1 comment", Format.plural(1, "comment"))
        assertEquals("2,000 comments", Format.plural(2000, "comment"))
        assertEquals("3 replies", Format.plural(3, "reply", "replies"))
        assertEquals("free", Format.usd(0.0))
        assertEquals("under \$0.01", Format.usd(0.004))
        assertEquals("\$0.42", Format.usd(0.4249))
        assertEquals("\$12.00", Format.usd(12.0))
    }

    @Test
    fun dates() {
        val utc = ZoneOffset.UTC
        val now = Instant.parse("2026-12-03T12:00:00Z")
        assertEquals("Dec 1, 2026", Format.date("2026-12-01T09:30:00Z", utc))
        assertEquals("", Format.date("yesterday", utc))
        assertEquals("", Format.ago(null, now, utc))
        assertEquals("just now", Format.ago("2026-12-03T11:59:30Z", now, utc))
        assertEquals("just now", Format.ago("2026-12-03T12:05:00Z", now, utc)) // a clock a little ahead
        assertEquals("5 min ago", Format.ago("2026-12-03T11:55:00Z", now, utc))
        assertEquals("3 h ago", Format.ago("2026-12-03T09:00:00Z", now, utc))
        assertEquals("yesterday", Format.ago("2026-12-02T09:00:00Z", now, utc))
        assertEquals("Nov 28", Format.ago("2026-11-28T09:00:00Z", now, utc))
        assertEquals("Nov 28, 2025", Format.ago("2025-11-28T09:00:00Z", now, utc))
        assertEquals("Dec 2, 2025", Format.epoch(1764700000.0, utc))
        assertEquals("", Format.epoch(null, utc))
    }

    @Test
    fun bytes() {
        assertEquals("1 KB", Format.bytes(10))
        assertEquals("512 KB", Format.bytes(512 * 1024))
        assertEquals("4.5 MB", Format.bytes((4.5 * 1024 * 1024).toLong()))
    }
}
