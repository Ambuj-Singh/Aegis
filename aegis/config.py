import os
from pathlib import Path

PROJECT_ROOT = Path(
    os.environ.get("AEGIS_PROJECT_ROOT", Path.cwd())
).expanduser().resolve()

OLLAMA_URL = "http://localhost:11434"

FAST_MODEL = "gemma3:4b"
CODING_MODEL = "qwen3-coder:latest"
VISION_MODEL = "qwen3-vl:8b"

DEFAULT_MODEL = FAST_MODEL

DATABASE_PATH = PROJECT_ROOT / "aegis.db"
PROJECT_INDEX_DATABASE_PATH = PROJECT_ROOT / "data" / "project_index.db"

MAX_HISTORY_MESSAGES = 10
OLLAMA_TIMEOUT_SECONDS = 1800
OLLAMA_KEEP_ALIVE = "10m"
