"""TTS engines (tone, espeak, Kokoro file handling), engine selection, model download, WAV parsing."""

from __future__ import annotations

import hashlib
import http.server
import os
import re
import stat
import struct
import sys
import textwrap
import threading
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from listener.audio.wav import parse_wav_bytes, read_wav, wav_bytes, write_wav  # noqa: E402
from listener.tts import (  # noqa: E402
    EspeakEngine,
    KokoroEngine,
    ToneEngine,
    TTSError,
    available_engines,
    default_models_dir,
    get_engine,
)
from listener.tts import espeak as espeak_module  # noqa: E402
from listener.tts import kokoro as kokoro_module  # noqa: E402
from listener.tts.base import as_mono_float32  # noqa: E402
from listener.tts.setup import QUALITIES, download_models, model_status  # noqa: E402


# --- ToneEngine ------------------------------------------------------------------------------

def test_tone_engine_basics():
    engine = ToneEngine()
    assert engine.name == "tone" and engine.sample_rate == 24000
    assert set(engine.default_voices()) == {"narrator", "host_a", "host_b"}
    assert all(v in engine.voices() for v in engine.default_voices().values())
    audio = engine.synthesize("Hello there, this is a test.", "tone-mid", 1.0)
    assert audio.dtype == np.float32 and audio.ndim == 1
    assert 0.05 < float(np.max(np.abs(audio))) <= 1.0


def test_tone_engine_is_deterministic():
    a = ToneEngine().synthesize("The same words every time.", "tone-high", 1.0)
    b = ToneEngine().synthesize("The same words every time.", "tone-high", 1.0)
    assert np.array_equal(a, b)
    c = ToneEngine().synthesize("Different words this time.", "tone-high", 1.0)
    assert not np.array_equal(a, c[: len(a)])
    assert ToneEngine().fingerprint() == ToneEngine().fingerprint() != ToneEngine(16000).fingerprint()


@pytest.mark.parametrize("speed", [0.5, 1.0, 1.5, 2.0])
def test_tone_engine_duration_is_150_wpm(speed):
    engine = ToneEngine()
    text = " ".join(["word"] * 25)
    audio = engine.synthesize(text, None, speed)
    expected = 25 * 60.0 / (150.0 * speed)
    assert abs(len(audio) / engine.sample_rate - expected) < 0.01
    assert engine.duration_for(text, speed) == pytest.approx(expected)


def test_tone_engine_word_count_and_blank_text():
    engine = ToneEngine()
    assert ToneEngine.word_count("It's a well-known fact, isn't it?") == 7  # "well-known" is two
    assert len(engine.synthesize("", None)) == 0
    assert len(engine.synthesize("  ... !!! ", None)) == 0
    assert len(engine.synthesize("Ünïcödé wörds", None)) == 2 * engine.sample_rate * 60 // 150


def test_voice_and_speed_validation():
    engine = ToneEngine()
    assert engine.check_voice(None) == "tone-mid"
    assert engine.check_voice("") == "tone-mid"
    with pytest.raises(TTSError, match="Unknown tone voice"):
        engine.synthesize("hi", "af_heart")
    for bad in (0.4, 2.1, "fast", None, float("nan")):
        with pytest.raises(TTSError):
            engine.synthesize("hi", None, bad)
    assert engine.voice_for("host_b") == "tone-low"
    assert engine.voice_for("host_b", {"host_b": "tone-high"}) == "tone-high"
    assert engine.voice_for("host_b", {"host_b": ""}) == "tone-low"
    assert engine.voice_for("someone_else") == "tone-mid"


def test_as_mono_float32():
    stereo = np.stack([np.ones(100), -np.ones(100) * 0.5], axis=1)
    assert as_mono_float32(stereo).shape == (100,)
    assert as_mono_float32(stereo.T).shape == (100,)
    assert np.allclose(as_mono_float32(stereo), 0.25)
    weird = as_mono_float32([np.nan, np.inf, -np.inf, 3.0, -3.0, 0.5])
    assert weird.dtype == np.float32
    assert weird.tolist() == [0.0, 0.0, 0.0, 1.0, -1.0, 0.5]


