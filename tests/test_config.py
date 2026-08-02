import os
from pathlib import Path
from subprocess import run
import sys

import pytest

from aegis import config


OLLAMA_ENVIRONMENT = {
    "AEGIS_OLLAMA_URL": "http://localhost:11434",
    "AEGIS_FAST_MODEL": "gemma3:4b",
    "AEGIS_CODING_MODEL": "qwen3-coder:latest",
    "AEGIS_VISION_MODEL": "qwen3-vl:8b",
}


def test_paths_default_to_current_project() -> None:
    expected_root = Path.cwd().resolve()
    assert config.PROJECT_ROOT == expected_root
    assert config.DATABASE_PATH == expected_root / "aegis.db"
    assert config.PROJECT_INDEX_DATABASE_PATH == expected_root / "data" / "project_index.db"


def test_project_root_environment_override(tmp_path: Path) -> None:
    env = os.environ.copy()
    env["AEGIS_PROJECT_ROOT"] = str(tmp_path)
    result = run(
        [sys.executable, "-c", "from aegis.config import PROJECT_ROOT; print(PROJECT_ROOT)"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert result.stdout.strip() == str(tmp_path.resolve())


def read_model_config(overrides: dict[str, str]) -> dict[str, str]:
    env = os.environ.copy()
    for name in OLLAMA_ENVIRONMENT:
        env.pop(name, None)
    env.update(overrides)
    script = (
        "import json; from aegis import config; "
        "print(json.dumps({"
        "'AEGIS_OLLAMA_URL': config.OLLAMA_URL,"
        "'AEGIS_FAST_MODEL': config.FAST_MODEL,"
        "'AEGIS_CODING_MODEL': config.CODING_MODEL,"
        "'AEGIS_VISION_MODEL': config.VISION_MODEL"
        "}, sort_keys=True))"
    )
    result = run(
        [sys.executable, "-c", script],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    import json

    return json.loads(result.stdout)


def test_ollama_and_model_environment_overrides() -> None:
    assert read_model_config(
        {
            "AEGIS_OLLAMA_URL": " https://ollama.example.test/ ",
            "AEGIS_FAST_MODEL": " fast:test ",
            "AEGIS_CODING_MODEL": " coding:test ",
            "AEGIS_VISION_MODEL": " vision:test ",
        }
    ) == {
        "AEGIS_OLLAMA_URL": "https://ollama.example.test",
        "AEGIS_FAST_MODEL": "fast:test",
        "AEGIS_CODING_MODEL": "coding:test",
        "AEGIS_VISION_MODEL": "vision:test",
    }


def test_whitespace_model_overrides_use_documented_defaults() -> None:
    assert read_model_config({name: " \t " for name in OLLAMA_ENVIRONMENT}) == (
        OLLAMA_ENVIRONMENT
    )


def test_run_state_root_uses_absolute_xdg_state_home(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.delenv("AEGIS_RUN_STATE_ROOT", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    assert config.get_run_state_root() == (tmp_path / "state" / "aegis").resolve()


def test_run_state_override_precedes_xdg(monkeypatch, tmp_path: Path) -> None:
    override = tmp_path / "override"
    monkeypatch.setenv("AEGIS_RUN_STATE_ROOT", str(override))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    assert config.get_run_state_root() == override.resolve()


def test_relative_run_state_override_fails_closed(monkeypatch) -> None:
    monkeypatch.setenv("AEGIS_RUN_STATE_ROOT", "relative/state")
    with pytest.raises(ValueError, match="absolute"):
        config.get_run_state_root()


def test_relative_xdg_falls_back_outside_current_directory(monkeypatch) -> None:
    monkeypatch.delenv("AEGIS_RUN_STATE_ROOT", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", "relative/state")
    result = config.get_run_state_root()
    assert result.is_absolute()
    assert result == (Path.home() / ".local" / "state" / "aegis").resolve()
