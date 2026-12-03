// AGP 9 compiles Kotlin itself; the Kotlin plugin is only put on the classpath here so that the
// compiler matches the Compose and serialization compiler plugins.
plugins {
    alias(libs.plugins.android.application) apply false
    alias(libs.plugins.kotlin.android) apply false
    alias(libs.plugins.kotlin.compose) apply false
    alias(libs.plugins.kotlin.serialization) apply false
}
