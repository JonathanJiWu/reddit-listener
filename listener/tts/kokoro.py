"""Kokoro (82M parameters, Apache-2.0) via kokoro-onnx: free, local, runs on a CPU.

The ONNX model and the voice pack live in `models_dir` (normally `<data dir>/models`);
`listener tts setup` downloads them. The model is loaded on first use.
"""

from __future__ import annotations

import importlib.util
import os
import threading
from pathlib import Path

import numpy as np

from listener.tts.base import TTSEngine, TTSError, as_mono_float32, package_version

# Preferred first: full precision, then half precision, then the 8-bit quantized model.
MODEL_FILES = ("kokoro-v1.0.onnx", "kokoro-v1.0.fp16.onnx", "kokoro-v1.0.int8.onnx")
VOICES_FILE = "voices-v1.0.bin"
# Sizes of the files published with the model-files-v1.0 release, to tell a complete
# file from a truncated one.
KNOWN_SIZES = {
    "kokoro-v1.0.onnx": 325_532_387,
    "kokoro-v1.0.fp16.onnx": 177_464_787,
    "kokoro-v1.0.int8.onnx": 92_361_271,
    "voices-v1.0.bin": 28_214_398,
}
# Their SHA-256, which `listener tts setup` checks after a download and before reusing a file.
KNOWN_SHA256 = {
    "kokoro-v1.0.onnx": "7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5",
    "kokoro-v1.0.fp16.onnx": "c1610a859f3bdea01107e73e50100685af38fff88f5cd8e5c56df109ec880204",
    "kokoro-v1.0.int8.onnx": "6e742170d309016e5891a994e1ce1559c702a2ccd0075e67ef7157974f6406cb",
    "voices-v1.0.bin": "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d",
}
SAMPLE_RATE = 24000
SETUP_HINT = "Run `listener tts setup` to download them."


def file_is_complete(path: Path) -> bool:
    """True if the file exists and, when its published size is known, has that size."""
    try:
        size = path.stat().st_size
    except OSError:
        return False
    expected = KNOWN_SIZES.get(path.name)
    return size == expected if expected is not None else size > 0


def find_model(models_dir: Path) -> Path | None:
    """The model file KokoroEngine would load from `models_dir`, or None."""
    for name in MODEL_FILES:
        candidate = Path(models_dir) / name
        if file_is_complete(candidate):
            return candidate
    return None


def kokoro_installed() -> bool:
    return importlib.util.find_spec("kokoro_onnx") is not None


