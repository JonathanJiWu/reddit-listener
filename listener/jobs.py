"""Background jobs: digests, audio, section rewrites, script rebuilds and voice-model downloads.

`run_job` runs one claimed job to completion and records the outcome in the store; the
`Worker` thread claims queued jobs one at a time. The command line calls `run_job`
directly, so a digest made with `listener digest` goes through exactly the same steps.
"""

from __future__ import annotations

import logging
import shutil
import threading
import time
import traceback
from dataclasses import asdict
from typing import Any, Callable

from listener import services
from listener.artifacts import ArtifactCache
from listener.config import Settings
from listener.llm.base import BudgetExceeded, Engine, EngineError, Usage
from listener.pipeline.options import DigestOptions
from listener.pipeline.runner import Cancelled, Pipeline, Reporter
from listener.schemas import DigestDoc
from listener.store import Store
from listener.util import iso, new_id

log = logging.getLogger("listener.jobs")

JOB_KINDS = ("digest", "audio", "section", "script", "tts_setup")
JOB_LABELS = {"digest": "Digest", "audio": "Audio", "section": "Section rewrite", "script": "Script rebuild",
              "tts_setup": "Voice download"}
AUDIO_SHARE = 0.2  # share of a digest job's progress bar for making the audio


class JobContext:
    """Progress, log lines, cost records and cancellation for one running job."""

    def __init__(self, store: Store, job_id: str, *, max_cost_usd: float | None = None):
        self.store, self.job_id = store, job_id
        self.span = (0.0, 1.0)
        self._lock = threading.Lock()
        self._last_write = 0.0
        self._last_stage: str | None = None
        self._checked_at = 0.0
        self._cancelled = False
        self.reporter = Reporter(progress=self._on_progress, log=self._on_log, record=self._on_record,
                                 max_cost_usd=max_cost_usd, cancelled=self.cancelled)

    # Cancellation is a status the web app sets; polled at most twice a second.
    def cancelled(self) -> bool:
        now = time.monotonic()
        if not self._cancelled and now - self._checked_at >= 0.5:
            self._checked_at = now
            job = self.store.get_job(self.job_id)
            self._cancelled = bool(job and job["status"] == "cancelling")
        return self._cancelled

    def check(self) -> None:
        if self.cancelled():
            raise Cancelled("Cancelled.")

    def progress(self, stage: str, fraction: float, message: str, *, force: bool = False) -> None:
        """Report progress within the current span of the job's progress bar."""
        lo, hi = self.span
        overall = lo + (hi - lo) * max(0.0, min(1.0, fraction))
        now = time.monotonic()
        with self._lock:
            new_stage = stage != self._last_stage
            if not (force or new_stage) and now - self._last_write < 0.4:
                return
            self._last_write, self._last_stage = now, stage
        if new_stage and message:
            self.log(message, stage=stage)
        self.store.update_job(self.job_id, stage=stage, progress=round(overall, 4), message=message,
                              cost_usd=round(self.reporter.cost.usd, 6))

    def log(self, message: str, *, level: str = "info", stage: str | None = None) -> None:
        self.store.add_job_log(self.job_id, message, level=level, stage=stage)

    def _on_progress(self, stage: str, overall: float, message: str) -> None:
        self.progress(stage, overall, message)

    def _on_log(self, level: str, message: str, stage: str | None) -> None:
        self.log(message, level=level, stage=stage)

    def _on_record(self, stage: str, usage: Usage, cached: bool) -> None:
        if cached:
            return  # cache hits are counted in the digest's cost info, not as calls
        self.store.add_stage_run(job_id=self.job_id, stage=stage, model=usage.model, cached=False,
                                 input_tokens=usage.input_tokens, output_tokens=usage.output_tokens,
                                 cache_read_tokens=usage.cache_read_tokens,
                                 cache_write_tokens=usage.cache_write_tokens, cost_usd=usage.cost_usd,
                                 duration_ms=usage.duration_ms, note=usage.note)


