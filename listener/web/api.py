"""JSON API v1, used by the Android app (and anything else that pairs with this server).

Every endpoint except `info` and `pair` needs `Authorization: Bearer <token>`: a paired
device's own token (from `POST /api/v1/pair`), or the browser extension's shared token.
The API offers exactly what the web pages offer: same services, same presenters, same
checks. Errors are always `{"detail": "<message for the user>"}`.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from pydantic import BaseModel, Field, ValidationError
from starlette.concurrency import run_in_threadpool

from listener import __version__, services
from listener.pipeline.render import to_markdown
from listener.reddit.capture import MAX_BUNDLE_BYTES, CaptureError
from listener.reddit.urls import parse_reddit_url
from listener.web import presenters
from listener.web.common import (clean_preferences, episode_file, estimate, job_event_stream, job_payload, job_title,
                                 last_options, log_payload, options_from, public_base, remember_options, tts_name,
                                 validation_message, voice_label, voice_preview_wav)

router = APIRouter(prefix="/api/v1")
CAPTURE_SOURCES = {"android": "android_app", "extension": "browser_extension"}


def install(app: FastAPI) -> None:
    app.include_router(router)

    @app.exception_handler(RequestValidationError)
    async def _invalid(request: Request, exc: RequestValidationError):
        errors = exc.errors()
        first = errors[0] if errors else {}
        where = ".".join(str(p) for p in first.get("loc", ()) if p != "body")
        message = f"{where}: {first.get('msg', 'invalid value')}" if where else "The request is invalid."
        return JSONResponse({"detail": message}, status_code=422)


def _ctx(request: Request):
    return request.app.state.ctx


# ==================================================================== auth
def current_device(request: Request) -> dict[str, Any]:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    device = services.authenticate_device(_ctx(request).store, token) if scheme.lower() == "bearer" else None
    if device is None:
        raise HTTPException(401, "This device isn't paired with the server (or was removed). Pair it again from "
                                 "Settings → Phones on the computer.", headers={"WWW-Authenticate": "Bearer"})
    return device


Device = Annotated[dict[str, Any], Depends(current_device)]


class PairBody(BaseModel):
    code: str = Field(max_length=32)
    name: str = Field(default="Phone", max_length=200)
    platform: str = Field(default="android", max_length=32)


@router.get("/info")
def info(request: Request):
    """Unauthenticated: lets an app check it reached a Listener server, and which version."""
    ctx = _ctx(request)
    return {"app": "reddit-listener", "version": __version__, "api": presenters.API_VERSION,
            "server_url": public_base(request), "pairing_open": services.pairing_code_status(ctx.store) is not None}


@router.post("/pair", status_code=201)
def pair(request: Request, body: PairBody):
    store = _ctx(request).store
    try:
        device, token = services.redeem_pairing_code(store, body.code, name=body.name, platform=body.platform)
    except services.PairingError as exc:
        raise HTTPException(403, str(exc)) from None
    return {"token": token, "device": presenters.device_payload(device, device["id"]),
            "server": {"version": __version__, "api": presenters.API_VERSION, "url": public_base(request)}}


@router.get("/me")
def me(device: Device):
    return {"device": presenters.device_payload(device, device["id"])}


@router.post("/unpair", status_code=204)
def unpair(request: Request, device: Device):
    if not device.get("legacy"):
        _ctx(request).store.delete_device(device["id"])
    return Response(status_code=204)


@router.get("/devices")
def devices(request: Request, device: Device):
    rows = _ctx(request).store.list_devices()
    return {"devices": [presenters.device_payload(r, device["id"]) for r in rows]}


@router.delete("/devices/{device_id}", status_code=204)
def remove_device(request: Request, device_id: str, _device: Device):
    if not _ctx(request).store.delete_device(device_id):
        raise HTTPException(404, "That device isn't paired.")
    return Response(status_code=204)


# ================================================================== browse
@router.get("/browse")
def browse(request: Request, _device: Device):
    """The start page of the phone's Reddit browser: the same shortcuts as the web Browse page."""
    store = _ctx(request).store
    favorites = services.get_favorites(store)
    taken = {f.lower() for f in favorites}
    return {"favorites": favorites,
            "suggestions": [s for s in services.BROWSE_SUGGESTIONS if s.lower() not in taken],
            "recent": [{"id": t["id"], "title": t["title"], "subreddit": t["subreddit"], "url": t["url"]}
                       for t in store.list_threads()[:12]]}


