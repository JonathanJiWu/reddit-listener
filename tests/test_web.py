"""The web app, end to end with the offline engine and the tone "voice" (fast, no models)."""

from __future__ import annotations

import base64
import json
import re
import time

import pytest
from fastapi.testclient import TestClient

from listener import services
from listener.jobs import JobRunner
from listener.store import Store
from listener.tts.tone import ToneEngine
from listener.web import create_app


def _runner(store, settings):
    return JobRunner(store, settings, tts_engine=ToneEngine())


@pytest.fixture
def app(settings):
    application = create_app(settings, start_worker=False, runner_factory=_runner)
    yield application
    application.state.ctx.store.close()


@pytest.fixture
def client(app):
    with TestClient(app) as c:
        yield c


def _store(app) -> Store:
    return app.state.ctx.store


def test_static_links_change_whenever_a_static_file_does(client, tmp_path):
    from listener.web.app import asset_version

    page = client.get("/").text
    assert f"/static/style.css?v={asset_version()}" in page and f"/static/app.js?v={asset_version()}" in page
    (tmp_path / "app.js").write_text("one")
    first = asset_version(tmp_path)
    assert asset_version(tmp_path) == first
    (tmp_path / "app.js").write_text("two")
    assert asset_version(tmp_path) != first


def test_the_stylesheet_keeps_hidden_buttons_hidden(client):
    # `button { display: inline-flex }` beats the browser's own [hidden] rule, so without this
    # the job page's "Continue" link and the capture page's fallback button always showed.
    css = client.get("/static/style.css").text
    assert re.search(r"\[hidden\]\s*\{\s*display:\s*none\s*!important;?\s*\}", css)


def _csrf(client) -> str:
    html = client.get("/").text
    return re.search(r'name="csrf-token" content="([^"]+)"', html).group(1)


def _device(app) -> dict[str, str]:
    return {"Authorization": "Bearer " + _store(app).ensure_token(services.DEVICE_TOKEN)}


def _upload(client, app, bundle) -> dict:
    res = client.post("/api/captures", content=json.dumps(bundle), headers={**_device(app),
                                                                         "Content-Type": "application/json"})
    assert res.status_code == 201, res.text
    return res.json()


def _make_digest(client, app, snapshot_id: str, **fields) -> str:
    form = {"csrf": _csrf(client), "length": "quick", "style": "narrator", "names": "main", "coverage": "top",
            "max_comments": "2000", "review_gate": "auto_hold", "make_audio": "on"}
    form.update(fields)
    res = client.post(f"/snapshots/{snapshot_id}/digest", data=form, follow_redirects=False)
    assert res.status_code == 303, res.text
    job_id = res.headers["location"].rsplit("/", 1)[1]
    app.state.ctx.worker.run_pending()
    return job_id