class JobRunner:
    """Runs jobs. Engines can be injected (tests, the CLI); otherwise they come from settings."""

    def __init__(self, store: Store, settings: Settings, *, llm_engine: Engine | None = None, tts_engine=None):
        self.store, self.settings = store, settings
        self.llm_engine, self.tts_engine = llm_engine, tts_engine

    # ------------------------------------------------------------------ entry
    def run(self, job: dict[str, Any]) -> dict[str, Any] | None:
        job_id, kind = job["id"], job["kind"]
        ctx = JobContext(self.store, job_id, max_cost_usd=self.settings.max_cost_usd)
        handler: Callable[[dict[str, Any], JobContext], dict[str, Any]] | None = getattr(self, f"_job_{kind}", None)
        started = time.monotonic()
        try:
            if handler is None:
                raise EngineError(f"Unknown job kind {kind!r}.")
            ctx.progress("start", 0.0, "Starting", force=True)
            result = handler(job, ctx)
        except Cancelled:
            self.store.update_job(job_id, status="cancelled", message="Cancelled", finished_at=iso(),
                                  cost_usd=round(ctx.reporter.cost.usd, 6))
            ctx.log("Cancelled.", level="warning")
            return None
        except Exception as exc:  # noqa: BLE001 - every failure is reported on the job page
            message = friendly_error(exc)
            if not isinstance(exc, _EXPECTED_ERRORS):
                ctx.log("".join(traceback.format_exception(exc)).strip()[-4000:], level="error")
                log.exception("Job %s (%s) failed", job_id, kind)
            ctx.log(message, level="error")
            self.store.update_job(job_id, status="failed", message=message, error=message, finished_at=iso(),
                                  cost_usd=round(ctx.reporter.cost.usd, 6))
            return None
        seconds = time.monotonic() - started
        summary = result.pop("message", None) or "Done"
        ctx.log(f"{summary} ({seconds:.0f} s).")
        self.store.update_job(job_id, status="done", progress=1.0, stage="done", message=summary, result=result,
                              finished_at=iso(), cost_usd=round(ctx.reporter.cost.usd, 6))
        return result

    # ---------------------------------------------------------------- helpers
    def _engine_for(self, engine_name: str | None = None) -> Engine:
        """The engine for a new digest (from settings), or the one that wrote an existing digest."""
        if self.llm_engine is not None:
            return self.llm_engine
        if engine_name == "heuristic":
            from listener.llm.heuristic import HeuristicEngine

            return HeuristicEngine()
        if engine_name is None:
            from listener.llm import get_engine

            return get_engine(self.settings)
        if not self.settings.anthropic_api_key:
            raise EngineError("This digest was written by Claude, and rewriting it needs ANTHROPIC_API_KEY. "
                              "Set it in .env, or make a new digest in offline mode.")
        from listener.llm.claude import ClaudeEngine

        return ClaudeEngine(self.settings)

    def _pipeline(self, engine: Engine, ctx: JobContext) -> Pipeline:
        return Pipeline(engine, ArtifactCache(self.settings.artifacts_dir), ctx.reporter,
                        concurrency=self.settings.concurrency)

    def _doc_context(self, job: dict[str, Any], ctx: JobContext):
        digest_id = job["digest_id"]
        meta, doc = services.load_digest(self.store, digest_id)
        snapshot = services.load_snapshot(self.store, doc.snapshot_id)
        options = DigestOptions.model_validate(doc.options or {})
        pipeline = self._pipeline(self._engine_for(doc.engine), ctx)
        analysis = pipeline.load_analysis(doc.analysis_key)
        if analysis is None:
            ctx.log("The saved analysis of this capture was missing, so the thread is being analyzed again.",
                    level="warning")
            analysis = pipeline.analyze(snapshot, options)
            doc.analysis_key = pipeline.analysis_key(snapshot, options)
        return meta, doc, snapshot, options, pipeline, analysis

    def _save(self, digest_id: str, started_version: int, doc: DigestDoc, note: str, ctx: JobContext,
              status: str | None = None) -> int:
        current = self.store.get_digest(digest_id)
        if current and current[0]["current_version"] != started_version:
            ctx.log(f"The digest was edited while this ran; those edits are kept in version "
                    f"{current[0]['current_version']} of the history.", level="warning")
        return services.save_digest(self.store, digest_id, doc, edited_by="pipeline", note=note, status=status)

    def render_audio(self, digest_id: str, ctx: JobContext) -> dict[str, Any]:
        """Make an episode from the digest's current version. Rebuilds a stale script first."""
        from listener.episode import episode_description, episode_title, render_digest_audio

        meta, doc = services.load_digest(self.store, digest_id)
        if doc.script is None or doc.script.stale:
            ctx.log("The listening script is out of date after edits, so it is rebuilt first.", stage="script")
            job = {"digest_id": digest_id}
            meta, doc, snapshot, options, pipeline, analysis = self._doc_context(job, ctx)
            pipeline.rebuild_script(doc, analysis, snapshot, options)
            self._save(digest_id, meta["version"], doc, "Rebuilt the listening script for audio", ctx)
            meta, doc = services.load_digest(self.store, digest_id)
        episode_id = new_id("ep_")
        out_dir = self.settings.media_dir / episode_id

        def progress(done: int, total: int, message: str) -> None:
            ctx.check()
            ctx.progress("audio", done / total if total else 0.0, message)

        ctx.progress("audio", 0.0, "Recording the episode", force=True)
        try:
            result = render_digest_audio(doc, out_dir, self.settings, progress=progress, engine=self.tts_engine)
        except BaseException:
            shutil.rmtree(out_dir, ignore_errors=True)
            raise
        timings = {"chapters": [asdict(c) for c in result.chapters],
                   "sentences": [asdict(s) for s in result.sentences]}
        self.store.add_episode(
            digest_id=digest_id, digest_version=meta["version"], title=episode_title(doc),
            description=episode_description(doc), audio_path=result.audio_path, vtt_path=result.vtt_path,
            chapters_path=result.chapters_json_path, timings=timings, duration_s=result.duration_s,
            size_bytes=result.size_bytes, mime=result.mime, engine=result.engine, voices=result.voices,
            loudness_lufs=result.loudness_lufs, episode_id=episode_id)
        minutes = result.duration_s / 60
        ctx.log(f"Recorded {minutes:.1f} minutes with {result.engine} ({result.cache_hits} sentences reused, "
                f"{result.cache_misses} synthesized).", stage="audio")
        return {"episode_id": episode_id, "duration_s": result.duration_s}

    # ------------------------------------------------------------------- jobs
    def _job_digest(self, job: dict[str, Any], ctx: JobContext) -> dict[str, Any]:
        options = DigestOptions.model_validate(job.get("options") or {})
        snapshot = services.load_snapshot(self.store, job["snapshot_id"])
        previous = services.previous_snapshot(self.store, snapshot.id)
        engine = self._engine_for()
        ctx.log(f"Using the {'offline' if engine.name == 'heuristic' else engine.name} engine on "
                f"{snapshot.coverage.captured} captured comments.")
        if options.make_audio:
            ctx.span = (0.0, 1.0 - AUDIO_SHARE)
        pipeline = self._pipeline(engine, ctx)
        doc, _analysis = pipeline.run(snapshot, options, previous=previous)
        status = services.digest_status_after_run(doc, options)
        digest_id = self.store.create_digest(snapshot_id=snapshot.id, thread_id=snapshot.post.id, job_id=job["id"],
                                             title=doc.thread.title, options=options.model_dump(mode="json"),
                                             doc=doc.model_dump(mode="json"), engine=engine.name, status=status)
        self.store.update_job(job["id"], digest_id=digest_id)
        result: dict[str, Any] = {"digest_id": digest_id, "held": status == "review"}
        verification = doc.verification
        if status == "review":
            reason = (f"{verification.errors} sentence(s) failed a check" if verification and verification.errors
                      else "you asked to review every digest")
            ctx.log(f"Held for review before audio: {reason}.", level="warning")
            result["message"] = "Digest ready for review"
            return result
        if options.make_audio:
            ctx.span = (1.0 - AUDIO_SHARE, 1.0)
            result.update(self.render_audio(digest_id, ctx))
            result["message"] = "Digest and episode ready"
        else:
            result["message"] = "Digest ready"
        return result

    def _job_audio(self, job: dict[str, Any], ctx: JobContext) -> dict[str, Any]:
        result = self.render_audio(job["digest_id"], ctx)
        result["digest_id"] = job["digest_id"]
        result["message"] = "Episode ready"
        return result

    def _job_section(self, job: dict[str, Any], ctx: JobContext) -> dict[str, Any]:
        opts = job.get("options") or {}
        section_id = opts.get("section_id") or ""
        meta, doc, snapshot, options, pipeline, analysis = self._doc_context(job, ctx)
        before = next((s.title for s in doc.sections if s.id == section_id), section_id)
        try:
            pipeline.regenerate_section(doc, analysis, snapshot, options, section_id, opts.get("instruction") or "")
        except KeyError:
            raise EngineError("That section can't be rewritten (it was added by hand or no longer exists).") from None
        version = self._save(job["digest_id"], meta["version"], doc, f"Rewrote “{before}”", ctx)
        return {"digest_id": job["digest_id"], "version": version, "message": "Section rewritten"}

    def _job_script(self, job: dict[str, Any], ctx: JobContext) -> dict[str, Any]:
        meta, doc, snapshot, options, pipeline, analysis = self._doc_context(job, ctx)
        pipeline.rebuild_script(doc, analysis, snapshot, options)
        version = self._save(job["digest_id"], meta["version"], doc, "Rebuilt the listening script", ctx)
        return {"digest_id": job["digest_id"], "version": version, "message": "Script rebuilt"}

    def _job_tts_setup(self, job: dict[str, Any], ctx: JobContext) -> dict[str, Any]:
        from listener.tts.setup import download_models

        quality = (job.get("options") or {}).get("quality") or "standard"

        def progress(done: int, total: int, name: str) -> None:
            ctx.check()
            mb = done / 1_000_000
            text = f"Downloading {name}: {mb:.0f} of {total / 1_000_000:.0f} MB" if total else \
                f"Downloading {name}: {mb:.0f} MB"
            ctx.progress("download", done / total if total else 0.0, text)

        paths = download_models(self.settings.models_dir, quality, progress=progress)
        return {"files": [p.name for p in paths], "message": "Voice model installed"}