class FavoritesBody(BaseModel):
    favorites: list[str] = Field(max_length=200)


@router.put("/browse/favorites")
def put_favorites(request: Request, body: FavoritesBody, device: Device):
    try:
        services.set_favorites(_ctx(request).store, body.favorites)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return browse(request, device)


# ================================================================ captures
class LinkBody(BaseModel):
    url: str = Field(max_length=4000)


@router.post("/links")
def check_link(request: Request, body: LinkBody, _device: Device):
    """Is this a Reddit thread link, and do we already have it? (Before the app captures it.)"""
    store = _ctx(request).store
    link = parse_reddit_url(body.url.strip())
    if link is None:
        raise HTTPException(422, "That doesn't look like a link to a Reddit thread.")
    thread = store.get_thread(link.post_id) if link.post_id else None
    snapshots = store.list_snapshots(link.post_id) if thread else []
    digests = store.list_digests(thread_id=link.post_id, limit=5) if thread else []
    return {
        "kind": link.kind, "post_id": link.post_id, "comment_id": link.comment_id, "subreddit": link.subreddit,
        "url": link.url, "needs_browser": link.needs_browser, "sort": link.sort,
        "thread": {"id": thread["id"], "title": thread["title"], "subreddit": thread["subreddit"]} if thread else None,
        "snapshots": [{"id": s["id"], "captured_at": s["captured_at"], "comment_count": s["comment_count"]}
                      for s in snapshots[:5]],
        "digests": [presenters.library_item(store, d) for d in digests],
    }


@router.post("/captures", status_code=201)
async def upload_capture(request: Request, device: Device):
    """A capture bundle (JSON, optionally gzip-compressed), as made by capture-core.js."""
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
    source = CAPTURE_SOURCES.get(device.get("platform") or "", "api")
    try:
        result = await run_in_threadpool(services.import_capture, ctx.store, ctx.settings, bytes(body),
                                         source=source)
    except CaptureError as exc:
        raise HTTPException(422, str(exc)) from None
    payload = presenters.capture_result_payload(result)
    payload["web_path"] = f"/snapshots/{result.snapshot_id}"
    return JSONResponse(payload, status_code=201)


def _snapshot(request: Request, snapshot_id: str):
    ctx = _ctx(request)
    meta = ctx.store.get_snapshot(snapshot_id)
    if meta is None:
        raise HTTPException(404, "That capture doesn't exist (it may have been deleted).")
    return meta, services.load_snapshot(ctx.store, snapshot_id)


class OptionsBody(BaseModel):
    options: dict[str, Any] = Field(default_factory=dict)


def _options(values: dict[str, Any]):
    try:
        return options_from(values)
    except ValidationError as exc:
        raise HTTPException(422, validation_message(exc)) from None


@router.get("/snapshots/{snapshot_id}")
def snapshot(request: Request, snapshot_id: str, _device: Device):
    ctx = _ctx(request)
    meta, snap = _snapshot(request, snapshot_id)
    options = last_options(ctx.store)
    settings = ctx.settings
    return presenters.snapshot_payload(ctx.store, meta, snap, options, estimate(snap, options, settings), settings)


@router.post("/snapshots/{snapshot_id}/estimate")
def snapshot_estimate(request: Request, snapshot_id: str, body: OptionsBody, _device: Device):
    _, snap = _snapshot(request, snapshot_id)
    return estimate(snap, _options(body.options), _ctx(request).settings)


@router.post("/snapshots/{snapshot_id}/digests", status_code=202)
def make_digest(request: Request, snapshot_id: str, body: OptionsBody, _device: Device):
    store = _ctx(request).store
    options = _options(body.options)
    try:
        job_id = services.start_digest(store, snapshot_id, options)
    except KeyError:
        raise HTTPException(404, "That capture doesn't exist.") from None
    remember_options(store, options)
    return {"job": job_payload(store, store.get_job(job_id))}


@router.delete("/threads/{thread_id}", status_code=204)
def delete_thread(request: Request, thread_id: str, _device: Device):
    """Deletes a thread with its captures, digests and episodes."""
    store = _ctx(request).store
    if store.get_thread(thread_id) is None:
        raise HTTPException(404, "That thread isn't in your library.")
    store.delete_thread(thread_id)
    return Response(status_code=204)


