package app.redditlistener.data

import android.content.Context
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.WorkInfo
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import androidx.work.workDataOf
import app.redditlistener.ListenerApp
import app.redditlistener.data.api.ApiException
import app.redditlistener.data.api.ApiJson
import app.redditlistener.data.api.Episode
import app.redditlistener.data.api.ListenerApi
import app.redditlistener.data.api.await
import java.io.File
import java.io.IOException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import okhttp3.Request

sealed interface DownloadState {
    data object None : DownloadState
    data class Running(val fraction: Float?) : DownloadState
    data object Done : DownloadState
    data class Failed(val message: String) : DownloadState
}

/**
 * Episodes kept on the phone for listening offline: the MP3 and the episode's JSON (chapters,
 * transcript, sources), in the app's private files. Downloads run in WorkManager, so they finish
 * even if you leave the app.
 */
class Downloads(private val context: Context, private val prefs: AppPrefs) {
    private val dir = File(context.filesDir, "episodes")
    private val changes = MutableStateFlow(0)

    fun audioFile(episodeId: String) = File(dir, "${safe(episodeId)}.mp3")
    private fun metaFile(episodeId: String) = File(dir, "${safe(episodeId)}.json")

    fun isDownloaded(episodeId: String) = audioFile(episodeId).isFile && metaFile(episodeId).isFile

    /** The saved episode, for the player and transcript when offline. */
    fun localEpisode(episodeId: String): Episode? = metaFile(episodeId).takeIf { it.isFile }?.let {
        runCatching { ApiJson.decodeFromString(Episode.serializer(), it.readText()) }.getOrNull()
    }

    fun all(): List<Episode> = (dir.listFiles { f -> f.name.endsWith(".json") } ?: emptyArray())
        .sortedByDescending { it.lastModified() }
        .mapNotNull { f -> localEpisode(f.nameWithoutExtension)?.takeIf { audioFile(it.id).isFile } }

    fun usedBytes(): Long = (dir.listFiles() ?: emptyArray()).sumOf { it.length() }

    /** The ids of the episodes on the phone, updated as downloads finish or are deleted. */
    val downloadedIds: Flow<Set<String>> = changes.map {
        withContext(Dispatchers.IO) { all().mapTo(HashSet()) { it.id } }
    }

    fun enqueue(episodeId: String) {
        val network = if (prefs.settings.value.downloadOnWifiOnly) NetworkType.UNMETERED else NetworkType.CONNECTED
        val request = OneTimeWorkRequestBuilder<DownloadWorker>()
            .setInputData(workDataOf(DownloadWorker.EPISODE_ID to episodeId))
            .setConstraints(Constraints.Builder().setRequiredNetworkType(network).build())
            .addTag(TAG)
            .build()
        WorkManager.getInstance(context).enqueueUniqueWork(workName(episodeId), ExistingWorkPolicy.KEEP, request)
    }

    fun cancel(episodeId: String) {
        WorkManager.getInstance(context).cancelUniqueWork(workName(episodeId))
    }

    fun delete(episodeId: String) {
        cancel(episodeId)
        audioFile(episodeId).delete()
        metaFile(episodeId).delete()
        File(dir, "${safe(episodeId)}.mp3.part").delete()
        changes.value += 1
    }

    fun deleteAll() {
        WorkManager.getInstance(context).cancelAllWorkByTag(TAG)
        dir.listFiles()?.forEach { it.delete() }
        changes.value += 1
    }

    fun state(episodeId: String): Flow<DownloadState> =
        combine(WorkManager.getInstance(context).getWorkInfosForUniqueWorkFlow(workName(episodeId)), changes) { infos, _ ->
            val info = infos.firstOrNull()
            when {
                isDownloaded(episodeId) -> DownloadState.Done
                info == null -> DownloadState.None
                info.state == WorkInfo.State.RUNNING || info.state == WorkInfo.State.ENQUEUED || info.state == WorkInfo.State.BLOCKED ->
                    DownloadState.Running(info.progress.getFloat(DownloadWorker.PROGRESS, -1f).takeIf { it >= 0 })
                info.state == WorkInfo.State.FAILED ->
                    DownloadState.Failed(info.outputData.getString(DownloadWorker.ERROR) ?: "The download failed.")
                else -> DownloadState.None
            }
        }

    internal fun saveEpisode(episode: Episode) {
        dir.mkdirs()
        val tmp = File(dir, "${safe(episode.id)}.json.tmp")
        tmp.writeText(ApiJson.encodeToString(Episode.serializer(), episode))
        tmp.renameTo(metaFile(episode.id))
    }

    internal fun notifyChanged() {
        changes.value += 1
    }

    internal fun partFile(episodeId: String) = File(dir, "${safe(episodeId)}.mp3.part")

    private fun workName(episodeId: String) = "download-$episodeId"
    private fun safe(id: String) = id.filter { it.isLetterOrDigit() || it == '_' || it == '-' }

    companion object {
        const val TAG = "episode-download"
    }
}

class DownloadWorker(context: Context, params: WorkerParameters) : CoroutineWorker(context, params) {
    override suspend fun doWork(): Result {
        val container = (applicationContext as ListenerApp).container
        val id = inputData.getString(EPISODE_ID) ?: return Result.failure()
        val downloads = container.downloads
        return try {
            val episode = container.api.episode(id)
            fetchAudio(container.api, container.mediaClient, id, downloads.partFile(id), episode.sizeBytes)
            downloads.partFile(id).renameTo(downloads.audioFile(id))
            downloads.saveEpisode(episode)
            downloads.notifyChanged()
            Result.success()
        } catch (e: ApiException) {
            if (e.unreachable && runAttemptCount < 5) Result.retry()
            else Result.failure(workDataOf(ERROR to (e.message ?: "The download failed.")))
        } catch (e: IOException) {
            if (runAttemptCount < 5) Result.retry() else Result.failure(workDataOf(ERROR to "The download failed: ${e.message}"))
        }
    }

    private suspend fun fetchAudio(api: ListenerApi, client: OkHttpClient, id: String, part: File, expected: Long) {
        part.parentFile?.mkdirs()
        val request = Request.Builder().url(api.audioUrl(id)).build()
        val response = client.newCall(request).await()
        withContext(Dispatchers.IO) {
            response.use {
                if (!it.isSuccessful) throw ApiException(it.code, "The server answered ${it.code} for the episode's audio.")
                val total = it.body.contentLength().takeIf { n -> n > 0 } ?: expected
                var done = 0L
                var lastReport = 0L
                part.outputStream().use { out ->
                    it.body.byteStream().use { input ->
                        val buffer = ByteArray(64 * 1024)
                        while (true) {
                            val n = input.read(buffer)
                            if (n < 0) break
                            out.write(buffer, 0, n)
                            done += n
                            if (total > 0 && done - lastReport > 256 * 1024) {
                                lastReport = done
                                setProgress(workDataOf(PROGRESS to (done.toFloat() / total).coerceIn(0f, 1f)))
                            }
                        }
                    }
                }
            }
        }
    }

    companion object {
        const val EPISODE_ID = "episode_id"
        const val PROGRESS = "progress"
        const val ERROR = "error"
    }
}
