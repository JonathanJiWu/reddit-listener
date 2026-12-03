package app.redditlistener.playback

import android.app.PendingIntent
import android.content.Intent
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import androidx.annotation.OptIn
import androidx.media3.common.AudioAttributes
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.DefaultDataSource
import androidx.media3.datasource.okhttp.OkHttpDataSource
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.source.DefaultMediaSourceFactory
import androidx.media3.session.MediaSession
import androidx.media3.session.MediaSessionService
import androidx.media3.session.SessionCommand
import androidx.media3.session.SessionResult
import app.redditlistener.ListenerApp
import app.redditlistener.MainActivity
import com.google.common.util.concurrent.Futures
import com.google.common.util.concurrent.ListenableFuture
import kotlinx.coroutines.launch

/**
 * Plays episodes in the background, with the lock-screen and notification controls Media3
 * provides. Streams from the server (with the device token) or plays a downloaded file.
 *
 * It also reports where you are to [app.redditlistener.data.ProgressSync] (every 15 s while
 * playing, and on pause, seek and end) and runs the sleep timer, so both keep working with the
 * screen off and the app closed.
 */
@OptIn(UnstableApi::class)
class PlaybackService : MediaSessionService() {
    private var session: MediaSession? = null
    private lateinit var player: ExoPlayer
    private val handler = Handler(Looper.getMainLooper())
    private val container get() = (application as ListenerApp).container

    private var lastReportAt = 0L
    private var lastId: String? = null
    private var lastPositionS = 0.0
    private var lastDurationS: Double? = null

    // Sleep timer: pause at a wall-clock time, or when the current chapter ends.
    private var sleepAtWallMs = 0L
    private var sleepAtPositionMs = -1L

