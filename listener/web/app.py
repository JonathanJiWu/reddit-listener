"""The web app: FastAPI with Jinja2 templates, semantic HTML and a little vanilla JavaScript.

    paste a link → capture (browser extension, or a saved file) → preflight options →
    job progress → review and edit the digest → listen (or subscribe to the private feed)

The backend never contacts Reddit: captures arrive from the extension running in your
own logged-in browser (`POST /api/captures`) or as an uploaded file.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlencode, urlsplit

import jinja2
from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.responses import (FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse,
                               Response, StreamingResponse)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.middleware.cors import CORSMiddleware

from listener import __version__, services
from listener.config import Settings, get_settings
from listener.jobs import JOB_LABELS, Worker
from listener.pipeline.options import LENGTH_MINUTES, DigestOptions
from listener.pipeline.render import SpeechState, render_tally, render_text, script_to_text, to_markdown
from listener.reddit.capture import MAX_BUNDLE_BYTES, CaptureError
from listener.reddit.urls import parse_reddit_url
from listener.schemas import DigestDoc, Sentence
from listener.store import FINISHED_JOB_STATES, Store
from listener.util import fold_text, format_duration, human_int, parse_iso, short_date
from listener.web.security import PasswordMiddleware, csrf_token, same_origin, tokens_match

log = logging.getLogger("listener.web")
HERE = Path(__file__).parent
DEFAULT_PUBLIC_URL = "http://localhost:8000"
KIND_LABELS = {"fact_claim": "Fact", "opinion": "View", "experience": "Experience", "advice": "Advice",
               "question": "Question", "correction": "Correction", "summary": "Summary", "verdict": "Verdict",
               "answer": "Answer"}
RELATION_LABELS = {"variant": "A variation", "dispute": "Pushback", "support": "Support", "correction": "Correction",
                   "answer": "Answer", "main": ""}
SEVERITY_ORDER = {"error": 0, "warning": 1, "info": 2}
VOICE_LANGS = {"a": "American English", "b": "British English", "e": "Spanish", "f": "French", "h": "Hindi",
               "i": "Italian", "j": "Japanese", "p": "Brazilian Portuguese", "z": "Mandarin Chinese"}
router = APIRouter()


# ===================================================================== app
class Context:
    """Everything the request handlers share."""

    def __init__(self, base_settings: Settings, store: Store, worker: Worker, templates: Jinja2Templates):
        self.base_settings, self.store, self.worker, self.templates = base_settings, store, worker, templates
        self._voices: dict[str, tuple[float, list[str]]] = {}

    @property
    def settings(self) -> Settings:
        return services.effective_settings(self.base_settings, self.store)

    @property
    def csrf(self) -> str:
        return csrf_token(self.store.ensure_token(services.CSRF_SECRET))

    def voices(self, engine_name: str) -> list[str]:
        cached = self._voices.get(engine_name)
        if cached and time.monotonic() - cached[0] < 120:
            return cached[1]
        from listener.tts import get_engine

        try:
            names = list(get_engine(engine_name, self.settings.models_dir).voices())
        except Exception:  # noqa: BLE001 - a missing model just means no voices to list
            names = []
        self._voices[engine_name] = (time.monotonic(), names)
        return names


def create_app(settings: Settings | None = None, *, store: Store | None = None, start_worker: bool = True,
               runner_factory=None) -> FastAPI:
    base = settings or get_settings()
    store = store or services.open_store(base)
    worker = Worker(store, lambda: services.effective_settings(base, store), runner_factory=runner_factory)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if start_worker:
            worker.start()
        try:
            yield
        finally:
            worker.stop()

    app = FastAPI(title="Reddit Listener", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None,
                  openapi_url=None)
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(HERE / "templates"),
                             autoescape=jinja2.select_autoescape(["html", "xml"]), trim_blocks=True,
                             lstrip_blocks=True)
    templates = Jinja2Templates(env=env)
    _register_filters(env)
    app.state.ctx = Context(base, store, worker, templates)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    app.include_router(router)
    # The capture extension uploads from its own origin (chrome-extension://, moz-extension://).
    app.add_middleware(CORSMiddleware, allow_origin_regex=r"^(chrome|moz|safari-web)-extension://[A-Za-z0-9._-]+$",
                       allow_methods=["GET", "POST", "OPTIONS"],
                       allow_headers=["Authorization", "Content-Type", "Content-Encoding"], max_age=600)
    app.add_middleware(PasswordMiddleware, password=base.ui_password)

    @app.exception_handler(HTTPException)
    async def _http_error(request: Request, exc: HTTPException):
        if request.url.path.startswith(("/api/", "/ui/", "/feed/", "/media/")) or exc.status_code < 400:
            return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers)
        return _ctx(request).templates.TemplateResponse(
            request, "error.html", _base_context(request, status=exc.status_code, detail=exc.detail),
            status_code=exc.status_code)

    return app


def _ctx(request: Request) -> Context:
    return request.app.state.ctx


# ================================================================ templates
def _register_filters(env: jinja2.Environment) -> None:
    env.filters["date"] = lambda v: short_date(v) if v else ""
    env.filters["duration"] = format_duration
    env.filters["num"] = human_int
    env.filters["kind_label"] = lambda k: KIND_LABELS.get(k, (k or "").replace("_", " ").capitalize())
    env.filters["relation_label"] = lambda r: RELATION_LABELS.get(r, (r or "").capitalize())
    env.filters["job_label"] = lambda k: JOB_LABELS.get(k, k)
    env.filters["percent"] = lambda v: f"{round((v or 0) * 100)}%"
    env.filters["usd"] = lambda v: f"${(v or 0):.2f}" if (v or 0) >= 0.01 or not v else "<$0.01"
    env.filters["voice_label"] = voice_label
    env.filters["ago"] = _ago


def _ago(value: str | None) -> str:
    when = parse_iso(value) if value else None
    if when is None:
        return ""
    seconds = max(0, int(time.time() - when.timestamp()))
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{seconds // 60} min ago"
    if seconds < 86400:
        return f"{seconds // 3600} h ago"
    return short_date(value)


def voice_label(name: str) -> str:
    m = re.match(r"^([a-z])([fm])_([a-z0-9]+)$", name or "")
    if not m:
        return name
    lang = VOICE_LANGS.get(m.group(1), m.group(1))
    gender = "female" if m.group(2) == "f" else "male"
    return f"{m.group(3).capitalize()} ({lang}, {gender})"


def _base_context(request: Request, **extra: Any) -> dict[str, Any]:
    ctx = _ctx(request)
    flash = None
    raw = request.cookies.get("flash")
    if raw:
        try:
            flash = json.loads(unquote(raw))
        except ValueError:
            flash = None
    data = {"csrf": ctx.csrf, "version": __version__, "path": request.url.path, "flash": flash,
            "active_jobs": len(ctx.store.list_jobs(active_only=True))}
    data.update(extra)
    return data


def page(request: Request, name: str, status_code: int = 200, **context: Any) -> HTMLResponse:
    ctx = _ctx(request)
    response = ctx.templates.TemplateResponse(request, name, _base_context(request, **context),
                                              status_code=status_code)
    if request.cookies.get("flash"):
        response.delete_cookie("flash", path="/")
    return response


def redirect(url: str, message: str | None = None, kind: str = "info") -> RedirectResponse:
    response = RedirectResponse(url, status_code=303)
    if message:
        # safe="" escapes "/" too, so the value never needs cookie quoting.
        response.set_cookie("flash", quote(json.dumps({"message": message, "kind": kind}), safe=""),
                            max_age=120, httponly=True, samesite="lax", path="/")
    return response


async def read_form(request: Request) -> dict[str, Any]:
    """A posted form, after the CSRF and same-origin checks."""
    ctx = _ctx(request)
    if not same_origin(request.headers.get("origin"), _allowed_hosts(request, ctx)):
        raise HTTPException(403, "This request came from another site.")
    form = await request.form()
    if not tokens_match(str(form.get("csrf") or request.headers.get("x-csrf-token") or ""), ctx.csrf):
        raise HTTPException(403, "The form expired; reload the page and try again.")
    return dict(form)


def _allowed_hosts(request: Request, ctx: Context) -> set[str]:
    hosts = {request.headers.get("host", "").lower(), urlsplit(ctx.base_settings.public_url).netloc.lower()}
    forwarded = request.headers.get("x-forwarded-host")
    if forwarded:
        hosts.add(forwarded.split(",")[0].strip().lower())
    return {h for h in hosts if h}


def public_base(request: Request) -> str:
    configured = _ctx(request).base_settings.public_url.rstrip("/")
    if configured and configured != DEFAULT_PUBLIC_URL:
        return configured
    return str(request.base_url).rstrip("/")


# ============================================================ digest views
class DigestView:
    """Helpers the digest templates call: rendering sentences, numbering citations."""

    def __init__(self, doc: DigestDoc):
        self.doc = doc
        self.numbers: dict[str, int] = {}
        for _, s in doc.all_sentences(include_script=False):
            for cid in s.cites:
                if cid in doc.sources and cid not in self.numbers:
                    self.numbers[cid] = len(self.numbers) + 1
        for _, s in doc.all_sentences():  # script-only citations go last
            for cid in s.cites:
                if cid in doc.sources and cid not in self.numbers:
                    self.numbers[cid] = len(self.numbers) + 1
        self._speech = SpeechState()

    def html(self, s: Sentence) -> Markup:
        return Markup(render_text(s, self.doc, "html"))

    def spoken(self, s: Sentence) -> str:
        return render_text(s, self.doc, "speech", self._speech)

    def plain(self, s: Sentence | str) -> str:
        return render_text(s, self.doc, "plain")

    def cites(self, s: Sentence) -> list[tuple[str, int]]:
        return [(cid, self.numbers[cid]) for cid in s.cites if cid in self.numbers]

    def worst(self, s: Sentence) -> str | None:
        severities = sorted((f.severity for f in s.flags), key=lambda v: SEVERITY_ORDER.get(v, 9))
        return severities[0] if severities else None

    def point_quote(self, point) -> Any | None:
        """The verbatim quote to show under a point, unless its sentences already quote it."""
        src = self.doc.sources.get(point.quote_from) if point.quote_from else None
        if src is None or not src.quote:
            return None
        said = fold_text(" ".join(self.plain(s) for s in point.sentences))
        head = fold_text(src.quote)[:60]
        return None if head and head in said else src

    def who(self, author_key: str) -> str:
        if author_key == "OP":
            return "OP"
        author = self.doc.authors.get(author_key)
        if author is None or author.username in ("", "[deleted]"):
            return "a deleted account"
        return f"u/{author.username}"

    @property
    def sources(self) -> list[tuple[int, Any]]:
        return [(n, self.doc.sources[cid]) for cid, n in sorted(self.numbers.items(), key=lambda kv: kv[1])]

    @property
    def flagged(self) -> list[tuple[str, Sentence]]:
        out = [(loc, s) for loc, s in self.doc.all_sentences() if any(f.severity != "info" for f in s.flags)]
        out.sort(key=lambda item: SEVERITY_ORDER.get(self.worst(item[1]) or "info", 9))
        return out

    @property
    def tally(self) -> str:
        return render_tally(self.doc.verdict_tally) if self.doc.verdict_tally else ""

    def location_label(self, location: str) -> str:
        if location == "tldr":
            return "Summary"
        if location.startswith("script:"):
            chapter = location.split(":", 1)[1]
            for c in (self.doc.script.chapters if self.doc.script else []):
                if c.id == chapter:
                    return f"Script · {c.title}"
            return "Script"
        for section in self.doc.sections:
            if section.id == location:
                return section.title
        return location


# ================================================================== pages
@router.get("/", response_class=HTMLResponse)
def home(request: Request):
    ctx = _ctx(request)
    digests = ctx.store.list_digests(limit=8)
    for d in digests:
        d["episode"] = ctx.store.latest_episode(d["id"])
    jobs = ctx.store.list_jobs(active_only=True)
    recent_jobs = [j for j in ctx.store.list_jobs(limit=6) if j["status"] in ("failed",)][:3]
    for job in jobs + recent_jobs:
        job["title"] = _job_title(ctx.store, job)
    return page(request, "home.html", digests=digests, jobs=jobs, failed_jobs=recent_jobs,
                engine=ctx.settings.engine_name())


@router.get("/capture", response_class=HTMLResponse)
def capture(request: Request, url: str = ""):
    ctx = _ctx(request)
    url = url.strip()
    link = parse_reddit_url(url) if url else None
    if link is None:
        return redirect("/", "That doesn't look like a link to a Reddit thread. Copy the link from the address bar "
                             "or the Share button and try again.", "error")
    thread = ctx.store.get_thread(link.post_id) if link.post_id else None
    snapshots = ctx.store.list_snapshots(link.post_id) if thread else []
    json_url = (f"https://www.reddit.com/comments/{link.post_id}.json?limit=500&raw_json=1"
                if link.post_id else None)
    return page(request, "capture.html", url=link.url if not link.needs_browser else url, link=link,
                thread=thread, snapshots=snapshots[:5], json_url=json_url,
                server_url=public_base(request))


@router.get("/share")
def share(request: Request, url: str = "", text: str = "", title: str = ""):
    """The target of the installed app's "Share" action (Android puts the link in `text`)."""
    for candidate in (url, *re.findall(r"https?://\S+", text or ""), *re.findall(r"https?://\S+", title or "")):
        candidate = candidate.strip().rstrip(").,")
        if candidate and parse_reddit_url(candidate):
            return RedirectResponse("/capture?" + urlencode({"url": candidate}), status_code=303)
    return redirect("/", "The shared item didn't include a Reddit thread link.", "error")


