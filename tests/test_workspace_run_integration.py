from datetime import datetime, timezone
import json
from pathlib import Path
from uuid import UUID

import pytest

from aegis.runs.models import AuditEventType, RunCreateRequest
from aegis.runs.service import RunService
from aegis.runs.store import RunConflictError, RunStore
from aegis.workspaces.models import WorkspaceEventKind

from tests.test_workspace_service import make_service, source_tree


NOW = datetime(2026, 6, 7, 8, 9, 10, 123000, tzinfo=timezone.utc)


def test_typed_workspace_receipt_records_only_a_separate_run_audit_event(
    tmp_path: Path,
) -> None:
    values = iter(UUID(int=value) for value in range(500, 600))
    runs = RunService(
        RunStore(tmp_path / "run-state"),
        clock=lambda: NOW,
        uuid_factory=values.__next__,
    )
    run = runs.create_run(RunCreateRequest("bounded workspace", "test"))
    source = source_tree(tmp_path)
    outcome = make_service(tmp_path / "workspace-state").create_workspace(
        run.specification.run_id,
        source,
    )
    receipt = outcome.receipts[0]

    recorded = runs.record_workspace_event(
        run.specification.run_id,
        expected_revision=run.state.revision,
        receipt=receipt,
    )
    assert recorded.state.revision == run.state.revision + 1
    assert recorded.state.recent_audit[-1].event_type is AuditEventType.WORKSPACE_CREATED
    serialized_audit = json.dumps(recorded.state.recent_audit[-1].to_dict())
    assert str(source) not in serialized_audit
    assert outcome.record.workspace_id not in serialized_audit
    assert receipt.kind is WorkspaceEventKind.WORKSPACE_CREATED


def test_failed_run_recording_does_not_roll_back_workspace_operation(
    tmp_path: Path,
) -> None:
    values = iter(UUID(int=value) for value in range(700, 800))
    runs = RunService(
        RunStore(tmp_path / "run-state"),
        clock=lambda: NOW,
        uuid_factory=values.__next__,
    )
    run = runs.create_run(RunCreateRequest("bounded workspace", "test"))
    workspace_service = make_service(tmp_path / "workspace-state")
    source = source_tree(tmp_path)
    outcome = workspace_service.create_workspace(run.specification.run_id, source)

    with pytest.raises(RunConflictError):
        runs.record_workspace_event(
            run.specification.run_id,
            expected_revision=999,
            receipt=outcome.receipts[0],
        )
    assert workspace_service.verify_workspace(outcome.record.workspace_id).valid
    assert workspace_service.store.tree_directory(outcome.record.workspace_id).exists()
