import os
from pathlib import Path
from subprocess import run
import sys

from typer.testing import CliRunner

from aegis.cli import app
from aegis.version import __version__


def test_version_command() -> None:
    result = CliRunner().invoke(app, ["version"])
    assert result.exit_code == 0
    assert result.stdout.strip() == __version__
    assert __version__ == "0.1.0b1"


def test_module_help_does_not_create_database(tmp_path: Path) -> None:
    result = run(
        [sys.executable, "-m", "aegis.cli", "--help"],
        cwd=tmp_path,
        env={
            **os.environ,
            "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
            "AEGIS_PROJECT_ROOT": str(tmp_path),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "Aegis local-first software engineering assistant" in result.stdout
    assert not (tmp_path / "aegis.db").exists()


def test_disabled_terminal_route_is_not_advertised() -> None:
    result = CliRunner().invoke(app, ["tools", "--help"])
    assert result.exit_code == 0
    assert "run" not in {
        line.strip().split()[0]
        for line in result.stdout.splitlines()
        if line.strip() and not line.lstrip().startswith(("Usage", "Inspect"))
    }
    unavailable = CliRunner().invoke(app, ["tools", "run", "pwd"])
    assert unavailable.exit_code != 0