@router.post("/import")
async def import_file(request: Request):
    ctx = _ctx(request)
    form = await read_form(request)
    upload = form.get("file")
    if upload is None or not hasattr(upload, "read"):
        return redirect(form.get("next") or "/", "Choose a file to import.", "error")
    data = await upload.read(MAX_BUNDLE_BYTES + 1)
    if not data:
        return redirect(form.get("next") or "/", "That file is empty.", "error")
    try:
        result = await run_in_threadpool(services.import_capture, ctx.store, ctx.settings, data, source="file_import")
    except CaptureError as exc:
        return redirect(form.get("next") or "/", str(exc), "error")
    note = "This capture was already imported." if result.duplicate else None
    return redirect(f"/snapshots/{result.snapshot_id}", note)


@router.get("/snapshots/{snapshot_id}", response_class=HTMLResponse)
def preflight(request: Request, snapshot_id: str):
    ctx = _ctx(request)
    meta = ctx.store.get_snapshot(snapshot_id)
    if meta is None:
        raise HTTPException(404, "That capture doesn't exist (it may have been deleted).")
    snapshot = services.load_snapshot(ctx.store, snapshot_id)
    thread = ctx.store.get_thread(meta["thread_id"])
    previous = ctx.store.previous_snapshot(snapshot_id)
    digests = [d for d in ctx.store.list_digests(thread_id=meta["thread_id"]) if d["snapshot_id"] == snapshot_id]
    options = _last_options(ctx.store)
    settings = ctx.settings
    estimate = _estimate(snapshot, options, settings)
    return page(request, "preflight.html", snapshot=snapshot, meta=meta, thread=thread, previous=previous,
                digests=digests, options=options, estimate=estimate, engine=settings.engine_name(),
                lengths=LENGTH_MINUTES, max_cost=settings.max_cost_usd)