# ==================================================================== jobs
def _job(request: Request, job_id: str) -> dict[str, Any]:
    job = _ctx(request).store.get_job(job_id)
    if job is None:
        raise HTTPException(404, "That job doesn't exist.")
    return job


@router.get("/jobs")
def jobs(request: Request, _device: Device, active: bool = False, limit: int = 30):
    store = _ctx(request).store
    rows = store.list_jobs(active_only=active, limit=max(1, min(limit, 100)))
    return {"jobs": [dict(job_payload(store, j), title=job_title(store, j)) for j in rows]}


@router.get("/jobs/{job_id}")
def job(request: Request, job_id: str, _device: Device, after: int = 0):
    store = _ctx(request).store
    row = _job(request, job_id)
    return {"job": dict(job_payload(store, row), title=job_title(store, row)),
            "logs": [log_payload(r) for r in store.job_logs(job_id, after_id=after)]}


@router.get("/jobs/{job_id}/events")
async def job_events(request: Request, job_id: str, _device: Device):
    return job_event_stream(request, job_id)


@router.post("/jobs/{job_id}/cancel")
def cancel_job(request: Request, job_id: str, _device: Device):
    store = _ctx(request).store
    if store.request_cancel(job_id) is None:
        raise HTTPException(404, "That job doesn't exist.")
    return {"job": job_payload(store, _job(request, job_id))}


@router.post("/jobs/{job_id}/retry", status_code=202)
def retry_job(request: Request, job_id: str, _device: Device):
    store = _ctx(request).store
    try:
        new_id = services.retry_job(store, job_id)
    except KeyError:
        raise HTTPException(404, "That job doesn't exist.") from None
    return {"job": job_payload(store, store.get_job(new_id))}


# ================================================================= library
@router.get("/library")
def library(request: Request, _device: Device, q: str = "", limit: int = 100):
    store = _ctx(request).store
    rows = store.list_digests(query=q.strip() or None, limit=max(1, min(limit, 300)))
    return {"items": [presenters.library_item(store, r) for r in rows],
            "active_jobs": len(store.list_jobs(active_only=True))}


# ================================================================= digests
def _digest(request: Request, digest_id: str, version: int | None = None):
    try:
        return services.load_digest(_ctx(request).store, digest_id, version)
    except KeyError:
        raise HTTPException(404, "That digest doesn't exist (it may have been deleted).") from None


def _digest_response(request: Request, digest_id: str, version: int | None = None) -> dict[str, Any]:
    meta, doc = _digest(request, digest_id, version)
    return presenters.digest_payload(_ctx(request).store, meta, doc)


@router.get("/digests/{digest_id}")
def digest(request: Request, digest_id: str, _device: Device, version: int | None = None):
    return _digest_response(request, digest_id, version)


class EditBody(BaseModel):
    action: str = Field(max_length=40)
    sentence_id: str | None = Field(default=None, max_length=80)
    section_id: str | None = Field(default=None, max_length=80)
    text: str | None = Field(default=None, max_length=4000)
    base_version: int | None = None  # the version the edit was made on; a newer one is a conflict


@router.post("/digests/{digest_id}/edits")
async def edit_digest(request: Request, digest_id: str, body: EditBody, _device: Device):
    ctx = _ctx(request)
    meta, _ = _digest(request, digest_id)
    if body.base_version is not None and body.base_version != meta["current_version"]:
        return JSONResponse({"detail": f"The digest changed on another device (it's now version "
                                       f"{meta['current_version']}). Your screen has been refreshed.",
                             "digest": _digest_response(request, digest_id)}, status_code=409)
    params = {k: v for k, v in (("sentence_id", body.sentence_id), ("section_id", body.section_id),
                                ("text", body.text)) if v is not None}
    try:
        result = await run_in_threadpool(services.apply_edit, ctx.store, ctx.settings, digest_id, body.action,
                                         **params)
    except KeyError as exc:
        missing = exc.args[0] if exc.args else ""
        if missing in ("sentence_id", "section_id"):
            raise HTTPException(422, f"This edit needs a {missing}.") from None
        raise HTTPException(404, "That digest doesn't exist.") from None
    except services.EditError as exc:
        raise HTTPException(422, str(exc)) from None
    return {"checked": result["checked"], "digest": _digest_response(request, digest_id)}