# --- Engine selection --------------------------------------------------------------------------

@pytest.fixture
def no_espeak(monkeypatch, tmp_path):
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))


@pytest.fixture
def kokoro_package(monkeypatch):
    """Pretend kokoro-onnx is installed: these tests are about finding the model files."""
    monkeypatch.setattr("listener.tts.kokoro_installed", lambda: True)
    monkeypatch.setattr("listener.tts.kokoro.kokoro_installed", lambda: True)


def _fake_model_files(models_dir: Path, monkeypatch, *names: str, size: int = 16) -> None:
    models_dir.mkdir(parents=True, exist_ok=True)
    for name in names:
        monkeypatch.setitem(kokoro_module.KNOWN_SIZES, name, size)
        (models_dir / name).write_bytes(b"\0" * size)


def test_auto_falls_back_to_tone(tmp_path, no_espeak, kokoro_package):
    engine = get_engine("auto", tmp_path / "models")
    assert isinstance(engine, ToneEngine)
    rows = {row["name"]: row for row in available_engines(tmp_path / "models")}
    assert set(rows) == {"kokoro", "espeak", "tone"}
    for row in rows.values():
        assert set(row) == {"name", "available", "detail", "auto"}
    assert not rows["kokoro"]["available"] and "listener tts setup" in rows["kokoro"]["detail"]
    assert not rows["espeak"]["available"]
    assert rows["tone"]["available"] and rows["tone"]["auto"]
    assert [row["name"] for row in available_engines(tmp_path) if row["auto"]] == ["tone"]


def test_auto_prefers_kokoro_when_model_files_exist(tmp_path, monkeypatch, no_espeak, kokoro_package):
    models = tmp_path / "models"
    _fake_model_files(models, monkeypatch, "kokoro-v1.0.int8.onnx", "voices-v1.0.bin")
    engine = get_engine("auto", models)
    assert isinstance(engine, KokoroEngine) and not engine.loaded  # lazy: nothing loaded yet
    rows = {row["name"]: row for row in available_engines(models)}
    assert rows["kokoro"]["available"] and rows["kokoro"]["auto"]
    assert "kokoro-v1.0.int8.onnx" in rows["kokoro"]["detail"]


def test_model_without_voice_pack_is_not_available(tmp_path, monkeypatch, no_espeak, kokoro_package):
    models = tmp_path / "models"
    _fake_model_files(models, monkeypatch, "kokoro-v1.0.int8.onnx")
    assert not KokoroEngine.available(models)
    assert isinstance(get_engine("auto", models), ToneEngine)
    rows = {row["name"]: row for row in available_engines(models)}
    assert "voices-v1.0.bin is missing" in rows["kokoro"]["detail"]


def test_get_engine_by_name(tmp_path, no_espeak):
    assert isinstance(get_engine("tone"), ToneEngine)
    assert isinstance(get_engine("TONE"), ToneEngine)
    assert isinstance(get_engine("kokoro", tmp_path), KokoroEngine)  # even without files
    with pytest.raises(TTSError, match="espeak-ng is not installed"):
        get_engine("espeak")
    with pytest.raises(TTSError, match="Unknown TTS engine"):
        get_engine("festival")


def test_default_models_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("LISTENER_DATA_DIR", str(tmp_path / "somewhere"))
    assert default_models_dir() == tmp_path / "somewhere" / "models"
    monkeypatch.delenv("LISTENER_DATA_DIR")
    assert default_models_dir() == (Path.cwd() / "data" / "models")


# --- Kokoro file handling (no model needed) ----------------------------------------------------

