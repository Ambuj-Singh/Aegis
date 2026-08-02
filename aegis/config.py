import os
from pathlib import Path


def _environment_value(name: str, default: str) -> str:
    value = os.environ.get(name)
    if value is None or not value.strip():
        return default
    return value.strip()


PROJECT_ROOT = Path(
    os.environ.get("AEGIS_PROJECT_ROOT", Path.cwd())
).expanduser().resolve()

OLLAMA_URL = _environment_value(
    "AEGIS_OLLAMA_URL",
    "http://localhost:11434",
).rstrip("/")

FAST_MODEL = _environment_value("AEGIS_FAST_MODEL", "gemma3:4b")
CODING_MODEL = _environment_value("AEGIS_CODING_MODEL", "qwen3-coder:latest")
VISION_MODEL = _environment_value("AEGIS_VISION_MODEL", "qwen3-vl:8b")

DEFAULT_MODEL = FAST_MODEL

DATABASE_PATH = PROJECT_ROOT / "aegis.db"
PROJECT_INDEX_DATABASE_PATH = PROJECT_ROOT / "data" / "project_index.db"

MAX_HISTORY_MESSAGES = 10
OLLAMA_TIMEOUT_SECONDS = 1800
OLLAMA_KEEP_ALIVE = "10m"
