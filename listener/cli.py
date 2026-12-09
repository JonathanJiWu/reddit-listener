"""The `listener` command: run the web app, make digests from the terminal, run evals, set up voices.

    listener serve                        start the web app (http://127.0.0.1:8000)
    listener import FILE...               import capture files (or saved Reddit JSON, or .thread fixtures)
    listener digest FILE|SNAPSHOT_ID      make a digest (and audio) without the web app
    listener eval [NAME...]               score digests of the golden threads in evals/golden
    listener tts setup|voices|test        download the Kokoro voice model, list voices, try one
    listener doctor                       check ffmpeg, voices, the analysis engine and the data folder
    listener token [--rotate device|feed] show the extension token and the private feed URL
    listener demo-site FOLDER             build the read-only demo: static files, for GitHub Pages

Configuration comes from environment variables (see .env.example).
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import platform
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Any

from listener import __version__
from listener.config import Settings, get_settings, load_dotenv
from listener.store import SchemaError

LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")


def _err(message: str) -> None:
    print(message, file=sys.stderr)


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _with_engine(settings: Settings, engine: str | None) -> Settings:
    if not engine or engine == "auto":
        return settings
    return dataclasses.replace(settings, llm="anthropic" if engine == "claude" else engine)


# ------------------------------------------------------------------- serve
def cmd_serve(args: argparse.Namespace, settings: Settings) -> int:
    import uvicorn

    from listener.web import create_app

    if args.host not in LOCAL_HOSTS and not settings.ui_password:
        _err(f"Warning: listening on {args.host} without LISTENER_UI_PASSWORD, so anyone who can reach this "
             "machine can use the app. Set a password, or keep the default host (127.0.0.1).")
    shown = "localhost" if args.host in ("127.0.0.1", "::1") else args.host
    print(f"Reddit Listener {__version__}: http://{shown}:{args.port}  (data in {settings.data_dir})")
    uvicorn.run(create_app(settings), host=args.host, port=args.port, log_level=args.log_level)
    return 0


# ------------------------------------------------------------------ import
def _read_capture(path: Path) -> bytes | dict:
    if path.suffix == ".thread":  # the synthetic fixture format used by the golden set
        from listener.reddit.fixtures import load_fixture_file

        return load_fixture_file(path)
    return path.read_bytes()


def _import(store, settings: Settings, path: Path):
    from listener import services

    result = services.import_capture(store, settings, _read_capture(path), source="file_import")
    note = " (already imported)" if result.duplicate else ""
    print(f"{path}: {result.snapshot_id}  r/{result.subreddit} · {result.title} · "
          f"{result.comment_count} comments{note}")
    for warning in result.warnings:
        print(f"  note: {warning}")
    return result


def cmd_import(args: argparse.Namespace, settings: Settings) -> int:
    from listener import services
    from listener.reddit.capture import CaptureError

    store = services.open_store(settings)
    failed = 0
    try:
        for name in args.files:
            path = Path(name)
            try:
                result = _import(store, settings, path)
            except (OSError, CaptureError, ValueError) as exc:
                _err(f"{path}: {exc}")
                failed += 1
                continue
            print(f"  review it at {settings.public_url}/snapshots/{result.snapshot_id}")
    finally:
        store.close()
    return 1 if failed else 0


# ------------------------------------------------------------------ digest
def _follow_job(store, settings: Settings, job_id: str, *, quiet: bool = False) -> dict[str, Any]:
    """Run a queued job in this process (or follow it if the web app's worker took it first)."""
    from listener.jobs import JobRunner

    job = store.claim_job(job_id)
    thread = None
    if job is not None:
        thread = threading.Thread(target=JobRunner(store, settings).run, args=(job,), daemon=True)
        thread.start()
    elif not quiet:
        _err("The running web app picked up this job; following it.")
    last = ""
    try:
        while True:
            row = store.get_job(job_id) or {}
            line = f"{int(100 * (row.get('progress') or 0)):3d}%  {row.get('message') or ''}"
            if line != last and not quiet:
                _err(line)
                last = line
            finished = row.get("status") in ("done", "failed", "cancelled")
            if (thread is not None and not thread.is_alive()) or (thread is None and finished):
                break
            time.sleep(0.5)
    except KeyboardInterrupt:
        _err("Cancelling…")
        store.request_cancel(job_id)
        if thread is not None:
            thread.join(30)
    return store.get_job(job_id) or {}


def cmd_digest(args: argparse.Namespace, settings: Settings) -> int:
    from listener import services
    from listener.pipeline.options import DigestOptions
    from listener.pipeline.render import script_to_text, to_markdown
    from listener.reddit.capture import CaptureError

    settings = _with_engine(settings, args.engine)
    if args.max_cost is not None:
        settings = dataclasses.replace(settings, max_cost_usd=args.max_cost)
    store = services.open_store(settings)
    try:
        source = Path(args.source)
        if source.exists():
            try:
                snapshot_id = _import(store, settings, source).snapshot_id
            except (OSError, CaptureError, ValueError) as exc:
                _err(f"{source}: {exc}")
                return 1
        elif store.get_snapshot(args.source):
            snapshot_id = args.source
        else:
            _err(f"{args.source} is neither a file nor a snapshot id (sn_…). Import a capture first.")
            return 1
        options = DigestOptions(length=args.length, style=args.style, names=args.names, focus=args.focus,
                                coverage="all" if args.all_comments else "top", make_audio=not args.no_audio,
                                review_gate="auto_hold")
        engine = "Claude" if settings.engine_name() == "anthropic" else "the offline engine"
        print(f"Making a {args.length} digest with {engine}…")
        job = _follow_job(store, settings, services.start_digest(store, snapshot_id, options), quiet=args.quiet)
        if job.get("status") != "done":
            _err(f"Digest {job.get('status', 'failed')}: {job.get('error') or job.get('message') or ''}")
            return 1
        digest_id = job["digest_id"]
        meta, doc = services.load_digest(store, digest_id)
        result = job.get("result") or {}
        print(f"Digest {digest_id} ({meta['status']}): {settings.public_url}/digests/{digest_id}")
        if doc.verification:
            print(f"  {doc.verification.summary}")
        episode = store.latest_episode(digest_id)
        if episode:
            print(f"  audio: {episode['audio_path']}  ({episode['duration_s'] / 60:.1f} min)")
        elif result.get("held"):
            print("  audio held for review: open the digest, check the flagged sentences and approve it.")
        if doc.cost.usd:
            print(f"  cost: ${doc.cost.usd:.2f}")
        if args.out:
            out = Path(args.out)
            out.mkdir(parents=True, exist_ok=True)
            (out / f"{digest_id}.md").write_text(to_markdown(doc), encoding="utf-8")
            (out / f"{digest_id}.script.txt").write_text(script_to_text(doc), encoding="utf-8")
            if episode:
                shutil.copyfile(episode["audio_path"], out / f"{digest_id}.mp3")
            print(f"  saved to {out}")
        return 0
    finally:
        store.close()


# -------------------------------------------------------------------- eval
def cmd_eval(args: argparse.Namespace, settings: Settings) -> int:
    from listener.artifacts import ArtifactCache
    from listener.evals import compare, format_report, golden_names, load_case, run_evals
    from listener.llm.heuristic import HeuristicEngine
    from listener.pipeline.options import DigestOptions
    from listener.pipeline.runner import estimate_cost
    from listener.util import iso

    golden = Path(args.golden) if args.golden else None
    names = args.names or golden_names(golden)
    unknown = sorted(set(names) - set(golden_names(golden)))
    if unknown:
        _err(f"Unknown golden threads: {', '.join(unknown)}")
        return 2
    options = DigestOptions(length=args.length, make_audio=False)
    cache = None
    if args.engine == "claude":
        settings = _with_engine(settings, "claude")
        if not settings.anthropic_api_key:
            _err("`--engine claude` needs ANTHROPIC_API_KEY.")
            return 2
        from listener.llm.claude import ClaudeEngine

        engine = ClaudeEngine(settings)
        usd = sum(estimate_cost(load_case(n, golden)[0], options, model=settings.model_for("extract"))["usd"]
                  for n in names)
        print(f"Running {len(names)} threads through Claude costs roughly ${usd:.2f} (cached stages are free).")
        if not args.yes and sys.stdin.isatty() and input("Continue? [y/N] ").strip().lower() not in ("y", "yes"):
            return 1
        if not args.no_cache:
            cache = ArtifactCache(settings.artifacts_dir)
    else:
        engine = HeuristicEngine()
    out = Path(args.out) if args.out else settings.data_dir / "evals" / iso().replace(":", "").replace("-", "")
    report = run_evals(engine, names=names, options=options, golden_dir=golden, out_dir=out, cache=cache,
                       max_cost_usd=settings.max_cost_usd, progress=None if args.quiet else print)
    if not args.quiet:
        print()
    text = format_report(report)
    table = text.split("\n## ", 1)[0]
    print(table.rstrip())
    print(f"\nFull report: {out / 'summary.md'}")
    code = 0 if report.passed else 1
    if not report.passed:
        for failure in report.gate_failures() + [f"{c.name}: {f}" for c in report.cases for f in c.gate_failures()]:
            print(f"GATE: {failure}")
    if args.baseline:
        baseline = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
        changes, regressions = compare(report.to_json(), baseline)
        print(f"\nCompared with {args.baseline}: {len(changes)} changes, {len(regressions)} faithfulness regressions")
        for line in changes:
            print(("  REGRESSION " if line in regressions else "  ") + line)
        if regressions:
            code = 1
    return code


# --------------------------------------------------------------------- tts
def cmd_tts_setup(args: argparse.Namespace, settings: Settings) -> int:
    from listener.tts.base import TTSError
    from listener.tts.setup import download_models, model_status

    last = [0.0]

    def progress(done: int, total: int, name: str) -> None:
        now = time.monotonic()
        if now - last[0] < 0.5 and done != total:
            return
        last[0] = now
        size = f"{done / 1e6:.0f} / {total / 1e6:.0f} MB" if total else f"{done / 1e6:.0f} MB"
        print(f"\r{name}: {size}   ", end="", file=sys.stderr, flush=True)

    print(f"Downloading the Kokoro voice model ({args.quality}) to {settings.models_dir}")
    try:
        paths = download_models(settings.models_dir, args.quality, progress)
    except TTSError as exc:
        _err(f"\n{exc}")
        return 1
    _err("")
    for path in paths:
        print(f"  {path} ({path.stat().st_size / 1e6:.0f} MB)")
    status = model_status(settings.models_dir)
    print("Ready." if status["ready"] else "The files are there but the model isn't usable yet; run `listener doctor`.")
    return 0 if status["ready"] else 1


def cmd_tts_voices(args: argparse.Namespace, settings: Settings) -> int:
    from listener.tts import get_engine

    engine = get_engine(args.engine or settings.tts, settings.models_dir)
    defaults = engine.default_voices()
    print(f"{engine.name} voices (defaults: {', '.join(f'{k}={v}' for k, v in defaults.items())}):")
    for voice in engine.voices():
        print(f"  {voice}")
    return 0


def cmd_tts_test(args: argparse.Namespace, settings: Settings) -> int:
    from listener.audio.wav import write_wav
    from listener.tts import get_engine
    from listener.tts.base import TTSError

    engine = get_engine(args.engine or settings.tts, settings.models_dir)
    text = args.text or "This is Reddit Listener. If you can hear this clearly, the voice is working."
    try:
        # An explicit --voice must exist; the configured voice is used only if this engine has it.
        voice = engine.check_voice(args.voice or (settings.voice if settings.voice in engine.voices() else None))
        started = time.monotonic()
        samples = engine.synthesize(text, voice, settings.speed)
    except TTSError as exc:
        _err(str(exc))
        return 1
    out = Path(args.out)
    write_wav(out, samples, engine.sample_rate)
    seconds = len(samples) / engine.sample_rate
    print(f"{engine.name} / {voice}: {seconds:.1f} s of audio in {time.monotonic() - started:.1f} s → {out}")
    return 0


# ------------------------------------------------------------------ doctor
def cmd_doctor(args: argparse.Namespace, settings: Settings) -> int:
    from listener.tts import available_engines
    from listener.tts.setup import model_status

    problems = 0

    def row(ok: bool | None, label: str, detail: str) -> None:
        mark = {True: "ok ", False: "!! ", None: " - "}[ok]
        print(f"{mark} {label:<16} {detail}")

    row(True, "version", f"reddit-listener {__version__}, Python {platform.python_version()}")
    try:
        settings.ensure_dirs()
        probe = settings.data_dir / ".write-test"
        probe.write_text("ok")
        probe.unlink()
        row(True, "data folder", str(settings.data_dir))
    except OSError as exc:
        problems += 1
        row(False, "data folder", f"{settings.data_dir} isn't writable: {exc}")
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        row(True, "ffmpeg", ffmpeg)
    else:
        problems += 1
        row(False, "ffmpeg", "not found: install it to make audio (apt install ffmpeg / brew install ffmpeg)")
    # Any one voice engine is enough; * marks the one digests will use.
    for engine in available_engines(settings.models_dir):
        chosen = engine["auto"] if settings.tts == "auto" else engine["name"] == settings.tts
        label = f"voice: {engine['name']}" + (" *" if chosen else "")
        row(True if engine["available"] and engine["name"] != "tone" else None, label, engine["detail"])
    if not model_status(settings.models_dir)["ready"]:
        print("    For natural speech, run `listener tts setup` (a free download of about 200 MB).")
    if settings.engine_name() == "anthropic":
        row(bool(settings.anthropic_api_key), "analysis", "Claude" + ("" if settings.anthropic_api_key else
                                                                     ": ANTHROPIC_API_KEY is missing"))
        problems += 0 if settings.anthropic_api_key else 1
    else:
        row(None, "analysis", "offline engine (set ANTHROPIC_API_KEY for much better digests)")
    row(None, "public URL", settings.public_url)
    row(None, "password", "set" if settings.ui_password else "not set (fine on 127.0.0.1)")
    try:
        from listener import services

        store = services.open_store(settings)
        try:
            jobs = len(store.list_jobs(active_only=True))
            threads, digests = len(store.list_threads()), len(store.list_digests(limit=100_000))
            row(True, "library", f"{_plural(threads, 'thread')}, {_plural(digests, 'digest')}, "
                                 f"{_plural(jobs, 'job')} waiting or running (database version "
                                 f"{store.schema_version})")
        finally:
            store.close()
    except Exception as exc:  # noqa: BLE001 - report anything that stops the database from opening
        problems += 1
        row(False, "library", f"the database didn't open: {exc}")
    print("\nAll good." if not problems else f"\n{problems} problem{'s' if problems > 1 else ''} to fix.")
    return 1 if problems else 0


# ------------------------------------------------------------------- token
def cmd_token(args: argparse.Namespace, settings: Settings) -> int:
    from listener import services

    store = services.open_store(settings)
    try:
        if args.rotate:
            store.rotate_token(services.DEVICE_TOKEN if args.rotate == "device" else services.FEED_TOKEN)
            print(f"Rotated the {args.rotate} token. Anything using the old one stops working.")
        device = store.ensure_token(services.DEVICE_TOKEN)
        feed = store.ensure_token(services.FEED_TOKEN)
    finally:
        store.close()
    print(f"Extension token:  {device}")
    print(f"Private feed URL: {settings.public_url}/feed/{feed}.xml")
    return 0


# -------------------------------------------------------------------- demo
def cmd_demo_site(args: argparse.Namespace, settings: Settings) -> int:
    from listener.demo_site import DemoSiteError, build_demo_site

    models = Path(args.voice_models).expanduser() if args.voice_models else settings.models_dir
    try:
        site = build_demo_site(Path(args.out), golden_dir=Path(args.golden) if args.golden else None,
                               models_dir=models, tts=args.tts, base_path=args.base_path,
                               log=(lambda _msg: None) if args.quiet else print)
    except DemoSiteError as exc:
        _err(str(exc))
        return 1
    for problem in site.missing:
        _err(f"A link didn't load: {problem}")
    voices = ", ".join(site.voices) or "no voice"
    print(f"Wrote {_plural(site.pages, 'page')} and {_plural(site.files, 'file')} ({site.size / 1e6:.1f} MB) "
          f"to {site.out_dir}: {_plural(len(site.digests), 'digest')}, spoken with {voices}.")
    return 1 if site.missing else 0


# ------------------------------------------------------------------ parser
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="listener", description="Reddit threads as digests and podcast episodes.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--env-file", default=".env", help="read settings from this file if it exists (default .env)")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    p = sub.add_parser("serve", help="start the web app")
    p.add_argument("--host", default="127.0.0.1", help="interface to listen on (default 127.0.0.1, this machine only)")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--log-level", default="info", choices=["critical", "error", "warning", "info", "debug"])
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("import", help="import capture files, saved Reddit JSON or .thread fixtures")
    p.add_argument("files", nargs="+", metavar="FILE")
    p.set_defaults(func=cmd_import)

    p = sub.add_parser("digest", help="make a digest (and audio) without the web app")
    p.add_argument("source", metavar="FILE|SNAPSHOT_ID")
    p.add_argument("--length", default="standard", choices=["quick", "standard", "deep"])
    p.add_argument("--style", default="narrator", choices=["narrator", "two_hosts"])
    p.add_argument("--names", default="main", choices=["roles", "main", "always"],
                   help="who is named in the audio (default: the main participants)")
    p.add_argument("--focus", help="what to focus on, e.g. 'the legal questions'")
    p.add_argument("--all-comments", action="store_true", help="analyze every comment, not just the top 2,000")
    p.add_argument("--engine", choices=["auto", "claude", "heuristic"], default="auto")
    p.add_argument("--max-cost", type=float, help="stop if the analysis would cost more than this (USD)")
    p.add_argument("--no-audio", action="store_true", help="skip the audio")
    p.add_argument("--out", help="also save the digest, script and audio to this folder")
    p.add_argument("--quiet", action="store_true", help="don't print progress")
    p.set_defaults(func=cmd_digest)

    p = sub.add_parser("eval", help="score digests of the golden threads")
    p.add_argument("names", nargs="*", metavar="NAME", help="golden threads to run (default: all)")
    p.add_argument("--engine", choices=["heuristic", "claude"], default="heuristic")
    p.add_argument("--length", default="standard", choices=["quick", "standard", "deep"])
    p.add_argument("--golden", help="folder with the golden threads (default evals/golden)")
    p.add_argument("--out", help="folder for the outputs (default data/evals/<time>)")
    p.add_argument("--baseline", help="a previous summary.json to compare with")
    p.add_argument("--no-cache", action="store_true", help="don't reuse cached Claude results")
    p.add_argument("--yes", action="store_true", help="don't ask before spending money")
    p.add_argument("--quiet", action="store_true")
    p.set_defaults(func=cmd_eval)

    tts = sub.add_parser("tts", help="voices: setup, voices, test")
    tsub = tts.add_subparsers(dest="tts_command", metavar="ACTION")
    p = tsub.add_parser("setup", help="download the free Kokoro voice model")
    p.add_argument("--quality", default="standard", choices=["small", "standard", "high"],
                   help="small 92 MB, standard 177 MB (default), high 326 MB; plus 28 MB of voices")
    p.set_defaults(func=cmd_tts_setup)
    p = tsub.add_parser("voices", help="list the voices")
    p.add_argument("--engine", choices=["auto", "kokoro", "espeak", "tone"])
    p.set_defaults(func=cmd_tts_voices)
    p = tsub.add_parser("test", help="speak a sentence into a WAV file")
    p.add_argument("--engine", choices=["auto", "kokoro", "espeak", "tone"])
    p.add_argument("--voice")
    p.add_argument("--text")
    p.add_argument("--out", default="voice-test.wav")
    p.set_defaults(func=cmd_tts_test)
    tts.set_defaults(func=lambda args, settings: (tts.print_help(), 2)[1])

    p = sub.add_parser("doctor", help="check that everything is set up")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("token", help="show the extension token and the private feed URL")
    p.add_argument("--rotate", choices=["device", "feed"], help="replace a token (the old one stops working)")
    p.set_defaults(func=cmd_token)

    p = sub.add_parser("demo-site", help="build the read-only demo: static files, for GitHub Pages")
    p.add_argument("out", metavar="FOLDER", help="where to write it: a new folder, or one an earlier build wrote")
    p.add_argument("--base-path", default="/", help="where it's served from, e.g. /reddit-listener/ (default /)")
    p.add_argument("--tts", default="auto", choices=["auto", "kokoro", "espeak", "tone"])
    p.add_argument("--voice-models", help="folder with the Kokoro files (default: the data folder's models)")
    p.add_argument("--golden", help="folder with the golden threads (default evals/golden)")
    p.add_argument("--quiet", action="store_true")
    p.set_defaults(func=cmd_demo_site)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 2
    load_dotenv(Path(args.env_file))
    settings = get_settings()
    try:
        return int(args.func(args, settings) or 0)
    except SchemaError as exc:  # the data folder is from a newer version, or couldn't be upgraded
        _err(str(exc))
        return 1
    except KeyboardInterrupt:
        return 130
