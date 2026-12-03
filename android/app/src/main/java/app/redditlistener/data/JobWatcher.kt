package app.redditlistener.data

import android.Manifest
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat
import androidx.work.BackoffPolicy
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import androidx.work.workDataOf
import app.redditlistener.ListenerApp
import app.redditlistener.MainActivity
import app.redditlistener.R
import app.redditlistener.data.api.ApiException
import app.redditlistener.data.api.Job
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.delay

/**
 * Tells you when a digest (or its audio) is ready while the app is in the background: a
 * WorkManager job follows the server job and posts a notification when it ends. Nothing is
 * posted while the app is on screen, since the job screen already shows it.
 */
class JobWatcher(private val context: Context) {
    fun watch(job: Job) {
        if (job.finished) return
        val request = OneTimeWorkRequestBuilder<JobWatchWorker>()
            .setInputData(workDataOf(JobWatchWorker.JOB_ID to job.id))
            .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build())
            .setBackoffCriteria(BackoffPolicy.LINEAR, 30, TimeUnit.SECONDS)
            .build()
        WorkManager.getInstance(context).enqueueUniqueWork("job-${job.id}", ExistingWorkPolicy.KEEP, request)
    }

    companion object {
        const val CHANNEL_JOBS = "jobs"

        fun createChannels(context: Context) {
            if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
            val manager = context.getSystemService(NotificationManager::class.java)
            manager.createNotificationChannel(
                NotificationChannel(CHANNEL_JOBS, "Digests and episodes", NotificationManager.IMPORTANCE_DEFAULT).apply {
                    description = "When a digest or its audio is ready, or a job failed."
                },
            )
        }

        fun canNotify(context: Context): Boolean =
            (Build.VERSION.SDK_INT < 33 ||
                ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED) &&
                NotificationManagerCompat.from(context).areNotificationsEnabled()
    }
}

class JobWatchWorker(context: Context, params: WorkerParameters) : CoroutineWorker(context, params) {
    override suspend fun doWork(): Result {
        val app = applicationContext as ListenerApp
        val api = app.container.api
        val id = inputData.getString(JOB_ID) ?: return Result.failure()
        val until = System.currentTimeMillis() + RUN_FOR_MS
        while (System.currentTimeMillis() < until) {
            val job = try {
                api.job(id).job
            } catch (e: ApiException) {
                if (e.status == 404 || e.status == 401) return Result.success()
                return Result.retry()
            }
            if (job.finished) {
                if (!app.inForeground) notify(job)
                return Result.success()
            }
            delay(POLL_MS)
        }
        return Result.retry() // WorkManager runs it again shortly; workers are limited to 10 minutes
    }

    private fun notify(job: Job) {
        val context = applicationContext
        if (!JobWatcher.canNotify(context)) return
        val target = job.target
        val (title, text) = when {
            job.failed -> "Couldn't finish" to (job.error ?: job.message)
            job.cancelled -> return
            target?.type == "episode" || (target?.type == "digest" && target.episodeId != null) -> "Episode ready" to (job.title ?: "")
            job.result["held"]?.toString() == "true" -> "Digest ready for review" to (job.title ?: "")
            else -> "Digest ready" to (job.title ?: "")
        }
        val route = when {
            job.failed -> "job:${job.id}"
            target?.episodeId != null -> "episode:${target.episodeId}"
            target?.digestId != null -> "digest:${target.digestId}"
            else -> "job:${job.id}"
        }
        val intent = Intent(context, MainActivity::class.java)
            .setAction(Intent.ACTION_VIEW)
            .putExtra(MainActivity.EXTRA_ROUTE, route)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP)
        val pending = PendingIntent.getActivity(context, job.id.hashCode(), intent,
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val notification = NotificationCompat.Builder(context, JobWatcher.CHANNEL_JOBS)
            .setSmallIcon(R.drawable.ic_notification)
            .setContentTitle(title)
            .setContentText(text)
            .setStyle(NotificationCompat.BigTextStyle().bigText(text))
            .setContentIntent(pending)
            .setAutoCancel(true)
            .build()
        try {
            NotificationManagerCompat.from(context).notify(job.id.hashCode(), notification)
        } catch (_: SecurityException) {
            // The permission was revoked between the check and here.
        }
    }

    companion object {
        const val JOB_ID = "job_id"
        private const val POLL_MS = 4000L
        private const val RUN_FOR_MS = 8 * 60 * 1000L
    }
}