class KokoroEngine(TTSEngine):
    name = "kokoro"
    sample_rate = SAMPLE_RATE
    DEFAULT_VOICES = {"narrator": "af_heart", "host_a": "af_heart", "host_b": "am_michael"}

    def __init__(self, models_dir: str | os.PathLike[str], *, model_file: str | None = None,
                 lang: str | None = None):
        """`model_file` pins a model file name in `models_dir`; `lang` forces an espeak
        language (by default en-gb for British voices "b?_*", else en-us)."""
        self.models_dir = Path(models_dir).expanduser()
        self._model_file = model_file
        self._lang = lang
        self._lock = threading.RLock()
        self._kokoro = None
        self._loaded_model: Path | None = None
        self._voice_names: list[str] | None = None

    # Files ---------------------------------------------------------------------------

    @property
    def model_path(self) -> Path | None:
        """The model file in use once loaded, else the one that would be loaded."""
        if self._loaded_model is not None:
            return self._loaded_model
        if self._model_file:
            path = self.models_dir / self._model_file
            return path if path.is_file() else None
        return find_model(self.models_dir)

    @property
    def voices_path(self) -> Path:
        return self.models_dir / VOICES_FILE

    @classmethod
    def available(cls, models_dir: str | os.PathLike[str] | None) -> bool:
        """Model files present and kokoro-onnx importable (nothing is loaded)."""
        if models_dir is None:
            return False
        models_dir = Path(models_dir).expanduser()
        return (kokoro_installed() and find_model(models_dir) is not None
                and file_is_complete(models_dir / VOICES_FILE))

    def _missing_files_message(self) -> str:
        return (f"Kokoro model files not found in {self.models_dir} (need one of "
                f"{', '.join(MODEL_FILES)} plus {VOICES_FILE}). {SETUP_HINT}")

    # Loading -------------------------------------------------------------------------

    def load(self):
        """Load the model now (it is otherwise loaded on the first synthesis)."""
        with self._lock:
            if self._kokoro is not None:
                return self._kokoro
            model = self.model_path
            if model is None or not file_is_complete(self.voices_path):
                raise TTSError(self._missing_files_message())
            if not kokoro_installed():
                raise TTSError("kokoro-onnx is not installed. In the project folder, run "
                               "`pip install -e '.[kokoro]'` (or `pip install kokoro-onnx`).")
            try:
                from kokoro_onnx import Kokoro

                self._kokoro = Kokoro(str(model), str(self.voices_path))
            except Exception as exc:  # corrupt files, onnxruntime problems, espeak library missing
                raise TTSError(f"Could not load the Kokoro model {model.name}: {exc}. If the file is "
                               "damaged, delete it and run `listener tts setup` again.") from exc
            self._loaded_model = model  # keeps fingerprint() honest if other files appear later
            return self._kokoro

    @property
    def loaded(self) -> bool:
        return self._kokoro is not None

    # Voices --------------------------------------------------------------------------

    def voices(self) -> list[str]:
        with self._lock:
            if self._voice_names is None:
                if self._kokoro is not None:
                    self._voice_names = sorted(self._kokoro.get_voices())
                elif file_is_complete(self.voices_path):
                    # The voice pack is an .npz archive: list it without loading the model.
                    try:
                        with np.load(self.voices_path) as pack:
                            self._voice_names = sorted(pack.files)
                    except Exception as exc:
                        raise TTSError(f"Could not read {self.voices_path}: {exc}") from exc
                else:
                    raise TTSError(self._missing_files_message())
            return list(self._voice_names)

    def default_voices(self) -> dict[str, str]:
        return dict(self.DEFAULT_VOICES)

    def lang_for(self, voice: str) -> str:
        if self._lang:
            return self._lang
        return "en-gb" if voice.startswith("b") else "en-us"

    # Synthesis -----------------------------------------------------------------------

    def synthesize(self, text: str, voice: str | None = None, speed: float = 1.0) -> np.ndarray:
        text = (text or "").strip()
        voice = self.check_voice(voice)
        speed = self.check_speed(speed)
        if not text:
            return np.zeros(0, dtype=np.float32)
        kokoro = self.load()
        with self._lock:
            try:
                samples, rate = kokoro.create(text, voice=voice, speed=speed, lang=self.lang_for(voice))
            except ValueError as exc:
                if "phoneme" in str(exc).lower():  # nothing pronounceable, e.g. only punctuation
                    return np.zeros(0, dtype=np.float32)
                raise TTSError(f"Kokoro could not synthesize {text[:60]!r}: {exc}") from exc
            except Exception as exc:
                raise TTSError(f"Kokoro could not synthesize {text[:60]!r}: {exc}") from exc
        if rate != self.sample_rate:
            from listener.audio.wav import resample_linear

            samples = resample_linear(np.asarray(samples, dtype=np.float32), rate, self.sample_rate)
        return as_mono_float32(samples)

    def fingerprint(self) -> str:
        model = self.model_path
        voices = self.voices_path

        def describe(path: Path | None) -> str:
            if path is None:
                return "missing"
            try:
                return f"{path.name}:{path.stat().st_size}"
            except OSError:
                return f"{path.name}:missing"

        versions = ",".join(f"{pkg}={package_version(pkg)}"
                            for pkg in ("kokoro-onnx", "onnxruntime", "espeakng-loader", "phonemizer"))
        lang = self._lang or "auto"
        return f"kokoro|model={describe(model)}|voices={describe(voices)}|lang={lang}|{versions}"