    override fun onCreate() {
        super.onCreate()
        val dataSource = DefaultDataSource.Factory(this, OkHttpDataSource.Factory(container.mediaClient))
        player = ExoPlayer.Builder(this)
            .setMediaSourceFactory(DefaultMediaSourceFactory(dataSource))
            .setAudioAttributes(
                AudioAttributes.Builder().setUsage(C.USAGE_MEDIA).setContentType(C.AUDIO_CONTENT_TYPE_SPEECH).build(),
                /* handleAudioFocus = */ true,
            )
            .setHandleAudioBecomingNoisy(true)
            .setWakeMode(C.WAKE_MODE_NETWORK)
            .setSeekBackIncrementMs(container.prefs.settings.value.skipBackS * 1000L)
            .setSeekForwardIncrementMs(container.prefs.settings.value.skipForwardS * 1000L)
            .build()
        player.addListener(listener)
        val open = Intent(this, MainActivity::class.java)
            .setAction(Intent.ACTION_VIEW)
            .putExtra(MainActivity.EXTRA_ROUTE, "player")
            .addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP)
        session = MediaSession.Builder(this, player)
            .setSessionActivity(PendingIntent.getActivity(this, 1, open, PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT))
            .setCallback(Callback())
            .build()
        handler.post(tick)
    }

    override fun onGetSession(controllerInfo: MediaSession.ControllerInfo): MediaSession? = session

    override fun onTaskRemoved(rootIntent: Intent?) {
        report()
        if (!player.playWhenReady || player.mediaItemCount == 0) {
            player.stop()
            stopSelf()
        }
    }

    override fun onDestroy() {
        report()
        handler.removeCallbacksAndMessages(null)
        session?.run {
            player.release()
            release()
        }
        session = null
        super.onDestroy()
    }

    private val listener = object : Player.Listener {
        override fun onIsPlayingChanged(isPlaying: Boolean) {
            if (!isPlaying) report()
        }

        override fun onPositionDiscontinuity(oldPosition: Player.PositionInfo, newPosition: Player.PositionInfo, reason: Int) {
            if (reason == Player.DISCONTINUITY_REASON_SEEK) report()
        }

        override fun onPlaybackStateChanged(state: Int) {
            if (state == Player.STATE_ENDED) {
                report(finished = true)
                clearSleep()
            }
        }

        override fun onMediaItemTransition(mediaItem: MediaItem?, reason: Int) {
            // Another episode replaced this one: save where the old one was (from the last tick).
            val previous = lastId
            if (previous != null && previous != mediaItem?.mediaId) {
                send(previous, lastPositionS, lastDurationS?.let { lastPositionS >= it - 1 } == true)
            }
            lastId = mediaItem?.mediaId
            lastPositionS = 0.0
            lastDurationS = null
            clearSleep()
        }
    }

    private val tick = object : Runnable {
        override fun run() {
            remember()
            if (player.isPlaying && SystemClock.elapsedRealtime() - lastReportAt > REPORT_EVERY_MS) report()
            checkSleep()
            handler.postDelayed(this, 1000)
        }
    }

    private fun remember() {
        val item = player.currentMediaItem ?: return
        lastId = item.mediaId
        lastPositionS = player.currentPosition / 1000.0
        lastDurationS = player.duration.takeIf { it != C.TIME_UNSET && it > 0 }?.div(1000.0)
    }

    private fun report(finished: Boolean = false) {
        remember()
        val id = lastId ?: return
        val done = finished || lastDurationS?.let { lastPositionS >= it - 1 } == true
        send(id, if (done) (lastDurationS ?: lastPositionS) else lastPositionS, done)
    }

    private fun send(id: String, positionS: Double, finished: Boolean) {
        lastReportAt = SystemClock.elapsedRealtime()
        val sync = container.progressSync
        container.scope.launch { sync.report(id, positionS, finished) }
    }

    // ------------------------------------------------------------------ sleep timer
    private fun setSleep(minutes: Long, endOfChapter: Boolean) {
        clearSleep()
        if (endOfChapter) {
            val starts = player.mediaMetadata.extras?.getDoubleArray(EXTRA_CHAPTER_STARTS) ?: doubleArrayOf()
            val now = player.currentPosition
            val next = starts.map { (it * 1000).toLong() }.firstOrNull { it > now + 500 }
            sleepAtPositionMs = next ?: player.duration.takeIf { it != C.TIME_UNSET } ?: -1L
        } else if (minutes > 0) {
            sleepAtWallMs = System.currentTimeMillis() + minutes * 60_000
        }
        publishSleep()
    }

    private fun clearSleep() {
        sleepAtWallMs = 0
        sleepAtPositionMs = -1
        publishSleep()
    }

    private fun checkSleep() {
        val due = (sleepAtWallMs > 0 && System.currentTimeMillis() >= sleepAtWallMs) ||
            (sleepAtPositionMs >= 0 && player.currentPosition >= sleepAtPositionMs)
        if (due) {
            player.pause()
            clearSleep()
        }
    }

    private fun publishSleep() {
        session?.setSessionExtras(Bundle().apply {
            putLong(EXTRA_SLEEP_AT_WALL, sleepAtWallMs)
            putBoolean(EXTRA_SLEEP_END_OF_CHAPTER, sleepAtPositionMs >= 0)
        })
    }

    private inner class Callback : MediaSession.Callback {
        override fun onConnect(session: MediaSession, controller: MediaSession.ControllerInfo): MediaSession.ConnectionResult {
            val commands = MediaSession.ConnectionResult.DEFAULT_SESSION_COMMANDS.buildUpon().add(SLEEP).build()
            return MediaSession.ConnectionResult.AcceptedResultBuilder(session).setAvailableSessionCommands(commands).build()
        }

        override fun onCustomCommand(
            session: MediaSession,
            controller: MediaSession.ControllerInfo,
            customCommand: SessionCommand,
            args: Bundle,
        ): ListenableFuture<SessionResult> {
            if (customCommand.customAction == SLEEP.customAction) {
                setSleep(args.getLong(ARG_MINUTES), args.getBoolean(ARG_END_OF_CHAPTER))
                return Futures.immediateFuture(SessionResult(SessionResult.RESULT_SUCCESS))
            }
            return super.onCustomCommand(session, controller, customCommand, args)
        }
    }

    companion object {
        const val EXTRA_CHAPTER_STARTS = "chapter_starts"
        const val EXTRA_SLEEP_AT_WALL = "sleep_at_wall"
        const val EXTRA_SLEEP_END_OF_CHAPTER = "sleep_end_of_chapter"
        const val ARG_MINUTES = "minutes"
        const val ARG_END_OF_CHAPTER = "end_of_chapter"
        val SLEEP = SessionCommand("app.redditlistener.SLEEP", Bundle.EMPTY)
        private const val REPORT_EVERY_MS = 15_000L
    }
}
