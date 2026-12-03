package app.redditlistener

import java.io.File
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject

/** The repository's contracts/ folder: fixtures and vectors shared with the server's tests. */
object Contracts {
    val dir: File = File(System.getProperty("contracts.dir") ?: "../../contracts").absoluteFile

    fun file(path: String): File = File(dir, path).also { require(it.isFile) { "missing contract file: $it" } }

    fun text(path: String): String = file(path).readText()

    fun json(path: String): JsonObject = Json.parseToJsonElement(text(path)).jsonObject
}