class RewriteBody(BaseModel):
    section_id: str = Field(max_length=80)
    instruction: str = Field(default="", max_length=500)


@router.post("/digests/{digest_id}/rewrite", status_code=202)
def rewrite_section(request: Request, digest_id: str, body: RewriteBody, _device: Device):
    store = _ctx(request).store
    _, doc = _digest(request, digest_id)
    if not any(s.id == body.section_id for s in doc.sections):
        raise HTTPException(422, "That section is no longer in the digest; refresh and try again.")
    if doc.engine == "heuristic":
        raise HTTPException(409, "Rewriting a section needs the Claude engine (an API key on the server).")
    job_id = services.start_section_rewrite(store, digest_id, body.section_id, body.instruction)
    return {"job": job_payload(store, store.get_job(job_id))}


@router.post("/digests/{digest_id}/script", status_code=202)
def rebuild_script(request: Request, digest_id: str, _device: Device):
    store = _ctx(request).store
    try:
        job_id = services.start_script_rebuild(store, digest_id)
    except KeyError:
        raise HTTPException(404, "That digest doesn't exist.") from None
    return {"job": job_payload(store, store.get_job(job_id))}


class AudioBody(BaseModel):
    approve: bool = False


@router.post("/digests/{digest_id}/audio", status_code=202)
def make_audio(request: Request, digest_id: str, _device: Device, body: AudioBody | None = None):
    store = _ctx(request).store
    try:
        if body is not None and body.approve:
            job_id = services.approve_digest(store, digest_id)
        else:
            job_id = services.start_audio(store, digest_id)
    except KeyError:
        raise HTTPException(404, "That digest doesn't exist.") from None
    return {"job": job_payload(store, store.get_job(job_id))}


@router.get("/digests/{digest_id}/versions")
def versions(request: Request, digest_id: str, _device: Device):
    meta, _ = _digest(request, digest_id)
    rows = _ctx(request).store.list_digest_versions(digest_id)
    return {"versions": [presenters.version_payload(r, meta["current_version"]) for r in rows]}


class RestoreBody(BaseModel):
    version: int = Field(ge=1)


@router.post("/digests/{digest_id}/restore")
def restore(request: Request, digest_id: str, body: RestoreBody, _device: Device):
    try:
        services.restore_version(_ctx(request).store, digest_id, body.version)
    except KeyError:
        raise HTTPException(404, "That version doesn't exist.") from None
    return {"digest": _digest_response(request, digest_id)}


@router.delete("/digests/{digest_id}", status_code=204)
def delete_digest(request: Request, digest_id: str, _device: Device):
    store = _ctx(request).store
    if store.get_digest(digest_id) is None:
        raise HTTPException(404, "That digest doesn't exist.")
    store.delete_digest(digest_id)
    return Response(status_code=204)


@router.get("/digests/{digest_id}/export.md")
def export_markdown(request: Request, digest_id: str, _device: Device, version: int | None = None):
    _, doc = _digest(request, digest_id, version)
    return PlainTextResponse(to_markdown(doc), media_type="text/markdown; charset=utf-8")


# ================================================================ episodes
def _episode(request: Request, episode_id: str) -> dict[str, Any]:
    ep = _ctx(request).store.get_episode(episode_id)
    if ep is None:
        raise HTTPException(404, "That episode doesn't exist.")
    return ep


@router.get("/episodes/{episode_id}")
def episode(request: Request, episode_id: str, _device: Device):
    store = _ctx(request).store
    ep = _episode(request, episode_id)
    found = store.get_digest(ep["digest_id"])
    current = found[0]["current_version"] if found else None
    return presenters.episode_payload(store, ep, current)


@router.get("/episodes/{episode_id}/audio")
def episode_audio(request: Request, episode_id: str, _device: Device):
    """The MP3 (Range requests work, for seeking while streaming)."""
    path, media_type = episode_file(_ctx(request).store, episode_id, "audio")
    return FileResponse(path, media_type=media_type, headers={"Cache-Control": "private, max-age=86400"})


class ProgressBody(BaseModel):
    position_s: float = Field(ge=0)
    finished: bool = False


@router.get("/episodes/{episode_id}/progress")
def get_progress(request: Request, episode_id: str, _device: Device):
    try:
        return services.get_progress(_ctx(request).store, episode_id)
    except KeyError:
        raise HTTPException(404, "That episode doesn't exist.") from None


