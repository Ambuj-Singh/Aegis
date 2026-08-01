import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from aegis import config
from aegis.cli import app
from aegis.cli import project as project_cli
from aegis.project.indexer import ProjectIndexRepository


runner = CliRunner()


@pytest.fixture
def project_database(monkeypatch, tmp_path: Path) -> Path:
    database_path = tmp_path / "runtime" / "data" / "project_index.db"
    monkeypatch.setattr(
        config,
        "PROJECT_INDEX_DATABASE_PATH",
        database_path,
    )
    return database_path


def make_project(root: Path) -> Path:
    root.mkdir(parents=True)
    (root / "main.py").write_text("print('hello')")
    (root / "README.md").write_text("# Example")
    return root


def index_with_cli(project: Path) -> int:
    result = runner.invoke(app, ["project", "index", str(project)])
    assert result.exit_code == 0, result.output
    line = next(line for line in result.output.splitlines() if line.startswith("ID"))
    return int(line.split(":", 1)[1].strip())


def test_project_command_is_registered() -> None:
    result = runner.invoke(app, ["project", "--help"])
    assert result.exit_code == 0
    for command in ("scan", "index", "list", "show", "remove"):
        assert command in result.output


def test_scan_valid_project_without_database_write(
    project_database: Path,
    tmp_path: Path,
) -> None:
    project = make_project(tmp_path / "sample")
    data_directory = project_database.parent
    assert not data_directory.exists()

    result = runner.invoke(app, ["project", "scan", str(project)])

    assert result.exit_code == 0
    assert "Project     : sample" in result.output
    assert "Python" in result.output
    assert not data_directory.exists()
    assert not project_database.exists()


@pytest.mark.parametrize("command", ["scan", "index"])
@pytest.mark.parametrize("kind", ["missing", "file"])
def test_commands_reject_invalid_paths(
    project_database: Path,
    tmp_path: Path,
    command: str,
    kind: str,
) -> None:
    path = tmp_path / kind
    if kind == "file":
        path.write_text("not a directory")

    result = runner.invoke(app, ["project", command, str(path)])

    assert result.exit_code == 1
    expected = "does not exist" if kind == "missing" else "not a directory"
    assert expected in result.output
    assert not project_database.exists()


def test_index_reuses_id_for_same_resolved_root(
    project_database: Path,
    tmp_path: Path,
) -> None:
    project = make_project(tmp_path / "sample")
    first_id = index_with_cli(project)
    (project / "extra.py").write_text("value = 1")
    second_id = index_with_cli(project / ".")

    records = ProjectIndexRepository(project_database).list_all()
    assert first_id == second_id
    assert len(records) == 1
    assert records[0].total_files == 3


def test_list_indexed_projects(project_database: Path, tmp_path: Path) -> None:
    project = make_project(tmp_path / "sample")
    project_id = index_with_cli(project)

    result = runner.invoke(app, ["project", "list"])

    assert result.exit_code == 0
    assert "Indexed Projects" in result.output
    assert str(project_id) in result.output
    assert "sample" in result.output
    assert "Updated (UTC)" in result.output


def test_show_existing_project(project_database: Path, tmp_path: Path) -> None:
    project = make_project(tmp_path / "sample")
    project_id = index_with_cli(project)

    result = runner.invoke(app, ["project", "show", str(project_id)])

    assert result.exit_code == 0
    assert "Stored metadata:" in result.output
    assert "Indexed UTC" in result.output
    assert "Latest live summary:" in result.output
    assert "Project     : sample" in result.output


def test_show_missing_project(project_database: Path) -> None:
    result = runner.invoke(app, ["project", "show", "999"])
    assert result.exit_code == 1
    assert "Indexed project not found: 999" in result.output


def test_remove_with_yes(project_database: Path, tmp_path: Path) -> None:
    project_id = index_with_cli(make_project(tmp_path / "sample"))

    result = runner.invoke(
        app,
        ["project", "remove", str(project_id), "--yes"],
    )

    assert result.exit_code == 0
    assert "Removed indexed project" in result.output
    assert ProjectIndexRepository(project_database).list_all() == []


def test_remove_confirmation_cancellation(
    project_database: Path,
    tmp_path: Path,
) -> None:
    project_id = index_with_cli(make_project(tmp_path / "sample"))

    result = runner.invoke(
        app,
        ["project", "remove", str(project_id)],
        input="n\n",
    )

    assert result.exit_code == 0
    assert "Cancelled." in result.output
    assert ProjectIndexRepository(project_database).get_by_id(project_id) is not None


def test_database_failure_has_nonzero_exit_and_message(
    monkeypatch,
) -> None:
    def fail_to_build() -> None:
        raise sqlite3.OperationalError("database is unavailable")

    monkeypatch.setattr(project_cli, "_build_indexer", fail_to_build)
    result = runner.invoke(app, ["project", "list"])

    assert result.exit_code == 1
    assert "Unable to read project index: database is unavailable" in result.output
