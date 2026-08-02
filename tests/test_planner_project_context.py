from pathlib import Path

from typer.testing import CliRunner

from aegis import config
from aegis.agents.planner import ExecutionPlan
from aegis.cli import app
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


def test_plan_without_project_preserves_existing_call(monkeypatch) -> None:
    calls: list[tuple[tuple, dict]] = []

    def fake_create_plan(self, *args, **kwargs):
        calls.append((args, kwargs))
        return completed_plan(str(args[0]))

    monkeypatch.setattr(
        "aegis.cli.PlannerAgent.create_plan",
        fake_create_plan,
    )
    result = runner.invoke(app, ["plan", "Keep behavior"])

    assert result.exit_code == 0
    assert calls == [(('Keep behavior',), {})]


def test_direct_context_reaches_planner_without_writes(
    monkeypatch,
    tmp_path: Path,
) -> None:
    root = tmp_path / "direct"
    root.mkdir()
    source = root / "main.py"
    source.write_text("print('unchanged')")
    source_mtime = source.stat().st_mtime_ns
    database = tmp_path / "runtime" / "data" / "project_index.db"
    monkeypatch.setattr(config, "PROJECT_INDEX_DATABASE_PATH", database)
    received: list[str] = []

    def fake_create_plan(self, goal, project_context=None):
        received.append(project_context)
        return completed_plan(goal)

    monkeypatch.setattr(
        "aegis.cli.PlannerAgent.create_plan",
        fake_create_plan,
    )
    result = runner.invoke(
        app,
        ["plan", "Add endpoint", "--project", str(root)],
    )

    assert result.exit_code == 0
    assert len(received) == 1
    assert received[0].startswith("<AEGIS_PROJECT_CONTEXT_UNTRUSTED_DATA>")
    assert '"selection":"direct_path"' in received[0]
    assert not database.exists()
    assert not database.parent.exists()
    assert source.read_text() == "print('unchanged')"
    assert source.stat().st_mtime_ns == source_mtime


def test_indexed_context_and_live_scan_warning(
    monkeypatch,
    tmp_path: Path,
) -> None:
    database = tmp_path / "index.db"
    missing_root = tmp_path / "removed"
    record = ProjectIndexRepository(database).upsert(
        ProjectInfo(root=missing_root, name="removed", total_files=3)
    )
    before = database.read_bytes()
    monkeypatch.setattr(config, "PROJECT_INDEX_DATABASE_PATH", database)

    def fake_create_plan(self, goal, project_context=None):
        assert f'"project_id":{record.id}' in project_context
        assert '"live_scan":null' in project_context
        return completed_plan(goal)

    monkeypatch.setattr(
        "aegis.cli.PlannerAgent.create_plan",
        fake_create_plan,
    )
    result = runner.invoke(
        app,
        ["plan", "Add endpoint", "--project", str(record.id)],
    )

    assert result.exit_code == 0
    assert "Project context warning: Live scan unavailable" in result.output
    assert database.read_bytes() == before


def test_context_selector_errors_are_useful(monkeypatch, tmp_path: Path) -> None:
    database = tmp_path / "missing" / "project_index.db"
    monkeypatch.setattr(config, "PROJECT_INDEX_DATABASE_PATH", database)
    result = runner.invoke(app, ["plan", "Goal", "--project", "999"])

    assert result.exit_code == 1
    assert "Project context error: Indexed project not found: 999" in result.output
    assert not database.exists()
    assert not database.parent.exists()