_EXPECTED_ERRORS: tuple[type[BaseException], ...] = (EngineError, ValueError, KeyError, OSError)
try:  # optional modules: keep the job runner importable without them
    from listener.audio.ffmpeg import AudioError
    from listener.tts.base import TTSError

    _EXPECTED_ERRORS = _EXPECTED_ERRORS + (AudioError, TTSError)
except ImportError:  # pragma: no cover
    pass


def friendly_error(exc: BaseException) -> str:
    if isinstance(exc, BudgetExceeded):
        return str(exc)
    if isinstance(exc, KeyError):
        return "Something this job needed was deleted (a capture, digest or section)."
    if isinstance(exc, _EXPECTED_ERRORS):
        text = str(exc).strip()
        return text or exc.__class__.__name__
    return f"Unexpected error ({exc.__class__.__name__}: {exc}). The job log has the details."


def run_job(store: Store, settings: Settings, job: dict[str, Any], **engines: Any) -> dict[str, Any] | None:
    return JobRunner(store, settings, **engines).run(job)


class Worker:
    """A background thread that runs queued jobs one at a time."""

    def __init__(self, store: Store, settings_fn: Callable[[], Settings], *, poll_s: float = 2.0,
                 runner_factory: Callable[[Store, Settings], JobRunner] | None = None):
        self.store, self.settings_fn, self.poll_s = store, settings_fn, poll_s
        self.runner_factory = runner_factory or (lambda store, settings: JobRunner(store, settings))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.current_job: str | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        resumed = self.store.requeue_interrupted_jobs()
        if resumed:
            log.info("Resuming %d interrupted job(s)", resumed)
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="listener-worker", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        services.NEW_JOB.set()
        if self._thread:
            self._thread.join(timeout)

    @property
    def alive(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def run_pending(self) -> int:
        """Run queued jobs until none are left (used by tests and the CLI). Returns how many ran."""
        count = 0
        while True:
            job = self.store.claim_next_job()
            if job is None:
                return count
            self._run(job)
            count += 1

    def _run(self, job: dict[str, Any]) -> None:
        self.current_job = job["id"]
        try:
            self.runner_factory(self.store, self.settings_fn()).run(job)
        except Exception:  # noqa: BLE001 - never let the worker thread die
            log.exception("Worker crashed while running %s", job["id"])
            self.store.update_job(job["id"], status="failed", message="The worker crashed; see the server log.",
                                  finished_at=iso())
        finally:
            self.current_job = None

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                job = self.store.claim_next_job()
            except Exception:  # noqa: BLE001 - e.g. the database is briefly locked
                log.exception("Couldn't claim a job")
                job = None
            if job is None:
                services.NEW_JOB.wait(self.poll_s)
                services.NEW_JOB.clear()
                continue
            self._run(job)
