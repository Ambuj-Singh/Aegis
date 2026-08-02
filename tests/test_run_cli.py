from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

from typer.testing import CliRunner

from aegis.cli import app
from aegis.cli import run as run_cli
from aegis.runs.models import (
    CriterionEvaluation,
    CriterionStatus,
    ResourceScope,
    RunCreateRequest,
    SuccessCriterionDefinition,
)
from aegis.runs.service import RunService
from aegis.runs.store import RunStore


runner = CliRunner()


def cli_service(tmp_path: Path) -> RunService:
    uuids = iter(UUID(int=value) for value in range(1, 100))
    return RunService(
        RunStore(tmp_path / "state"),
        uuid_factory=uuids.__next__,
        clock=lambda: datetime(2026, 3, 4, 5, 6, 7, tzinfo=timezone.utc),
    )


def test_run_command_registration() -> None:
    result = runner.invoke(app, ["run", "--help"])
    assert result.exit_code == 0
    for command in (
        "create", "status", "list", "approvals", "approve", "reject", "cancel"
    ):
        assert command in result.output
    for internal in ("pause", "resume", "heartbeat", "progress", "recover", "expire"):
        assert runner.invoke(app, ["run", internal, "--help"]).exit_code != 0


def test_create_message_is_exact_and_no_worker_claim(monkeypatch, tmp_path: Path) -> None:
    service = cli_service(tmp_path)
    monkeypatch.setattr(run_cli, "_service", lambda: service)
    result = runner.invoke(app, ["run", "create", "safe goal", "--domain", "test"])
    assert result.exit_code == 0, result.output
    assert (
        "Run control record created. No worker was started and no authorized "
        "capability was exercised."
    ) in result.output
    assert service.list_runs()[0][0].state.lifecycle.value == "ready"


def test_status_redacts_sensitive_fields_by_default(monkeypatch, tmp_path: Path) -> None:
    service = cli_service(tmp_path)
    monkeypatch.setattr(run_cli, "_service", lambda: service)
    record = service.create_run(
        RunCreateRequest(
            "goal contains private material",
            "test",
            scopes=(ResourceScope("primary", "account", "credential-like-locator"),),
            success_criteria=(SuccessCriterionDefinition("done", "sensitive description"),),
        )
    )
    running = service.acquire_lease(
        record.specification.run_id,
        expected_revision=1,
        owner_id="private-owner",
        diagnostic_pid=9876,
    )
    result = runner.invoke(app, ["run", "status", record.specification.run_id])
    assert result.exit_code == 0, result.output
    assert "Goal SHA-256" in result.output
    assert "goal contains private material" not in result.output
    assert "credential-like-locator" not in result.output
    assert "private-owner" not in result.output
    assert running.state.lease.lease_id not in result.output
    assert "9876" not in result.output
    assert "sensitive description" not in result.output
    assert "primary (account)" in result.output

    shown = runner.invoke(
        app, ["run", "status", record.specification.run_id, "--show-goal"]
    )
    assert shown.exit_code == 0
    assert "goal contains private material" in shown.output


def test_list_hides_goal_and_locator(monkeypatch, tmp_path: Path) -> None:
    service = cli_service(tmp_path)
    monkeypatch.setattr(run_cli, "_service", lambda: service)
    service.create_run(
        RunCreateRequest(
            "never list this goal",
            "test",
            scopes=(ResourceScope("primary", "account", "never-list-locator"),),
        )
    )
    result = runner.invoke(app, ["run", "list"])
    assert result.exit_code == 0
    assert "Run Control Records" in result.output
    assert "never list this goal" not in result.output
    assert "never-list-locator" not in result.output


def test_missing_status_and_list_do_not_create_storage(monkeypatch, tmp_path: Path) -> None:
    service = cli_service(tmp_path)
    root = service.store.root
    monkeypatch.setattr(run_cli, "_service", lambda: service)
    missing = runner.invoke(
        app, ["run", "status", "00000000-0000-0000-0000-000000000001"]
    )
    assert missing.exit_code == 1
    listed = runner.invoke(app, ["run", "list"])
    assert listed.exit_code == 0
    assert "No run control records" in listed.output
    assert not root.exists()


def test_cancel_ready_and_running_semantics(monkeypatch, tmp_path: Path) -> None:
    service = cli_service(tmp_path)
    monkeypatch.setattr(run_cli, "_service", lambda: service)
    ready = service.create_run(RunCreateRequest("ready", "test"))
    cancelled = runner.invoke(
        app, ["run", "cancel", ready.specification.run_id, "--yes"]
    )
    assert cancelled.exit_code == 0
    assert "Run cancelled" in cancelled.output

    second = service.create_run(RunCreateRequest("running", "test"))
    running = service.acquire_lease(
        second.specification.run_id, expected_revision=1, owner_id="controller"
    )
    stop = runner.invoke(
        app, ["run", "cancel", running.specification.run_id, "--yes"]
    )
    assert stop.exit_code == 0
    assert "Stop intent recorded" in stop.output


def test_cancel_confirmation_decline_is_read_only(monkeypatch, tmp_path: Path) -> None:
    service = cli_service(tmp_path)
    monkeypatch.setattr(run_cli, "_service", lambda: service)
    record = service.create_run(RunCreateRequest("goal", "test"))
    path = service.store.runs_directory / f"{record.specification.run_id}.json"
    before = path.read_bytes()
    result = runner.invoke(
        app, ["run", "cancel", record.specification.run_id], input="n\n"
    )
    assert result.exit_code == 0
    assert "not changed" in result.output
    assert path.read_bytes() == before