# ------------------------------------------------------------------ the API
def test_api_ping_and_token(client, app):
    assert client.get("/api/ping").json() == {"app": "reddit-listener", "version": "0.1.0"}
    assert client.get("/api/whoami").status_code == 401
    assert client.get("/api/whoami", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert client.get("/api/whoami", headers=_device(app)).json() == {"ok": True}


def test_api_capture_validation(client, app, small_bundle):
    assert client.post("/api/captures", content=b"{}").status_code == 401
    bad = client.post("/api/captures", content=b"not json", headers=_device(app))
    assert bad.status_code == 422 and "JSON" in bad.json()["detail"]
    wrong = client.post("/api/captures", content=json.dumps({"format": "other"}), headers=_device(app))
    assert wrong.status_code == 422
    first = _upload(client, app, small_bundle)
    assert first["preflight_url"] == f"http://testserver/snapshots/{first['snapshot_id']}"
    assert first["thread_id"] == "pf1" and first["comment_count"] == 11 and not first["duplicate"]
    again = _upload(client, app, small_bundle)
    assert again["snapshot_id"] == first["snapshot_id"] and again["duplicate"]


def test_api_capture_accepts_gzip_and_cors(client, app, small_bundle):
    import gzip

    body = gzip.compress(json.dumps(small_bundle).encode())
    res = client.post("/api/captures", content=body, headers={**_device(app), "Content-Encoding": "gzip"})
    assert res.status_code == 201
    origin = "chrome-extension://abcdefghijklmnop"
    pre = client.options("/api/captures", headers={"Origin": origin, "Access-Control-Request-Method": "POST",
                                                    "Access-Control-Request-Headers": "authorization,content-type"})
    assert pre.status_code == 200
    assert pre.headers["access-control-allow-origin"] == origin
    evil = client.options("/api/captures", headers={"Origin": "https://evil.example",
                                                    "Access-Control-Request-Method": "POST"})
    assert "access-control-allow-origin" not in evil.headers


# ------------------------------------------------------------ the main flow
def test_capture_digest_listen_flow(client, app, small_bundle):
    store = _store(app)
    snap = _upload(client, app, small_bundle)
    page = client.get(f"/snapshots/{snap['snapshot_id']}")
    assert page.status_code == 200 and "Make the digest" in page.text
    est = client.get(f"/ui/snapshots/{snap['snapshot_id']}/estimate", params={"length": "deep"}).json()
    assert est["engine"] == "heuristic" and est["usd"] == 0 and est["comments_selected"] > 0

    job_id = _make_digest(client, app, snap["snapshot_id"], style="two_hosts")
    job = client.get(f"/ui/jobs/{job_id}").json()["job"]
    assert job["status"] == "done", job
    digest_id = job["digest_id"]
    assert job["redirect"] == f"/digests/{digest_id}"
    assert job["result"]["episode_id"]

    with client.stream("GET", f"/jobs/{job_id}/events") as stream:
        body = "".join(stream.iter_text())
    assert "event: job" in body and "event: log" in body and "event: end" in body

    html = client.get(f"/digests/{digest_id}").text
    assert "▶ Listen" in html and 'class="s' in html and "Sources" in html
    assert client.get(f"/digests/{digest_id}?view=script").status_code == 200
    assert "Generated" in client.get(f"/digests/{digest_id}?view=history").text

    listen = client.get(f"/digests/{digest_id}/listen").text
    assert 'id="audio"' in listen and listen.count('class="t"') > 5 and "data-seek" in listen
    episode = store.latest_episode(digest_id)
    full = client.get(f"/media/{episode['id']}.mp3")
    assert full.status_code == 200 and full.headers["content-type"] == "audio/mpeg"
    part = client.get(f"/media/{episode['id']}.mp3", headers={"Range": "bytes=10-109"})
    assert part.status_code == 206 and len(part.content) == 100
    assert part.headers["content-range"].startswith("bytes 10-109/")
    assert client.get(f"/media/{episode['id']}.vtt").text.startswith("WEBVTT")
    chapters = client.get(f"/media/{episode['id']}.chapters.json").json()
    assert chapters["chapters"]

    md = client.get(f"/digests/{digest_id}/export.md")
    assert md.status_code == 200 and md.text.startswith("# ") and "attachment" in md.headers["content-disposition"]
    data = client.get(f"/digests/{digest_id}/export.json").json()
    assert data["snapshot_id"] == snap["snapshot_id"]
    assert client.get(f"/digests/{digest_id}/script.txt").text.strip()

    assert "car loan" in client.get("/library", params={"q": "car"}).text
    assert client.get("/threads/pf1").status_code == 200
    assert client.get("/jobs").status_code == 200
    home = client.get("/").text
    assert f"/digests/{digest_id}/listen" in home


def test_private_feed(client, app, small_bundle):
    store = _store(app)
    snap = _upload(client, app, small_bundle)
    job_id = _make_digest(client, app, snap["snapshot_id"])
    digest_id = store.get_job(job_id)["digest_id"]
    episode = store.latest_episode(digest_id)
    token = store.ensure_token(services.FEED_TOKEN)
    assert client.get("/feed/wrong-token.xml").status_code == 404
    feed = client.get(f"/feed/{token}.xml")
    assert feed.status_code == 200 and "rss" in feed.headers["content-type"]
    assert feed.text.count("<item>") == 1
    assert f"http://testserver/feed/{token}/media/{episode['id']}.mp3" in feed.text
    assert "<itunes:block>Yes</itunes:block>" in feed.text
    assert client.get(f"/feed/{token}/media/{episode['id']}.mp3").status_code == 200
    assert client.get(f"/feed/{token}/transcripts/{episode['id']}.vtt").status_code == 200
    assert client.get(f"/feed/wrong/media/{episode['id']}.mp3").status_code == 404
    csrf = _csrf(client)
    client.post(f"/episodes/{episode['id']}/feed", data={"csrf": csrf, "in_feed": "0"})
    assert client.get(f"/feed/{token}.xml").text.count("<item>") == 0


def test_review_gate_and_approve(client, app, small_bundle):
    store = _store(app)
    snap = _upload(client, app, small_bundle)
    job_id = _make_digest(client, app, snap["snapshot_id"], review_gate="always_review")
    job = store.get_job(job_id)
    assert job["status"] == "done" and job["result"]["held"]
    digest_id = job["digest_id"]
    assert store.get_digest(digest_id)[0]["status"] == "review"
    assert store.latest_episode(digest_id) is None
    page = client.get(f"/digests/{digest_id}").text
    assert "Approve and make the audio" in page
    res = client.post(f"/digests/{digest_id}/audio", data={"csrf": _csrf(client), "approve": "1"},
                      follow_redirects=False)
    assert res.status_code == 303
    app.state.ctx.worker.run_pending()
    assert store.get_digest(digest_id)[0]["status"] == "ready"
    assert store.latest_episode(digest_id) is not None


# -------------------------------------------------------------------- edits
def _first_sentence(client, digest_id: str) -> str:
    html = client.get(f"/digests/{digest_id}").text
    return re.search(r'id="s-([^"]+)" data-sid', html).group(1)


def test_edit_delete_hide_restore(client, app, small_bundle):
    store = _store(app)
    snap = _upload(client, app, small_bundle)
    digest_id = store.get_job(_make_digest(client, app, snap["snapshot_id"]))["digest_id"]
    csrf = _csrf(client)
    sid = _first_sentence(client, digest_id)

    res = client.post(f"/digests/{digest_id}/edit", data={"csrf": csrf, "action": "edit_sentence",
                                                          "sentence_id": sid, "text": "My own words.",
                                                          "anchor": f"s-{sid}"}, follow_redirects=False)
    assert res.status_code == 303 and res.headers["location"].endswith(f"#s-{sid}")
    meta, doc = services.load_digest(store, digest_id)
    assert meta["current_version"] == 2
    edited = next(s for _, s in doc.all_sentences() if s.id == sid)
    assert edited.text == "My own words." and edited.edited
    assert doc.script.stale
    page = client.get(f"/digests/{digest_id}").text
    assert "Rebuild the script now" in page and "Make new audio" in page

    client.post(f"/digests/{digest_id}/edit", data={"csrf": csrf, "action": "delete_sentence", "sentence_id": sid})
    _, doc = services.load_digest(store, digest_id)
    assert all(s.id != sid for _, s in doc.all_sentences())

    section = doc.sections[1].id
    client.post(f"/digests/{digest_id}/edit", data={"csrf": csrf, "action": "hide_section", "section_id": section})
    client.post(f"/digests/{digest_id}/edit", data={"csrf": csrf, "action": "move_up", "section_id": section})
    _, doc = services.load_digest(store, digest_id)
    assert doc.sections[0].id == section and doc.sections[0].hidden
    assert doc.sections[0].title not in client.get(f"/digests/{digest_id}/export.md").text.split("\n", 3)[3]

    bad = client.post(f"/digests/{digest_id}/edit", data={"csrf": csrf, "action": "edit_sentence",
                                                          "sentence_id": "nope", "text": "x"}, follow_redirects=False)
    assert bad.status_code == 303 and "flash" in bad.cookies

    old = client.get(f"/digests/{digest_id}?version=1").text
    assert "Restore this version" in old
    client.post(f"/digests/{digest_id}/restore", data={"csrf": csrf, "version": "1"})
    meta, doc = services.load_digest(store, digest_id)
    assert meta["current_version"] == 6 and any(s.id == sid for _, s in doc.all_sentences())

    # Rebuilding the script clears the stale flag; new audio follows the newest version.
    client.post(f"/digests/{digest_id}/script", data={"csrf": csrf})
    client.post(f"/digests/{digest_id}/audio", data={"csrf": csrf})
    app.state.ctx.worker.run_pending()
    meta, doc = services.load_digest(store, digest_id)
    assert not doc.script.stale
    assert store.latest_episode(digest_id)["digest_version"] == meta["current_version"]


def test_audio_job_rebuilds_a_stale_script(client, app, small_bundle):
    store = _store(app)
    snap = _upload(client, app, small_bundle)
    digest_id = store.get_job(_make_digest(client, app, snap["snapshot_id"], make_audio=""))["digest_id"]
    assert store.latest_episode(digest_id) is None
    csrf = _csrf(client)
    sid = _first_sentence(client, digest_id)
    client.post(f"/digests/{digest_id}/edit", data={"csrf": csrf, "action": "edit_sentence", "sentence_id": sid,
                                                   "text": "Edited before the audio."})
    client.post(f"/digests/{digest_id}/audio", data={"csrf": csrf})
    app.state.ctx.worker.run_pending()
    meta, doc = services.load_digest(store, digest_id)
    assert not doc.script.stale and meta["current_version"] == 3
    assert store.latest_episode(digest_id)["digest_version"] == 3


# ----------------------------------------------------------------- security
def test_forms_need_csrf_and_same_origin(client, app, small_bundle):
    snap = _upload(client, app, small_bundle)
    url = f"/snapshots/{snap['snapshot_id']}/digest"
    assert client.post(url, data={"csrf": "wrong"}).status_code == 403
    res = client.post(url, data={"csrf": _csrf(client)}, headers={"Origin": "https://evil.example"})
    assert res.status_code == 403
    ok = client.post(url, data={"csrf": _csrf(client)}, headers={"Origin": "http://testserver"},
                     follow_redirects=False)
    assert ok.status_code == 303


def test_password_protection(settings, monkeypatch):
    import dataclasses

    locked = dataclasses.replace(settings, ui_password="s3cret")
    application = create_app(locked, start_worker=False, runner_factory=_runner)
    with TestClient(application) as c:
        assert c.get("/").status_code == 401
        assert "basic" in c.get("/").headers["www-authenticate"].lower()
        good = "Basic " + base64.b64encode(b"listener:s3cret").decode()
        bad = "Basic " + base64.b64encode(b"listener:nope").decode()
        assert c.get("/", headers={"Authorization": bad}).status_code == 401
        assert c.get("/", headers={"Authorization": good}).status_code == 200
        assert c.get("/api/ping").status_code == 200  # the extension uses its token instead
        assert c.get("/static/style.css").status_code == 200
        assert c.get("/healthz").status_code == 200
    application.state.ctx.store.close()


# --------------------------------------------------------------- the rest
def test_capture_page_and_share_target(client):
    res = client.get("/capture", params={"url": "https://old.reddit.com/r/personalfinance/comments/abc123/x/"})
    assert res.status_code == 200
    assert "https://www.reddit.com/comments/abc123.json" in res.text
    bad = client.get("/capture", params={"url": "https://example.com/"}, follow_redirects=False)
    assert bad.status_code == 303 and bad.headers["location"] == "/"
    share = client.get("/share", params={"text": "Look: https://www.reddit.com/r/a/comments/abc123/b/ cool"},
                       follow_redirects=False)
    assert share.status_code == 303 and "abc123" in share.headers["location"]
    manifest = client.get("/manifest.webmanifest").json()
    assert manifest["share_target"]["action"] == "/share"


def test_file_import(client, app, small_bundle):
    csrf = _csrf(client)
    res = client.post("/import", data={"csrf": csrf},
                      files={"file": ("thread.json", json.dumps(small_bundle).encode(), "application/json")},
                      follow_redirects=False)
    assert res.status_code == 303 and res.headers["location"].startswith("/snapshots/sn_")
    # A raw thread JSON saved from reddit.com (the post and comment listings) works too.
    raw = small_bundle["listings"][0]
    res = client.post("/import", data={"csrf": csrf},
                      files={"file": ("raw.json", json.dumps(raw).encode(), "application/json")},
                      follow_redirects=False)
    assert res.status_code == 303 and res.headers["location"].startswith("/snapshots/sn_")
    bad = client.post("/import", data={"csrf": csrf, "next": "/"},
                      files={"file": ("x.json", b"[1, 2]", "application/json")}, follow_redirects=False)
    assert bad.status_code == 303 and bad.headers["location"] == "/"
    flash = json.loads(__import__("urllib.parse").parse.unquote(bad.cookies["flash"]))
    assert flash["kind"] == "error"


def test_settings_page_and_tokens(client, app):
    store = _store(app)
    page = client.get("/settings")
    assert page.status_code == 200 and "Device token" in page.text
    csrf = _csrf(client)
    res = client.post("/settings", data={"csrf": csrf, "llm": "heuristic", "tts": "tone", "speed": "1.2",
                                         "max_cost_usd": "2.5", "voice": "tone_low"}, follow_redirects=False)
    assert res.status_code == 303
    effective = app.state.ctx.settings
    assert effective.speed == 1.2 and effective.max_cost_usd == 2.5 and effective.voice == "tone_low"
    out_of_range = client.post("/settings", data={"csrf": csrf, "speed": "9"}, follow_redirects=False)
    assert "flash" in out_of_range.cookies and app.state.ctx.settings.speed == 1.2
    before = store.ensure_token(services.DEVICE_TOKEN)
    client.post("/settings/rotate", data={"csrf": csrf, "which": "device"})
    assert store.ensure_token(services.DEVICE_TOKEN) != before
    preview = client.get("/settings/voice-preview", params={"engine": "tone"})
    assert preview.status_code == 200 and preview.content[:4] == b"RIFF"
    assert client.get("/settings/voice-preview", params={"engine": "tone", "voice": "nope"}).status_code == 400


def test_cancel_and_retry(client, app, small_bundle):
    store = _store(app)
    snap = _upload(client, app, small_bundle)
    csrf = _csrf(client)
    res = client.post(f"/snapshots/{snap['snapshot_id']}/digest", data={"csrf": csrf, "length": "quick"},
                      follow_redirects=False)
    job_id = res.headers["location"].rsplit("/", 1)[1]
    assert "Cancel" in client.get(f"/jobs/{job_id}").text
    client.post(f"/jobs/{job_id}/cancel", data={"csrf": csrf})
    assert store.get_job(job_id)["status"] == "cancelled"
    page = client.get(f"/jobs/{job_id}").text
    assert "Try again" in page
    res = client.post(f"/jobs/{job_id}/retry", data={"csrf": csrf}, follow_redirects=False)
    new_id = res.headers["location"].rsplit("/", 1)[1]
    assert new_id != job_id
    app.state.ctx.worker.run_pending()
    assert store.get_job(new_id)["status"] == "done"


def test_running_job_can_be_cancelled(settings, small_bundle):
    """A cancel request reaches a running pipeline at its next check."""
    from listener.jobs import JobRunner

    store = services.open_store(settings)
    result = services.import_capture(store, settings, small_bundle)
    from listener.pipeline.options import DigestOptions

    job_id = services.start_digest(store, result.snapshot_id, DigestOptions())
    job = store.claim_next_job()
    store.request_cancel(job_id)  # the job is "running", so this asks it to stop
    assert store.get_job(job_id)["status"] == "cancelling"
    JobRunner(store, settings, tts_engine=ToneEngine()).run(job)
    assert store.get_job(job_id)["status"] == "cancelled"
    store.close()


def test_worker_thread_runs_queued_jobs(settings, small_bundle):
    application = create_app(settings, start_worker=True, runner_factory=_runner)
    with TestClient(application) as c:
        store = application.state.ctx.store
        snap = _upload(c, application, small_bundle)
        from listener.pipeline.options import DigestOptions

        job_id = services.start_digest(store, snap["snapshot_id"], DigestOptions(make_audio=False))
        deadline = time.monotonic() + 30
        while store.get_job(job_id)["status"] not in ("done", "failed") and time.monotonic() < deadline:
            time.sleep(0.1)
        assert store.get_job(job_id)["status"] == "done"
        assert c.get("/healthz").json()["worker"] is True
    application.state.ctx.store.close()


def test_failed_job_reports_a_friendly_error(client, app, small_bundle, monkeypatch):
    store = _store(app)
    snap = _upload(client, app, small_bundle)
    from listener.llm.base import EngineError
    from listener.pipeline import runner

    def boom(self, *args, **kwargs):
        raise EngineError("The extract call failed: overloaded")

    monkeypatch.setattr(runner.Pipeline, "analyze", boom)
    job_id = _make_digest(client, app, snap["snapshot_id"])
    job = store.get_job(job_id)
    assert job["status"] == "failed" and job["error"] == "The extract call failed: overloaded"
    assert "Try again" in client.get(f"/jobs/{job_id}").text


def test_missing_things_are_404(client):
    assert client.get("/digests/dg_missing").status_code == 404
    assert "Not found" in client.get("/digests/dg_missing").text
    assert client.get("/snapshots/sn_missing").status_code == 404
    assert client.get("/jobs/job_missing").status_code == 404
    assert client.get("/media/ep_missing.mp3").status_code == 404
    assert client.get("/ui/jobs/job_missing").json()["detail"]


# ------------------------------------------------------- browse and phones
def test_browse_page_and_go_box(client, app):
    page = client.get("/browse")
    assert page.status_code == 200 and "Digest this thread" in page.text and 'href="/browse" aria-current' in page.text
    go = client.get("/browse/go", params={"q": "r/AskHistorians"}, follow_redirects=False)
    assert go.status_code == 303 and go.headers["location"] == "https://www.reddit.com/r/AskHistorians/"
    search = client.get("/browse/go", params={"q": "car loan"}, follow_redirects=False)
    assert search.headers["location"] == "https://www.reddit.com/search/?q=car+loan"
    thread = client.get("/browse/go", params={"q": "https://redd.it/abc123"}, follow_redirects=False)
    assert thread.headers["location"].startswith("/capture?url=")

    csrf = _csrf(client)
    client.post("/browse/favorites", data={"csrf": csrf, "name": "r/books", "action": "add"})
    client.post("/browse/favorites", data={"csrf": csrf, "name": "AskHistorians", "action": "add"})
    assert services.get_favorites(_store(app)) == ["books", "AskHistorians"]
    bad = client.post("/browse/favorites", data={"csrf": csrf, "name": "no spaces allowed", "action": "add"},
                      follow_redirects=False)
    assert bad.status_code == 303 and services.get_favorites(_store(app)) == ["books", "AskHistorians"]
    client.post("/browse/favorites", data={"csrf": csrf, "name": "books", "action": "remove"})
    assert services.get_favorites(_store(app)) == ["AskHistorians"]
    assert 'href="https://www.reddit.com/r/AskHistorians/"' in client.get("/browse").text
    no_csrf = client.post("/browse/favorites", data={"name": "x1", "action": "add"})
    assert no_csrf.status_code == 403


def test_pairing_a_phone_from_settings(client, app):
    store = _store(app)
    settings_page = client.get("/settings").text
    assert 'id="phones"' in settings_page and "No phones are paired yet" in settings_page
    assert client.post("/settings/pair", data={}).status_code == 403  # needs the CSRF token
    res = client.post("/settings/pair", data={"csrf": _csrf(client)})
    assert res.status_code == 200 and res.headers["cache-control"] == "no-store"
    code = re.search(r'class="pair-code"><span class="visually-hidden">Pairing code: </span>(\d{4}) (\d{4})',
                     res.text)
    assert code and "<svg" in res.text and "http://testserver" in res.text
    since = re.search(r'data-since="([^"]+)"', res.text).group(1)
    assert client.get("/ui/pairing", params={"since": since}).json() == {"waiting": True, "paired": []}

    paired = client.post("/api/v1/pair", json={"code": code.group(1) + code.group(2), "name": "Pixel 9"})
    assert paired.status_code == 201
    status = client.get("/ui/pairing", params={"since": since}).json()
    assert status["waiting"] is False and [d["name"] for d in status["paired"]] == ["Pixel 9"]

    page = client.get("/settings").text
    assert "Pixel 9" in page and "/settings/devices/" in page
    device_id = store.list_devices()[0]["id"]
    removed = client.post(f"/settings/devices/{device_id}/delete", data={"csrf": _csrf(client)},
                          follow_redirects=False)
    assert removed.status_code == 303 and store.list_devices() == []
    token = paired.json()["token"]
    assert client.get("/api/v1/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_pairing_page_warns_when_the_phone_cannot_reach_the_server(settings, monkeypatch):
    import dataclasses

    local = dataclasses.replace(settings, public_url="http://localhost:8000")
    application = create_app(local, start_worker=False, runner_factory=_runner)
    with TestClient(application, base_url="http://localhost:8000") as c:
        csrf = re.search(r'name="csrf-token" content="([^"]+)"', c.get("/").text).group(1)
        page = c.post("/settings/pair", data={"csrf": csrf}).text
        assert "Your phone can't reach this server yet" in page and "--host 0.0.0.0" in page
    application.state.ctx.store.close()


def test_web_player_saves_progress_for_the_phone(client, app, small_bundle):
    store = _store(app)
    snap = _upload(client, app, small_bundle)
    job_id = _make_digest(client, app, snap["snapshot_id"])
    digest_id = store.get_job(job_id)["digest_id"]
    episode = store.latest_episode(digest_id)
    url = f"/ui/episodes/{episode['id']}/progress"
    assert client.put(url, json={"position_s": 12}).status_code == 403  # no CSRF header
    assert client.put(url, json={"position_s": 12}, headers={"X-CSRF-Token": _csrf(client),
                                                             "Origin": "https://evil.example"}).status_code == 403
    ok = client.put(url, json={"position_s": 12.5}, headers={"X-CSRF-Token": _csrf(client)})
    assert ok.status_code == 200 and ok.json()["position_s"] == 12.5 and ok.json()["device"] == "Web browser"
    listen = client.get(f"/digests/{digest_id}/listen").text
    assert 'data-position="12.5"' in listen and 'data-progress-url="/ui/episodes/' in listen
    assert 'class="cite" href="#lsrc-' in listen and "lsources-title" in listen
    bad = client.put(url, json={"position_s": "later"}, headers={"X-CSRF-Token": _csrf(client)})
    assert bad.status_code == 422