def test_kokoro_missing_files_message(tmp_path):
    engine = KokoroEngine(tmp_path / "nothing-here")
    assert engine.model_path is None
    with pytest.raises(TTSError, match=r"listener tts setup") as excinfo:
        engine.synthesize("Hello.", "af_heart")
    assert "kokoro-v1.0.onnx" in str(excinfo.value)
    with pytest.raises(TTSError, match=r"listener tts setup"):
        engine.load()
    assert engine.default_voices() == {"narrator": "af_heart", "host_a": "af_heart", "host_b": "am_michael"}
    assert "missing" in engine.fingerprint()


def test_kokoro_model_preference(tmp_path, monkeypatch):
    models = tmp_path / "models"
    _fake_model_files(models, monkeypatch, "kokoro-v1.0.int8.onnx", "voices-v1.0.bin")
    assert kokoro_module.find_model(models).name == "kokoro-v1.0.int8.onnx"
    _fake_model_files(models, monkeypatch, "kokoro-v1.0.fp16.onnx")
    assert kokoro_module.find_model(models).name == "kokoro-v1.0.fp16.onnx"
    _fake_model_files(models, monkeypatch, "kokoro-v1.0.onnx")
    assert kokoro_module.find_model(models).name == "kokoro-v1.0.onnx"
    # A truncated file (wrong size) is skipped.
    (models / "kokoro-v1.0.onnx").write_bytes(b"\0" * 3)
    assert kokoro_module.find_model(models).name == "kokoro-v1.0.fp16.onnx"
    engine = KokoroEngine(models)
    assert "model=kokoro-v1.0.fp16.onnx:16" in engine.fingerprint()
    assert "voices=voices-v1.0.bin:16" in engine.fingerprint()
    assert KokoroEngine(models, model_file="kokoro-v1.0.int8.onnx").model_path.name == "kokoro-v1.0.int8.onnx"


def test_kokoro_voices_are_read_without_loading_the_model(tmp_path, monkeypatch):
    models = tmp_path / "models"
    models.mkdir()
    pack = models / "voices-v1.0.bin"
    with open(pack, "wb") as fh:
        np.savez(fh, af_heart=np.zeros((2, 1, 256), np.float32), am_michael=np.zeros((2, 1, 256), np.float32),
                 bf_emma=np.zeros((2, 1, 256), np.float32))
    monkeypatch.setitem(kokoro_module.KNOWN_SIZES, "voices-v1.0.bin", pack.stat().st_size)
    engine = KokoroEngine(models)
    assert engine.voices() == ["af_heart", "am_michael", "bf_emma"]
    assert not engine.loaded
    assert engine.check_voice("am_michael") == "am_michael"
    with pytest.raises(TTSError, match="Unknown kokoro voice 'nope'"):
        engine.check_voice("nope")
    assert engine.lang_for("bf_emma") == "en-gb" and engine.lang_for("af_heart") == "en-us"
    assert KokoroEngine(models, lang="en-gb").lang_for("af_heart") == "en-gb"


def test_kokoro_corrupt_model_gives_clear_error(tmp_path, monkeypatch):
    pytest.importorskip("kokoro_onnx")
    models = tmp_path / "models"
    _fake_model_files(models, monkeypatch, "kokoro-v1.0.int8.onnx", "voices-v1.0.bin")
    with pytest.raises(TTSError, match="delete it and run `listener tts setup` again"):
        KokoroEngine(models).load()


# --- espeak ----------------------------------------------------------------------------------

