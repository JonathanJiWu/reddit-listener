package app.redditlistener.data.session

import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.stringPreferencesKey
import app.redditlistener.data.api.Credentials
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.first
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull

/** Seals small secrets (the device token) so they are unreadable outside this app on this phone. */
interface SecretBox {
    fun seal(plain: ByteArray): ByteArray
    fun open(sealed: ByteArray): ByteArray
}

/** AES-256-GCM with a key that lives in the Android Keystore and never leaves it. */
class KeystoreSecretBox(private val alias: String = "reddit-listener-device-token") : SecretBox {
    private fun key(): SecretKey {
        val keyStore = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (keyStore.getKey(alias, null) as? SecretKey)?.let { return it }
        val generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
        generator.init(
            KeyGenParameterSpec.Builder(alias, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .build(),
        )
        return generator.generateKey()
    }

    override fun seal(plain: ByteArray): ByteArray {
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, key())
        return cipher.iv + cipher.doFinal(plain)
    }

    override fun open(sealed: ByteArray): ByteArray {
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, sealed, 0, IV_BYTES))
        return cipher.doFinal(sealed, IV_BYTES, sealed.size - IV_BYTES)
    }

    private companion object {
        const val IV_BYTES = 12
    }
}

/** This phone's pairing with a Listener server. */
data class Pairing(
    val serverUrl: String,
    val token: String,
    val deviceId: String,
    val deviceName: String,
    val serverVersion: String = "",
) {
    fun credentials(): Credentials? = serverUrl.toHttpUrlOrNull()?.let { Credentials(it, token) }
}

/**
 * The pairing, kept in DataStore with the token sealed by [SecretBox]. [pairing] is null until the
 * phone is paired; [signedOutReason] says why it was unpaired when the server removed it.
 */
class SessionStore(private val store: DataStore<Preferences>, private val box: SecretBox) {
    private val _pairing = MutableStateFlow<Pairing?>(null)
    val pairing: StateFlow<Pairing?> = _pairing.asStateFlow()
    private val _loaded = MutableStateFlow(false)
    val loaded: StateFlow<Boolean> = _loaded.asStateFlow()
    private val _signedOutReason = MutableStateFlow<String?>(null)
    val signedOutReason: StateFlow<String?> = _signedOutReason.asStateFlow()

    @Volatile private var cached: Credentials? = null

    /** Read on every API call, so it must not block. */
    fun credentials(): Credentials? = cached

    suspend fun load() {
        val prefs = store.data.first()
        val sealed = prefs[TOKEN]
        val server = prefs[SERVER]
        val pairing = if (sealed != null && server != null) {
            try {
                val token = box.open(Base64.decode(sealed, Base64.NO_WRAP)).decodeToString()
                Pairing(server, token, prefs[DEVICE_ID].orEmpty(), prefs[DEVICE_NAME].orEmpty(), prefs[VERSION].orEmpty())
            } catch (e: Exception) {
                // The key is gone (e.g. app data moved to a new phone): the token can't be used.
                _signedOutReason.value = "This phone's saved pairing can't be read any more. Pair it again."
                store.edit { it.clear() }
                null
            }
        } else null
        set(pairing)
        _loaded.value = true
    }

    suspend fun save(pairing: Pairing) {
        val sealed = Base64.encodeToString(box.seal(pairing.token.encodeToByteArray()), Base64.NO_WRAP)
        store.edit {
            it[SERVER] = pairing.serverUrl
            it[TOKEN] = sealed
            it[DEVICE_ID] = pairing.deviceId
            it[DEVICE_NAME] = pairing.deviceName
            it[VERSION] = pairing.serverVersion
        }
        _signedOutReason.value = null
        set(pairing)
    }

    suspend fun clear(reason: String? = null) {
        store.edit { it.clear() }
        _signedOutReason.value = reason
        set(null)
    }

    fun dismissReason() {
        _signedOutReason.value = null
    }

    private fun set(pairing: Pairing?) {
        cached = pairing?.credentials()
        _pairing.value = pairing
    }

    private companion object {
        val SERVER = stringPreferencesKey("server_url")
        val TOKEN = stringPreferencesKey("token_sealed")
        val DEVICE_ID = stringPreferencesKey("device_id")
        val DEVICE_NAME = stringPreferencesKey("device_name")
        val VERSION = stringPreferencesKey("server_version")
    }
}
