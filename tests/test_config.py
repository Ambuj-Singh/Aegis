import os
from pathlib import Path
from subprocess import run
import sys

from aegis import config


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
