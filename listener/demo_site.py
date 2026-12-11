"""The public demo: a read-only copy of the web app with made-up threads, as static files.

`build_demo_site()` imports a few synthetic threads from the golden set, makes their digests and
episodes with the offline engine, then saves every page the web app shows for them. Links become
relative paths, so the copy works from any folder: a project site's subpath (GitHub Pages) or
straight from disk. What needs the server (forms, edits, voice samples, links to the made-up
threads on Reddit) says so in a short note instead of failing.
"""

from __future__ import annotations

import html
import posixpath
import re
import shutil
import tempfile
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urljoin, urlsplit

from listener.config import Settings

REPO_URL = "https://github.com/JonathanJiWu/reddit-listener"
# Marks a folder this wrote, so a rebuild may empty it; any other folder with files in it is refused.
MARKER = ".forum-listener-demo"
LEGACY_MARKERS = (".reddit-listener-demo",)  # written by builds made before the rename


@dataclass(frozen=True)
class DemoThread:
    """A thread from the golden set to include, and the kind of episode to make of it."""

    name: str
    style: str = "narrator"  # or "two_hosts"
    length: str = "standard"


DEMO_THREADS = (
    DemoThread("pf_loan_vs_invest", style="two_hosts"),
    DemoThread("cmv_remote_work"),
    DemoThread("aita_car", style="two_hosts"),
    DemoThread("ama_lighthouse"),
)

SEEDS = ("/", "/library", "/browse", "/jobs", "/settings")

# Not part of the demo: never fetched, and links to them get the note instead.
_SKIP = re.compile(r"^/(?:api|ui|feed)/|^/(?:capture|browse/go|share|import|healthz|manifest\.webmanifest"
                   r"|settings/voice-preview)\b|^/jobs/[^/]+/events$")
