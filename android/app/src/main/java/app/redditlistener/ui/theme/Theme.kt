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
    primary = Teal, // --accent
    onPrimary = Color.White, // --accent-fg
    primaryContainer = TealWeak, // --accent-weak
    onPrimaryContainer = Color(0xFF0E2E2C),
    inversePrimary = Color(0xFF5FB3A9),
    // Selected items (the current tab, chapter, filter) use the accent, as the web app's do.
    secondary = Teal,
    onSecondary = Color.White,
    secondaryContainer = TealWeak,
    onSecondaryContainer = Color(0xFF0E2E2C),
    tertiary = Color(0xFF1C5A8A), // --link
    onTertiary = Color.White,
    tertiaryContainer = Color(0xFFDCE8F3),
    onTertiaryContainer = Color(0xFF0B2A44),
    background = Color(0xFFF7F7F4), // --bg
    onBackground = Color(0xFF1D1F1E), // --fg
    surface = Color(0xFFF7F7F4),
    onSurface = Color(0xFF1D1F1E),
    surfaceVariant = Color(0xFFF0EFEA), // --surface-2
    onSurfaceVariant = Color(0xFF5D6360), // --muted
    surfaceTint = Teal,
    inverseSurface = Color(0xFF2E3230),
    inverseOnSurface = Color(0xFFF0F1ED),
    error = Color(0xFFA3261C), // --error
    onError = Color.White,
    errorContainer = Color(0xFFF9E3DF), // --error-weak
    onErrorContainer = Color(0xFF410E0B),
    outline = Color(0xFFB9B8B0),
    outlineVariant = Color(0xFFDCDBD4), // --border
    scrim = Color.Black,
    surfaceBright = Color(0xFFF7F7F4),
    surfaceDim = Color(0xFFDEDDD6),
    surfaceContainerLowest = Color.White, // --surface
    surfaceContainerLow = Color.White,
    surfaceContainer = Color(0xFFF0EFEA),
    surfaceContainerHigh = Color(0xFFEAE9E3),
    surfaceContainerHighest = Color(0xFFE4E3DC),
)

private val Dark = darkColorScheme(
    primary = Color(0xFF5FB3A9), // --accent
    onPrimary = Color(0xFF0F1A19), // --accent-fg
    primaryContainer = Color(0xFF1F3533), // --accent-weak
    onPrimaryContainer = Color(0xFFCDEBE7),
    inversePrimary = Teal,
    secondary = Color(0xFF5FB3A9),
    onSecondary = Color(0xFF0F1A19),
    secondaryContainer = Color(0xFF1F3533),
    onSecondaryContainer = Color(0xFFCDEBE7),
    tertiary = Color(0xFF8CC2EF), // --link
    onTertiary = Color(0xFF0B2A44),
    tertiaryContainer = Color(0xFF1D3447),
    onTertiaryContainer = Color(0xFFD3E6F7),
    background = Color(0xFF141615), // --bg
    onBackground = Color(0xFFE7E9E6), // --fg
    surface = Color(0xFF141615),
    onSurface = Color(0xFFE7E9E6),
    surfaceVariant = Color(0xFF242826), // --surface-2
    onSurfaceVariant = Color(0xFFA2AAA5), // --muted
    surfaceTint = Color(0xFF5FB3A9),
    inverseSurface = Color(0xFFE7E9E6),
    inverseOnSurface = Color(0xFF1D1F1E),
    error = Color(0xFFFF8C80), // --error
    onError = Color(0xFF3A0A06),
    errorContainer = Color(0xFF3A1F1C), // --error-weak
    onErrorContainer = Color(0xFFFFDAD5),
    outline = Color(0xFF59605C),
    outlineVariant = Color(0xFF353A37), // --border
    scrim = Color.Black,
    surfaceBright = Color(0xFF2E3230),
    surfaceDim = Color(0xFF141615),
    surfaceContainerLowest = Color(0xFF0F1110),
    surfaceContainerLow = Color(0xFF181A19),
    surfaceContainer = Color(0xFF1C1F1E), // --surface
    surfaceContainerHigh = Color(0xFF242826),
    surfaceContainerHighest = Color(0xFF2C302E),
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
    /** The web app's panels and cards (--surface): white, or a step above the background in the dark. */
    val panel: Color,
)

private val LightTones = Tones(
    ok = Color(0xFF26643A), okContainer = Color(0xFFDFF0E3),
    warning = Color(0xFF8A5A00), warningContainer = Color(0xFFFBEFD2),
    fact = Color(0xFF1C5A8A), opinion = Color(0xFF7A4B8C), highlight = Color(0xFFFFF1A8),
    panel = Color.White,
)
private val DarkTones = Tones(
    ok = Color(0xFF8FD6A0), okContainer = Color(0xFF1B3322),
    warning = Color(0xFFF1C062), warningContainer = Color(0xFF3A2F17),
    fact = Color(0xFF8CC2EF), opinion = Color(0xFFD3A6E3), highlight = Color(0xFF5A5020),
    panel = Color(0xFF1C1F1E),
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
