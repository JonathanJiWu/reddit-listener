package app.redditlistener.playback

import android.content.ComponentName
import android.content.Context
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.net.Uri
import android.os.Bundle
import android.util.Log
import androidx.core.content.ContextCompat
import androidx.media3.common.MediaItem
import androidx.media3.common.MediaMetadata
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.session.MediaController
import androidx.media3.session.SessionToken
import app.redditlistener.AppContainer
import app.redditlistener.R
import app.redditlistener.data.api.ApiException
import app.redditlistener.data.api.Episode
import app.redditlistener.data.resumePosition
import com.google.common.util.concurrent.ListenableFuture
import com.google.common.util.concurrent.MoreExecutors
import java.io.ByteArrayOutputStream
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock

/** What the mini player and the player screen show. */
data class NowPlaying(
    val episodeId: String,
    val digestId: String?,
    val title: String,
    val subtitle: String,
    val isPlaying: Boolean,
    val buffering: Boolean,
    val positionMs: Long,
    val durationMs: Long,
    val speed: Float,
    val sleepAtWallMs: Long,
    val sleepEndOfChapter: Boolean,
    val error: String?,
)

/**
 * The app's handle on [PlaybackService]: one MediaController for the whole process, and a
 * [state] flow the screens collect. Positions tick four times a second while something plays.
 */
class PlayerConnection(private val context: Context, private val container: AppContainer) {
    private val _state = MutableStateFlow<NowPlaying?>(null)
    val state: StateFlow<NowPlaying?> = _state.asStateFlow()
    private var controller: MediaController? = null
    private val connecting = Mutex()
    private var ticker: Job? = null
    private var lastError: String? = null
    private val artwork: ByteArray by lazy { drawArtwork() }

    suspend fun controller(): MediaController = connecting.withLock {
        controller?.takeIf { it.isConnected }?.let { return it }
        val token = SessionToken(context, ComponentName(context, PlaybackService::class.java))
        val built = MediaController.Builder(context, token)
            .setListener(object : MediaController.Listener {
                override fun onExtrasChanged(controller: MediaController, extras: Bundle) = publish()
                override fun onDisconnected(controller: MediaController) {
                    this@PlayerConnection.controller = null
                    _state.value = null
                }
            })
            .buildAsync()
            .await()
        built.addListener(object : Player.Listener {
            override fun onEvents(player: Player, events: Player.Events) = publish()
            override fun onPlayerError(error: PlaybackException) {
                lastError = when (val cause = error.cause) {
                    is ApiException -> cause.message
                    else -> "Can't play this episode: ${error.errorCodeName.removePrefix("ERROR_CODE_").lowercase().replace('_', ' ')}."
                }
                publish()
            }
        })
        controller = built
        publish()
        built
    }

    /** Opens [episode] where you left off (here or on another device) and starts playing. */
    suspend fun play(episode: Episode, subtitle: String) {
        val c = controller()
        if (c.currentMediaItem?.mediaId == episode.id) {
            c.play()
            return
        }
        val local = container.positions.get(episode.id)
        val server = try {
            container.api.progress(episode.id)
        } catch (_: ApiException) {
            null
        }
        val start = resumePosition(local, server, episode.durationS)
        val file = container.downloads.audioFile(episode.id).takeIf { container.downloads.isDownloaded(episode.id) }
        val uri = file?.let { Uri.fromFile(it) } ?: Uri.parse(container.api.audioUrl(episode.id).toString())
        val metadata = MediaMetadata.Builder()
            .setTitle(episode.title)
            .setArtist(subtitle)
            .setAlbumTitle("Reddit Listener")
            .setArtworkData(artwork, MediaMetadata.PICTURE_TYPE_FRONT_COVER)
            .setMediaType(MediaMetadata.MEDIA_TYPE_PODCAST_EPISODE)
            .setExtras(Bundle().apply {
                putDoubleArray(PlaybackService.EXTRA_CHAPTER_STARTS, episode.chapters.map { it.start }.toDoubleArray())
                putString(EXTRA_DIGEST_ID, episode.digestId)
            })
            .build()
        val item = MediaItem.Builder().setMediaId(episode.id).setUri(uri).setMimeType(episode.mime).setMediaMetadata(metadata).build()
        lastError = null
        c.setMediaItem(item, (start * 1000).toLong())
        c.setPlaybackSpeed(container.prefs.settings.value.playbackSpeed)
        c.prepare()
        c.play()
    }