_ATTR = re.compile(r'\b(href|src|action|poster)="([^"]*)"')
_SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*:(?!//)", re.IGNORECASE)  # mailto:, javascript:, data:…
_ORIGIN = "http://localhost:8000"  # where the pages think they are: a fresh install's address
_APP_HOSTS = {"localhost:8000", "testserver"}
# What the pages show of the build, and what a fresh install shows there instead.
_DEVICE_TOKEN_SHOWN = "your-own-device-token"
_FEED_TOKEN_SHOWN = "your-own-feed-token"
_DATA_DIR_SHOWN = "./data"
_REDDIT = re.compile(r"^https?://(?:[a-z0-9-]+\.)?(?:reddit\.com|redd\.it)(?P<path>/[^?#]*)?", re.IGNORECASE)
_REDDIT_PAGE = re.compile(r"^/(?:r/[^/]+/comments|comments|u|user)/")  # a thread, comment or person
# Data attributes that point the scripts at the server (listening position, estimates, job events).
_SERVER_DATA = re.compile(r'\s(?:data-progress-url|data-estimate-url|data-events)="[^"]*"')


class DemoSiteError(Exception):
    """The demo couldn't be built: a thread didn't digest, or the folder isn't safe to write."""


@dataclass
class DemoSite:
    out_dir: Path
    digests: list[str] = field(default_factory=list)
    voices: list[str] = field(default_factory=list)  # the speech engines the episodes used
    missing: list[str] = field(default_factory=list)  # linked pages that didn't load ("path: status")
    pages: int = 0
    files: int = 0
    size: int = 0


@dataclass(frozen=True)
class _Page:
    content_type: str
    body: bytes

    @property
    def is_html(self) -> bool:
        return self.content_type.startswith("text/html")


def build_demo_site(out_dir: str | Path, *, golden_dir: Path | None = None, models_dir: Path | None = None,
                    tts: str = "auto", threads: tuple[DemoThread, ...] = DEMO_THREADS, base_path: str = "/",
                    repo_url: str = REPO_URL, log: Callable[[str], None] = lambda _msg: None) -> DemoSite:
    """Write the demo to `out_dir`. `models_dir` holds the Kokoro files (without them the episodes
    use espeak-ng or a test tone); `base_path` is where the site is served from, for its 404 page."""
    try:
        from fastapi.testclient import TestClient
    except ImportError as exc:  # the test client needs httpx, a dev dependency
        raise DemoSiteError("Building the demo needs httpx: pip install -e '.[dev]'") from exc
    from listener import services
    from listener.evals import default_golden_dir
    from listener.web.app import HERE, create_app

    site = DemoSite(Path(out_dir))
    _prepare(site.out_dir)
    golden_dir = golden_dir or default_golden_dir()
    with tempfile.TemporaryDirectory(prefix="listener-demo-") as work:
        settings = Settings(data_dir=Path(work), llm="heuristic", tts=tts)
        if models_dir is not None and Path(models_dir).is_dir():
            (Path(work) / "models").symlink_to(Path(models_dir).resolve(), target_is_directory=True)
        store = services.open_store(settings)
        try:
            for thread in threads:
                log(f"Making the digest and episode of {thread.name}…")
                digest_id, engine = _make_digest(store, settings, golden_dir, thread)
                site.digests.append(digest_id)
                if engine and engine not in site.voices:
                    site.voices.append(engine)
            app = create_app(settings, store=store, start_worker=False)
            env = app.state.ctx.templates.env
            env.filters["ago"] = env.filters["date"]  # "3 h ago" goes wrong once the pages are saved
            log("Saving the pages…")
            static = sorted(f"/static/{p.name}" for p in (HERE / "static").iterdir() if p.is_file())
            with TestClient(app, base_url=_ORIGIN) as client:
                found, redirects, site.missing = _crawl(client, (*SEEDS, *static))
                not_found = client.get("/digests/dg_not_in_the_demo").text
            shown = {store.ensure_token(services.DEVICE_TOKEN): _DEVICE_TOKEN_SHOWN,
                     store.ensure_token(services.FEED_TOKEN): _FEED_TOKEN_SHOWN,
                     str(Path(work).resolve()): _DATA_DIR_SHOWN, str(work): _DATA_DIR_SHOWN}
        finally:
            store.close()
    found = {key: _scrub(page, shown) for key, page in found.items()}
    not_found = _scrub(_Page("text/html", not_found.encode()), shown).body.decode()
    _write(site, found, redirects, not_found, base_path=base_path, repo_url=repo_url)
    return site


def _scrub(page: _Page, shown: dict[str, str]) -> _Page:
    """The page without the build's tokens and temporary folder (the tokens are of a throwaway
    database, but would look like secrets)."""
    if not (page.content_type.startswith("text/") or "json" in page.content_type):
        return page
    body = page.body
    for value, replacement in shown.items():
        body = body.replace(value.encode(), replacement.encode())
    return _Page(page.content_type, body)


# ------------------------------------------------------------------ content
def _make_digest(store, settings: Settings, golden_dir: Path, thread: DemoThread) -> tuple[str, str]:
    from listener import services
    from listener.pipeline.options import DigestOptions
    from listener.reddit.fixtures import load_fixture_file

    path = golden_dir / f"{thread.name}.thread"
    if not path.is_file():
        raise DemoSiteError(f"There's no golden thread {path}.")
    snapshot = services.import_capture(store, settings, load_fixture_file(path), source="file_import")
    options = DigestOptions(length=thread.length, style=thread.style)
    job = _run(store, settings, services.start_digest(store, snapshot.snapshot_id, options))
    digest_id = job.get("digest_id")
    if not digest_id:
        raise DemoSiteError(f"{thread.name}: the digest job didn't make a digest.")
    episode = store.latest_episode(digest_id)
    if episode is None:
        raise DemoSiteError(f"{thread.name}: no episode was made (the digest may be waiting for review).")
    return digest_id, episode.get("engine") or ""


def _run(store, settings: Settings, job_id: str) -> dict[str, Any]:
    """Run a queued job here, and the ones it queues in turn (its audio)."""
    from listener.jobs import JobRunner

    runner = JobRunner(store, settings)
    job = store.claim_job(job_id)
    if job is not None:
        runner.run(job)
    while (follow_up := store.claim_next_job()) is not None:
        runner.run(follow_up)
    row = store.get_job(job_id) or {}
    if row.get("status") != "done":
        raise DemoSiteError(f"Job {job_id} {row.get('status', 'vanished')}: {row.get('error') or ''}".strip())
    return row


# -------------------------------------------------------------------- crawl
def _crawl(client, seeds: tuple[str, ...]) -> tuple[dict[str, _Page], dict[str, str], list[str]]:
    """Every page and file the seeds lead to (by path and query), the redirects on the way, and
    the links that didn't load."""
    found: dict[str, _Page] = {}
    redirects: dict[str, str] = {}
    missing: list[str] = []
    queue, seen = deque(seeds), set(seeds)

    def follow(value: str, base: str) -> None:
        target = _app_link(value, base)
        if target is not None and target[0] not in seen and not _SKIP.search(target[0]):
            seen.add(target[0])
            queue.append(target[0])

    while queue:
        key = queue.popleft()
        client.cookies.clear()  # a redirect's message is for the next page only, not for whichever is saved next
        response = client.get(key, follow_redirects=False)
        if response.is_redirect:
            location = response.headers.get("location", "")
            target = _app_link(location, key)
            if target is not None:
                redirects[key] = target[0]
                follow(location, key)
            continue
        if response.status_code != 200:
            missing.append(f"{key}: {response.status_code}")
            continue
        page = _Page(response.headers.get("content-type", ""), response.content)
        found[key] = page
        if len(found) > 5000:
            raise DemoSiteError("The demo has over 5000 pages: something links in circles.")
        if page.is_html:
            for attr, raw in _ATTR.findall(page.body.decode("utf-8")):
                if attr != "action":
                    follow(html.unescape(raw), key)
    return found, redirects, missing


def _app_link(value: str, base: str) -> tuple[str, str] | None:
    """The app page or file a link points to (path and query) and its #fragment, or None if the
    link goes elsewhere or is just a fragment. `base` is the page it's on."""
    if not value or value.startswith("#") or _SCHEME.match(value):
        return None
    parts = urlsplit(urljoin(_ORIGIN + base, value))
    if parts.scheme not in ("http", "https") or parts.netloc not in _APP_HOSTS:
        return None
    path = parts.path or "/"
    query = "" if path.startswith("/static/") else parts.query  # ?v= only busts the browser's cache
    return (f"{path}?{query}" if query else path), parts.fragment


def target_path(key: str, is_html: bool) -> str:
    """Where a page or file goes in the copy, relative to its root. A page becomes index.html in
    a folder named like its path, and a query becomes part of the name (?view=script →
    view-script.html), because a static host ignores queries."""
    path, _, query = key.partition("?")
    path = path.strip("/")
    slug = "_".join(re.sub(r"[^A-Za-z0-9]+", "-", f"{k}-{v}").strip("-")
                    for k, v in parse_qsl(query, keep_blank_values=True))
    if is_html:
        name = f"{slug}.html" if slug else "index.html"
        return posixpath.join(path, name) if path else name
    if slug:
        stem, dot, ext = path.rpartition(".")
        return f"{stem}.{slug}.{ext}" if dot else f"{path}.{slug}"
    return path


# -------------------------------------------------------------------- write
def _prepare(out_dir: Path) -> None:
    """Empty a folder an earlier build wrote (keeping a .git checkout); refuse other folders with files."""
    if out_dir.exists():
        if not out_dir.is_dir():
            raise DemoSiteError(f"{out_dir} is a file, not a folder.")
        entries = [p for p in out_dir.iterdir() if p.name != ".git"]
        if entries and not any((out_dir / name).exists() for name in (MARKER, *LEGACY_MARKERS)):
            raise DemoSiteError(f"{out_dir} has files in it. Choose a new folder, or one an earlier demo build wrote.")
        for entry in entries:
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry)
            else:
                entry.unlink()
    out_dir.mkdir(parents=True, exist_ok=True)


