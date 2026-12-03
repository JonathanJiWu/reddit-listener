"""API v1 (the Android app's API): pairing, the whole flow, edits, playback progress.

Each payload is also checked against a fixture in contracts/api/.
The Android unit tests parse the same files, so a change to a payload's shape fails here
until the fixtures are regenerated, and then fails there if the app can't read it:

    UPDATE_CONTRACT=1 pytest tests/test_api.py
"""

from __future__ import annotations

import gzip
import json
import os
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from listener import services
from listener.jobs import JobRunner
from listener.tts.tone import ToneEngine
from listener.web import create_app

CONTRACT_DIR = Path(__file__).resolve().parents[1] / "contracts" / "api"
UPDATE = os.environ.get("UPDATE_CONTRACT") == "1"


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


def _store(app):
    return app.state.ctx.store


def _pair(client, app, name: str = "Pixel 9") -> dict[str, str]:
    code = services.create_pairing_code(_store(app))["code"]
    res = client.post("/api/v1/pair", json={"code": code, "name": name, "platform": "android"})
    assert res.status_code == 201, res.text
    return {"Authorization": f"Bearer {res.json()['token']}"}


# ----------------------------------------------------------------- contract
def _shape(value):
    if isinstance(value, dict):
        return {k: _shape(v) for k, v in value.items()}
    if isinstance(value, list):
        merged = None
        for item in value:
            merged = _merge(merged, _shape(item))
        return [] if merged is None else [merged]
    if value is None:
        return None
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return "number"
    return "str"


def _merge(a, b):
    if a is None:
        return b
    if b is None:
        return a
    if isinstance(a, dict) and isinstance(b, dict):
        return {k: _merge(a.get(k), b.get(k)) for k in {**a, **b}}
    if isinstance(a, list) and isinstance(b, list):
        return [_merge(a[0] if a else None, b[0] if b else None)] if (a or b) else []
    return a


def _differences(expected, actual, path="$") -> list[str]:
    if expected is None or actual is None:
        return []  # null is compatible with anything (optional fields)
    if isinstance(expected, dict) and isinstance(actual, dict):
        out = [f"{path}.{k}: missing" for k in expected if k not in actual]
        out += [f"{path}.{k}: new field" for k in actual if k not in expected]
        for k in expected.keys() & actual.keys():
            out += _differences(expected[k], actual[k], f"{path}.{k}")
        return out
    if isinstance(expected, list) and isinstance(actual, list):
        if not expected or not actual:
            return []
        return _differences(expected[0], actual[0], f"{path}[]")
    if type(expected) is not type(actual) or (isinstance(expected, str) and expected != actual):
        return [f"{path}: was {expected}, now {actual}"]
    return []


_TMP_PATH = re.compile(r"/[^\s\"']*?/pytest-of-[^/\s\"']+/pytest-\d+/[^/\s\"']+")


def contract(name: str, payload) -> None:
    """Compare a payload's shape with its contract fixture (or rewrite the fixture)."""
    path = CONTRACT_DIR / f"{name}.json"
    if UPDATE:
        path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
        # The test's temporary folders say nothing about the API (and differ on every machine).
        path.write_text(_TMP_PATH.sub("/path/to/listener", text), encoding="utf-8")
        return
    assert path.is_file(), f"No contract fixture {path.name}; run UPDATE_CONTRACT=1 pytest tests/test_api.py"
    expected = json.loads(path.read_text(encoding="utf-8"))
    problems = _differences(_shape(expected), _shape(payload))
    assert not problems, (f"{name} changed shape (run UPDATE_CONTRACT=1 pytest tests/test_api.py and update the "
                          f"Android models):\n" + "\n".join(problems[:30]))


def test_contract_shape_checker():
    assert _differences(_shape({"a": 1, "b": [{"c": "x"}]}), _shape({"a": 2, "b": []})) == []
    assert _differences(_shape({"a": 1}), _shape({"a": None})) == []
    assert _differences(_shape({"a": 1}), _shape({"a": "1"})) == ["$.a: was number, now str"]
    assert _differences(_shape({"a": 1}), _shape({"b": 1})) == ["$.a: missing", "$.b: new field"]
    merged = _shape([{"q": None}, {"q": {"text": "x"}}])
    assert merged == [{"q": {"text": "str"}}]


