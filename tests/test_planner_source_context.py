from pathlib import Path

from typer.testing import CliRunner

from aegis import config
from aegis.agents.planner import ExecutionPlan
from aegis.cli import app
from aegis.project.retrieval import SOURCE_CONTEXT_END, SOURCE_CONTEXT_START
from aegis.project.indexer import ProjectIndexRepository
from aegis.project.models import ProjectInfo


runner = CliRunner()


def completed_plan(goal: str) -> ExecutionPlan:
    return ExecutionPlan(
        goal=goal,
        summary="Safe approach",
        complexity="low",
        steps=[],
    )


def test_with_source_requires_project(monkeypatch) -> None:
    called = False

    def fake_create_plan(self, *args, **kwargs):
        nonlocal called
        called = True
        return completed_plan(str(args[0]))

    monkeypatch.setattr("aegis.cli.PlannerAgent.create_plan", fake_create_plan)
    result = runner.invoke(app, ["plan", "Goal", "--with-source"])

    assert result.exit_code == 1
    assert "source retrieval requires --project" in result.output
    assert not called


def test_metadata_only_context_is_unchanged(monkeypatch, tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "main.py").write_text("print('safe')")
    database = tmp_path / "runtime" / "project_index.db"
    monkeypatch.setattr(config, "PROJECT_INDEX_DATABASE_PATH", database)
    received: list[str] = []

    def fake_create_plan(self, goal, project_context=None):
        received.append(project_context)
        return completed_plan(goal)

    monkeypatch.setattr("aegis.cli.PlannerAgent.create_plan", fake_create_plan)
    result = runner.invoke(
        app,
        ["plan", "Goal", "--project", str(project)],
    )

    assert result.exit_code == 0
    assert len(received) == 1
    assert SOURCE_CONTEXT_START not in received[0]
    assert not database.exists()


def test_source_aware_planning_includes_only_permitted_files(
    monkeypatch,
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    safe = project / "auth.py"
    safe.write_text("def authenticate_jwt():\n    return True\n")
    secret = project / ".env"
    secret.write_text("JWT_SECRET=do-not-read")
    database = tmp_path / "runtime" / "data" / "project_index.db"
    chat_database = tmp_path / "runtime" / "aegis.db"
    monkeypatch.setattr(config, "PROJECT_INDEX_DATABASE_PATH", database)
    received: list[str] = []

    def fake_create_plan(self, goal, project_context=None):
        received.append(project_context)
        return completed_plan(goal)

    monkeypatch.setattr("aegis.cli.PlannerAgent.create_plan", fake_create_plan)
    safe_before = (safe.read_bytes(), safe.stat().st_mtime_ns)
    result = runner.invoke(
        app,
        [
            "plan",
            "Add JWT authentication",
            "--project",
            str(project),
            "--with-source",
            "--max-files",
            "2",
            "--max-context-bytes",
            "2000",
        ],
    )

    assert result.exit_code == 0, result.output
    assert len(received) == 1
    context = received[0]
    assert SOURCE_CONTEXT_START in context
    assert SOURCE_CONTEXT_END in context
    assert "auth.py" in context
    assert "authenticate_jwt" in context
    assert ".env" not in context
    assert "do-not-read" not in context
    assert str(project.resolve()) not in context.split(SOURCE_CONTEXT_START, 1)[1]
    assert not database.exists()
    assert not chat_database.exists()
    assert (safe.read_bytes(), safe.stat().st_mtime_ns) == safe_before


def test_cli_passes_exact_bounded_source_wrapper(
    monkeypatch,
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "jwt.py").write_text("jwt αβγ <tag> " * 200)
    monkeypatch.setattr(
        config,
        "PROJECT_INDEX_DATABASE_PATH",
        tmp_path / "absent" / "index.db",
    )
    wrappers: list[str] = []

    def fake_create_plan(self, goal, project_context=None):
        wrapper = project_context.split(SOURCE_CONTEXT_START, 1)[1]
        wrappers.append(SOURCE_CONTEXT_START + wrapper)
        return completed_plan(goal)

    monkeypatch.setattr("aegis.cli.PlannerAgent.create_plan", fake_create_plan)
    result = runner.invoke(
        app,
        [
            "plan", "jwt", "--project", str(project), "--with-source",
            "--max-context-bytes", "400",
        ],
    )

    assert result.exit_code == 0, result.output
    assert len(wrappers[0].encode("utf-8")) <= 400
    assert wrappers[0].endswith(SOURCE_CONTEXT_END)
    assert "Source retrieval warning:" in result.output


def test_indexed_project_source_reaches_planner(
    monkeypatch,
    tmp_path: Path,
) -> None:
    project = tmp_path / "indexed"
    project.mkdir()
    (project / "auth.py").write_text("jwt authentication")
    database = tmp_path / "project_index.db"
    record = ProjectIndexRepository(database).upsert(
        ProjectInfo(root=project, name="indexed")
    )
    database_before = database.read_bytes()
    monkeypatch.setattr(config, "PROJECT_INDEX_DATABASE_PATH", database)
    received: list[str] = []

    def fake_create_plan(self, goal, project_context=None):
        received.append(project_context)
        return completed_plan(goal)

    monkeypatch.setattr("aegis.cli.PlannerAgent.create_plan", fake_create_plan)
    result = runner.invoke(
        app,
        [
            "plan", "Add JWT authentication", "--project", str(record.id),
            "--with-source",
        ],
    )

    assert result.exit_code == 0, result.output
    assert "auth.py" in received[0]
    assert "jwt authentication" in received[0]
    assert database.read_bytes() == database_before


def test_too_small_context_limit_returns_clear_error(
    monkeypatch,
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setattr(
        config,
        "PROJECT_INDEX_DATABASE_PATH",
        tmp_path / "absent.db",
    )
    result = runner.invoke(
        app,
        [
            "plan", "Goal", "--project", str(project), "--with-source",
            "--max-context-bytes", "1",
        ],
    )

    assert result.exit_code == 1
    assert "too small for the source context wrapper" in result.output
