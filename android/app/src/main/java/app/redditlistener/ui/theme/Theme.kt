package app.redditlistener.ui.theme

import android.os.Build
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material3.ColorScheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Typography
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.dynamicDarkColorScheme
import androidx.compose.material3.dynamicLightColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.Immutable
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.sp

// The web app's palette (listener/web/static/style.css), so both apps look like one product.
private val Teal = Color(0xFF1F5F5B)
private val TealWeak = Color(0xFFDCEBE8)

private val Light = lightColorScheme(
    primary = Teal,
    onPrimary = Color.White,
    primaryContainer = TealWeak,
    onPrimaryContainer = Color(0xFF0E2E2C),
    secondary = Color(0xFF1C5A8A),
    onSecondary = Color.White,
    background = Color(0xFFF7F7F4),
    onBackground = Color(0xFF1D1F1E),
    surface = Color(0xFFF7F7F4),
    onSurface = Color(0xFF1D1F1E),
    surfaceVariant = Color(0xFFF0EFEA),
    onSurfaceVariant = Color(0xFF5D6360),
    surfaceContainer = Color(0xFFF0EFEA),
    surfaceContainerHigh = Color(0xFFEAE9E3),
    surfaceContainerLow = Color(0xFFFFFFFF),
    outline = Color(0xFFB9B8B0),
    outlineVariant = Color(0xFFDCDBD4),
    error = Color(0xFFA3261C),
    errorContainer = Color(0xFFF9E3DF),
)

private val Dark = darkColorScheme(
    primary = Color(0xFF7CC7BF),
    onPrimary = Color(0xFF00332F),
    primaryContainer = Color(0xFF1F4A47),
    onPrimaryContainer = Color(0xFFCDEBE7),
    secondary = Color(0xFF8DBFE8),
    background = Color(0xFF141615),
    onBackground = Color(0xFFE6E7E3),
    surface = Color(0xFF141615),
    onSurface = Color(0xFFE6E7E3),
    surfaceVariant = Color(0xFF242826),
    onSurfaceVariant = Color(0xFFA8AEAA),
    surfaceContainer = Color(0xFF1C1F1E),
    surfaceContainerHigh = Color(0xFF242826),
    surfaceContainerLow = Color(0xFF181A19),
    outline = Color(0xFF59605C),
    outlineVariant = Color(0xFF333836),
    error = Color(0xFFFF8A80),
    errorContainer = Color(0xFF5C1D17),
)

/** Colors for what the theme doesn't name: check results, facts vs opinions. */
@Immutable
data class Tones(
    val ok: Color,
    val okContainer: Color,
    val warning: Color,
    val warningContainer: Color,
    val fact: Color,
    val opinion: Color,
    val highlight: Color,
)

private val LightTones = Tones(
    ok = Color(0xFF26643A), okContainer = Color(0xFFDFF0E3),
    warning = Color(0xFF8A5A00), warningContainer = Color(0xFFFBEFD2),
    fact = Color(0xFF1C5A8A), opinion = Color(0xFF7A4B8C), highlight = Color(0xFFFFF1A8),
)
private val DarkTones = Tones(
    ok = Color(0xFF8BD3A0), okContainer = Color(0xFF1E3A26),
    warning = Color(0xFFF2C46B), warningContainer = Color(0xFF3D2F10),
    fact = Color(0xFF8DBFE8), opinion = Color(0xFFD3A6E3), highlight = Color(0xFF4A4320),
)

val LocalTones = staticCompositionLocalOf { LightTones }

/** Reading text (digests and transcripts) uses a serif, like the web app's reading column. */
val ReadingStyle = TextStyle(fontFamily = FontFamily.Serif, fontSize = 17.sp, lineHeight = 26.sp)

/** [dynamicColor] (wallpaper colors, Android 12+) is off: the app keeps the web app's colors. */
@Composable
fun ListenerTheme(dynamicColor: Boolean = false, content: @Composable () -> Unit) {
    val dark = isSystemInDarkTheme()
    val context = LocalContext.current
    val scheme: ColorScheme = when {
        dynamicColor && Build.VERSION.SDK_INT >= Build.VERSION_CODES.S ->
            if (dark) dynamicDarkColorScheme(context) else dynamicLightColorScheme(context)
        dark -> Dark
        else -> Light
    }
    androidx.compose.runtime.CompositionLocalProvider(LocalTones provides if (dark) DarkTones else LightTones) {
        MaterialTheme(colorScheme = scheme, typography = Typography(), content = content)
    }
}