    fun toggle() = withController { if (it.isPlaying) it.pause() else { if (it.playbackState == Player.STATE_ENDED) it.seekTo(0); it.play() } }
    fun seekTo(ms: Long) = withController { it.seekTo(ms.coerceAtLeast(0)) }
    fun skip(deltaMs: Long) = withController { it.seekTo((it.currentPosition + deltaMs).coerceIn(0, it.duration.coerceAtLeast(0))) }
    fun stop() = withController {
        it.stop()
        it.clearMediaItems()
    }

    fun setSpeed(speed: Float) {
        withController { it.setPlaybackSpeed(speed) }
        container.scope.launch { container.prefs.update { s -> s.copy(playbackSpeed = speed) } }
    }

    /** [minutes] > 0 pauses after that long; [endOfChapter] pauses when the chapter ends; neither turns it off. */
    fun setSleep(minutes: Long, endOfChapter: Boolean) = withController {
        it.sendCustomCommand(PlaybackService.SLEEP, Bundle().apply {
            putLong(PlaybackService.ARG_MINUTES, minutes)
            putBoolean(PlaybackService.ARG_END_OF_CHAPTER, endOfChapter)
        })
    }

    /** A command for the player. If the player can't be reached, the command is dropped (and logged). */
    private fun withController(action: (MediaController) -> Unit) {
        container.scope.launch {
            try {
                action(controller())
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                Log.w(TAG, "The player isn't available", e)
            }
        }
    }

    private fun publish() {
        val c = controller ?: return
        val item = c.currentMediaItem
        if (item == null) {
            _state.value = null
            return
        }
        val extras = c.sessionExtras
        _state.value = NowPlaying(
            episodeId = item.mediaId,
            digestId = item.mediaMetadata.extras?.getString(EXTRA_DIGEST_ID),
            title = item.mediaMetadata.title?.toString().orEmpty(),
            subtitle = item.mediaMetadata.artist?.toString().orEmpty(),
            isPlaying = c.isPlaying,
            buffering = c.playbackState == Player.STATE_BUFFERING,
            positionMs = c.currentPosition,
            durationMs = c.duration.coerceAtLeast(0),
            speed = c.playbackParameters.speed,
            sleepAtWallMs = extras.getLong(PlaybackService.EXTRA_SLEEP_AT_WALL),
            sleepEndOfChapter = extras.getBoolean(PlaybackService.EXTRA_SLEEP_END_OF_CHAPTER),
            error = lastError,
        )
        if (c.isPlaying && ticker?.isActive != true) {
            ticker = container.scope.launch {
                while (isActive && controller?.isPlaying == true) {
                    delay(250)
                    publish()
                }
            }
        }
    }

    /** The app icon on its teal background, as the cover on the lock screen and notification. */
    private fun drawArtwork(): ByteArray {
        val size = 512
        val bitmap = Bitmap.createBitmap(size, size, Bitmap.Config.ARGB_8888)
        val canvas = Canvas(bitmap)
        canvas.drawColor(Color.rgb(0x1f, 0x5f, 0x5b))
        ContextCompat.getDrawable(context, R.drawable.ic_launcher_foreground)?.apply {
            setBounds(0, 0, size, size)
            draw(canvas)
        }
        return ByteArrayOutputStream().use { out ->
            bitmap.compress(Bitmap.CompressFormat.PNG, 100, out)
            out.toByteArray()
        }
    }

    companion object {
        const val EXTRA_DIGEST_ID = "digest_id"
        private const val TAG = "PlayerConnection"
    }
}

/** Waits for a Guava future without blocking. */
suspend fun <T> ListenableFuture<T>.await(): T = suspendCancellableCoroutine { continuation ->
    addListener({
        try {
            continuation.resume(get())
        } catch (e: Exception) {
            continuation.resumeWithException(e.cause ?: e)
        }
    }, MoreExecutors.directExecutor())
    continuation.invokeOnCancellation { cancel(false) }
}
