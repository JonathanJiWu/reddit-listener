"""The `listener` command, run in-process against a temporary data folder."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from listener.cli import main

GOLDEN = Path(__file__).resolve().parents[1] / "evals" / "golden"


@pytest.fixture
def cli(settings, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)  # so no real .env is read
    return settings


def test_help_and_version(cli, capsys):
    assert main([]) == 2
    assert "digest" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        main(["--version"])
    assert "0.1.0" in capsys.readouterr().out


def test_import_reports_snapshots_and_errors(cli, capsys, tmp_path):
    assert main(["import", str(GOLDEN / "small_smoke.thread")]) == 0
    out = capsys.readouterr().out
    assert "sn_" in out and "9 comments" in out and "http://testserver/snapshots/sn_" in out
    assert main(["import", str(GOLDEN / "small_smoke.thread")]) == 0
    assert "(already imported)" in capsys.readouterr().out
    bad = tmp_path / "bad.json"
    bad.write_text("[1, 2, 3]")
    assert main(["import", str(bad)]) == 1
    assert "bad.json" in capsys.readouterr().err


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_digest_with_audio(cli, capsys, tmp_path):
    out = tmp_path / "out"
    code = main(["digest", str(GOLDEN / "small_smoke.thread"), "--length", "quick", "--engine", "heuristic",
                 "--out", str(out), "--quiet"])
    printed = capsys.readouterr().out
    assert code == 0, printed
    digest_id = next(w for w in printed.split() if w.startswith("dg_"))
    assert (out / f"{digest_id}.md").read_text().startswith("# Is it OK to store coffee beans")
    assert (out / f"{digest_id}.script.txt").read_text().strip()
    assert (out / f"{digest_id}.mp3").stat().st_size > 10_000
    assert "audio:" in printed and "http://testserver/digests/dg_" in printed


def test_digest_without_audio_from_a_snapshot_id(cli, capsys):
    main(["import", str(GOLDEN / "small_smoke.thread")])
    snapshot_id = next(w for w in capsys.readouterr().out.split() if w.startswith("sn_"))
    assert main(["digest", snapshot_id, "--no-audio", "--quiet"]) == 0
    assert "audio:" not in capsys.readouterr().out
    assert main(["digest", "sn_missing", "--quiet"]) == 1


def test_eval_command(cli, capsys, tmp_path):
    out = tmp_path / "eval"
    assert main(["eval", "small_smoke", "aita_car", "--out", str(out), "--quiet"]) == 0
    printed = capsys.readouterr().out
    assert "| aita_car |" in printed and "Full report" in printed
    summary = json.loads((out / "summary.json").read_text())
    assert set(summary["cases"]) == {"small_smoke", "aita_car"}
    # Comparing with itself: no changes. With a better baseline: a regression and a non-zero exit.
    assert main(["eval", "small_smoke", "--out", str(tmp_path / "again"), "--baseline", str(out / "summary.json"),
                 "--quiet"]) == 0
    assert "0 changes" in capsys.readouterr().out
    summary["cases"]["small_smoke"]["stance"] = -1
    better = tmp_path / "better.json"
    better.write_text(json.dumps(summary))
    assert main(["eval", "small_smoke", "--out", str(tmp_path / "third"), "--baseline", str(better), "--quiet"]) == 1
    assert "REGRESSION" in capsys.readouterr().out
    assert main(["eval", "no_such_thread"]) == 2


def test_tokens(cli, capsys):
    assert main(["token"]) == 0
    first = capsys.readouterr().out
    assert "Extension token:" in first and "http://testserver/feed/" in first
    assert main(["token", "--rotate", "device"]) == 0
    second = capsys.readouterr().out
    token = [line for line in first.splitlines() if line.startswith("Extension token")][0]
    assert token not in second
    assert first.splitlines()[-1] == second.splitlines()[-1]  # the feed URL didn't change


def test_a_database_from_a_newer_version_is_refused(cli, capsys):
    import sqlite3

    from listener.store import SCHEMA_VERSION

    assert main(["token"]) == 0
    conn = sqlite3.connect(cli.db_path)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    conn.close()
    capsys.readouterr()
    assert main(["token"]) == 1
    captured = capsys.readouterr()
    assert "newer version of Reddit Listener" in captured.err and "Extension token" not in captured.out


def test_tts_commands(cli, capsys, tmp_path):
    assert main(["tts", "voices", "--engine", "tone"]) == 0
    assert "tone-mid" in capsys.readouterr().out
    wav = tmp_path / "test.wav"
    assert main(["tts", "test", "--engine", "tone", "--out", str(wav)]) == 0
    assert wav.read_bytes()[:4] == b"RIFF"
    assert main(["tts", "test", "--engine", "tone", "--voice", "nope", "--out", str(wav)]) == 1
    assert main(["tts"]) == 2


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_doctor(cli, capsys):
    assert main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert "ffmpeg" in out and "offline engine" in out and "All good." in out


def test_env_file_is_read(settings, monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("LISTENER_PUBLIC_URL")
    (tmp_path / "custom.env").write_text("LISTENER_PUBLIC_URL=https://listener.example\n")
    assert main(["--env-file", "custom.env", "token"]) == 0
    assert "https://listener.example/feed/" in capsys.readouterr().out
    monkeypatch.delenv("LISTENER_PUBLIC_URL")  # load_dotenv set it in os.environ