def _estimate(snapshot, options: DigestOptions, settings: Settings) -> dict[str, Any]:
    from listener.pipeline.runner import estimate_cost

    engine = "heuristic" if settings.engine_name() == "heuristic" else "claude"
    est = estimate_cost(snapshot, options, model=settings.model_for("extract"), engine_name=engine)
    est["engine"] = engine
    est["over_limit"] = engine != "heuristic" and settings.max_cost_usd > 0 and est["high_usd"] > settings.max_cost_usd
    # Recording time: Kokoro on a CPU speaks at roughly 3 times real time, plus encoding.
    audio = 0.0
    if options.make_audio:
        audio = options.target_minutes * {"kokoro": 0.45, "espeak": 0.05, "tone": 0.02}.get(_tts_name(settings), 0.45)
    total = est["minutes"] + audio
    est["audio_minutes"] = round(audio, 1)
    est["total_label"] = "under a minute" if total < 1 else f"about {round(total)} min"
    return est


def _tts_name(settings: Settings) -> str:
    if settings.tts != "auto":
        return settings.tts
    from listener.tts import available_engines

    return next((e["name"] for e in available_engines(settings.models_dir) if e.get("auto")), "tone")


def _last_options(store: Store) -> DigestOptions:
    raw = store.get_setting("last_options")
    if raw:
        try:
            data = json.loads(raw)
            data.pop("focus", None)  # a focus is specific to one thread
            return DigestOptions.model_validate(data)
        except (ValueError, ValidationError):
            pass
    return DigestOptions()


