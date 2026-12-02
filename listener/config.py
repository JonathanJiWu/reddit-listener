"""Settings, read from environment variables (and an optional `.env` file)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

STAGES = ("EXTRACT", "CONSOLIDATE", "WRITE", "JUDGE")


def parse_dotenv(text: str) -> dict[str, str]:
    """Parse the simple KEY=value format used by `.env` files."""
    out: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        if key:
            out[key] = value
    return out


def load_dotenv(path: Path | None = None) -> bool:
    """Load `.env` into the environment without overriding variables that are already set."""
    path = path or Path.cwd() / ".env"
    if not path.is_file():
        return False
    for key, value in parse_dotenv(path.read_text(encoding="utf-8")).items():
        os.environ.setdefault(key, value)
    return True


def _float(value: str | None, default: float) -> float:
    try:
        return float(value) if value not in (None, "") else default
    except ValueError:
        return default


def _int(value: str | None, default: int) -> int:
    try:
        return int(value) if value not in (None, "") else default
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    public_url: str = "http://localhost:8000"
    llm: str = "auto"  # auto | anthropic | heuristic
    anthropic_api_key: str | None = None
    model: str | None = None
    stage_models: dict[str, str] = field(default_factory=dict)
    tts: str = "auto"  # auto | kokoro | espeak | tone
    voice: str = "af_heart"
    voice_b: str = "am_michael"
    speed: float = 1.0
    ui_password: str | None = None
    concurrency: int = 4
    max_cost_usd: float = 5.0

    @property
    def db_path(self) -> Path:
        return self.data_dir / "listener.sqlite3"

    @property
    def artifacts_dir(self) -> Path:
        return self.data_dir / "artifacts"

    @property
    def captures_dir(self) -> Path:
        return self.data_dir / "captures"

    @property
    def snapshots_dir(self) -> Path:
        return self.data_dir / "snapshots"

    @property
    def media_dir(self) -> Path:
        return self.data_dir / "media"

    @property
    def models_dir(self) -> Path:
        return self.data_dir / "models"

    @property
    def tts_cache_dir(self) -> Path:
        return self.data_dir / "tts-cache"

    def ensure_dirs(self) -> None:
        for path in (self.data_dir, self.artifacts_dir, self.captures_dir, self.snapshots_dir,
                     self.media_dir, self.models_dir, self.tts_cache_dir):
            path.mkdir(parents=True, exist_ok=True)

    def engine_name(self) -> str:
        """Which analysis engine to use: "anthropic" (Claude) or "heuristic" (offline)."""
        choice = (self.llm or "auto").lower()
        if choice in ("anthropic", "claude"):
            return "anthropic"
        if choice in ("heuristic", "offline", "none"):
            return "heuristic"
        return "anthropic" if self.anthropic_api_key else "heuristic"

    def model_for(self, stage: str) -> str | None:
        return self.stage_models.get(stage.upper()) or self.model


def get_settings(env: dict[str, str] | None = None) -> Settings:
    env = dict(os.environ if env is None else env)
    data_dir = Path(env.get("LISTENER_DATA_DIR") or "./data").expanduser()
    if not data_dir.is_absolute():
        data_dir = (Path.cwd() / data_dir).resolve()
    stage_models = {
        stage: env[f"LISTENER_MODEL_{stage}"] for stage in STAGES if env.get(f"LISTENER_MODEL_{stage}")
    }
    return Settings(
        data_dir=data_dir,
        public_url=(env.get("LISTENER_PUBLIC_URL") or "http://localhost:8000").rstrip("/"),
        llm=env.get("LISTENER_LLM") or "auto",
        anthropic_api_key=env.get("ANTHROPIC_API_KEY") or None,
        model=env.get("LISTENER_MODEL") or None,
        stage_models=stage_models,
        tts=env.get("LISTENER_TTS") or "auto",
        voice=env.get("LISTENER_VOICE") or "af_heart",
        voice_b=env.get("LISTENER_VOICE_B") or "am_michael",
        speed=_float(env.get("LISTENER_SPEED"), 1.0),
        ui_password=env.get("LISTENER_UI_PASSWORD") or None,
        concurrency=max(1, _int(env.get("LISTENER_CONCURRENCY"), 4)),
        max_cost_usd=_float(env.get("LISTENER_MAX_COST_USD"), 5.0),
    )
