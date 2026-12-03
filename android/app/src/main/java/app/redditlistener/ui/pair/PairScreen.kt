package app.redditlistener.ui.pair

import android.os.Build
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.QrCodeScanner
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.lifecycle.ViewModel
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewModelScope
import app.redditlistener.AppContainer
import app.redditlistener.data.api.ApiException
import app.redditlistener.data.api.ListenerApi
import app.redditlistener.data.api.PairRequest
import app.redditlistener.data.session.Pairing
import app.redditlistener.data.session.PairingLink
import app.redditlistener.ui.common.Notice
import app.redditlistener.ui.common.Tone
import app.redditlistener.ui.common.containerViewModel
import app.redditlistener.ui.common.readingWidth
import com.google.mlkit.vision.barcode.common.Barcode
import com.google.mlkit.vision.codescanner.GmsBarcodeScannerOptions
import com.google.mlkit.vision.codescanner.GmsBarcodeScanning
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

data class PairForm(
    val server: String = "",
    val code: String = "",
    val busy: Boolean = false,
    val error: String? = null,
)

class PairViewModel(private val container: AppContainer, prefill: PairingLink?) : ViewModel() {
    private val _form = MutableStateFlow(PairForm(server = prefill?.server.orEmpty(), code = prefill?.code.orEmpty()))
    val form: StateFlow<PairForm> = _form.asStateFlow()

    fun setServer(value: String) = _form.update { it.copy(server = value, error = null) }
    fun setCode(value: String) = _form.update { it.copy(code = PairingLink.cleanCode(value).take(PairingLink.CODE_LENGTH), error = null) }

    /** A scanned QR code: fill the form and pair straight away. */
    fun scanned(raw: String?, onPaired: () -> Unit) {
        val link = PairingLink.parse(raw)
        if (link == null) {
            _form.update { it.copy(error = "That QR code isn't a Reddit Listener pairing code. Open Settings → Pair a phone in the web app and scan the code there.") }
            return
        }
        _form.update { it.copy(server = link.server, code = link.code, error = null) }
        pair(onPaired)
    }

    private var autoPaired = false

    /** The app was opened with a pairing link: pair straight away, once (the code works only once). */
    fun autoPair(onPaired: () -> Unit) {
        if (autoPaired) return
        autoPaired = true
        pair(onPaired)
    }

    fun pair(onPaired: () -> Unit) {
        val f = _form.value
        if (f.busy) return
        val base = ListenerApi.parseServerUrl(f.server)
        when {
            base == null -> return _form.update { it.copy(error = "Type the server's address, e.g. http://192.168.1.20:8000") }
            f.code.length != PairingLink.CODE_LENGTH -> return _form.update { it.copy(error = "The pairing code has ${PairingLink.CODE_LENGTH} digits.") }
        }
        _form.update { it.copy(busy = true, error = null) }
        viewModelScope.launch {
            try {
                val info = container.api.info(base!!)
                if (info.api < 1) {
                    _form.update { it.copy(busy = false, error = "That server is too old for this app. Update Reddit Listener on your computer.") }
                    return@launch
                }
                val response = container.api.pair(base, PairRequest(code = f.code, name = deviceName()))
                container.session.save(
                    Pairing(
                        serverUrl = base.toString(),
                        token = response.token,
                        deviceId = response.device.id,
                        deviceName = response.device.name,
                        serverVersion = response.server.version.ifBlank { info.version },
                    ),
                )
                _form.update { it.copy(busy = false) }
                onPaired()
            } catch (e: ApiException) {
                val message = when (e.status) {
                    404 -> "There's no Reddit Listener at that address. Check the address and port."
                    -1 -> "That address answered, but it isn't a Reddit Listener server."
                    else -> e.message ?: "Pairing failed."
                }
                _form.update { it.copy(busy = false, error = message) }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                // Sealing the token failed (the phone's keystore): nothing was saved.
                _form.update { it.copy(busy = false, error = "This phone couldn't store the pairing safely (${e.message ?: e.javaClass.simpleName}). Try again.") }
            }
        }
    }

    fun scanFailed(detail: String?) = _form.update {
        it.copy(error = "The QR scanner didn't start${detail?.let { d -> " ($d)" } ?: ""}. Type the address and code instead.")
    }

    private fun deviceName(): String {
        val model = Build.MODEL.orEmpty().trim()
        val maker = Build.MANUFACTURER.orEmpty().trim().replaceFirstChar { it.uppercase() }
        val name = if (model.startsWith(maker, ignoreCase = true) || maker.isEmpty()) model else "$maker $model"
        return name.ifBlank { "Android phone" }.take(60)
    }
}