def _options_from(values: dict[str, Any]) -> DigestOptions:
    def get(key: str, default: str) -> str:
        value = values.get(key)
        return str(value) if value not in (None, "") else default

    data = {
        "length": get("length", "standard"), "style": get("style", "narrator"), "names": get("names", "main"),
        "coverage": get("coverage", "top"), "focus": get("focus", "") or None,
        "review_gate": get("review_gate", "auto_hold"),
        "economy": str(values.get("economy", "")).lower() in ("on", "true", "1"),
        "make_audio": str(values.get("make_audio", "")).lower() in ("on", "true", "1"),
    }
    try:
        data["max_comments"] = int(get("max_comments", "2000"))
    except ValueError:
        data["max_comments"] = 2000
    return DigestOptions.model_validate(data)


@router.get("/ui/snapshots/{snapshot_id}/estimate")
def estimate(request: Request, snapshot_id: str):
    ctx = _ctx(request)
    if ctx.store.get_snapshot(snapshot_id) is None:
        raise HTTPException(404, "Unknown capture.")
    values = dict(request.query_params)
    values.setdefault("make_audio", "on")
    try:
        options = _options_from(values)
    except ValidationError as exc:
        raise HTTPException(422, _validation_message(exc)) from None
    snapshot = services.load_snapshot(ctx.store, snapshot_id)
    return _estimate(snapshot, options, ctx.settings)


def _validation_message(exc: ValidationError) -> str:
    first = exc.errors()[0] if exc.errors() else {}
    field = ".".join(str(p) for p in first.get("loc", ()))
    return f"{field}: {first.get('msg', 'invalid value')}" if field else "Some options are invalid."


@router.post("/snapshots/{snapshot_id}/digest")
async def make_digest(request: Request, snapshot_id: str):
    ctx = _ctx(request)
    form = await read_form(request)
    try:
        options = _options_from(form)
    except ValidationError as exc:
        return redirect(f"/snapshots/{snapshot_id}", _validation_message(exc), "error")
    try:
        job_id = services.start_digest(ctx.store, snapshot_id, options)
    except KeyError:
        raise HTTPException(404, "That capture doesn't exist.") from None
    remembered = options.model_dump(mode="json")
    remembered.pop("focus", None)
    ctx.store.set_setting("last_options", json.dumps(remembered))
    return redirect(f"/jobs/{job_id}")


# ------------------------------------------------------------------- jobs
def _job_title(store: Store, job: dict[str, Any]) -> str:
    if job.get("digest_id"):
        digest = store.get_digest(job["digest_id"])
        if digest:
            return digest[0]["title"]
    if job.get("snapshot_id"):
        snap = store.get_snapshot(job["snapshot_id"])
        if snap:
            thread = store.get_thread(snap["thread_id"])
            if thread:
                return thread["title"]
    if job["kind"] == "tts_setup":
        return "Voice model"
    return ""


def _job_payload(store: Store, job: dict[str, Any]) -> dict[str, Any]:
    result = job.get("result") or {}
    done = job["status"] == "done"
    target = None
    digest_id = job.get("digest_id") or result.get("digest_id")
    if done:
        if job["kind"] == "audio" and digest_id:
            target = f"/digests/{digest_id}/listen"
        elif job["kind"] == "digest" and digest_id:
            target = f"/digests/{digest_id}"
        elif job["kind"] == "section" and digest_id:
            section = (job.get("options") or {}).get("section_id")
            target = f"/digests/{digest_id}" + (f"#sec-{section}" if section else "")
        elif job["kind"] == "script" and digest_id:
            target = f"/digests/{digest_id}?view=script"
        elif job["kind"] == "tts_setup":
            target = "/settings#voices"
    return {"id": job["id"], "kind": job["kind"], "status": job["status"], "stage": job.get("stage"),
            "progress": job.get("progress") or 0.0, "message": job.get("message") or "", "error": job.get("error"),
            "cost_usd": job.get("cost_usd") or 0.0, "digest_id": digest_id, "result": result,
            "finished": job["status"] in FINISHED_JOB_STATES, "redirect": target}


@router.get("/jobs/{job_id}", response_class=HTMLResponse)
def job_page(request: Request, job_id: str):
    ctx = _ctx(request)
    job = ctx.store.get_job(job_id)
    if job is None:
        raise HTTPException(404, "That job doesn't exist.")
    logs = ctx.store.job_logs(job_id, limit=1000)
    return page(request, "job.html", job=job, payload=_job_payload(ctx.store, job), logs=logs,
                title=_job_title(ctx.store, job), runs=ctx.store.stage_runs(job_id))


@router.get("/ui/jobs/{job_id}")
def job_json(request: Request, job_id: str, after: int = 0):
    ctx = _ctx(request)
    job = ctx.store.get_job(job_id)
    if job is None:
        raise HTTPException(404, "Unknown job.")
    logs = [_log_payload(row) for row in ctx.store.job_logs(job_id, after_id=after)]
    return {"job": _job_payload(ctx.store, job), "logs": logs}


def _log_payload(row: dict[str, Any]) -> dict[str, Any]:
    return {"id": row["id"], "ts": row["ts"], "level": row["level"], "stage": row["stage"], "message": row["message"]}


