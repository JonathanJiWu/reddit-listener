package app.redditlistener.data

import android.content.Context
import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.work.BackoffPolicy
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import app.redditlistener.ListenerApp
import app.redditlistener.data.api.ApiException
import app.redditlistener.data.api.ListenerApi
import app.redditlistener.data.api.Progress
import java.time.Instant
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock

/** Where you are in an episode on this phone; [dirty] until the server has it. */
data class LocalPosition(val positionS: Double, val updatedAtMs: Long, val finished: Boolean, val dirty: Boolean) {
    fun encode() = "$positionS|$updatedAtMs|${if (finished) 1 else 0}|${if (dirty) 1 else 0}"

    companion object {
        fun decode(text: String): LocalPosition? {
            val parts = text.split('|')
            if (parts.size != 4) return null
            return LocalPosition(
                parts[0].toDoubleOrNull() ?: return null,
                parts[1].toLongOrNull() ?: return null,
                parts[2] == "1",
                parts[3] == "1",
            )
        }
    }
}

/**
 * Where to start playing: the newer of this phone's position and the server's (which another
 * phone or the web player may have moved), from the top if it was finished or nearly so. The web
 * player (static/player.js) makes the same choice.
 */
fun resumePosition(local: LocalPosition?, server: Progress?, durationS: Double): Double {
    val serverAt = server?.updatedAt?.let { runCatching { Instant.parse(it).toEpochMilli() }.getOrNull() } ?: 0L
    val (position, finished) = when {
        local != null && (server == null || local.updatedAtMs >= serverAt) -> local.positionS to local.finished
        server != null -> server.positionS to server.finished
        else -> 0.0 to false
    }
    if (finished || (durationS > 0 && position >= durationS - 5)) return 0.0
    return position.coerceAtLeast(0.0)
}

class PositionStore(private val store: DataStore<Preferences>) {
    private fun key(episodeId: String) = stringPreferencesKey("pos:$episodeId")

    suspend fun get(episodeId: String): LocalPosition? = store.data.first()[key(episodeId)]?.let(LocalPosition::decode)

    suspend fun put(episodeId: String, positionS: Double, finished: Boolean, nowMs: Long = System.currentTimeMillis()) {
        store.edit { it[key(episodeId)] = LocalPosition(positionS, nowMs, finished, dirty = true).encode() }
    }

    /** Clears [LocalPosition.dirty] unless a newer position was saved meanwhile. */
    suspend fun markSynced(episodeId: String, savedAtMs: Long) {
        store.edit { prefs ->
            val current = prefs[key(episodeId)]?.let(LocalPosition::decode) ?: return@edit
            if (current.updatedAtMs == savedAtMs) prefs[key(episodeId)] = current.copy(dirty = false).encode()
        }
    }

    suspend fun remove(episodeId: String) {
        store.edit { it.remove(key(episodeId)) }
    }

    suspend fun dirty(): List<Pair<String, LocalPosition>> = store.data.first().asMap().mapNotNull { (k, v) ->
        val id = k.name.removePrefix("pos:").takeIf { k.name.startsWith("pos:") } ?: return@mapNotNull null
        LocalPosition.decode(v as? String ?: return@mapNotNull null)?.takeIf { it.dirty }?.let { id to it }
    }
}

/**
 * Sends listening positions to the server (so the web player and other phones resume where this
 * one stopped). Offline, positions stay on the phone and a WorkManager job sends them later.
 */
class ProgressSync(private val api: ListenerApi, private val positions: PositionStore, private val context: Context) {
    private val mutex = Mutex()

    suspend fun report(episodeId: String, positionS: Double, finished: Boolean) {
        positions.put(episodeId, positionS, finished)
        if (!sync(episodeId)) schedule()
    }

    /** True when the server has this episode's latest position (or no longer has the episode). */
    suspend fun sync(episodeId: String): Boolean = mutex.withLock {
        val local = positions.get(episodeId) ?: return true
        if (!local.dirty) return true
        try {
            api.saveProgress(episodeId, local.positionS, local.finished)
            positions.markSynced(episodeId, local.updatedAtMs)
            true
        } catch (e: ApiException) {
            when (e.status) {
                404 -> {
                    positions.remove(episodeId)
                    true
                }
                401, 422 -> true // unpaired, or a value the server refuses: retrying won't help
                else -> false
            }
        }
    }

    suspend fun syncAll(): Boolean {
        var ok = true
        for ((id, _) in positions.dirty()) ok = sync(id) && ok
        return ok
    }

    fun schedule() {
        val request = OneTimeWorkRequestBuilder<ProgressSyncWorker>()
            .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build())
            .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 30, TimeUnit.SECONDS)
            .build()
        WorkManager.getInstance(context).enqueueUniqueWork("progress-sync", ExistingWorkPolicy.REPLACE, request)
    }
}

class ProgressSyncWorker(context: Context, params: WorkerParameters) : CoroutineWorker(context, params) {
    override suspend fun doWork(): Result {
        val container = (applicationContext as ListenerApp).container
        if (container.session.credentials() == null) return Result.success()
        return if (container.progressSync.syncAll()) Result.success() else Result.retry()
    }
}