FAKE_ESPEAK = textwrap.dedent('''\
    #!{python}
    import json, os, struct, sys
    args = sys.argv[1:]
    with open(os.environ["FAKE_ESPEAK_LOG"], "a") as log:
        log.write(json.dumps(args) + "\\n")
    if args == ["--version"]:
        print("eSpeak NG text-to-speech: 1.51  Data at: /usr/share/espeak-ng-data")
        sys.exit(0)
    if args == ["--voices"]:
        print("Pty Language       Age/Gender VoiceName          File                 Other Languages")
        print(" 5  en-us            --/M      English_(America)  gmw/en-US            (en 10)")
        print(" 2  en-gb            --/M      English_(Great_Britain) gmw/en          (en 2)")
        print(" 5  fr-fr            --/M      French_(France)    roa/fr               (fr 5)")
        sys.exit(0)
    text = sys.stdin.buffer.read().decode("utf-8")
    if "FAIL" in text:
        sys.stderr.write("boom\\n")
        sys.exit(1)
    rate = 22050
    n = int(rate * 0.05 * len(text.split()))
    data = struct.pack("<" + "h" * n, *([8000, -8000] * (n // 2) + [0] * (n % 2)))
    header = (b"RIFF" + struct.pack("<I", 0xFFFFFFFF) + b"WAVE" + b"fmt "
              + struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16)
              + b"data" + struct.pack("<I", 0xFFFFFFFF))  # streamed: no real sizes
    sys.stdout.buffer.write(header + data)
''')


@pytest.fixture
def fake_espeak(tmp_path, monkeypatch):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    script = bindir / "espeak-ng"
    script.write_text(FAKE_ESPEAK.format(python=sys.executable))
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "espeak.log"
    monkeypatch.setenv("PATH", str(bindir))
    monkeypatch.setenv("FAKE_ESPEAK_LOG", str(log))
    return log


def test_espeak_engine_with_fake_binary(fake_espeak, tmp_path):
    import json

    assert espeak_module.find_espeak().endswith("espeak-ng")
    engine = get_engine("auto", tmp_path / "no-models")
    assert isinstance(engine, EspeakEngine)
    assert engine.version().startswith("eSpeak NG")
    assert {"en-us", "en-gb", "fr-fr"} <= set(engine.voices())
    assert engine.check_voice("en-us+f3") == "en-us+f3"
    with pytest.raises(TTSError, match="Unknown espeak voice"):
        engine.check_voice("xx-yy")
    with pytest.raises(TTSError, match="Invalid espeak voice"):
        engine.check_voice("en-us; rm -rf /")
    audio = engine.synthesize("one two three four", "en-gb", 1.5)
    assert audio.dtype == np.float32
    assert len(audio) == int(22050 * 0.05 * 4)
    assert abs(float(np.max(audio)) - 8000 / 32768) < 1e-4
    calls = [json.loads(line) for line in fake_espeak.read_text().splitlines()]
    synth = [c for c in calls if "--stdout" in c][-1]
    assert synth[synth.index("-v") + 1] == "en-gb"
    assert synth[synth.index("-s") + 1] == str(round(165 * 1.5))
    assert "--stdin" in synth and "one two three four" not in " ".join(synth)  # text not in argv
    with pytest.raises(TTSError, match="boom"):
        engine.synthesize("FAIL please", None)
    assert len(engine.synthesize("   ", None)) == 0
    assert engine.fingerprint().startswith("espeak|eSpeak NG")
    rows = {row["name"]: row for row in available_engines(tmp_path / "no-models")}
    assert rows["espeak"]["available"] and rows["espeak"]["auto"]


@pytest.mark.skipif(espeak_module.find_espeak() is None, reason="espeak-ng is not installed")
def test_real_espeak():
    engine = EspeakEngine()
    audio = engine.synthesize("Hello from Reddit Listener.", None, 1.0)
    assert len(audio) > 0.5 * engine.sample_rate
    assert 0.01 < float(np.max(np.abs(audio))) <= 1.0


# --- WAV parsing -------------------------------------------------------------------------------

