package app.redditlistener.core

import java.time.Duration
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.Locale
import kotlin.math.roundToLong

/** Formatting shared by the screens, worded like the web app's templates. */
object Format {
    /** 187.9 → "3:07"; 3725 → "1:02:05". */
    fun clock(seconds: Double): String {
        val total = seconds.coerceAtLeast(0.0).roundToLong()
        val h = total / 3600
        val m = (total % 3600) / 60
        val s = total % 60
        return if (h > 0) "%d:%02d:%02d".format(h, m, s) else "%d:%02d".format(m, s)
    }

    /** 187.9 → "3 min"; 40 → "under a minute"; 4000 → "1 h 7 min". */
    fun minutes(seconds: Double): String {
        val m = (seconds / 60).roundToLong()
        return when {
            seconds < 60 -> "under a minute"
            m < 60 -> "$m min"
            else -> "${m / 60} h ${m % 60} min"
        }
    }

    fun count(n: Int): String = "%,d".format(Locale.US, n)

    fun plural(n: Int, word: String, many: String = word + "s"): String = "${count(n)} ${if (n == 1) word else many}"

    /** "$0.42", "under $0.01", or "free" for nothing at all. */
    fun usd(value: Double): String = when {
        value <= 0.0 -> "free"
        value < 0.01 -> "under \$0.01"
        else -> "\$%.2f".format(Locale.US, value)
    }

    fun parseIso(iso: String?): Instant? = iso?.let { runCatching { Instant.parse(it) }.getOrNull() }

    private val dateFormat = DateTimeFormatter.ofPattern("MMM d, yyyy", Locale.US)
    private val shortDate = DateTimeFormatter.ofPattern("MMM d", Locale.US)

    /** "Dec 1, 2026" in the phone's time zone. */
    fun date(iso: String?, zone: ZoneId = ZoneId.systemDefault()): String =
        parseIso(iso)?.atZone(zone)?.format(dateFormat) ?: ""

    /** "just now", "5 min ago", "3 h ago", "yesterday", "Nov 28". */
    fun ago(iso: String?, now: Instant = Instant.now(), zone: ZoneId = ZoneId.systemDefault()): String {
        val then = parseIso(iso) ?: return ""
        val d = Duration.between(then, now)
        return when {
            d.isNegative || d.seconds < 60 -> "just now"
            d.toMinutes() < 60 -> "${d.toMinutes()} min ago"
            d.toHours() < 24 -> "${d.toHours()} h ago"
            d.toDays() < 2 -> "yesterday"
            then.atZone(zone).year == now.atZone(zone).year -> then.atZone(zone).format(shortDate)
            else -> then.atZone(zone).format(dateFormat)
        }
    }

    /** Reddit post times are epoch seconds. */
    fun epoch(seconds: Double?, zone: ZoneId = ZoneId.systemDefault()): String =
        seconds?.let { Instant.ofEpochMilli((it * 1000).toLong()).atZone(zone).format(dateFormat) } ?: ""

    fun bytes(n: Long): String = when {
        n < 1024 * 1024 -> "${(n / 1024).coerceAtLeast(1)} KB"
        else -> "%.1f MB".format(Locale.US, n / (1024.0 * 1024.0))
    }
}