# ------------------------------------------------------------------ pairing
def test_info_needs_no_token_and_everything_else_does(client):
    info = client.get("/api/v1/info").json()
    assert info["app"] == "reddit-listener" and info["api"] == 1 and info["pairing_open"] is False
    contract("info", info)
    res = client.get("/api/v1/library")
    assert res.status_code == 401 and res.headers["www-authenticate"] == "Bearer"
    assert "Pair it again" in res.json()["detail"]
    contract("error", res.json())
    assert client.get("/api/v1/library", headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_pairing_codes_are_single_use_and_tokens_are_hashed(client, app):
    store = _store(app)
    assert client.post("/api/v1/pair", json={"code": "12345678"}).json()["detail"].startswith("No pairing code")
    code = services.create_pairing_code(store)["code"]
    assert len(code) == 8 and code.isdigit()
    assert client.get("/api/v1/info").json()["pairing_open"] is True
    res = client.post("/api/v1/pair", json={"code": f"{code[:4]} {code[4:]}", "name": "  Pixel   9 ",
                                            "platform": "android"})
    assert res.status_code == 201
    paired = res.json()
    contract("pair", paired)
    assert paired["device"]["name"] == "Pixel 9" and paired["device"]["platform"] == "android"
    token = paired["token"]
    assert all(token not in json.dumps(row) for row in store.list_devices())  # only a hash is stored
    again = client.post("/api/v1/pair", json={"code": code})
    assert again.status_code == 403 and "No pairing code" in again.json()["detail"]

    auth = {"Authorization": f"Bearer {token}"}
    me = client.get("/api/v1/me", headers=auth).json()["device"]
    assert me["id"] == paired["device"]["id"] and me["current"] is True
    devices = client.get("/api/v1/devices", headers=auth).json()
    contract("devices", devices)
    assert [d["name"] for d in devices["devices"]] == ["Pixel 9"]

    # The extension's shared token keeps working, and is reported as the "extension" device.
    legacy = {"Authorization": "Bearer " + store.ensure_token(services.DEVICE_TOKEN)}
    assert client.get("/api/v1/me", headers=legacy).json()["device"]["id"] == "extension"
    # A paired phone can also use the extension's upload endpoint.
    assert client.get("/api/whoami", headers=auth).json() == {"ok": True}

    assert client.delete(f"/api/v1/devices/{me['id']}", headers=legacy).status_code == 204
    assert client.get("/api/v1/me", headers=auth).status_code == 401


def test_wrong_and_expired_pairing_codes(client, app):
    store = _store(app)
    code = services.create_pairing_code(store)["code"]
    wrong = "0" * 8 if code != "0" * 8 else "1" * 8
    for _ in range(services.PAIRING_MAX_FAILURES - 1):
        res = client.post("/api/v1/pair", json={"code": wrong})
        assert res.status_code == 403 and "isn't right" in res.json()["detail"]
    res = client.post("/api/v1/pair", json={"code": wrong})
    assert "Too many wrong codes" in res.json()["detail"]
    assert client.post("/api/v1/pair", json={"code": code}).status_code == 403  # the code is gone

    code = services.create_pairing_code(store)["code"]
    data = json.loads(store.get_setting(services.PAIRING_CODE))
    data["expires_at"] = "2020-01-01T00:00:00Z"
    store.set_setting(services.PAIRING_CODE, json.dumps(data))
    res = client.post("/api/v1/pair", json={"code": code})
    assert res.status_code == 403 and "expired" in res.json()["detail"]
    assert services.pairing_code_status(store) is None


def test_unpair_removes_only_the_calling_device(client, app):
    phone = _pair(client, app, "Phone")
    tablet = _pair(client, app, "Tablet")
    assert client.post("/api/v1/unpair", headers=phone).status_code == 204
    assert client.get("/api/v1/me", headers=phone).status_code == 401
    assert client.get("/api/v1/me", headers=tablet).status_code == 200


# --------------------------------------------------------------- whole flow
def test_whole_flow_through_the_api(client, app, small_bundle):
    store = _store(app)
    auth = _pair(client, app)

    link = client.post("/api/v1/links", json={"url": "https://www.reddit.com/r/personalfinance/comments/pf1/"
                                                     "car_loan/?utm_source=share"}, headers=auth)
    assert link.status_code == 200
    assert link.json()["post_id"] == "pf1" and link.json()["thread"] is None
    contract("link", link.json())
    bad = client.post("/api/v1/links", json={"url": "https://example.com/"}, headers=auth)
    assert bad.status_code == 422 and "Reddit thread" in bad.json()["detail"]

    body = gzip.compress(json.dumps(small_bundle).encode())
    res = client.post("/api/v1/captures", content=body, headers={**auth, "Content-Type": "application/json"})
    assert res.status_code == 201, res.text
    capture = res.json()
    contract("capture", capture)
    snapshot_id = capture["snapshot_id"]
    assert capture["comment_count"] == 11 and capture["duplicate"] is False
    assert client.post("/api/v1/links", json={"url": "https://redd.it/pf1"}, headers=auth).json()["thread"]

    snap = client.get(f"/api/v1/snapshots/{snapshot_id}", headers=auth).json()
    contract("snapshot", snap)
    assert snap["post"]["title"].startswith("Should I pay off")
    assert [c["value"] for c in snap["choices"]["length"]] == ["quick", "standard", "deep"]
    assert snap["estimate"]["engine"] == "heuristic" and snap["options"]["length"] == "standard"

    est = client.post(f"/api/v1/snapshots/{snapshot_id}/estimate", json={"options": {"length": "deep"}},
                      headers=auth).json()
    contract("estimate", est)
    assert est["comments_selected"] > 0
    invalid = client.post(f"/api/v1/snapshots/{snapshot_id}/estimate", json={"options": {"length": "huge"}},
                          headers=auth)
    assert invalid.status_code == 422 and "length" in invalid.json()["detail"]

    queued = client.post(f"/api/v1/snapshots/{snapshot_id}/digests",
                         json={"options": {"length": "quick", "style": "two_hosts", "make_audio": True}},
                         headers=auth)
    assert queued.status_code == 202
    contract("job_queued", queued.json())
    job_id = queued.json()["job"]["id"]
    assert queued.json()["job"]["status"] == "queued"
    app.state.ctx.worker.run_pending()

    job = client.get(f"/api/v1/jobs/{job_id}", headers=auth).json()
    contract("job", job)
    assert job["job"]["status"] == "done" and job["job"]["target"]["type"] == "digest"
    assert job["job"]["title"].startswith("Should I pay off") and job["logs"]
    digest_id = job["job"]["target"]["digest_id"]
    assert job["job"]["target"]["episode_id"]
    with client.stream("GET", f"/api/v1/jobs/{job_id}/events", headers=auth) as stream:
        events = "".join(stream.iter_text())
    assert "event: job" in events and "event: log" in events and "event: end" in events
    if UPDATE:
        (CONTRACT_DIR / "job_events.txt").write_text(events, encoding="utf-8")
    jobs = client.get("/api/v1/jobs", headers=auth).json()
    contract("jobs", jobs)
    assert client.get("/api/v1/jobs?active=true", headers=auth).json() == {"jobs": []}

    library = client.get("/api/v1/library", params={"q": "car"}, headers=auth).json()
    contract("library", library)
    assert [i["id"] for i in library["items"]] == [digest_id]
    assert library["items"][0]["episode"]["duration_s"] > 0

    digest = client.get(f"/api/v1/digests/{digest_id}", headers=auth).json()
    contract("digest", digest)
    assert digest["status"] == "ready" and digest["version"] == 1 and not digest["read_only"]
    assert digest["sections"] and digest["script"]["chapters"] and digest["sources"]
    numbers = {s["n"] for s in digest["sources"]}
    cited = {c["n"] for sec in digest["sections"] for p in sec["points"] for s in p["sentences"] for c in s["cites"]}
    assert cited and cited <= numbers
    assert "{{" not in json.dumps([s["text"] for s in digest["tldr"]])  # placeholders are filled in
    assert digest["episode"]["id"] == job["job"]["target"]["episode_id"] and not digest["episode_stale"]
    assert digest["script"]["chapters"][0]["segments"][0]["speaker_label"] in ("Host A", "Host B", "")

    # ---- edits
    sentence = digest["sections"][0]["points"][0]["sentences"][0]
    edited = client.post(f"/api/v1/digests/{digest_id}/edits", headers=auth,
                         json={"action": "edit_sentence", "sentence_id": sentence["id"], "text": "A new sentence.",
                               "base_version": 1})
    assert edited.status_code == 200, edited.text
    contract("edit", edited.json())
    after = edited.json()["digest"]
    assert after["version"] == 2 and after["episode_stale"] and after["script"]["stale"]
    changed = after["sections"][0]["points"][0]["sentences"][0]
    assert changed["text"] == "A new sentence." and changed["edited"]
    conflict = client.post(f"/api/v1/digests/{digest_id}/edits", headers=auth,
                           json={"action": "hide_section", "section_id": digest["sections"][0]["id"],
                                 "base_version": 1})
    assert conflict.status_code == 409 and conflict.json()["digest"]["version"] == 2
    contract("conflict", conflict.json())
    for payload, message in (({"action": "edit_sentence", "sentence_id": sentence["id"], "text": " "}, "empty"),
                             ({"action": "explode"}, "Unknown edit"),
                             ({"action": "edit_sentence", "text": "x"}, "needs a sentence_id"),
                             ({"action": "edit_sentence", "sentence_id": "nope", "text": "x"}, "no longer")):
        res = client.post(f"/api/v1/digests/{digest_id}/edits", headers=auth, json=payload)
        assert res.status_code == 422 and message in res.json()["detail"], (payload, res.text)
    hidden = client.post(f"/api/v1/digests/{digest_id}/edits", headers=auth,
                         json={"action": "hide_section", "section_id": digest["sections"][0]["id"]}).json()
    assert hidden["digest"]["sections"][0]["hidden"] and hidden["digest"]["version"] == 3

    versions = client.get(f"/api/v1/digests/{digest_id}/versions", headers=auth).json()
    contract("versions", versions)
    assert [v["version"] for v in versions["versions"]] == [3, 2, 1] and versions["versions"][0]["current"]
    old = client.get(f"/api/v1/digests/{digest_id}", params={"version": 1}, headers=auth).json()
    assert old["read_only"] and old["version"] == 1
    restored = client.post(f"/api/v1/digests/{digest_id}/restore", json={"version": 1}, headers=auth).json()
    assert restored["digest"]["version"] == 4 and not restored["digest"]["sections"][0]["hidden"]
    assert client.post(f"/api/v1/digests/{digest_id}/restore", json={"version": 99},
                       headers=auth).status_code == 404
    rewrite = client.post(f"/api/v1/digests/{digest_id}/rewrite", headers=auth,
                          json={"section_id": digest["sections"][0]["id"]})
    assert rewrite.status_code == 409 and "Claude" in rewrite.json()["detail"]
    md = client.get(f"/api/v1/digests/{digest_id}/export.md", headers=auth)
    assert md.status_code == 200 and md.text.startswith("# ")

    # ---- audio and playback
    script = client.post(f"/api/v1/digests/{digest_id}/script", headers=auth)
    assert script.status_code == 202
    app.state.ctx.worker.run_pending()
    audio = client.post(f"/api/v1/digests/{digest_id}/audio", json={}, headers=auth)
    assert audio.status_code == 202
    app.state.ctx.worker.run_pending()
    episode_id = client.get(f"/api/v1/jobs/{audio.json()['job']['id']}", headers=auth).json()["job"]["target"][
        "episode_id"]
    episode = client.get(f"/api/v1/episodes/{episode_id}", headers=auth).json()
    contract("episode", episode)
    assert episode["chapters"] and episode["transcript"][0]["paragraphs"][0]["sentences"][0]["end"] > 0
    assert not episode["stale"] and episode["position_s"] == 0
    transcript_cites = {c["n"] for ch in episode["transcript"] for p in ch["paragraphs"] for s in p["sentences"]
                        for c in s["cites"]}
    assert transcript_cites <= {s["n"] for s in episode["sources"]}
    part = client.get(episode["audio_path"], headers={**auth, "Range": "bytes=0-99"})
    assert part.status_code == 206 and len(part.content) == 100
    assert client.get(episode["audio_path"]).status_code == 401

    progress = client.put(f"/api/v1/episodes/{episode_id}/progress", json={"position_s": 1.5}, headers=auth).json()
    contract("progress", progress)
    assert progress["position_s"] == 1.5 and not progress["finished"] and progress["device"] == "Pixel 9"
    assert client.get(f"/api/v1/episodes/{episode_id}/progress", headers=auth).json()["position_s"] == 1.5
    end = client.put(f"/api/v1/episodes/{episode_id}/progress", json={"position_s": 10_000}, headers=auth).json()
    assert end["finished"] and end["position_s"] == pytest.approx(episode["duration_s"], abs=0.01)
    assert client.put(f"/api/v1/episodes/{episode_id}/progress", json={"position_s": -1},
                      headers=auth).status_code == 422
    assert client.get("/api/v1/library", headers=auth).json()["items"][0]["episode"]["finished"] is True

    fed = client.post(f"/api/v1/episodes/{episode_id}/feed", json={"in_feed": False}, headers=auth).json()
    assert fed["in_feed"] is False
    assert client.delete(f"/api/v1/episodes/{episode_id}", headers=auth).status_code == 204
    assert store.get_playback(episode_id) is None  # progress goes with the episode
    assert client.get(f"/api/v1/episodes/{episode_id}", headers=auth).status_code == 404

    assert client.delete(f"/api/v1/digests/{digest_id}", headers=auth).status_code == 204
    assert client.get(f"/api/v1/digests/{digest_id}", headers=auth).status_code == 404
    assert client.delete("/api/v1/threads/pf1", headers=auth).status_code == 204
    assert client.get(f"/api/v1/snapshots/{snapshot_id}", headers=auth).status_code == 404


def test_review_gate_and_approve_through_the_api(client, app, small_bundle):
    store = _store(app)
    auth = _pair(client, app)
    res = client.post("/api/v1/captures", content=json.dumps(small_bundle), headers=auth)
    queued = client.post(f"/api/v1/snapshots/{res.json()['snapshot_id']}/digests", headers=auth,
                         json={"options": {"length": "quick", "review_gate": "always_review", "make_audio": True}})
    app.state.ctx.worker.run_pending()
    digest_id = client.get(f"/api/v1/jobs/{queued.json()['job']['id']}", headers=auth).json()["job"]["digest_id"]
    digest = client.get(f"/api/v1/digests/{digest_id}", headers=auth).json()
    assert digest["status"] == "review" and digest["episode"] is None and digest["checks"] is not None
    approved = client.post(f"/api/v1/digests/{digest_id}/audio", json={"approve": True}, headers=auth)
    assert approved.status_code == 202
    app.state.ctx.worker.run_pending()
    assert store.get_digest(digest_id)[0]["status"] == "ready"
    assert client.get(f"/api/v1/digests/{digest_id}", headers=auth).json()["episode"]


def test_settings_through_the_api(client, app):
    auth = _pair(client, app)
    current = client.get("/api/v1/settings", headers=auth).json()
    contract("settings", current)
    assert current["llm_engine"] == "heuristic" and current["tts"] == "tone"
    assert current["feed_url"].startswith("http://testserver/feed/")
    changed = client.patch("/api/v1/settings", json={"speed": 1.25, "max_cost_usd": "2.5"}, headers=auth).json()
    assert changed["speed"] == 1.25 and changed["max_cost_usd"] == 2.5
    for body, message in (({"speed": 9}, "between"), ({"tts": "robot"}, "one of"), ({"voice": "a b"}, "voice")):
        res = client.patch("/api/v1/settings", json=body, headers=auth)
        assert res.status_code == 422 and message in res.json()["detail"], body
    assert client.patch("/api/v1/settings", content=b"[1]", headers=auth).status_code == 400
    bad = client.post("/api/v1/settings/voice-model", json={"quality": "ultra"}, headers=auth)
    assert bad.status_code == 422


def test_voice_preview_through_the_api(client, app):
    auth = _pair(client, app)
    assert client.get("/api/v1/settings/voice-preview").status_code == 401
    res = client.get("/api/v1/settings/voice-preview", params={"speed": 1.2}, headers=auth)
    assert res.status_code == 200 and res.headers["content-type"] == "audio/wav"
    assert res.content[:4] == b"RIFF" and res.content[8:12] == b"WAVE"
    assert client.get("/api/v1/settings/voice-preview", params={"speed": 5}, headers=auth).status_code == 422
    unknown = client.get("/api/v1/settings/voice-preview", params={"engine": "robot"}, headers=auth)
    assert unknown.status_code == 400 and "robot" in unknown.json()["detail"]


def test_validation_errors_are_plain_messages(client, app):
    auth = _pair(client, app)
    res = client.put("/api/v1/episodes/ep_x/progress", json={"position_s": "soon"}, headers=auth)
    assert res.status_code == 422 and isinstance(res.json()["detail"], str)
    assert res.json()["detail"].startswith("position_s:")
    assert client.put("/api/v1/episodes/ep_x/progress", json={"position_s": 3},
                      headers=auth).status_code == 404


def test_browse_shortcuts_are_shared_with_the_web(client, app):
    auth = _pair(client, app)
    start = client.get("/api/v1/browse", headers=auth).json()
    assert start["favorites"] == [] and "AskHistorians" in start["suggestions"]
    saved = client.put("/api/v1/browse/favorites", json={"favorites": ["r/AskHistorians", "books", "BOOKS"]},
                       headers=auth).json()
    contract("browse", saved)
    assert saved["favorites"] == ["AskHistorians", "books"] and "AskHistorians" not in saved["suggestions"]
    assert "r/books" in client.get("/browse").text  # the web page shows the same list
    bad = client.put("/api/v1/browse/favorites", json={"favorites": ["not a sub!"]}, headers=auth)
    assert bad.status_code == 422 and "isn't a subreddit" in bad.json()["detail"]
