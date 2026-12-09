"""Free, local text-to-speech engines behind one interface.

    engine = get_engine("auto", models_dir)   # kokoro > espeak > tone
    samples = engine.synthesize("Hello.", engine.default_voices()["narrator"], 1.0)

Importing this package is cheap: Kokoro (onnxruntime) is only imported when its model is
first loaded.
"""

from __future__ import annotations

import os
from pathlib import Path

from listener.tts.base import TTSEngine, TTSError
from listener.tts.espeak import EspeakEngine, find_espeak
from listener.tts.kokoro import KokoroEngine, find_model, kokoro_installed
from listener.tts.tone import ToneEngine

__all__ = ["ENGINE_NAMES", "EspeakEngine", "KokoroEngine", "TTSEngine", "TTSError", "ToneEngine",
           "available_engines", "default_models_dir", "get_engine"]

ENGINE_NAMES = ("kokoro", "espeak", "tone")
_ALIASES = {"kokoro-onnx": "kokoro", "espeak-ng": "espeak", "test": "tone", "tones": "tone"}


def default_models_dir() -> Path:
    """`$LISTENER_DATA_DIR/models`, or `./data/models`."""
    return (Path(os.environ.get("LISTENER_DATA_DIR") or "./data").expanduser() / "models").absolute()


def _resolve_name(name: str | None) -> str:
    choice = (name or "auto").strip().lower()
    choice = _ALIASES.get(choice, choice)
    if choice != "auto" and choice not in ENGINE_NAMES:
        raise TTSError(f"Unknown TTS engine {name!r}; choose auto, {', '.join(ENGINE_NAMES)}")
    return choice


def get_engine(name: str = "auto", models_dir: str | os.PathLike[str] | None = None) -> TTSEngine:
    """Build an engine by name.

    "auto" picks Kokoro if its model files are in `models_dir`, else espeak-ng if it is
    installed, else the tone generator. Asking for "kokoro" by name always returns a
    KokoroEngine; if its files are missing, the first synthesis raises a TTSError that
    says to run `listener tts setup`.
    """
    choice = _resolve_name(name)
    models_dir = Path(models_dir).expanduser() if models_dir is not None else default_models_dir()
    if choice == "auto":
        if KokoroEngine.available(models_dir):
            return KokoroEngine(models_dir)
        if find_espeak():
            return EspeakEngine()
        return ToneEngine()
    if choice == "kokoro":
        return KokoroEngine(models_dir)
    if choice == "espeak":
        return EspeakEngine()
    return ToneEngine()


def available_engines(models_dir: str | os.PathLike[str] | None = None) -> list[dict]:
    """One entry per engine: name, available, detail, and auto (the one "auto" picks)."""
    models_dir = Path(models_dir).expanduser() if models_dir is not None else default_models_dir()
    rows = []

    model = find_model(models_dir)
    kokoro_ok = KokoroEngine.available(models_dir)
    if not kokoro_installed():
        detail = "kokoro-onnx is not installed: in the project folder, run pip install -e '.[kokoro]'"
    elif kokoro_ok and model is not None:
        size_mb = model.stat().st_size / 1_000_000
        detail = f"{model.name} ({size_mb:.0f} MB) in {models_dir}"
    elif model is not None:
        detail = f"voices-v1.0.bin is missing from {models_dir}: run `listener tts setup`"
    else:
        detail = f"no model files in {models_dir}: run `listener tts setup`"
    rows.append({"name": "kokoro", "available": kokoro_ok, "detail": detail})

    binary = find_espeak()
    if binary:
        try:
            version = EspeakEngine(binary).version()
        except TTSError:
            version = "unknown version"
        rows.append({"name": "espeak", "available": True, "detail": f"{version} ({binary})"})
    else:
        rows.append({"name": "espeak", "available": False,
                     "detail": "espeak-ng not found on PATH (e.g. apt install espeak-ng)"})

    rows.append({"name": "tone", "available": True,
                 "detail": "test tones instead of speech (for tests and as a last resort)"})

    auto = "kokoro" if kokoro_ok else "espeak" if binary else "tone"
    for row in rows:
        row["auto"] = row["name"] == auto
    return rows