/**
 * Connects the app to your Listener server: scan the QR code on the web app's pairing page, or
 * type the address and code it shows. [onBack] is null when there's nothing to go back to (the
 * app isn't paired yet).
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun PairScreen(
    prefill: PairingLink?,
    signedOutReason: String?,
    replacing: Boolean,
    onPaired: () -> Unit,
    onBack: (() -> Unit)?,
    vm: PairViewModel = containerViewModel(key = "pair-${prefill?.code}") { PairViewModel(it, prefill) },
) {
    val form by vm.form.collectAsStateWithLifecycle()
    val context = LocalContext.current

    // A pairing link (scanned with the camera app) pairs at once.
    LaunchedEffect(prefill) { if (prefill != null) vm.autoPair(onPaired) }

    val scan = {
        val options = GmsBarcodeScannerOptions.Builder().setBarcodeFormats(Barcode.FORMAT_QR_CODE).enableAutoZoom().build()
        GmsBarcodeScanning.getClient(context, options).startScan()
            .addOnSuccessListener { barcode -> vm.scanned(barcode.rawValue, onPaired) }
            .addOnFailureListener { e -> vm.scanFailed(e.message) }
        Unit
    }

    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text(if (replacing) "Pair with a server" else "Reddit Listener") },
                navigationIcon = {
                    if (onBack != null) {
                        IconButton(onClick = onBack) { Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back") }
                    }
                },
            )
        },
    ) { padding ->
        Column(
            Modifier
                .fillMaxSize()
                .padding(padding)
                .imePadding()
                .verticalScroll(rememberScrollState())
                .readingWidth(560)
                .padding(horizontal = 20.dp, vertical = 12.dp),
            verticalArrangement = Arrangement.spacedBy(14.dp),
        ) {
            if (signedOutReason != null && !replacing) {
                Notice(Tone.Warning) { Text("This phone was unpaired: $signedOutReason") }
            }
            Text(
                if (replacing) "Pair with another Listener server" else "Pair this phone with your Listener server",
                style = MaterialTheme.typography.headlineSmall,
            )
            Text(
                "Reddit Listener runs on your computer; this app is its remote. On the computer, open the web app and go to " +
                    "Settings → Pair a phone. Then scan the QR code shown there.",
                style = MaterialTheme.typography.bodyLarge,
            )
            if (replacing) {
                Text(
                    "Pairing with a new server replaces the current one on this phone.",
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            Button(onClick = scan, enabled = !form.busy, modifier = Modifier.fillMaxWidth()) {
                Icon(Icons.Filled.QrCodeScanner, contentDescription = null)
                Spacer(Modifier.padding(4.dp))
                Text("Scan the QR code")
            }
            HorizontalDivider()
            Text("Or type what the pairing page shows", style = MaterialTheme.typography.titleSmall)
            OutlinedTextField(
                value = form.server,
                onValueChange = vm::setServer,
                label = { Text("Server address") },
                placeholder = { Text("http://192.168.1.20:8000") },
                singleLine = true,
                enabled = !form.busy,
                modifier = Modifier.fillMaxWidth(),
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri, imeAction = ImeAction.Next, autoCorrectEnabled = false),
                supportingText = { Text("Your computer's address on this Wi-Fi, or its Tailscale name") },
            )
            OutlinedTextField(
                value = form.code,
                onValueChange = vm::setCode,
                label = { Text("Pairing code") },
                placeholder = { Text("8 digits") },
                singleLine = true,
                enabled = !form.busy,
                modifier = Modifier.fillMaxWidth(),
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.NumberPassword, imeAction = ImeAction.Done),
                keyboardActions = KeyboardActions(onDone = { vm.pair(onPaired) }),
                supportingText = { Text("Codes work for 10 minutes") },
            )
            form.error?.let { Notice(Tone.Error) { Text(it) } }
            Button(
                onClick = { vm.pair(onPaired) },
                enabled = !form.busy,
                modifier = Modifier.fillMaxWidth(),
                colors = ButtonDefaults.buttonColors(),
            ) {
                if (form.busy) {
                    CircularProgressIndicator(Modifier.height(18.dp), strokeWidth = 2.dp)
                    Spacer(Modifier.padding(4.dp))
                    Text("Pairing…")
                } else {
                    Text("Pair")
                }
            }
            Text(
                "The phone and the computer talk directly: nothing goes through anyone else's servers. Your Reddit " +
                    "login stays in this app's browser.",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}
