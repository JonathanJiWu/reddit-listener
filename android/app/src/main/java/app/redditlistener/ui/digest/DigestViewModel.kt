package app.redditlistener.ui.digest

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import app.redditlistener.AppContainer
import app.redditlistener.data.api.ApiException
import app.redditlistener.data.api.Digest
import app.redditlistener.data.api.DigestVersion
import app.redditlistener.data.api.EditOutcome
import app.redditlistener.data.api.EditRequest
import app.redditlistener.data.api.Job
import app.redditlistener.data.api.Point
import app.redditlistener.data.api.Sentence
import app.redditlistener.ui.common.Load
import app.redditlistener.ui.common.friendly
import app.redditlistener.ui.common.load
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch

/**
 * One digest, for reading, reviewing and editing. [version] 0 is the current version; another
 * number shows that version, read-only, with the option to restore it.
 */
class DigestViewModel(private val container: AppContainer, val digestId: String, val version: Int) : ViewModel() {
    private val _digest = MutableStateFlow<Load<Digest>>(Load.Loading)
    val digest: StateFlow<Load<Digest>> = _digest.asStateFlow()
    private val _versions = MutableStateFlow<Load<List<DigestVersion>>>(Load.Loading)
    val versions: StateFlow<Load<List<DigestVersion>>> = _versions.asStateFlow()
    private val _busy = MutableStateFlow(false)
    /** An edit or action is on its way to the server. */
    val busy: StateFlow<Boolean> = _busy.asStateFlow()
    private val _messages = MutableSharedFlow<String>(extraBufferCapacity = 4)
    val messages: SharedFlow<String> = _messages

    /** Every sentence by id (digest and script), for the checks list and the edit sheet. */
    var sentences: Map<String, Sentence> = emptyMap()
        private set

    fun refresh() {
        viewModelScope.launch {
            val result = load { container.api.digest(digestId, version.takeIf { it > 0 }) }
            // A failed refresh keeps what's on screen.
            if (result is Load.Ready || _digest.value !is Load.Ready) set(result)
        }
    }

    private fun set(result: Load<Digest>) {
        (result as? Load.Ready)?.value?.let { sentences = index(it) }
        _digest.value = result
    }

    fun loadVersions() {
        viewModelScope.launch { _versions.value = load { container.api.versions(digestId) } }
    }

    /**
     * An edit made on the version on screen: if the digest changed elsewhere in the meantime (the
     * web app, another phone), the server refuses it and sends the digest as it is now.
     */
    fun edit(action: String, sentenceId: String? = null, sectionId: String? = null, text: String? = null, onSaved: () -> Unit = {}) {
        val current = _digest.value.valueOrNull ?: return
        if (_busy.value) return
        _busy.value = true
        viewModelScope.launch {
            try {
                val request = EditRequest(action, sentenceId, sectionId, text, baseVersion = current.currentVersion)
                when (val outcome = container.api.edit(digestId, request)) {
                    is EditOutcome.Saved -> {
                        set(Load.Ready(outcome.response.digest))
                        _messages.tryEmit(savedMessage(action, outcome.response.digest.currentVersion, outcome.response.checked))
                        onSaved()
                    }
                    is EditOutcome.Conflict -> {
                        set(Load.Ready(outcome.conflict.digest))
                        _messages.tryEmit(outcome.conflict.detail.ifBlank { "The digest changed on another device. Your screen has been refreshed." })
                    }
                }
            } catch (e: ApiException) {
                _messages.tryEmit(e.friendly())
            } finally {
                _busy.value = false
            }
        }
    }

    fun rewrite(sectionId: String, instruction: String, onJob: (Job) -> Unit) = startJob(onJob) {
        container.api.rewrite(digestId, sectionId, instruction.trim())
    }

    fun makeAudio(approve: Boolean, onJob: (Job) -> Unit) = startJob(onJob) { container.api.makeAudio(digestId, approve) }

    fun rebuildScript(onJob: (Job) -> Unit) = startJob(onJob) { container.api.rebuildScript(digestId) }

    private fun startJob(onJob: (Job) -> Unit, block: suspend () -> Job) {
        if (_busy.value) return
        _busy.value = true
        viewModelScope.launch {
            try {
                val job = block()
                container.jobWatcher.watch(job)
                onJob(job)
            } catch (e: ApiException) {
                _messages.tryEmit(e.friendly())
            } finally {
                _busy.value = false
            }
        }
    }

    fun restore(version: Int, onRestored: () -> Unit) {
        viewModelScope.launch {
            try {
                val restored = container.api.restore(digestId, version)
                _messages.tryEmit("Restored version $version as version ${restored.currentVersion}.")
                onRestored()
            } catch (e: ApiException) {
                _messages.tryEmit(e.friendly())
            }
        }
    }

    fun delete(onDeleted: () -> Unit) {
        viewModelScope.launch {
            try {
                container.api.deleteDigest(digestId)
                _digest.value.valueOrNull?.episode?.let { container.downloads.delete(it.id) }
                onDeleted()
            } catch (e: ApiException) {
                _messages.tryEmit(e.friendly())
            }
        }
    }

    fun exportMarkdown(onText: (String) -> Unit) {
        viewModelScope.launch {
            try {
                onText(container.api.exportMarkdown(digestId, version.takeIf { it > 0 }))
            } catch (e: ApiException) {
                _messages.tryEmit(e.friendly())
            }
        }
    }

    fun webUrl(path: String?): String? = path?.let { container.api.webUrl(it) }

    private fun savedMessage(action: String, version: Int, checked: Boolean): String {
        val what = when (action) {
            "edit_sentence" -> "Saved"
            "delete_sentence" -> "Deleted"
            "hide_section" -> "Section hidden"
            "show_section" -> "Section shown"
            else -> "Moved"
        }
        return "$what · version $version" + if (checked) " · checked again" else ""
    }

    companion object {
        fun index(digest: Digest): Map<String, Sentence> {
            val out = HashMap<String, Sentence>()
            fun point(p: Point) {
                p.sentences.forEach { out[it.id] = it }
                p.subPoints.forEach(::point)
            }
            digest.tldr.forEach { out[it.id] = it }
            for (section in digest.sections) {
                section.intro.forEach { out[it.id] = it }
                section.points.forEach(::point)
            }
            digest.script?.chapters?.forEach { ch -> ch.segments.forEach { seg -> seg.sentences.forEach { out[it.id] = it } } }
            return out
        }
    }
}