def _write(site: DemoSite, found: dict[str, _Page], redirects: dict[str, str], not_found: str, *,
           base_path: str, repo_url: str) -> None:
    targets = {key: target_path(key, page.is_html) for key, page in found.items()}
    for key, destination in redirects.items():
        hops = 0
        while destination in redirects and hops < 10:
            destination, hops = redirects[destination], hops + 1
        if destination in targets:
            targets[key] = targets[destination]  # links to a redirect go straight to where it leads
    for key, page in found.items():
        dest = site.out_dir / targets[key]
        dest.parent.mkdir(parents=True, exist_ok=True)
        if page.is_html:
            dest.write_text(rewrite_page(page.body.decode("utf-8"), key, targets[key], targets, repo_url),
                            encoding="utf-8")
            site.pages += 1
        else:
            body = page.body
            if key == "/static/player.js":  # its lock-screen artwork is an absolute path
                body = body.replace(b'"/static/cover.png"',
                                    b'new URL("cover.png", document.querySelector(\'script[src*="player.js"]\').src).href')
            dest.write_bytes(body)
            site.files += 1
        site.size += dest.stat().st_size
    static = site.out_dir / "static"
    static.mkdir(exist_ok=True)
    (static / "demo.css").write_text(DEMO_CSS, encoding="utf-8")
    (static / "demo.js").write_text(DEMO_JS.replace("{repo}", repo_url), encoding="utf-8")
    # GitHub Pages serves 404.html for any missing path, so its links start from <base>.
    page_404 = rewrite_page(not_found, "/", "404.html", targets, repo_url)
    base = "/" + base_path.strip("/") + "/" if base_path.strip("/") else "/"
    page_404 = page_404.replace("<head>", f'<head>\n  <base href="{html.escape(base, quote=True)}">', 1)
    (site.out_dir / "404.html").write_text(page_404, encoding="utf-8")
    (site.out_dir / ".nojekyll").write_text("", encoding="utf-8")  # serve the files as they are
    (site.out_dir / MARKER).write_text("Written by `listener demo-site`. A rebuild empties this folder.\n",
                                       encoding="utf-8")


