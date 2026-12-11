"""The read-only demo: static pages with relative links, and nothing that needs the server."""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest

from listener import demo_site
from listener.cli import main
from listener.demo_site import DemoSite, DemoSiteError, DemoThread, build_demo_site, rewrite_page, target_path

LINK = re.compile(r'\b(href|src|action|poster)="([^"]*)"')


def test_target_paths():
    assert target_path("/", True) == "index.html"
    assert target_path("/library", True) == "library/index.html"
    assert target_path("/digests/dg_1?view=script", True) == "digests/dg_1/view-script.html"
    assert target_path("/digests/dg_1/listen?episode=ep_2", True) == "digests/dg_1/listen/episode-ep-2.html"
    assert target_path("/media/ep_1.mp3", False) == "media/ep_1.mp3"
    assert target_path("/digests/dg_1/export.md", False) == "digests/dg_1/export.md"


PAGE = """<!doctype html>
<html><head><title>A digest</title>
  <link rel="manifest" href="/manifest.webmanifest">
  <script src="/static/app.js?v=0.1.0" defer></script>
</head><body>
<main id="main" class="wide">
  <a href="/library">Library</a> <a href="?view=script#s2">Script</a> <a href="/threads/t1">Thread</a>
  <a href="https://www.reddit.com/r/test/comments/abc/a_title/">On Reddit</a>
  <a href="https://www.reddit.com/r/test/">r/test</a>
  <a href="/feed/secret.xml">Feed</a> <a href="mailto:someone@example.com">Mail</a>
  <form method="post" action="/digests/dg_1/edit"><button type="submit">Save</button></form>
  <div id="player" data-progress-url="/api/v1/progress/ep_1" data-title="Kept"></div>
</main></body></html>"""


def test_rewrite_page_makes_links_relative_and_turns_off_the_server():
    targets = {"/digests/dg_1": "digests/dg_1/index.html", "/library": "library/index.html",
               "/digests/dg_1?view=script": "digests/dg_1/view-script.html", "/static/app.js": "static/app.js"}
    out = rewrite_page(PAGE, "/digests/dg_1", "digests/dg_1/index.html", targets, "https://example.com/repo")
    assert 'href="../../library/index.html"' in out
    assert 'href="view-script.html#s2"' in out
    assert 'href="#" data-demo-off="">Thread' in out  # not in the copy
    assert 'href="#" data-demo-off="reddit">On Reddit' in out  # a made-up thread
    assert 'href="https://www.reddit.com/r/test/"' in out  # the subreddit is real
    assert 'href="#" data-demo-off="">Feed' in out
    assert 'href="mailto:someone@example.com"' in out
    assert 'action="#" data-demo-off=""' in out and "/edit" not in out
    assert "manifest" not in out and "data-progress-url" not in out and 'data-title="Kept"' in out
    # The demo's script comes before the app's, so its handlers run first.
    assert out.index('src="../../static/demo.js"') < out.index('src="../../static/app.js"')
    assert '<link rel="stylesheet" href="../../static/demo.css">' in out
    assert re.search(r'<main id="main" class="wide">\s*<div class="notice demo-note"', out)
    assert 'href="https://example.com/repo#quick-start"' in out


def test_prepare_empties_only_a_folder_it_wrote(tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    (other / "notes.txt").write_text("mine")
    with pytest.raises(DemoSiteError, match="has files in it"):
        build_demo_site(other, threads=())
    assert (other / "notes.txt").exists()

    ours = tmp_path / "ours"
    (ours / ".git").mkdir(parents=True)
    (ours / "old.html").write_text("old")
    (ours / demo_site.MARKER).write_text("")
    demo_site._prepare(ours)
    assert [p.name for p in ours.iterdir()] == [".git"]

    # A folder a build made before the rename (it has the old marker) is emptied too.
    (ours / "old.html").write_text("old")
    (ours / ".reddit-listener-demo").write_text("")
    demo_site._prepare(ours)
    assert [p.name for p in ours.iterdir()] == [".git"]


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_build_demo_site(tmp_path):
    out = tmp_path / "site"
    site = build_demo_site(out, tts="tone", threads=(DemoThread("small_smoke", length="quick"),),
                           base_path="/forum-listener/")
    assert site.missing == [] and len(site.digests) == 1 and site.voices == ["tone"]
    assert (out / ".nojekyll").exists() and (out / demo_site.MARKER).exists()
    assert '<base href="/forum-listener/">' in (out / "404.html").read_text()
    digest = out / "digests" / site.digests[0]
    assert (digest / "index.html").exists() and (digest / "listen" / "index.html").exists()
    assert list((out / "media").glob("*.mp3"))

    pages = sorted(out.rglob("*.html"))
    for page in pages:
        text = page.read_text()
        assert "static/demo.js" in text and "demo-note" in text, page
        for attr, value in LINK.findall(re.sub(r"<base [^>]*>", "", text)):
            if attr == "action":
                assert value == "#", (page, value)
                continue
            if not value or value.startswith("#") or re.match(r"^[a-z]+:", value):
                continue
            assert not value.startswith("/"), (page, value)  # would leave the project's subpath
            base = out if page.name == "404.html" else page.parent
            assert (base / unquote(urlsplit(value).path)).exists(), (page, value)

    # Nothing of the build shows: its temporary folder, its tokens, the test client's address.
    for path in out.rglob("*"):
        if path.suffix in {".html", ".json", ".md", ".txt", ".vtt"}:
            text = path.read_text()
            assert "listener-demo-" not in text and "testserver" not in text, path
    settings_page = (out / "settings" / "index.html").read_text()
    assert "your-own-device-token" in settings_page and "http://localhost:8000" in settings_page


def test_demo_site_command(settings, monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)  # so no real .env is read
    calls = {}

    def fake(out: Path, **kwargs):
        calls.update(kwargs, out=out)
        return DemoSite(out, digests=["dg_1", "dg_2"], voices=["kokoro"], pages=30, files=12, size=2_400_000)

    monkeypatch.setattr(demo_site, "build_demo_site", fake)
    assert main(["demo-site", "site", "--base-path", "/forum-listener/", "--tts", "tone", "--quiet"]) == 0
    assert "Wrote 30 pages and 12 files (2.4 MB) to site: 2 digests, spoken with kokoro." in capsys.readouterr().out
    assert calls["out"] == Path("site") and calls["base_path"] == "/forum-listener/" and calls["tts"] == "tone"
    assert calls["models_dir"] == settings.models_dir

    def refuse(out: Path, **kwargs):
        raise DemoSiteError("site has files in it.")

    monkeypatch.setattr(demo_site, "build_demo_site", refuse)
    assert main(["demo-site", "site", "--quiet"]) == 1
    assert "site has files in it." in capsys.readouterr().err
