from __future__ import annotations

from dataclasses import fields
from datetime import datetime, timedelta, timezone
import json
import threading
from pathlib import Path

import pytest

from aegis.controller import (
    MAX_ITERATIONS_PER_INVOCATION,
    MAX_SEMANTIC_OBSERVATIONS,
    ControllerOutcomeCode,
    ControllerService,
    IterationResult,
    TestWorkspaceRootCapability,
)
from aegis.runs import (
    ApprovalAction,
    ApprovalRiskLevel,
    BudgetLimits,
    Capability,
    ResourceScope,
    RunCreateRequest,
    RunService,
    RunStore,
)
from aegis.runs.service import RunServiceError
from aegis.runs.models import RunValidationError
from aegis.workspaces import (
    CheckpointLifecycle,
    ControllerCheckpointRetirementReason,
    WorkspaceEventKind,
    WorkspaceService,
    WorkspaceServiceError,
    WorkspaceStore,
)
from aegis.workspaces.service import SimulatedWorkspaceCrash
from aegis.workspaces.store import WorkspaceConflictError, WorkspaceNotFoundError


def setup_controller(tmp_path: Path, *, limits: BudgetLimits | None = None):
    state = tmp_path / "state"
    runs = RunService(RunStore(state))
    workspaces = WorkspaceService(WorkspaceStore(state))
    run = runs.create_run(
        RunCreateRequest(
            "bounded controller",
            "test",
            scopes=(ResourceScope("workspace", "project", "opaque"),),
            budget_limits=limits or BudgetLimits(),
        )
    )
    source = tmp_path / "source"
    source.mkdir()
    (source / "app.py").write_text("value = 1\n", encoding="utf-8")
    (source / ".git").mkdir()
    (source / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (source / "aegis.db").write_bytes(b"database sentinel")
    created = workspaces.create_workspace(run.specification.run_id, source)
    return runs, workspaces, run, created.record, source


def setup_clocked_controller(tmp_path: Path, *, limits: BudgetLimits | None = None):
    now = [datetime(2026, 8, 2, 12, 0, tzinfo=timezone.utc)]
    state = tmp_path / "state"
    runs = RunService(RunStore(state), clock=lambda: now[0])
    workspaces = WorkspaceService(WorkspaceStore(state), clock=lambda: now[0])
    run = runs.create_run(
        RunCreateRequest(
            "crash recovery",
            "test",
            budget_limits=limits or BudgetLimits(),
        )
    )
    source = tmp_path / "source"
    source.mkdir()
    (source / "app.py").write_text("before\n", encoding="utf-8")
    (source / ".git").mkdir()
    (source / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (source / "aegis.db").write_bytes(b"database sentinel")
    workspace = workspaces.create_workspace(run.specification.run_id, source).record
    return now, runs, workspaces, run, workspace, source


def test_controller_commits_checkpoint_before_safe_point_and_never_changes_source(
    tmp_path: Path,
) -> None:
    runs, workspaces, run, workspace, source = setup_controller(tmp_path)
    source_before = (source / "app.py").read_bytes()
    git_before = (source / ".git" / "HEAD").read_bytes()
    database_before = (source / "aegis.db").read_bytes()
    replacement = b"value = 2\n"

    def worker(capability: TestWorkspaceRootCapability) -> IterationResult:
        capability.write_bytes("app.py", replacement)
        return IterationResult(declared_written_bytes=len(replacement), goal_complete=True)

    result = ControllerService(runs, workspaces).run_bounded(
        run.specification.run_id,
        workspace.workspace_id,
        expected_source_identity_sha256=workspace.source_identity.identity_sha256,
        worker=worker,
    )

    assert result.code is ControllerOutcomeCode.RUN_TERMINAL
    persisted_run = runs.store.read(run.specification.run_id)
    persisted_workspace = workspaces.store.read(workspace.workspace_id)
    assert persisted_run.state.budget_usage.iterations == 1
    assert len(persisted_run.state.controller_commits) == 1
    evidence = persisted_run.state.controller_commits[0]
    checkpoint = next(
        item for item in persisted_workspace.checkpoints if item.checkpoint_id == evidence.checkpoint_id
    )
    assert checkpoint.expected_tree_fingerprint == evidence.resulting_tree_fingerprint
    metadata = dict(checkpoint.safe_metadata)
    assert metadata["controller_intent_sha256"] == evidence.checkpoint_intent_fingerprint
    assert metadata["controller_attempt_id"] == evidence.attempt_id
    assert checkpoint.lifecycle.value == "committed"
    assert (source / "app.py").read_bytes() == source_before
    assert (source / ".git" / "HEAD").read_bytes() == git_before
    assert (source / "aegis.db").read_bytes() == database_before


def test_explicit_workspace_binding_and_source_identity_are_required(tmp_path: Path) -> None:
    runs, workspaces, run, workspace, _ = setup_controller(tmp_path)
    other = runs.create_run(RunCreateRequest("other", "test"))
    controller = ControllerService(runs, workspaces)
    worker_called = False

    def worker(capability: TestWorkspaceRootCapability) -> IterationResult:
        nonlocal worker_called
        worker_called = True
        return IterationResult(goal_complete=True)

    wrong_run = controller.run_bounded(
        other.specification.run_id,
        workspace.workspace_id,
        expected_source_identity_sha256=workspace.source_identity.identity_sha256,
        worker=worker,
    )
    wrong_source = controller.run_bounded(
        run.specification.run_id,
        workspace.workspace_id,
        expected_source_identity_sha256="0" * 64,
        worker=worker,
    )
    assert wrong_run.code is ControllerOutcomeCode.INVALID_WORKSPACE_BINDING
    assert wrong_source.code is ControllerOutcomeCode.INVALID_WORKSPACE_BINDING
    assert not worker_called


def test_worker_contract_has_no_authoritative_state_fields_and_rejects_bad_byte_claim(
    tmp_path: Path,
) -> None:
    names = {item.name for item in fields(IterationResult)}
    assert not names & {
        "workspace_id", "workspace_root", "tree_fingerprint", "checkpoint_id",
        "lease_id", "revision", "timestamp_utc",
    }
    runs, workspaces, run, workspace, _ = setup_controller(tmp_path)

    def worker(capability: TestWorkspaceRootCapability) -> IterationResult:
        capability.write_text("app.py", "changed\n")
        return IterationResult(declared_written_bytes=1)

    result = ControllerService(runs, workspaces).run_bounded(
        run.specification.run_id,
        workspace.workspace_id,
        expected_source_identity_sha256=workspace.source_identity.identity_sha256,
        worker=worker,
    )
    assert result.code is ControllerOutcomeCode.WORKER_CONTRACT_VIOLATION
    assert runs.store.read(run.specification.run_id).state.budget_usage.iterations == 1


def test_approved_but_unconsumed_request_never_starts_worker(tmp_path: Path) -> None:
    runs, workspaces, run, workspace, _ = setup_controller(tmp_path)
    leased = runs.acquire_lease(
        run.specification.run_id,
        expected_revision=run.state.revision,
        owner_id="approval-controller",
    )
    requested = runs.request_approval(
        run.specification.run_id,
        expected_revision=leased.state.revision,
        lease_id=leased.state.lease.lease_id,
        owner_id=leased.state.lease.owner_id,
        action=ApprovalAction(
            Capability.RESOURCE_WRITE,
            "workspace",
            "replace_file",
            (("resource", "app.py"),),
        ),
        safe_summary="replace one workspace file",
        risk_level=ApprovalRiskLevel.MEDIUM,
    )
    approved = runs.approve_request(
        run.specification.run_id,
        requested.request.request_id,
        expected_revision=requested.record.state.revision,
    )
    called = False

    def worker(capability: TestWorkspaceRootCapability) -> IterationResult:
        nonlocal called
        called = True
        return IterationResult()

    result = ControllerService(runs, workspaces).run_bounded(
        run.specification.run_id,
        workspace.workspace_id,
        expected_source_identity_sha256=workspace.source_identity.identity_sha256,
        worker=worker,
    )
    assert approved.state.recent_approvals[-1].status.value == "approved"
    assert result.code is ControllerOutcomeCode.APPROVAL_REQUIRED
    assert not called


def test_iteration_limit_and_exact_attempt_budget_boundary(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=str(MAX_ITERATIONS_PER_INVOCATION)):
        runs, workspaces, run, workspace, _ = setup_controller(tmp_path)
        ControllerService(runs, workspaces).run_bounded(
            run.specification.run_id,
            workspace.workspace_id,
            expected_source_identity_sha256=workspace.source_identity.identity_sha256,
            worker=lambda capability: IterationResult(),
            max_iterations=MAX_ITERATIONS_PER_INVOCATION + 1,
        )
    with pytest.raises(RunValidationError, match="semantic observations"):
        IterationResult(
            completed_required_criterion_ids=tuple(
                f"criterion-{index}" for index in range(MAX_SEMANTIC_OBSERVATIONS + 1)
            )
        )


def test_controller_checkpoint_intent_is_idempotent(tmp_path: Path) -> None:
    runs, workspaces, run, workspace, _ = setup_controller(tmp_path)
    leased = workspaces.acquire_lease(
        workspace.workspace_id,
        expected_revision=workspace.revision,
        owner_id="controller-owner",
    )
    intent = "a" * 64
    first = workspaces.create_controller_checkpoint(
        workspace.workspace_id,
        expected_revision=leased.revision,
        lease_id=leased.lease.lease_id,
        owner_id=leased.lease.owner_id,
        expected_current_fingerprint=leased.current_tree_fingerprint,
        intent_fingerprint=intent,
        attempt_id="00000000-0000-0000-0000-000000000999",
        iteration_sequence=1,
    )
    second = workspaces.create_controller_checkpoint(
        workspace.workspace_id,
        expected_revision=first.record.revision,
        lease_id=first.record.lease.lease_id,
        owner_id=first.record.lease.owner_id,
        expected_current_fingerprint=first.record.current_tree_fingerprint,
        intent_fingerprint=intent,
        attempt_id="00000000-0000-0000-0000-000000000999",
        iteration_sequence=1,
    )
    assert len(first.record.checkpoints) == len(second.record.checkpoints)
    assert second.receipts == ()


def test_identical_tree_at_distinct_iterations_has_distinct_intent_evidence(
    tmp_path: Path,
) -> None:
    runs, workspaces, run, workspace, _ = setup_controller(tmp_path)
    controller = ControllerService(runs, workspaces)
    for _ in range(2):
        result = controller.run_bounded(
            run.specification.run_id,
            workspace.workspace_id,
            expected_source_identity_sha256=workspace.source_identity.identity_sha256,
            worker=lambda capability: IterationResult(),
        )
        assert result.code is ControllerOutcomeCode.COMPLETED
    commits = runs.store.read(run.specification.run_id).state.controller_commits
    assert len(commits) == 2
    assert commits[0].resulting_tree_fingerprint == commits[1].resulting_tree_fingerprint
    assert commits[0].checkpoint_id != commits[1].checkpoint_id
    assert commits[0].checkpoint_intent_fingerprint != commits[1].checkpoint_intent_fingerprint


def test_crash_after_checkpoint_before_safe_point_restores_durable_baseline_once(
    monkeypatch, tmp_path: Path
) -> None:
    now, runs, workspaces, run, workspace, source = setup_clocked_controller(tmp_path)
    original_record = runs.record_workspace_event
    calls = 0

    def fail_once(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RunServiceError("simulated receipt boundary failure")
        return original_record(*args, **kwargs)

    monkeypatch.setattr(runs, "record_workspace_event", fail_once)

    def worker(capability: TestWorkspaceRootCapability) -> IterationResult:
        capability.write_text("app.py", "after\n")
        return IterationResult(declared_written_bytes=len(b"after\n"))

    first = ControllerService(runs, workspaces).run_bounded(
        run.specification.run_id,
        workspace.workspace_id,
        expected_source_identity_sha256=workspace.source_identity.identity_sha256,
        worker=worker,
    )
    assert first.code is ControllerOutcomeCode.RECONCILIATION_FAILED
    after_crash = workspaces.store.read(workspace.workspace_id)
    assert len(after_crash.checkpoints) == 2
    assert runs.store.read(run.specification.run_id).state.controller_attempt is not None

    now[0] += timedelta(seconds=61)
    second = ControllerService(runs, workspaces).run_bounded(
        run.specification.run_id,
        workspace.workspace_id,
        expected_source_identity_sha256=workspace.source_identity.identity_sha256,
        worker=lambda capability: pytest.fail("pending attempt must not replay"),
    )
    assert second.code is ControllerOutcomeCode.UNCOMMITTED_WORKSPACE_CHANGE
    recovered = workspaces.store.read(workspace.workspace_id)
    assert len(recovered.checkpoints) == 1
    assert len(recovered.recent_retired_controller_checkpoints) == 1
    assert workspaces.store.tree_directory(workspace.workspace_id).joinpath("app.py").read_text() == "before\n"
    assert (source / "app.py").read_text() == "before\n"
    recovered_run = runs.store.read(run.specification.run_id)
    assert recovered_run.state.budget_usage.iterations == 1
    assert recovered_run.state.controller_attempt is None
    assert recovered_run.state.controller_commits == ()
    assert recovered_run.state.last_resolved_controller_attempt is None


def test_budget_exact_limit_commits_once_and_never_starts_one_beyond(tmp_path: Path) -> None:
    limits = BudgetLimits(iterations=1, model_calls=1, execution_actions=1)
    runs, workspaces, run, workspace, _ = setup_controller(tmp_path, limits=limits)
    calls = 0

    def worker(capability: TestWorkspaceRootCapability) -> IterationResult:
        nonlocal calls
        calls += 1
        return IterationResult(model_calls=1, execution_actions=1)

    result = ControllerService(runs, workspaces).run_bounded(
        run.specification.run_id,
        workspace.workspace_id,
        expected_source_identity_sha256=workspace.source_identity.identity_sha256,
        worker=worker,
        max_iterations=2,
    )
    persisted = runs.store.read(run.specification.run_id)
    assert result.code is ControllerOutcomeCode.BUDGET_EXHAUSTED
    assert calls == 1
    assert persisted.state.budget_usage.iterations == 1
    assert persisted.state.budget_usage.model_calls == 1
    assert persisted.state.budget_usage.execution_actions == 1
    assert len(persisted.state.controller_commits) == 1


def test_second_invocation_cannot_steal_unexpired_run_lease(tmp_path: Path) -> None:
    runs, workspaces, run, workspace, _ = setup_controller(tmp_path)
    leased = runs.acquire_lease(
        run.specification.run_id,
        expected_revision=run.state.revision,
        owner_id="first-invocation",
    )
    result = ControllerService(runs, workspaces).run_bounded(
        run.specification.run_id,
        workspace.workspace_id,
        expected_source_identity_sha256=workspace.source_identity.identity_sha256,
        worker=lambda capability: pytest.fail("worker must not run"),
    )
    assert result.code is ControllerOutcomeCode.LEASE_CONFLICT
    assert runs.store.read(run.specification.run_id).state.lease == leased.state.lease


def test_expired_run_lease_is_explicitly_recovered_before_new_invocation(
    tmp_path: Path,
) -> None:
    now, runs, workspaces, run, workspace, _ = setup_clocked_controller(tmp_path)
    runs.acquire_lease(
        run.specification.run_id,
        expected_revision=run.state.revision,
        owner_id="crashed-invocation",
        duration_seconds=5,
    )
    now[0] += timedelta(seconds=6)
    result = ControllerService(runs, workspaces).run_bounded(
        run.specification.run_id,
        workspace.workspace_id,
        expected_source_identity_sha256=workspace.source_identity.identity_sha256,
        worker=lambda capability: IterationResult(goal_complete=True),
    )
    assert result.code is ControllerOutcomeCode.RUN_TERMINAL
    assert runs.store.read(run.specification.run_id).state.budget_usage.iterations == 1


def test_capability_rejects_absolute_escape_and_audit_contains_no_absolute_paths(
    tmp_path: Path,
) -> None:
    runs, workspaces, run, workspace, source = setup_controller(tmp_path)

    def worker(capability: TestWorkspaceRootCapability) -> IterationResult:
        capability.write_text(str(tmp_path / "escape.txt"), "forbidden")
        return IterationResult()

    ControllerService(runs, workspaces).run_bounded(
        run.specification.run_id,
        workspace.workspace_id,
        expected_source_identity_sha256=workspace.source_identity.identity_sha256,
        worker=worker,
    )
    assert not (tmp_path / "escape.txt").exists()
    audit = json.dumps(
        [item.to_dict() for item in runs.store.read(run.specification.run_id).state.recent_audit]
    )
    assert str(source) not in audit
    assert str(workspaces.store.tree_directory(workspace.workspace_id)) not in audit


def test_checkpoint_failure_cannot_create_run_commit_evidence(
    monkeypatch, tmp_path: Path
) -> None:
    runs, workspaces, run, workspace, _ = setup_controller(tmp_path)

    def fail_checkpoint(*args, **kwargs):
        raise WorkspaceServiceError("simulated checkpoint failure")

    monkeypatch.setattr(workspaces, "create_controller_checkpoint", fail_checkpoint)
    result = ControllerService(runs, workspaces).run_bounded(
        run.specification.run_id,
        workspace.workspace_id,
        expected_source_identity_sha256=workspace.source_identity.identity_sha256,
        worker=lambda capability: IterationResult(),
    )
    persisted = runs.store.read(run.specification.run_id)
    assert result.code is ControllerOutcomeCode.RECONCILIATION_FAILED
    assert persisted.state.controller_commits == ()
    assert persisted.state.controller_attempt is not None


def test_preparing_checkpoint_retry_uses_same_identity_and_finalizes_verified_payload(
    tmp_path: Path,
) -> None:
    runs, original, run, workspace, _ = setup_controller(tmp_path)
    phases: list[str] = []

    def crash(phase: str) -> None:
        phases.append(phase)
        if phase == "payload_verified":
            raise SimulatedWorkspaceCrash(phase)

    crashing = WorkspaceService(
        original.store,
        controller_checkpoint_hook=crash,
    )
    leased = crashing.acquire_lease(
        workspace.workspace_id,
        expected_revision=workspace.revision,
        owner_id="controller-owner",
    )
    intent = "b" * 64
    attempt_id = "00000000-0000-0000-0000-000000000888"
    with pytest.raises(SimulatedWorkspaceCrash):
        crashing.create_controller_checkpoint(
            workspace.workspace_id,
            expected_revision=leased.revision,
            lease_id=leased.lease.lease_id,
            owner_id=leased.lease.owner_id,
            expected_current_fingerprint=leased.current_tree_fingerprint,
            intent_fingerprint=intent,
            attempt_id=attempt_id,
            iteration_sequence=1,
        )
    prepared = original.store.read(workspace.workspace_id)
    checkpoint_id = next(
        item.checkpoint_id
        for item in prepared.checkpoints
        if dict(item.safe_metadata).get("controller_intent_sha256") == intent
    )
    assert next(
        item for item in prepared.checkpoints if item.checkpoint_id == checkpoint_id
    ).lifecycle is CheckpointLifecycle.PREPARING
    recovered = WorkspaceService(original.store).create_controller_checkpoint(
        workspace.workspace_id,
        expected_revision=prepared.revision,
        lease_id=prepared.lease.lease_id,
        owner_id=prepared.lease.owner_id,
        expected_current_fingerprint=prepared.current_tree_fingerprint,
        intent_fingerprint=intent,
        attempt_id=attempt_id,
        iteration_sequence=1,
    )
    assert len(recovered.record.checkpoints) == 2
    descriptor = next(
        item for item in recovered.record.checkpoints if item.checkpoint_id == checkpoint_id
    )
    assert descriptor.lifecycle is CheckpointLifecycle.FINALIZED_UNCOMMITTED


def test_crash_after_preparing_metadata_is_retired_without_duplicate(
    tmp_path: Path,
) -> None:
    now, runs, base_workspaces, run, workspace, _ = setup_clocked_controller(tmp_path)

    def crash(phase: str) -> None:
        if phase == "metadata_created":
            raise SimulatedWorkspaceCrash(phase)

    crashing_workspaces = WorkspaceService(
        base_workspaces.store,
        clock=lambda: now[0],
        controller_checkpoint_hook=crash,
    )
    with pytest.raises(SimulatedWorkspaceCrash):
        ControllerService(runs, crashing_workspaces).run_bounded(
            run.specification.run_id,
            workspace.workspace_id,
            expected_source_identity_sha256=workspace.source_identity.identity_sha256,
            worker=lambda capability: IterationResult(),
        )
    prepared = base_workspaces.store.read(workspace.workspace_id)
    assert len(prepared.checkpoints) == 2
    assert prepared.checkpoints[-1].lifecycle is CheckpointLifecycle.PREPARING
    now[0] += timedelta(seconds=61)
    reconciled = ControllerService(runs, base_workspaces).run_bounded(
        run.specification.run_id,
        workspace.workspace_id,
        expected_source_identity_sha256=workspace.source_identity.identity_sha256,
        worker=lambda capability: pytest.fail("preparing attempt must not replay"),
    )
    assert reconciled.code is ControllerOutcomeCode.RECONCILIATION_FAILED
    final = base_workspaces.store.read(workspace.workspace_id)
    assert len(final.checkpoints) == 1
    assert len(final.recent_retired_controller_checkpoints) == 1
    assert final.recent_retired_controller_checkpoints[0].reason is (
        ControllerCheckpointRetirementReason.INCOMPLETE_PREPARATION
    )


def test_crash_after_orphan_payload_deletion_resumes_without_double_release(
    tmp_path: Path,
) -> None:
    runs, base, run, workspace, _ = setup_controller(tmp_path)
    leased = base.acquire_lease(
        workspace.workspace_id,
        expected_revision=workspace.revision,
        owner_id="controller-owner",
    )
    attempt_id = "00000000-0000-0000-0000-000000000555"
    intent = "e" * 64
    created = base.create_controller_checkpoint(
        workspace.workspace_id,
        expected_revision=leased.revision,
        lease_id=leased.lease.lease_id,
        owner_id=leased.lease.owner_id,
        expected_current_fingerprint=leased.current_tree_fingerprint,
        intent_fingerprint=intent,
        attempt_id=attempt_id,
        iteration_sequence=1,
    ).record
    checkpoint = created.checkpoints[-1]
    reserved_before = created.reserved_bytes

    def crash(phase: str) -> None:
        if phase == "retirement_payload_deleted":
            raise SimulatedWorkspaceCrash(phase)

    crashing = WorkspaceService(base.store, controller_checkpoint_hook=crash)
    with pytest.raises(SimulatedWorkspaceCrash):
        crashing.retire_controller_checkpoint(
            workspace.workspace_id,
            checkpoint.checkpoint_id,
            expected_revision=created.revision,
            intent_fingerprint=intent,
            attempt_id=attempt_id,
            iteration_sequence=1,
            resulting_tree_fingerprint=checkpoint.expected_tree_fingerprint,
            reason=ControllerCheckpointRetirementReason.ATTEMPT_RESOLVED_UNCOMMITTED,
        )
    interrupted = base.store.read(workspace.workspace_id)
    assert interrupted.reserved_bytes == reserved_before
    assert interrupted.checkpoints[-1].lifecycle is CheckpointLifecycle.RETIRED_UNCOMMITTED
    finished = base.retire_controller_checkpoint(
        workspace.workspace_id,
        checkpoint.checkpoint_id,
        expected_revision=interrupted.revision,
        intent_fingerprint=intent,
        attempt_id=attempt_id,
        iteration_sequence=1,
        resulting_tree_fingerprint=checkpoint.expected_tree_fingerprint,
        reason=ControllerCheckpointRetirementReason.ATTEMPT_RESOLVED_UNCOMMITTED,
    )
    assert len(finished.checkpoints) == 1
    expected_release = int(
        dict(interrupted.checkpoints[-1].safe_metadata)[
            "controller_retirement_reserved_bytes"
        ]
    )
    assert finished.reserved_bytes == reserved_before - expected_release


def test_two_reconcilers_retiring_same_orphan_have_one_cas_winner(tmp_path: Path) -> None:
    runs, workspaces, run, workspace, _ = setup_controller(tmp_path)
    leased = workspaces.acquire_lease(
        workspace.workspace_id,
        expected_revision=workspace.revision,
        owner_id="controller-owner",
    )
    attempt_id = "00000000-0000-0000-0000-000000000777"
    intent = "c" * 64
    created = workspaces.create_controller_checkpoint(
        workspace.workspace_id,
        expected_revision=leased.revision,
        lease_id=leased.lease.lease_id,
        owner_id=leased.lease.owner_id,
        expected_current_fingerprint=leased.current_tree_fingerprint,
        intent_fingerprint=intent,
        attempt_id=attempt_id,
        iteration_sequence=1,
    ).record
    checkpoint = created.checkpoints[-1]
    outcomes: list[object] = []

    def retire() -> None:
        try:
            outcomes.append(
                workspaces.retire_controller_checkpoint(
                    workspace.workspace_id,
                    checkpoint.checkpoint_id,
                    expected_revision=created.revision,
                    intent_fingerprint=intent,
                    attempt_id=attempt_id,
                    iteration_sequence=1,
                    resulting_tree_fingerprint=checkpoint.expected_tree_fingerprint,
                    reason=ControllerCheckpointRetirementReason.ATTEMPT_RESOLVED_UNCOMMITTED,
                )
            )
        except (WorkspaceConflictError, WorkspaceNotFoundError, WorkspaceServiceError) as exc:
            outcomes.append(exc)

    threads = [threading.Thread(target=retire) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sum(not isinstance(item, Exception) for item in outcomes) == 1
    final = workspaces.store.read(workspace.workspace_id)
    assert len(final.checkpoints) == 1
    assert len(final.recent_retired_controller_checkpoints) == 1


def test_preparing_finalization_racing_stale_lease_recovery_has_one_cas_winner(
    tmp_path: Path,
) -> None:
    now = [datetime(2026, 8, 2, 12, 0, tzinfo=timezone.utc)]
    state = tmp_path / "state"
    base = WorkspaceService(WorkspaceStore(state), clock=lambda: now[0])
    source = tmp_path / "source"
    source.mkdir()
    (source / "app.py").write_text("value\n")
    workspace = base.create_workspace(
        "00000000-0000-0000-0000-000000000100", source
    ).record
    leased = base.acquire_lease(
        workspace.workspace_id,
        expected_revision=workspace.revision,
        owner_id="controller-owner",
        duration_seconds=1,
    )

    def crash(phase: str) -> None:
        if phase == "payload_verified":
            raise SimulatedWorkspaceCrash(phase)

    crashing = WorkspaceService(
        base.store,
        clock=lambda: now[0],
        controller_checkpoint_hook=crash,
    )
    intent = "f" * 64
    attempt_id = "00000000-0000-0000-0000-000000000444"
    with pytest.raises(SimulatedWorkspaceCrash):
        crashing.create_controller_checkpoint(
            workspace.workspace_id,
            expected_revision=leased.revision,
            lease_id=leased.lease.lease_id,
            owner_id=leased.lease.owner_id,
            expected_current_fingerprint=leased.current_tree_fingerprint,
            intent_fingerprint=intent,
            attempt_id=attempt_id,
            iteration_sequence=1,
        )
    prepared = base.store.read(workspace.workspace_id)
    checkpoint = prepared.checkpoints[-1]
    now[0] += timedelta(seconds=1)
    outcomes: list[object] = []

    def finalize() -> None:
        try:
            outcomes.append(
                base.recover_preparing_controller_checkpoint(
                    workspace.workspace_id,
                    checkpoint.checkpoint_id,
                    expected_revision=prepared.revision,
                    intent_fingerprint=intent,
                    attempt_id=attempt_id,
                    iteration_sequence=1,
                )
            )
        except (WorkspaceConflictError, WorkspaceServiceError) as exc:
            outcomes.append(exc)

    def recover_lease() -> None:
        try:
            outcomes.append(
                base.recover_stale_lease(
                    workspace.workspace_id,
                    expected_revision=prepared.revision,
                    expected_lease_id=prepared.lease.lease_id,
                    expected_owner_id=prepared.lease.owner_id,
                )
            )
        except (WorkspaceConflictError, WorkspaceServiceError) as exc:
            outcomes.append(exc)

    threads = [threading.Thread(target=finalize), threading.Thread(target=recover_lease)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sum(not isinstance(item, Exception) for item in outcomes) == 1


def test_retirement_racing_restore_has_one_revision_winner(tmp_path: Path) -> None:
    runs, workspaces, run, workspace, _ = setup_controller(tmp_path)
    leased = workspaces.acquire_lease(
        workspace.workspace_id,
        expected_revision=workspace.revision,
        owner_id="controller-owner",
    )
    attempt_id = "00000000-0000-0000-0000-000000000333"
    intent = "1" * 64
    created = workspaces.create_controller_checkpoint(
        workspace.workspace_id,
        expected_revision=leased.revision,
        lease_id=leased.lease.lease_id,
        owner_id=leased.lease.owner_id,
        expected_current_fingerprint=leased.current_tree_fingerprint,
        intent_fingerprint=intent,
        attempt_id=attempt_id,
        iteration_sequence=1,
    ).record
    ready = workspaces.release_lease(
        workspace.workspace_id,
        expected_revision=created.revision,
        lease_id=created.lease.lease_id,
        owner_id=created.lease.owner_id,
    )
    origin = ready.checkpoints[0]
    orphan = ready.checkpoints[-1]
    outcomes: list[object] = []

    def retire() -> None:
        try:
            outcomes.append(
                workspaces.retire_controller_checkpoint(
                    ready.workspace_id,
                    orphan.checkpoint_id,
                    expected_revision=ready.revision,
                    intent_fingerprint=intent,
                    attempt_id=attempt_id,
                    iteration_sequence=1,
                    resulting_tree_fingerprint=orphan.expected_tree_fingerprint,
                    reason=ControllerCheckpointRetirementReason.ATTEMPT_RESOLVED_UNCOMMITTED,
                )
            )
        except (WorkspaceConflictError, WorkspaceServiceError) as exc:
            outcomes.append(exc)

    def restore() -> None:
        try:
            outcomes.append(
                workspaces.restore_workspace(
                    ready.workspace_id,
                    origin.checkpoint_id,
                    expected_revision=ready.revision,
                    expected_current_fingerprint=ready.current_tree_fingerprint,
                )
            )
        except (WorkspaceConflictError, WorkspaceServiceError) as exc:
            outcomes.append(exc)

    threads = [threading.Thread(target=retire), threading.Thread(target=restore)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sum(not isinstance(item, Exception) for item in outcomes) == 1


def test_origin_and_committed_checkpoints_cannot_be_retired(tmp_path: Path) -> None:
    runs, workspaces, run, workspace, _ = setup_controller(tmp_path)
    result = ControllerService(runs, workspaces).run_bounded(
        run.specification.run_id,
        workspace.workspace_id,
        expected_source_identity_sha256=workspace.source_identity.identity_sha256,
        worker=lambda capability: IterationResult(goal_complete=True),
    )
    assert result.code is ControllerOutcomeCode.RUN_TERMINAL
    final = workspaces.store.read(workspace.workspace_id)
    committed = next(
        item for item in final.checkpoints if item.lifecycle is CheckpointLifecycle.COMMITTED
    )
    metadata = dict(committed.safe_metadata)
    with pytest.raises(WorkspaceServiceError, match="committed"):
        workspaces.retire_controller_checkpoint(
            final.workspace_id,
            committed.checkpoint_id,
            expected_revision=final.revision,
            intent_fingerprint=metadata["controller_intent_sha256"],
            attempt_id=metadata["controller_attempt_id"],
            iteration_sequence=int(metadata["controller_iteration_sequence"]),
            resulting_tree_fingerprint=committed.expected_tree_fingerprint,
            reason=ControllerCheckpointRetirementReason.ATTEMPT_RESOLVED_UNCOMMITTED,
        )
    origin = next(item for item in final.checkpoints if item.kind.value == "origin")
    with pytest.raises(WorkspaceServiceError, match="origin"):
        workspaces.retire_controller_checkpoint(
            final.workspace_id,
            origin.checkpoint_id,
            expected_revision=final.revision,
            intent_fingerprint="d" * 64,
            attempt_id="00000000-0000-0000-0000-000000000666",
            iteration_sequence=1,
            resulting_tree_fingerprint=origin.expected_tree_fingerprint,
            reason=ControllerCheckpointRetirementReason.ATTEMPT_RESOLVED_UNCOMMITTED,
        )


def test_sixty_four_crash_reconcile_cycles_do_not_exhaust_checkpoint_capacity(
    monkeypatch, tmp_path: Path
) -> None:
    limits = BudgetLimits(
        runtime_milliseconds=10_000_000,
        iterations=100,
        model_calls=100,
        execution_actions=100,
        changed_resources=100,
        written_bytes=10_000,
    )
    now, runs, workspaces, run, workspace, source = setup_clocked_controller(
        tmp_path, limits=limits
    )
    source_before = (source / "app.py").read_bytes()
    git_before = (source / ".git" / "HEAD").read_bytes()
    database_before = (source / "aegis.db").read_bytes()
    initial_reserved = workspace.reserved_bytes
    original_record = runs.record_workspace_event

    def fail_checkpoint_receipt(*args, **kwargs):
        receipt = kwargs["receipt"]
        if receipt.kind is WorkspaceEventKind.CHECKPOINT_CREATED:
            raise RunServiceError("simulated checkpoint receipt crash")
        return original_record(*args, **kwargs)

    monkeypatch.setattr(runs, "record_workspace_event", fail_checkpoint_receipt)
    for cycle in range(64):
        payload = f"cycle-{cycle:02d}\n"

        def worker(capability: TestWorkspaceRootCapability, value=payload) -> IterationResult:
            capability.write_text("app.py", value)
            return IterationResult(declared_written_bytes=len(value.encode()))

        crashed = ControllerService(runs, workspaces).run_bounded(
            run.specification.run_id,
            workspace.workspace_id,
            expected_source_identity_sha256=workspace.source_identity.identity_sha256,
            worker=worker,
        )
        assert crashed.code is ControllerOutcomeCode.RECONCILIATION_FAILED
        now[0] += timedelta(seconds=61)
        reconciled = ControllerService(runs, workspaces).run_bounded(
            run.specification.run_id,
            workspace.workspace_id,
            expected_source_identity_sha256=workspace.source_identity.identity_sha256,
            worker=lambda capability: pytest.fail("charged attempt must not replay"),
        )
        assert reconciled.code is ControllerOutcomeCode.UNCOMMITTED_WORKSPACE_CHANGE
        current = workspaces.store.read(workspace.workspace_id)
        assert len(current.checkpoints) == 1
        assert current.reserved_bytes == initial_reserved

    monkeypatch.setattr(runs, "record_workspace_event", original_record)
    before_success = workspaces.store.read(workspace.workspace_id)
    assert len(before_success.recent_retired_controller_checkpoints) == 16
    assert before_success.retired_controller_checkpoint_archive.archived_count == 48
    success = ControllerService(runs, workspaces).run_bounded(
        run.specification.run_id,
        workspace.workspace_id,
        expected_source_identity_sha256=workspace.source_identity.identity_sha256,
        worker=lambda capability: IterationResult(goal_complete=True),
    )
    assert success.code is ControllerOutcomeCode.RUN_TERMINAL
    final_workspace = workspaces.store.read(workspace.workspace_id)
    final_run = runs.store.read(run.specification.run_id)
    assert len(final_workspace.checkpoints) == 2
    assert sum(
        item.lifecycle is CheckpointLifecycle.COMMITTED
        for item in final_workspace.checkpoints
    ) == 1
    assert len(final_run.state.controller_commits) == 1
    assert (source / "app.py").read_bytes() == source_before
    assert (source / ".git" / "HEAD").read_bytes() == git_before
    assert (source / "aegis.db").read_bytes() == database_before
