from pathlib import Path

from typer.testing import CliRunner

from aegis.cli import app
from aegis.cli import workspace as workspace_cli

from tests.test_workspace_service import RUN_ID, make_service, source_tree


runner = CliRunner()


def test_workspace_and_checkpoint_commands_are_bounded_and_registered() -> None:
    workspace_help = runner.invoke(app, ["workspace", "--help"])
    checkpoint_help = runner.invoke(app, ["checkpoint", "--help"])
    assert workspace_help.exit_code == 0
    assert checkpoint_help.exit_code == 0
    for command in ("list", "status", "verify", "discard"):
        assert command in workspace_help.output
    for command in ("list", "status", "verify"):
        assert command in checkpoint_help.output
    assert runner.invoke(app, ["checkpoint", "list"]).exit_code != 0
    assert runner.invoke(app, ["checkpoint", "status"]).exit_code != 0
    assert runner.invoke(app, ["checkpoint", "verify"]).exit_code != 0
    assert "restore" not in workspace_help.output
    assert "recover" not in workspace_help.output


def test_read_only_cli_does_not_create_missing_storage(monkeypatch, tmp_path: Path) -> None:
    service = make_service(tmp_path / "absent")
    monkeypatch.setattr(workspace_cli, "_service", lambda: service)
    listed = runner.invoke(app, ["workspace", "list"])
    missing = runner.invoke(
        app,
        ["workspace", "status", "00000000-0000-0000-0000-000000000001"],
    )
    assert listed.exit_code == 0
    assert missing.exit_code == 1
    assert not service.store.root.exists()


def test_default_workspace_output_redacts_source_path(monkeypatch, tmp_path: Path) -> None:
    source = source_tree(tmp_path)
    service = make_service(tmp_path / "state")
    record = service.create_workspace(RUN_ID, source).record
    monkeypatch.setattr(workspace_cli, "_service", lambda: service)

    status = runner.invoke(app, ["workspace", "status", record.workspace_id])
    listed = runner.invoke(app, ["workspace", "list"])
    checkpoints = runner.invoke(
        app,
        ["checkpoint", "list", record.workspace_id],
    )
    assert status.exit_code == listed.exit_code == checkpoints.exit_code == 0
    assert "Source path           : redacted" in status.output
    for output in (status.output, listed.output, checkpoints.output):
        assert str(source) not in output
    assert record.source_identity.identity_sha256 in status.output
    assert record.source_fingerprint in status.output


def test_discard_requires_confirmation_and_revision(monkeypatch, tmp_path: Path) -> None:
    source = source_tree(tmp_path)
    service = make_service(tmp_path / "state")
    record = service.create_workspace(RUN_ID, source).record
    monkeypatch.setattr(workspace_cli, "_service", lambda: service)
    cancelled = runner.invoke(
        app,
        ["workspace", "discard", record.workspace_id, "--if-revision", str(record.revision)],
        input="n\n",
    )
    assert cancelled.exit_code == 0
    assert "cancelled" in cancelled.output
    assert service.store.tree_directory(record.workspace_id).exists()

    discarded = runner.invoke(
        app,
        [
            "workspace",
            "discard",
            record.workspace_id,
            "--if-revision",
            str(record.revision),
            "--yes",
        ],
    )
    assert discarded.exit_code == 0
    assert "source project was not modified" in discarded.output
    assert (source / "app.py").read_text() == "value = 1\n"

    default_list = runner.invoke(app, ["workspace", "list"])
    history = runner.invoke(
        app,
        ["workspace", "list", "--include-discarded"],
    )
    assert default_list.exit_code == history.exit_code == 0
    assert record.workspace_id not in default_list.output
    assert record.workspace_id in history.output
    assert "Archived discarded count : 0" in history.output
    assert "Archive cumulative SHA-256:" in history.output
