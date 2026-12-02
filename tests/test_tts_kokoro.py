"""Kokoro smoke test: one short sentence. Skipped unless the model files are downloaded.

Looks for the files in $LISTENER_DATA_DIR/models, then ./data/models, then the repository's
data/models (`listener tts setup` puts them there).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from listener.tts.kokoro import KokoroEngine  # noqa: E402


def _models_dir() -> Path | None:
    candidates = []
    if os.environ.get("LISTENER_DATA_DIR"):
        candidates.append(Path(os.environ["LISTENER_DATA_DIR"]).expanduser() / "models")
    candidates += [Path("data") / "models", ROOT / "data" / "models"]
    for candidate in candidates:
        if KokoroEngine.available(candidate):
            return candidate
    return None


MODELS_DIR = _models_dir()
pytestmark = pytest.mark.skipif(MODELS_DIR is None,
                                reason="Kokoro model files not found (run `listener tts setup`)")


@pytest.fixture(scope="module")
def engine():
    return KokoroEngine(MODELS_DIR)


def test_kokoro_speaks_a_sentence(engine):
    audio = engine.synthesize("Welcome to Reddit Listener, your daily thread digest.", "af_heart", 1.0)
    assert engine.loaded
    assert audio.dtype == np.float32 and audio.ndim == 1
    seconds = len(audio) / engine.sample_rate
    assert 1.5 < seconds < 8.0
    peak = float(np.max(np.abs(audio)))
    assert 0.01 < peak <= 1.0
    assert np.isfinite(audio).all()


def test_kokoro_voices_and_fingerprint(engine):
    voices = engine.voices()
    assert {"af_heart", "am_michael"} <= set(voices)
    assert set(engine.default_voices().values()) <= set(voices)
    fingerprint = engine.fingerprint()
    assert fingerprint.startswith("kokoro|model=kokoro-v1.0")
    assert "kokoro-onnx=" in fingerprint and "voices=voices-v1.0.bin:28214398" in fingerprint


def test_kokoro_nothing_to_say(engine):
    assert len(engine.synthesize("   ", "am_michael")) == 0