@router.get("/jobs/{job_id}/events")
async def job_events(request: Request, job_id: str):
    """Server-sent events: `job` (state changes), `log` (new log lines) and `end`."""
    ctx = _ctx(request)
    if ctx.store.get_job(job_id) is None:
        raise HTTPException(404, "Unknown job.")
    try:
        after = int(request.headers.get("last-event-id") or request.query_params.get("after") or 0)
    except ValueError:
        after = 0

    async def stream():
        last_log, last_state, ticks = after, None, 0
        yield "retry: 2000\n\n"
        while True:
            job = ctx.store.get_job(job_id)
            if job is None:
                yield "event: end\ndata: {}\n\n"
                return
            for row in ctx.store.job_logs(job_id, after_id=last_log):
                last_log = row["id"]
                yield f"id: {row['id']}\nevent: log\ndata: {json.dumps(_log_payload(row))}\n\n"
            state = _job_payload(ctx.store, job)
            if state != last_state:
                last_state = state
                yield f"event: job\ndata: {json.dumps(state)}\n\n"
            if state["finished"]:
                yield "event: end\ndata: {}\n\n"
                return
            if await request.is_disconnected():
                return
            ticks += 1
            if ticks % 30 == 0:
                yield ": keep-alive\n\n"
            await asyncio.sleep(0.5)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.post("/jobs/{job_id}/cancel")
async def cancel_job(request: Request, job_id: str):
    await read_form(request)
    status = _ctx(request).store.request_cancel(job_id)
    if status is None:
        raise HTTPException(404, "That job doesn't exist.")
    return redirect(f"/jobs/{job_id}", "Cancelling…" if status == "cancelling" else None)


@router.post("/jobs/{job_id}/retry")
async def retry_job(request: Request, job_id: str):
    await read_form(request)
    try:
        new_id = services.retry_job(_ctx(request).store, job_id)
    except KeyError:
        raise HTTPException(404, "That job doesn't exist.") from None
    return redirect(f"/jobs/{new_id}")


@router.get("/jobs", response_class=HTMLResponse)
def jobs_page(request: Request):
    ctx = _ctx(request)
    jobs = ctx.store.list_jobs(limit=100)
    for job in jobs:
        job["title"] = _job_title(ctx.store, job)
    return page(request, "jobs.html", jobs=jobs, costs=ctx.store.cost_summary())


# ---------------------------------------------------------------- digests
def _load(request: Request, digest_id: str, version: int | None = None):
    try:
        return services.load_digest(_ctx(request).store, digest_id, version)
    except KeyError:
        raise HTTPException(404, "That digest doesn't exist (it may have been deleted).") from None


@router.get("/digests/{digest_id}", response_class=HTMLResponse)
def digest_page(request: Request, digest_id: str, view: str = "digest", version: int | None = None):
    ctx = _ctx(request)
    meta, doc = _load(request, digest_id, version)
    if view not in ("digest", "script", "history", "sources"):
        view = "digest"
    latest = ctx.store.latest_episode(digest_id)
    active = ctx.store.find_active_job(digest_id=digest_id)
    versions = ctx.store.list_digest_versions(digest_id) if view == "history" else []
    snapshot = ctx.store.get_snapshot(doc.snapshot_id)
    newer = None
    if snapshot:
        others = ctx.store.list_snapshots(snapshot["thread_id"])
        newer = next((s for s in others if s["captured_at"] > snapshot["captured_at"]), None)
    read_only = version is not None and version != meta["current_version"]
    return page(request, "digest.html", meta=meta, doc=doc, v=DigestView(doc), view=view, episode=latest,
                active_job=active, versions=versions, read_only=read_only, newer_snapshot=newer,
                episode_stale=bool(latest and latest["digest_version"] != meta["current_version"]))


@router.post("/digests/{digest_id}/edit")
async def digest_edit(request: Request, digest_id: str):
    ctx = _ctx(request)
    form = await read_form(request)
    action = str(form.get("action") or "")
    back = _back(digest_id, form)
    params = {k: str(form[k]) for k in ("sentence_id", "section_id", "text") if form.get(k) is not None}
    try:
        result = await run_in_threadpool(services.apply_edit, ctx.store, ctx.settings, digest_id, action, **params)
    except KeyError:
        raise HTTPException(404, "That digest doesn't exist.") from None
    except services.EditError as exc:
        return redirect(back, str(exc), "error")
    message = None if result["checked"] else "Saved. The automatic checks were skipped because the cached analysis is gone."
    return redirect(back, message)


def _back(digest_id: str, form: dict[str, Any]) -> str:
    view = str(form.get("view") or "digest")
    view = view if view in ("digest", "script") else "digest"
    url = f"/digests/{digest_id}" + ("?view=script" if view == "script" else "")
    anchor = str(form.get("anchor") or "")
    if re.fullmatch(r"[A-Za-z0-9_-]{1,80}", anchor):
        url += f"#{anchor}"
    return url


@router.post("/digests/{digest_id}/rewrite")
async def digest_rewrite(request: Request, digest_id: str):
    form = await read_form(request)
    section_id = str(form.get("section_id") or "")
    try:
        job_id = services.start_section_rewrite(_ctx(request).store, digest_id, section_id,
                                                str(form.get("instruction") or ""))
    except KeyError:
        raise HTTPException(404, "That digest doesn't exist.") from None
    return redirect(f"/jobs/{job_id}")


@router.post("/digests/{digest_id}/script")
async def digest_script(request: Request, digest_id: str):
    await read_form(request)
    try:
        job_id = services.start_script_rebuild(_ctx(request).store, digest_id)
    except KeyError:
        raise HTTPException(404, "That digest doesn't exist.") from None
    return redirect(f"/jobs/{job_id}")


@router.post("/digests/{digest_id}/audio")
async def digest_audio(request: Request, digest_id: str):
    form = await read_form(request)
    store = _ctx(request).store
    try:
        if form.get("approve"):
            job_id = services.approve_digest(store, digest_id)
        else:
            job_id = services.start_audio(store, digest_id)
    except KeyError:
        raise HTTPException(404, "That digest doesn't exist.") from None
    return redirect(f"/jobs/{job_id}")