def _wav(payload: bytes, *, fmt: int = 1, channels: int = 1, rate: int = 16000, bits: int = 16,
         data_size: int | None = None, extensible: bool = False, extra_chunk: bool = False) -> bytes:
    block = channels * bits // 8
    if extensible:
        fmt_body = struct.pack("<HHIIHH", 0xFFFE, channels, rate, rate * block, block, bits)
        fmt_body += struct.pack("<HHI", 22, bits, 0) + struct.pack("<H", fmt) + b"\x00" * 14
    else:
        fmt_body = struct.pack("<HHIIHH", fmt, channels, rate, rate * block, block, bits)
    chunks = b"fmt " + struct.pack("<I", len(fmt_body)) + fmt_body
    if extra_chunk:
        chunks += b"LIST" + struct.pack("<I", 3) + b"abc\x00"  # odd size, padded
    size = len(payload) if data_size is None else data_size
    chunks += b"data" + struct.pack("<I", size) + payload
    return b"RIFF" + struct.pack("<I", 4 + len(chunks)) + b"WAVE" + chunks


def test_parse_wav_formats():
    ref = np.array([0.0, 0.5, -0.5, 0.25], dtype=np.float32)
    pcm16 = struct.pack("<4h", 0, 16384, -16384, 8192)
    samples, rate = parse_wav_bytes(_wav(pcm16))
    assert rate == 16000 and np.allclose(samples, ref)
    pcm8 = bytes([128, 192, 64, 160])
    assert np.allclose(parse_wav_bytes(_wav(pcm8, bits=8))[0], ref)
    pcm24 = b"".join(int(v * (1 << 23)).to_bytes(3, "little", signed=True) for v in ref)
    assert np.allclose(parse_wav_bytes(_wav(pcm24, bits=24))[0], ref)
    pcm32 = struct.pack("<4i", *(int(v * (1 << 31)) for v in ref))
    assert np.allclose(parse_wav_bytes(_wav(pcm32, bits=32))[0], ref)
    f32 = ref.astype("<f4").tobytes()
    assert np.allclose(parse_wav_bytes(_wav(f32, fmt=3, bits=32))[0], ref)
    f64 = ref.astype("<f8").tobytes()
    assert np.allclose(parse_wav_bytes(_wav(f64, fmt=3, bits=64))[0], ref)
    assert np.allclose(parse_wav_bytes(_wav(f32, fmt=3, bits=32, extensible=True))[0], ref)
    stereo = struct.pack("<4h", 16384, 0, -16384, -16384)
    assert np.allclose(parse_wav_bytes(_wav(stereo, channels=2))[0], [0.25, -0.5])


def test_parse_streamed_and_odd_wavs():
    pcm16 = struct.pack("<4h", 0, 16384, -16384, 8192)
    for size in (0, 0xFFFFFFFF, 0x7FFFFFFF):  # what espeak-ng writes to a pipe
        assert len(parse_wav_bytes(_wav(pcm16, data_size=size))[0]) == 4
    assert len(parse_wav_bytes(_wav(pcm16, extra_chunk=True))[0]) == 4
    assert len(parse_wav_bytes(_wav(pcm16 + b"\x01"))[0]) == 4  # a trailing half sample
    for bad in (b"", b"RIFF\0\0\0\0WAVX", b"RIFF\x04\x00\x00\x00WAVE"):
        with pytest.raises(ValueError):
            parse_wav_bytes(bad)


def test_wav_round_trip(tmp_path):
    audio = (0.5 * np.sin(np.linspace(0, 40, 2000))).astype(np.float32)
    path = tmp_path / "x" / "a.wav"
    write_wav(path, audio, 24000)
    back, rate = read_wav(path)
    assert rate == 24000 and np.max(np.abs(back - audio)) < 1e-4
    assert stat.S_IMODE(path.stat().st_mode) == 0o644
    assert parse_wav_bytes(wav_bytes(audio, 8000))[1] == 8000
    assert not [p for p in path.parent.iterdir() if p.name.startswith(".tmp-")]


# --- Model download --------------------------------------------------------------------------

