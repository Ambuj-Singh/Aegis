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


def get_run_state_root() -> Path:
    """Return the absolute run-control state root without creating it."""

    override = os.environ.get("AEGIS_RUN_STATE_ROOT")
    if override is not None:
        value = override.strip()
        if not value:
            raise ValueError("AEGIS_RUN_STATE_ROOT must not be empty")
        if any(ord(character) < 32 or ord(character) == 127 for character in value):
            raise ValueError("AEGIS_RUN_STATE_ROOT contains control characters")
        path = Path(value).expanduser()
        if not path.is_absolute():
            raise ValueError("AEGIS_RUN_STATE_ROOT must be an absolute path")
        return Path(os.path.abspath(path))

    xdg_state_home = os.environ.get("XDG_STATE_HOME", "").strip()
    if (
        xdg_state_home
        and not any(ord(character) < 32 or ord(character) == 127 for character in xdg_state_home)
    ):
        xdg_path = Path(xdg_state_home).expanduser()
        if xdg_path.is_absolute():
            return Path(os.path.abspath(xdg_path / "aegis"))

    home = Path.home()
    if not home.is_absolute():
        raise ValueError("unable to determine an absolute user state directory")
    return Path(os.path.abspath(home / ".local" / "state" / "aegis"))

MAX_HISTORY_MESSAGES = 10
OLLAMA_TIMEOUT_SECONDS = 1800
OLLAMA_KEEP_ALIVE = "10m"