def rewrite_page(text: str, key: str, target: str, targets: dict[str, str], repo_url: str = REPO_URL) -> str:
    """One saved page: relative links, server calls turned off, and the demo's note and script.
    `key` is the page's path (and query) in the app, `target` its file in the copy."""
    here = posixpath.dirname(target) or "."
    root = posixpath.relpath(".", here)
    prefix = "" if root == "." else root + "/"

    def link(match: re.Match[str]) -> str:
        attr, value = match.group(1), html.unescape(match.group(2))
        if attr == "action":
            return 'action="#" data-demo-off=""'
        reddit = _REDDIT.match(value)
        if reddit and _REDDIT_PAGE.match(reddit.group("path") or ""):
            return f'{attr}="#" data-demo-off="reddit"'  # the threads are made up
        app = _app_link(value, key)
        if app is None:
            return match.group(0)
        path, fragment = app
        if path not in targets:
            return f'{attr}="#" data-demo-off=""'
        rel = posixpath.relpath(targets[path], here) + (f"#{fragment}" if fragment else "")
        return f'{attr}="{html.escape(rel, quote=True)}"'

    text = re.sub(r'\s*<link rel="manifest"[^>]*>', "", text)
    text = _SERVER_DATA.sub("", text)
    text = _ATTR.sub(link, text)
    # Before the app's own scripts, so its handlers come first.
    assets = (f'<link rel="stylesheet" href="{prefix}static/demo.css">\n  '
              f'<script src="{prefix}static/demo.js"></script>\n  ')
    marker = "<script " if "<script " in text else "</head>"
    text = text.replace(marker, assets + marker, 1)
    note = DEMO_NOTE.replace("{repo}", html.escape(repo_url, quote=True))
    return re.sub(r"(<main\b[^>]*>)", lambda m: m.group(1) + note, text, count=1)


DEMO_NOTE = """
  <div class="notice demo-note" role="note">
    <p><strong>This is a demo</strong> with made-up threads: read the digests and play the episodes. To capture
      real threads and make your own, run Forum Listener on your computer.
      <a href="{repo}#quick-start">How to run it</a> · <a href="{repo}/releases/latest">Android app</a></p>
  </div>"""

DEMO_CSS = """/* The read-only demo: its note on each page, and the message for what needs the server. */
.demo-note { border-color: var(--accent); background: var(--accent-weak); }
.demo-toast {
  position: fixed; left: 50%; bottom: 1.25rem; transform: translateX(-50%); z-index: 50;
  width: max-content; max-width: calc(100vw - 2rem); padding: 0.7rem 1rem; border-radius: var(--radius);
  background: var(--fg); color: var(--bg); box-shadow: 0 6px 24px rgba(0, 0, 0, 0.25);
}
.demo-toast a { color: inherit; font-weight: 600; }
.demo-toast[hidden] { display: none; }
"""

DEMO_JS = """/* The read-only demo: what needs the server says so, instead of failing. */
"use strict";

(() => {
  const HOW = "{repo}#quick-start";
  const MESSAGES = {
    "": "This is a read-only demo, so this needs your own copy of Forum Listener.",
    reddit: "The threads in this demo are made up, so there's no Reddit page to open.",
  };
  let toast = null;
  let timer = 0;

  function say(kind) {
    if (!toast) {
      toast = document.createElement("div");
      toast.className = "demo-toast";
      toast.setAttribute("role", "status");
      document.body.append(toast);
    }
    toast.replaceChildren(MESSAGES[kind] || MESSAGES[""]);
    if (kind !== "reddit") {
      const how = document.createElement("a");
      how.href = HOW;
      how.textContent = "How to run it";
      toast.append(" ", how);
    }
    toast.hidden = false;
    clearTimeout(timer);
    timer = setTimeout(() => { toast.hidden = true; }, 6000);
  }

  function stop(event, kind) {
    event.preventDefault();
    event.stopImmediatePropagation();
    say(kind);
  }

  // Capturing, so these run before the app's own handlers (confirmations, dialogs).
  document.addEventListener("click", (event) => {
    const off = event.target.closest("a[data-demo-off]");
    if (off) { stop(event, off.dataset.demoOff); return; }
    const button = event.target.closest("button, input");
    if (button && button.type === "submit" && button.form) stop(event, "");
  }, true);
  document.addEventListener("submit", (event) => stop(event, ""), true);

  // There's no server, so every call gets this answer; the scripts show its detail as the reason.
  window.fetch = () => Promise.resolve(new Response(JSON.stringify({ detail: MESSAGES[""] }),
    { status: 403, headers: { "Content-Type": "application/json" } }));
})();
"""
