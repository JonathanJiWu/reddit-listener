package app.redditlistener

import android.app.Application
import android.content.Context
import androidx.datastore.preferences.preferencesDataStore
import androidx.lifecycle.DefaultLifecycleObserver
import androidx.lifecycle.LifecycleOwner
import androidx.lifecycle.ProcessLifecycleOwner
import app.redditlistener.data.AppPrefs
import app.redditlistener.data.Downloads
import app.redditlistener.data.JobWatcher
import app.redditlistener.data.PositionStore
import app.redditlistener.data.ProgressSync
import app.redditlistener.data.api.JobEvents
import app.redditlistener.data.api.ListenerApi
import app.redditlistener.data.session.KeystoreSecretBox
import app.redditlistener.data.session.SecretBox
import app.redditlistener.data.session.SessionStore
import app.redditlistener.playback.PlayerConnection
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import okhttp3.Interceptor
import okhttp3.OkHttpClient

private val Context.sessionStore by preferencesDataStore("session")
private val Context.prefsStore by preferencesDataStore("prefs")
private val Context.positionsStore by preferencesDataStore("positions")

class ListenerApp : Application() {
    lateinit var container: AppContainer
        private set

    @Volatile var inForeground = false
        private set

    override fun onCreate() {
        super.onCreate()
        container = AppContainer(this, KeystoreSecretBox())
        JobWatcher.createChannels(this)
        ProcessLifecycleOwner.get().lifecycle.addObserver(object : DefaultLifecycleObserver {
            override fun onStart(owner: LifecycleOwner) {
                inForeground = true
            }

            override fun onStop(owner: LifecycleOwner) {
                inForeground = false
            }
        })
    }
}

/** A message for whichever screen is showing (a snackbar), e.g. "Capture saved". */
data class AppMessage(val text: String, val actionLabel: String? = null, val route: String? = null)

/** Everything the screens and services share, created once per process. */
class AppContainer(context: Context, secretBox: SecretBox) {
    val appContext: Context = context.applicationContext
    val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)

    val session = SessionStore(appContext.sessionStore, secretBox).also {
        // Tiny (a few keys); read once so the first screen knows whether this phone is paired.
        runBlocking { it.load() }
    }
    val prefs = AppPrefs(appContext.prefsStore, scope)

    /** For API calls: the token is added by ListenerApi itself. */
    val http: OkHttpClient = OkHttpClient.Builder()
        .connectTimeout(10, TimeUnit.SECONDS)
        .readTimeout(60, TimeUnit.SECONDS)
        .writeTimeout(120, TimeUnit.SECONDS)
        .build()

    /** For audio (streaming and downloads): adds the token to requests for the paired server only. */
    val mediaClient: OkHttpClient = http.newBuilder()
        .readTimeout(30, TimeUnit.SECONDS)
        .addInterceptor(Interceptor { chain ->
            val request = chain.request()
            val creds = session.credentials()
            val sameServer = creds != null && request.url.host == creds.baseUrl.host && request.url.port == creds.baseUrl.port
            chain.proceed(if (sameServer) request.newBuilder().header("Authorization", "Bearer ${creds!!.token}").build() else request)
        })
        .build()

    private val _messages = MutableSharedFlow<AppMessage>(extraBufferCapacity = 8)
    val messages: SharedFlow<AppMessage> = _messages

    fun post(message: AppMessage) {
        _messages.tryEmit(message)
    }

    val api = ListenerApi(http, credentials = { session.credentials() }, onUnauthorized = { detail ->
        scope.launch { if (session.pairing.value != null) session.clear(detail) }
    })
    val jobEvents = JobEvents(api, http)
    val positions = PositionStore(appContext.positionsStore)
    val progressSync = ProgressSync(api, positions, appContext)
    val downloads = Downloads(appContext, prefs)
    val jobWatcher = JobWatcher(appContext)
    val player by lazy { PlayerConnection(appContext, this) }
}