@router.put("/episodes/{episode_id}/progress")
def put_progress(request: Request, episode_id: str, body: ProgressBody, device: Device):
    try:
        return services.save_progress(_ctx(request).store, episode_id, position_s=body.position_s,
                                      finished=body.finished, device=device.get("name"))
    except KeyError:
        raise HTTPException(404, "That episode doesn't exist.") from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


class FeedBody(BaseModel):
    in_feed: bool


@router.post("/episodes/{episode_id}/feed")
def episode_feed(request: Request, episode_id: str, body: FeedBody, _device: Device):
    store = _ctx(request).store
    _episode(request, episode_id)
    store.set_episode_in_feed(episode_id, body.in_feed)
    return presenters.episode_summary(store, _episode(request, episode_id))


@router.delete("/episodes/{episode_id}", status_code=204)
def delete_episode(request: Request, episode_id: str, _device: Device):
    _episode(request, episode_id)
    _ctx(request).store.delete_episode(episode_id)
    return Response(status_code=204)


# ================================================================ settings
def settings_payload(request: Request) -> dict[str, Any]:
    from listener.tts import available_engines
    from listener.tts.setup import QUALITIES, model_status

    ctx = _ctx(request)
    settings = ctx.settings
    engine = tts_name(settings)
    feed_token = ctx.store.ensure_token(services.FEED_TOKEN)
    base = public_base(request)
    status = model_status(settings.models_dir)
    tts_job = ctx.store.find_active_job(kind="tts_setup")
    return {
        "llm": settings.llm, "llm_engine": settings.engine_name(), "has_api_key": bool(settings.anthropic_api_key),
        "tts": settings.tts, "tts_engine": engine,
        "engines": [{"name": e["name"], "available": bool(e.get("available")), "auto": bool(e.get("auto")),
                     "detail": e.get("detail", "")} for e in available_engines(settings.models_dir)],
        "voice": settings.voice, "voice_b": settings.voice_b,
        "voices": [{"name": name, "label": voice_label(name)} for name in ctx.voices(engine)],
        "speed": settings.speed, "max_cost_usd": settings.max_cost_usd,
        "voice_model": {"ready": bool(status.get("ready")), "quality": status.get("quality"),
                        "qualities": list(QUALITIES)},
        "voice_model_job": job_payload(ctx.store, tts_job) if tts_job else None,
        "feed_url": f"{base}/feed/{feed_token}.xml",
        "server_url": base,
        "costs": ctx.store.cost_summary(),
        "version": __version__,
    }


@router.get("/settings")
def get_settings(request: Request, _device: Device):
    return settings_payload(request)


@router.patch("/settings")
async def patch_settings(request: Request, _device: Device):
    ctx = _ctx(request)
    try:
        values = await request.json()
    except ValueError:
        raise HTTPException(400, "The request body must be a JSON object.") from None
    if not isinstance(values, dict):
        raise HTTPException(400, "The request body must be a JSON object.")
    try:
        cleaned = clean_preferences(values)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    services.save_preferences(ctx.store, cleaned)
    ctx._voices.clear()
    return settings_payload(request)


@router.get("/settings/voice-preview")
async def voice_preview(request: Request, _device: Device, voice: str = "", speed: float = 1.0, engine: str = ""):
    """A sample of a voice (WAV), so the phone can try voices before choosing one."""
    from listener.tts import TTSError

    if not 0.5 <= speed <= 2.0:
        raise HTTPException(422, "speed must be between 0.5 and 2.")
    try:
        wav = await run_in_threadpool(voice_preview_wav, _ctx(request).settings, voice, speed, engine)
    except TTSError as exc:
        raise HTTPException(400, str(exc)) from None
    return Response(wav, media_type="audio/wav", headers={"Cache-Control": "private, max-age=600"})


class VoiceModelBody(BaseModel):
    quality: str = "standard"


@router.post("/settings/voice-model", status_code=202)
def install_voice_model(request: Request, body: VoiceModelBody, _device: Device):
    from listener.tts.setup import QUALITIES

    if body.quality not in QUALITIES:
        raise HTTPException(422, f"quality must be one of: {', '.join(QUALITIES)}.")
    store = _ctx(request).store
    job_id = services.start_tts_setup(store, body.quality)
    return {"job": job_payload(store, store.get_job(job_id))}