@router.post("/digests/{digest_id}/restore")
async def digest_restore(request: Request, digest_id: str):
    form = await read_form(request)
    try:
        version = int(form.get("version") or 0)
        new_version = services.restore_version(_ctx(request).store, digest_id, version)
    except (KeyError, ValueError):
        raise HTTPException(404, "That version doesn't exist.") from None
    return redirect(f"/digests/{digest_id}", f"Restored version {version} as version {new_version}.")


@router.post("/digests/{digest_id}/delete")
async def digest_delete(request: Request, digest_id: str):
    await read_form(request)
    store = _ctx(request).store
    found = store.get_digest(digest_id)
    if found is None:
        raise HTTPException(404, "That digest doesn't exist.")
    store.delete_digest(digest_id)
    return redirect("/library", f"Deleted “{found[0]['title']}”.")


@router.get("/digests/{digest_id}/export.md")
def export_markdown(request: Request, digest_id: str, version: int | None = None):
    meta, doc = _load(request, digest_id, version)
    return PlainTextResponse(to_markdown(doc), media_type="text/markdown; charset=utf-8",
                             headers=_download(f"{_slug(doc.thread.title)}.md"))


@router.get("/digests/{digest_id}/export.json")
def export_json(request: Request, digest_id: str, version: int | None = None):
    meta, doc = _load(request, digest_id, version)
    return Response(doc.model_dump_json(indent=2), media_type="application/json",
                    headers=_download(f"{_slug(doc.thread.title)}.json"))


@router.get("/digests/{digest_id}/script.txt")
def export_script(request: Request, digest_id: str, version: int | None = None):
    meta, doc = _load(request, digest_id, version)
    return PlainTextResponse(script_to_text(doc), headers=_download(f"{_slug(doc.thread.title)}-script.txt"))


def _slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "digest").lower()).strip("-")
    return (slug[:60].rstrip("-")) or "digest"


def _download(filename: str) -> dict[str, str]:
    return {"Content-Disposition": f'attachment; filename="{filename}"'}


@router.get("/digests/{digest_id}/listen", response_class=HTMLResponse)
def listen(request: Request, digest_id: str, episode: str | None = None):
    ctx = _ctx(request)
    meta, doc = _load(request, digest_id)
    episodes = ctx.store.list_episodes(digest_id=digest_id)
    current = next((e for e in episodes if e["id"] == episode), None) if episode else (episodes[0] if episodes else None)
    active = ctx.store.find_active_job(digest_id=digest_id)
    transcript = _transcript(current) if current else []
    return page(request, "listen.html", meta=meta, doc=doc, episode=current, episodes=episodes,
                transcript=transcript, active_job=active,
                episode_stale=bool(current and current["digest_version"] != meta["current_version"]))


def _transcript(episode: dict[str, Any]) -> list[dict[str, Any]]:
    """Chapters with their paragraphs (one per script segment) of timed sentences."""
    timings = episode.get("timings") or {}
    chapters = [dict(c, paragraphs=[]) for c in timings.get("chapters", [])]
    by_id = {c["id"]: c for c in chapters}
    for sentence in timings.get("sentences", []):
        chapter = by_id.get(sentence.get("chapter_id"))
        if chapter is None:
            chapter = {"id": sentence.get("chapter_id"), "title": "", "start": sentence["start"],
                       "end": sentence["end"], "paragraphs": []}
            by_id[chapter["id"]] = chapter
            chapters.append(chapter)
        paragraphs = chapter["paragraphs"]
        if not paragraphs or paragraphs[-1]["segment_id"] != sentence.get("segment_id"):
            paragraphs.append({"segment_id": sentence.get("segment_id"), "speaker": sentence.get("speaker"),
                               "sentences": []})
        paragraphs[-1]["sentences"].append(sentence)
    return chapters


# ------------------------------------------------------------------- media
def _episode_file(store: Store, episode_id: str, kind: str) -> tuple[Path, str]:
    ep = store.get_episode(episode_id)
    if ep is None:
        raise HTTPException(404, "That episode doesn't exist.")
    if kind == "audio":
        path, media_type = ep["audio_path"], ep["mime"] or "audio/mpeg"
    elif kind == "vtt":
        path, media_type = ep["vtt_path"], "text/vtt; charset=utf-8"
    else:
        path, media_type = ep["chapters_path"], "application/json+chapters"
    if not path or not Path(path).is_file():
        raise HTTPException(404, "That file is missing.")
    return Path(path), media_type


@router.get("/media/{episode_id}.mp3")
def media_audio(request: Request, episode_id: str):
    path, media_type = _episode_file(_ctx(request).store, episode_id, "audio")
    return FileResponse(path, media_type=media_type, headers={"Cache-Control": "private, max-age=3600"})


@router.get("/media/{episode_id}.vtt")
def media_vtt(request: Request, episode_id: str):
    path, media_type = _episode_file(_ctx(request).store, episode_id, "vtt")
    return FileResponse(path, media_type=media_type)


@router.get("/media/{episode_id}.chapters.json")
def media_chapters(request: Request, episode_id: str):
    path, media_type = _episode_file(_ctx(request).store, episode_id, "chapters")
    return FileResponse(path, media_type=media_type)


@router.post("/episodes/{episode_id}/feed")
async def episode_feed(request: Request, episode_id: str):
    form = await read_form(request)
    store = _ctx(request).store
    ep = store.get_episode(episode_id)
    if ep is None:
        raise HTTPException(404, "That episode doesn't exist.")
    in_feed = str(form.get("in_feed") or "") in ("1", "on", "true")
    store.set_episode_in_feed(episode_id, in_feed)
    return redirect(f"/digests/{ep['digest_id']}/listen?episode={episode_id}",
                    "Added to your podcast feed." if in_feed else "Removed from your podcast feed.")