class _FileServer:
    """A tiny HTTP server for the download tests, with HEAD and Range support."""

    def __init__(self, files: dict[str, bytes]):
        self.files = files
        self.requests: list[tuple[str, str, str | None]] = []
        self.honor_range = True
        self.truncate_after: int | None = None  # send only this many body bytes, then hang up
        server = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_HEAD(self):
                self._serve(head=True)

            def do_GET(self):
                self._serve(head=False)

            def _serve(self, head: bool):
                name = self.path.lstrip("/")
                rng = self.headers.get("Range")
                server.requests.append((self.command, name, rng))
                data = server.files.get(name)
                if data is None:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                start = 0
                if rng and server.honor_range and not head:
                    start = int(rng.split("=", 1)[1].split("-", 1)[0])
                    if start >= len(data):
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{len(data)}")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
                else:
                    self.send_response(200)
                body = data[start:]
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Content-Type", "application/octet-stream")
                self.end_headers()
                if head:
                    return
                if server.truncate_after is not None:
                    self.wfile.write(body[: server.truncate_after])
                    self.wfile.flush()
                    self.close_connection = True
                    return
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/"
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.02},
                                       daemon=True)
        self.thread.start()

    def gets(self) -> list[tuple[str, str | None]]:
        return [(name, rng) for method, name, rng in self.requests if method == "GET"]

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def file_server(monkeypatch):
    for var in ("http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(var, raising=False)
    files = {"kokoro-v1.0.int8.onnx": os.urandom(300_000), "voices-v1.0.bin": os.urandom(50_000),
             "kokoro-v1.0.fp16.onnx": os.urandom(1000)}
    server = _FileServer(files)
    yield server
    server.close()


def test_download_models(file_server, tmp_path):
    models = tmp_path / "models"
    calls = []
    paths = download_models(models, "small", lambda done, total, name: calls.append((done, total, name)),
                            base_url=file_server.url)
    assert [p.name for p in paths] == ["kokoro-v1.0.int8.onnx", "voices-v1.0.bin"]
    for path in paths:
        assert path.read_bytes() == file_server.files[path.name]
    assert not list(models.glob("*.part"))
    assert calls[-1] == (50_000, 50_000, "voices-v1.0.bin")
    model_calls = [c for c in calls if c[2] == "kokoro-v1.0.int8.onnx"]
    assert model_calls[0][0] == 0 and model_calls[-1] == (300_000, 300_000, "kokoro-v1.0.int8.onnx")
    assert [d for d, _, _ in model_calls] == sorted(d for d, _, _ in model_calls)

    # A second run downloads nothing.
    file_server.requests.clear()
    download_models(models, "small", base_url=file_server.url)
    assert file_server.gets() == []


def test_download_resumes_a_partial_file(file_server, tmp_path):
    models = tmp_path / "models"
    models.mkdir()
    data = file_server.files["kokoro-v1.0.int8.onnx"]
    (models / "kokoro-v1.0.int8.onnx.part").write_bytes(data[:123_456])
    download_models(models, "small", base_url=file_server.url)
    assert (models / "kokoro-v1.0.int8.onnx").read_bytes() == data
    assert ("kokoro-v1.0.int8.onnx", "bytes=123456-") in file_server.gets()


def test_download_restarts_when_the_server_ignores_range(file_server, tmp_path):
    models = tmp_path / "models"
    models.mkdir()
    data = file_server.files["kokoro-v1.0.int8.onnx"]
    (models / "kokoro-v1.0.int8.onnx.part").write_bytes(b"garbage")
    file_server.honor_range = False
    download_models(models, "small", base_url=file_server.url)
    assert (models / "kokoro-v1.0.int8.onnx").read_bytes() == data


def test_download_interrupted_then_resumed(file_server, tmp_path):
    models = tmp_path / "models"
    file_server.truncate_after = 100_000
    with pytest.raises(TTSError, match="Run setup again to resume"):
        download_models(models, "small", base_url=file_server.url)
    part = models / "kokoro-v1.0.int8.onnx.part"
    assert part.stat().st_size == 100_000
    assert not (models / "kokoro-v1.0.int8.onnx").exists()
    file_server.truncate_after = None
    download_models(models, "small", base_url=file_server.url)
    assert (models / "kokoro-v1.0.int8.onnx").read_bytes() == file_server.files["kokoro-v1.0.int8.onnx"]
    assert not part.exists()


def test_download_errors(file_server, tmp_path):
    with pytest.raises(TTSError, match="Unknown quality"):
        download_models(tmp_path, "ultra", base_url=file_server.url)
    with pytest.raises(TTSError, match="HTTP 404"):
        download_models(tmp_path / "m", "high", base_url=file_server.url)  # fp32 file not served
    assert set(QUALITIES) == {"small", "standard", "high"}


def test_download_replaces_a_file_of_the_wrong_size(file_server, tmp_path):
    models = tmp_path / "models"
    models.mkdir()
    (models / "voices-v1.0.bin").write_bytes(b"short")
    download_models(models, "standard", base_url=file_server.url)
    assert (models / "voices-v1.0.bin").read_bytes() == file_server.files["voices-v1.0.bin"]


def _checksums(files: dict[str, bytes]) -> dict[str, str]:
    return {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}


def test_download_checks_checksums(file_server, tmp_path):
    good = _checksums(file_server.files)
    models = tmp_path / "models"
    download_models(models, "small", base_url=file_server.url, checksums=good)
    assert (models / "kokoro-v1.0.int8.onnx").read_bytes() == file_server.files["kokoro-v1.0.int8.onnx"]

    # A download that doesn't match is deleted, and the message says to run setup again.
    other = tmp_path / "other"
    with pytest.raises(TTSError, match="damaged.*run setup again"):
        download_models(other, "small", base_url=file_server.url,
                        checksums={**good, "kokoro-v1.0.int8.onnx": "0" * 64})
    assert not list(other.glob("kokoro-v1.0.int8.onnx*"))


def test_download_replaces_a_damaged_file_of_the_right_size(file_server, tmp_path):
    models = tmp_path / "models"
    models.mkdir()
    data = file_server.files["voices-v1.0.bin"]
    (models / "voices-v1.0.bin").write_bytes(bytes(len(data)))  # the right size, but zeros
    download_models(models, "small", base_url=file_server.url, checksums=_checksums(file_server.files))
    assert (models / "voices-v1.0.bin").read_bytes() == data


def test_every_published_file_has_a_checksum():
    assert set(kokoro_module.KNOWN_SHA256) == set(kokoro_module.KNOWN_SIZES)
    assert all(re.fullmatch(r"[0-9a-f]{64}", value) for value in kokoro_module.KNOWN_SHA256.values())


def test_model_status(tmp_path, monkeypatch):
    models = tmp_path / "models"
    status = model_status(models)
    assert status["ready"] is False and status["model"] is None and status["voices"] is False
    assert [f["name"] for f in status["files"]] == ["kokoro-v1.0.onnx", "kokoro-v1.0.fp16.onnx",
                                                    "kokoro-v1.0.int8.onnx", "voices-v1.0.bin"]
    _fake_model_files(models, monkeypatch, "kokoro-v1.0.fp16.onnx", "voices-v1.0.bin")
    (models / "kokoro-v1.0.onnx.part").write_bytes(b"\0" * 5)
    status = model_status(models)
    assert status["ready"] is True
    assert status["model"] == "kokoro-v1.0.fp16.onnx" and status["quality"] == "standard"
    files = {f["name"]: f for f in status["files"]}
    assert files["kokoro-v1.0.onnx"]["partial_bytes"] == 5 and not files["kokoro-v1.0.onnx"]["present"]
    assert files["kokoro-v1.0.fp16.onnx"]["complete"] and files["kokoro-v1.0.fp16.onnx"]["size"] == 16
    assert files["voices-v1.0.bin"]["kind"] == "voices"
    assert files["kokoro-v1.0.int8.onnx"]["quality"] == "small"
