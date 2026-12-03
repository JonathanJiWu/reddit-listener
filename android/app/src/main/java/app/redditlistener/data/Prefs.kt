package app.redditlistener.data

import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.booleanPreferencesKey
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.floatPreferencesKey
import androidx.datastore.preferences.core.intPreferencesKey
import androidx.datastore.preferences.core.stringPreferencesKey
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.stateIn

/**
 * This phone's own settings. The capture settings match the browser extension's (mode, comment
 * cap, pause between Reddit requests), with the same defaults and limits.
 */
data class AppSettings(
    val captureMode: String = "full",
    val maxComments: Int = 2000,
    val delayMs: Int = 1000,
    val playbackSpeed: Float = 1.0f,
    val skipBackS: Int = 15,
    val skipForwardS: Int = 30,
    val downloadOnWifiOnly: Boolean = false,
    val notificationsAsked: Boolean = false,
) {
    companion object {
        val MAX_COMMENT_CHOICES = listOf(500, 2000, 5000, 0) // 0: no cap
        const val MIN_DELAY_MS = 500
        const val MAX_DELAY_MS = 60_000
        val DELAY_CHOICES = listOf(500, 1000, 2000, 5000)
        val SPEEDS = listOf(0.8f, 1.0f, 1.2f, 1.5f, 1.75f, 2.0f)
    }
}

class AppPrefs(private val store: DataStore<Preferences>, scope: CoroutineScope) {
    val settings: StateFlow<AppSettings> = store.data.map { p ->
        AppSettings(
            captureMode = p[CAPTURE_MODE]?.takeIf { it == "full" || it == "visible" } ?: "full",
            maxComments = p[MAX_COMMENTS]?.takeIf { it in AppSettings.MAX_COMMENT_CHOICES } ?: 2000,
            delayMs = (p[DELAY_MS] ?: 1000).coerceIn(AppSettings.MIN_DELAY_MS, AppSettings.MAX_DELAY_MS),
            playbackSpeed = (p[SPEED] ?: 1.0f).coerceIn(0.5f, 2.0f),
            skipBackS = p[SKIP_BACK] ?: 15,
            skipForwardS = p[SKIP_FORWARD] ?: 30,
            downloadOnWifiOnly = p[WIFI_ONLY] ?: false,
            notificationsAsked = p[NOTIFICATIONS_ASKED] ?: false,
        )
    }.stateIn(scope, SharingStarted.Eagerly, AppSettings())

    suspend fun update(change: (AppSettings) -> AppSettings) {
        store.edit { p ->
            val current = settings.value
            val next = change(current)
            p[CAPTURE_MODE] = next.captureMode
            p[MAX_COMMENTS] = next.maxComments
            p[DELAY_MS] = next.delayMs.coerceIn(AppSettings.MIN_DELAY_MS, AppSettings.MAX_DELAY_MS)
            p[SPEED] = next.playbackSpeed
            p[SKIP_BACK] = next.skipBackS
            p[SKIP_FORWARD] = next.skipForwardS
            p[WIFI_ONLY] = next.downloadOnWifiOnly
            p[NOTIFICATIONS_ASKED] = next.notificationsAsked
        }
    }

    private companion object {
        val CAPTURE_MODE = stringPreferencesKey("capture_mode")
        val MAX_COMMENTS = intPreferencesKey("capture_max_comments")
        val DELAY_MS = intPreferencesKey("capture_delay_ms")
        val SPEED = floatPreferencesKey("playback_speed")
        val SKIP_BACK = intPreferencesKey("skip_back_s")
        val SKIP_FORWARD = intPreferencesKey("skip_forward_s")
        val WIFI_ONLY = booleanPreferencesKey("download_wifi_only")
        val NOTIFICATIONS_ASKED = booleanPreferencesKey("notifications_asked")
    }
}