@router.post("/episodes/{episode_id}/delete")
async def episode_delete(request: Request, episode_id: str):
    await read_form(request)
    store = _ctx(request).store
    ep = store.get_episode(episode_id)
    if ep is None:
        raise HTTPException(404, "That episode doesn't exist.")
    store.delete_episode(episode_id)
    return redirect(f"/digests/{ep['digest_id']}/listen", "Deleted the episode.")


# ----------------------------------------------------------------- library
@router.get("/library", response_class=HTMLResponse)
def library(request: Request, q: str = ""):
    ctx = _ctx(request)
    digests = ctx.store.list_digests(query=q.strip() or None, limit=300)
    for d in digests:
        d["episode"] = ctx.store.latest_episode(d["id"])
    return page(request, "library.html", digests=digests, q=q)


@router.get("/threads/{thread_id}", response_class=HTMLResponse)
def thread_page(request: Request, thread_id: str):
    ctx = _ctx(request)
    thread = ctx.store.get_thread(thread_id)
    if thread is None:
        raise HTTPException(404, "That thread isn't in your library.")
    snapshots = ctx.store.list_snapshots(thread_id)
    digests = ctx.store.list_digests(thread_id=thread_id)
    for d in digests:
        d["episode"] = ctx.store.latest_episode(d["id"])
    return page(request, "thread.html", thread=thread, snapshots=snapshots, digests=digests)


@router.post("/threads/{thread_id}/delete")
async def thread_delete(request: Request, thread_id: str):
    await read_form(request)
    store = _ctx(request).store
    thread = store.get_thread(thread_id)
    if thread is None:
        raise HTTPException(404, "That thread isn't in your library.")
    store.delete_thread(thread_id)
    return redirect("/library", f"Deleted “{thread['title']}” with its captures, digests and episodes.")


# ---------------------------------------------------------------- settings
@router.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request):
    from listener.tts import available_engines
    from listener.tts.setup import QUALITIES, model_status

    ctx = _ctx(request)
    settings = ctx.settings
    engines = available_engines(settings.models_dir)
    auto_engine = next((e["name"] for e in engines if e.get("auto")), None)
    tts_name = settings.tts if settings.tts != "auto" else (auto_engine or "tone")
    voices = ctx.voices(tts_name)
    english = [v for v in voices if v[:1] in ("a", "b")] if tts_name == "kokoro" else voices
    other = [v for v in voices if v not in english]
    base = public_base(request)
    feed_token = ctx.store.ensure_token(services.FEED_TOKEN)
    return page(request, "settings.html", settings=settings, base_settings=ctx.base_settings, engines=engines,
                tts_name=tts_name, voices_en=english, voices_other=other, model=model_status(settings.models_dir),
                qualities=list(QUALITIES), device_token=ctx.store.ensure_token(services.DEVICE_TOKEN),
                server_url=base, feed_url=f"{base}/feed/{feed_token}.xml", costs=ctx.store.cost_summary(),
                has_key=bool(settings.anthropic_api_key), llm_engine=settings.engine_name(),
                tts_job=ctx.store.find_active_job(kind="tts_setup"))


@router.post("/settings")
async def settings_save(request: Request):
    ctx = _ctx(request)
    form = await read_form(request)
    values: dict[str, Any] = {}
    if form.get("llm") in ("auto", "anthropic", "heuristic"):
        values["llm"] = form["llm"]
    if form.get("tts") in ("auto", "kokoro", "espeak", "tone"):
        values["tts"] = form["tts"]
    for key in ("voice", "voice_b"):
        value = str(form.get(key) or "").strip()
        if value and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", value):
            values[key] = value
    for key, low, high in (("speed", 0.5, 2.0), ("max_cost_usd", 0.0, 1000.0)):
        raw = str(form.get(key) or "").strip()
        if raw:
            try:
                number = float(raw)
            except ValueError:
                return redirect("/settings", f"{key.replace('_', ' ')} must be a number.", "error")
            if not low <= number <= high:
                return redirect("/settings", f"{key.replace('_', ' ')} must be between {low:g} and {high:g}.",
                                "error")
            values[key] = number
    services.save_preferences(ctx.store, values)
    ctx._voices.clear()
    return redirect("/settings", "Settings saved.")


@router.post("/settings/rotate")
async def settings_rotate(request: Request):
    form = await read_form(request)
    which = str(form.get("which") or "")
    store = _ctx(request).store
    if which == "device":
        store.rotate_token(services.DEVICE_TOKEN)
        return redirect("/settings#extension", "New device token created. Paste it into the extension's settings.")
    if which == "feed":
        store.rotate_token(services.FEED_TOKEN)
        return redirect("/settings#feed", "New feed address created. Re-subscribe in your podcast app; "
                                          "the old address no longer works.")
    raise HTTPException(400, "Unknown token.")


@router.post("/settings/tts-setup")
async def settings_tts_setup(request: Request):
    from listener.tts.setup import QUALITIES

    form = await read_form(request)
    quality = str(form.get("quality") or "standard")
    if quality not in QUALITIES:
        quality = "standard"
    job_id = services.start_tts_setup(_ctx(request).store, quality)
    return redirect(f"/jobs/{job_id}")


@router.get("/settings/voice-preview")
def voice_preview(request: Request, voice: str = "", speed: float = 1.0, engine: str = ""):
    from listener.audio.wav import wav_bytes
    from listener.tts import TTSError, get_engine

    settings = _ctx(request).settings
    try:
        tts = get_engine(engine or settings.tts, settings.models_dir)
        chosen = tts.check_voice(voice or None)
        samples = tts.synthesize("Here's what the thread said, who said it, and where people disagreed.", chosen,
                                 tts.check_speed(speed))
    except TTSError as exc:
        raise HTTPException(400, str(exc)) from None
    return Response(wav_bytes(samples, tts.sample_rate), media_type="audio/wav",
                    headers={"Cache-Control": "private, max-age=600"})


# ==================================================================== feed
def _check_feed_token(store: Store, token: str) -> None:
    if not tokens_match(token, store.ensure_token(services.FEED_TOKEN)):
        raise HTTPException(404, "Not found.")


@router.get("/feed/{token}.xml")
def feed(request: Request, token: str):
    from listener.feed import FeedChannel, FeedItem, build_rss

    store = _ctx(request).store
    _check_feed_token(store, token)
    base = public_base(request)
    prefix = f"{base}/feed/{token}"
    items = []
    for ep in store.list_episodes(feed_only=True, limit=200):
        items.append(FeedItem(
            guid=ep["id"], title=ep["title"], description=ep["description"],
            pub_date=parse_iso(ep["created_at"]), enclosure_url=f"{prefix}/media/{ep['id']}.mp3",
            enclosure_length=int(ep["size_bytes"] or 0), enclosure_type=ep["mime"] or "audio/mpeg",
            duration_s=ep["duration_s"], link=f"{base}/digests/{ep['digest_id']}/listen?episode={ep['id']}",
            chapters_url=f"{prefix}/chapters/{ep['id']}.json" if ep.get("chapters_path") else None,
            transcript_url=f"{prefix}/transcripts/{ep['id']}.vtt" if ep.get("vtt_path") else None))
    channel = FeedChannel(title="Reddit Listener",
                          link=f"{base}/",
                          description="Private audio digests of Reddit discussions, made by your own Reddit "
                                      "Listener. Each episode is an automatic summary; check the original "
                                      "thread before relying on it.",
                          image_url=f"{base}/static/cover.png", self_url=f"{prefix}.xml")
    return Response(build_rss(channel, items), media_type="application/rss+xml; charset=utf-8",
                    headers={"Cache-Control": "private, max-age=300"})


@router.get("/feed/{token}/media/{episode_id}.mp3")
def feed_audio(request: Request, token: str, episode_id: str):
    store = _ctx(request).store
    _check_feed_token(store, token)
    path, media_type = _episode_file(store, episode_id, "audio")
    return FileResponse(path, media_type=media_type)


@router.get("/feed/{token}/chapters/{episode_id}.json")
def feed_chapters(request: Request, token: str, episode_id: str):
    store = _ctx(request).store
    _check_feed_token(store, token)
    path, media_type = _episode_file(store, episode_id, "chapters")
    return FileResponse(path, media_type=media_type)


@router.get("/feed/{token}/transcripts/{episode_id}.vtt")
def feed_transcript(request: Request, token: str, episode_id: str):
    store = _ctx(request).store
    _check_feed_token(store, token)
    path, media_type = _episode_file(store, episode_id, "vtt")
    return FileResponse(path, media_type=media_type)


# ===================================================================== api
def _require_device(request: Request) -> None:
    store = _ctx(request).store
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not tokens_match(token, store.ensure_token(services.DEVICE_TOKEN)):
        raise HTTPException(401, "The device token is missing or wrong. Copy it from Settings in the Listener app.",
                            headers={"WWW-Authenticate": "Bearer"})


@router.get("/api/ping")
def api_ping():
    return {"app": "reddit-listener", "version": __version__}


@router.get("/api/whoami")
def api_whoami(request: Request):
    _require_device(request)
    return {"ok": True}


@router.post("/api/captures", status_code=201)
async def api_capture(request: Request):
    _require_device(request)
    ctx = _ctx(request)
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_BUNDLE_BYTES:
        raise HTTPException(413, "The capture is larger than 64 MB.")
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BUNDLE_BYTES:
            raise HTTPException(413, "The capture is larger than 64 MB.")
    if not body:
        raise HTTPException(400, "The request had no capture in it.")
    try:
        result = await run_in_threadpool(services.import_capture, ctx.store, ctx.settings, bytes(body),
                                         source="extension")
    except CaptureError as exc:
        raise HTTPException(422, str(exc)) from None
    base = str(request.base_url).rstrip("/")
    return JSONResponse({"snapshot_id": result.snapshot_id, "thread_id": result.thread_id, "title": result.title,
                         "comment_count": result.comment_count, "duplicate": result.duplicate,
                         "preflight_url": f"{base}/snapshots/{result.snapshot_id}"}, status_code=201)


# ==================================================================== misc
@router.get("/healthz")
def healthz(request: Request):
    ctx = _ctx(request)
    return {"ok": True, "version": __version__, "worker": ctx.worker.alive}


@router.get("/manifest.webmanifest")
def manifest():
    return JSONResponse({
        "name": "Reddit Listener", "short_name": "Listener", "start_url": "/", "scope": "/",
        "display": "standalone", "background_color": "#f7f7f4", "theme_color": "#1f5f5b",
        "description": "Turn Reddit threads into attributed digests you can read or listen to.",
        "icons": [{"src": "/static/icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "any"},
                  {"src": "/static/cover.png", "sizes": "1400x1400", "type": "image/png"}],
        "share_target": {"action": "/share", "method": "GET",
                         "params": {"title": "title", "text": "text", "url": "url"}},
    }, media_type="application/manifest+json")


@router.get("/favicon.ico")
def favicon():
    return RedirectResponse("/static/icon.svg", status_code=301)
