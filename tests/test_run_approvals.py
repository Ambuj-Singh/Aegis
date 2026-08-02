from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
from pathlib import Path
import socket
import sqlite3
import subprocess
import threading
from uuid import UUID

import pytest
from typer.testing import CliRunner

from aegis.cli import app
from aegis.cli import run as run_cli
from aegis.runs.models import (
    APPROVAL_ARCHIVE_DOMAIN,
    APPROVAL_ARCHIVE_INITIAL_HEX,
    ApprovalAction,
    ApprovalResolutionReason,
    ApprovalRiskLevel,
    ApprovalStatus,
    AuthorizationGrant,
    Capability,
    Lifecycle,
    ResourceScope,
    RunCreateRequest,
    RunValidationError,
    SafePointRequest,
)
from aegis.runs.service import ClockRegressionError, RunService, RunServiceError
from aegis.runs.store import RunConflictError, RunStore, canonical_json_bytes


@dataclass
class Clock:
    value: datetime

    def __call__(self) -> datetime:
        return self.value

    def advance(self, seconds: int) -> None:
        self.value += timedelta(seconds=seconds)


def setup_run(tmp_path: Path, *, authorized: bool = False, uuid_start: int = 1):
    clock = Clock(datetime(2026, 4, 5, 6, 7, 8, 123456, tzinfo=timezone.utc))
    uuids = iter(UUID(int=value) for value in range(uuid_start, uuid_start + 10000))
    service = RunService(
        RunStore(tmp_path / "state"),
        uuid_factory=uuids.__next__,
        clock=clock,
    )
    scope = ResourceScope("workspace", "project", "opaque-private-locator")
    grants = (
        (AuthorizationGrant("workspace", Capability.RESOURCE_WRITE),)
        if authorized
        else ()
    )
    record = service.create_run(
        RunCreateRequest(
            "approval goal",
            "test",
            scopes=(scope,),
            authorization_manifest=grants,
        )
    )
    running = service.acquire_lease(
        record.specification.run_id,
        expected_revision=1,
        owner_id="controller-owner",
        diagnostic_pid=7890,
        duration_seconds=300,
    )
    return service, clock, running


def action(resource: str = "calculator.py", *, action_type: str = "replace_file"):
    return ApprovalAction(
        capability=Capability.RESOURCE_WRITE,
        scope_id="workspace",
        action_type=action_type,
        metadata=(("resource", resource), ("version", 1)),
    )


def request(
    service: RunService,
    running,
    *,
    selected_action=None,
    summary="Replace one file",
    lifetime_seconds: int = 60,
):
    return service.request_approval(
        running.specification.run_id,
        expected_revision=running.state.revision,
        lease_id=running.state.lease.lease_id,
        owner_id=running.state.lease.owner_id,
        action=selected_action or action(),
        safe_summary=summary,
        risk_level=ApprovalRiskLevel.MEDIUM,
        lifetime_seconds=lifetime_seconds,
    )


def test_request_identity_timestamp_fingerprint_and_atomic_block(tmp_path: Path) -> None:
    service, _, running = setup_run(tmp_path)
    manifest = running.specification.authorization_manifest
    outcome = request(service, running)
    approval = outcome.request
    assert approval is not None
    assert approval.request_id == "00000000-0000-0000-0000-000000000003"
    assert approval.run_id == running.specification.run_id
    assert approval.created_at_utc == "2026-04-05T06:07:08.123Z"
    assert approval.expires_at_utc == "2026-04-05T06:08:08.123Z"
    assert approval.revision_created == 3
    expected = hashlib.sha256(
        canonical_json_bytes(
            {
                "action_type": "replace_file",
                "capability": "resource_write",
                "metadata": {"resource": "calculator.py", "version": 1},
                "run_id": running.specification.run_id,
                "scope_id": "workspace",
            }
        )
    ).hexdigest()
    assert approval.action_fingerprint == expected
    assert outcome.record.state.lifecycle is Lifecycle.BLOCKED
    assert outcome.record.state.block_reason.value == "approval_pending"
    assert outcome.record.state.lease is None
    assert outcome.record.state.revision == 3
    assert outcome.record.specification.authorization_manifest == manifest
    assert outcome.record.state.recent_audit[-1].event_type.value == "approval_requested"
    encoded_state = (
        service.store.runs_directory / f"{running.specification.run_id}.json"
    ).read_bytes()
    assert b"calculator.py" not in encoded_state


def test_action_metadata_and_summary_bounds_reject_without_mutation(tmp_path: Path) -> None:
    service, _, running = setup_run(tmp_path)
    path = service.store.runs_directory / f"{running.specification.run_id}.json"
    before = path.read_bytes()
    oversized_metadata = ApprovalAction(
        Capability.RESOURCE_WRITE,
        "workspace",
        "replace_file",
        tuple((f"field{index}", "x" * 256) for index in range(16)),
    )
    with pytest.raises(RunValidationError, match="canonical approval metadata exceeds"):
        request(service, running, selected_action=oversized_metadata)
    assert path.read_bytes() == before
    with pytest.raises(RunValidationError, match="512 UTF-8 bytes"):
        request(service, running, summary="é" * 257)
    assert path.read_bytes() == before


def test_already_authorized_action_does_not_create_approval(tmp_path: Path) -> None:
    service, _, running = setup_run(tmp_path, authorized=True)
    path = service.store.runs_directory / f"{running.specification.run_id}.json"
    before = path.read_bytes()
    with pytest.raises(RunServiceError, match="already authorized"):
        request(service, running)
    assert path.read_bytes() == before


def test_approve_and_reject_keep_run_blocked_without_resuming(tmp_path: Path) -> None:
    service, _, running = setup_run(tmp_path)
    pending = request(service, running)
    approved = service.approve_request(
        running.specification.run_id,
        pending.request.request_id,
        expected_revision=3,
    )
    item = approved.state.recent_approvals[0]
    assert item.status is ApprovalStatus.APPROVED
    assert item.resolution_reason is ApprovalResolutionReason.USER_APPROVED
    assert approved.state.lifecycle is Lifecycle.BLOCKED
    assert approved.state.block_reason.value == "approval_granted"
    assert approved.state.lease is None

    service2, _, running2 = setup_run(tmp_path / "reject")
    pending2 = request(service2, running2)
    rejected = service2.reject_request(
        running2.specification.run_id,
        pending2.request.request_id,
        expected_revision=3,
    )
    assert rejected.state.recent_approvals[0].status is ApprovalStatus.REJECTED
    assert rejected.state.lifecycle is Lifecycle.BLOCKED
    assert rejected.state.block_reason.value == "approval_rejected"


def test_stale_and_concurrent_resolution_only_allow_one_winner(tmp_path: Path) -> None:
    service, _, running = setup_run(tmp_path)
    pending = request(service, running)
    request_id = pending.request.request_id
    successes: list[str] = []
    failures: list[BaseException] = []
    barrier = threading.Barrier(2)

    def resolve(kind: str) -> None:
        try:
            barrier.wait()
            method = service.approve_request if kind == "approve" else service.reject_request
            method(running.specification.run_id, request_id, expected_revision=3)
            successes.append(kind)
        except BaseException as exc:  # thread results are asserted by the parent
            failures.append(exc)

    threads = [threading.Thread(target=resolve, args=(kind,)) for kind in ("approve", "reject")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(successes) == 1
    assert len(failures) == 1
    assert isinstance(failures[0], RunConflictError)
    final = service.store.read(running.specification.run_id)
    assert final.state.revision == 4


def test_expiry_detection_is_read_only_and_explicit_processing_mutates(tmp_path: Path) -> None:
    service, clock, running = setup_run(tmp_path)
    pending = request(service, running)
    path = service.store.runs_directory / f"{running.specification.run_id}.json"
    before = path.read_bytes()
    clock.advance(60)
    views = service.list_approvals(running.specification.run_id)
    assert views[0].expired_pending
    assert path.read_bytes() == before
    with pytest.raises(RunServiceError, match="has expired"):
        service.approve_request(
            running.specification.run_id,
            pending.request.request_id,
            expected_revision=3,
        )
    assert path.read_bytes() == before
    expired = service.expire_approvals(
        running.specification.run_id, expected_revision=3
    )
    assert expired.state.recent_approvals[0].status is ApprovalStatus.EXPIRED
    assert expired.state.block_reason.value == "approval_expired"
    assert expired.state.revision == 4
    assert expired.state.recent_audit[-1].event_type.value == "approval_expired"


def test_noop_expiry_does_not_write_or_advance_revision(
    monkeypatch,
    tmp_path: Path,
) -> None:
    service, _, running = setup_run(tmp_path)
    pending = request(service, running)
    path = service.store.runs_directory / f"{running.specification.run_id}.json"
    before = path.read_bytes()
    writes = 0
    original_write = service.store._write_record

    def counted_write(record) -> None:
        nonlocal writes
        writes += 1
        original_write(record)

    monkeypatch.setattr(service.store, "_write_record", counted_write)

    unchanged = service.expire_approvals(
        running.specification.run_id,
        expected_revision=pending.record.state.revision,
    )

    assert unchanged == pending.record
    assert unchanged.state.revision == 3
    assert writes == 0
    assert path.read_bytes() == before


def test_expiry_performs_exactly_one_atomic_revision_write(
    monkeypatch,
    tmp_path: Path,
) -> None:
    service, clock, running = setup_run(tmp_path)
    pending = request(service, running)
    clock.advance(60)
    writes = 0
    original_write = service.store._write_record

    def counted_write(record) -> None:
        nonlocal writes
        writes += 1
        original_write(record)

    monkeypatch.setattr(service.store, "_write_record", counted_write)
    expired = service.expire_approvals(
        running.specification.run_id,
        expected_revision=pending.record.state.revision,
    )

    assert writes == 1
    assert expired.state.revision == pending.record.state.revision + 1


def test_expiry_stale_revision_is_rejected_atomically(tmp_path: Path) -> None:
    service, clock, running = setup_run(tmp_path)
    pending = request(service, running)
    clock.advance(60)
    path = service.store.runs_directory / f"{running.specification.run_id}.json"
    before = path.read_bytes()

    with pytest.raises(RunConflictError, match="revision conflict"):
        service.expire_approvals(
            running.specification.run_id,
            expected_revision=pending.record.state.revision - 1,
        )

    assert path.read_bytes() == before


def test_expiry_rejects_clock_regression_without_mutation(tmp_path: Path) -> None:
    service, clock, running = setup_run(tmp_path)
    pending = request(service, running)
    path = service.store.runs_directory / f"{running.specification.run_id}.json"
    before = path.read_bytes()
    clock.value -= timedelta(seconds=1)

    with pytest.raises(ClockRegressionError, match="behind persisted run time"):
        service.expire_approvals(
            running.specification.run_id,
            expected_revision=pending.record.state.revision,
        )

    assert path.read_bytes() == before


def test_expiry_processes_all_eligible_requests_in_one_revision(tmp_path: Path) -> None:
    service, clock, running = setup_run(tmp_path)
    first = request(service, running)
    approved = service.approve_request(
        running.specification.run_id,
        first.request.request_id,
        expected_revision=first.record.state.revision,
    )
    resumed = service.acquire_lease(
        running.specification.run_id,
        expected_revision=approved.state.revision,
        owner_id="controller-owner",
    )
    second = request(service, resumed, selected_action=action("second.py"))
    clock.advance(60)

    expired = service.expire_approvals(
        running.specification.run_id,
        expected_revision=second.record.state.revision,
    )

    assert expired.state.revision == second.record.state.revision + 1
    assert [item.status for item in expired.state.recent_approvals] == [
        ApprovalStatus.EXPIRED,
        ApprovalStatus.EXPIRED,
    ]
    assert [item.event_type.value for item in expired.state.recent_audit[-2:]] == [
        "approval_expired",
        "approval_expired",
    ]


def test_expiry_block_reason_prioritizes_pending_then_usable_approved(
    tmp_path: Path,
) -> None:
    service, clock, running = setup_run(tmp_path)
    first = request(service, running, lifetime_seconds=60)
    approved = service.approve_request(
        running.specification.run_id,
        first.request.request_id,
        expected_revision=first.record.state.revision,
    )
    clock.advance(30)
    resumed = service.acquire_lease(
        running.specification.run_id,
        expected_revision=approved.state.revision,
        owner_id="controller-owner",
    )
    second = request(
        service,
        resumed,
        selected_action=action("later.py"),
        lifetime_seconds=60,
    )
    clock.advance(30)
    pending_wins = service.expire_approvals(
        running.specification.run_id,
        expected_revision=second.record.state.revision,
    )
    assert [item.status for item in pending_wins.state.recent_approvals] == [
        ApprovalStatus.EXPIRED,
        ApprovalStatus.PENDING,
    ]
    assert pending_wins.state.block_reason.value == "approval_pending"

    service2, clock2, running2 = setup_run(tmp_path / "usable")
    first2 = request(service2, running2, lifetime_seconds=120)
    approved2 = service2.approve_request(
        running2.specification.run_id,
        first2.request.request_id,
        expected_revision=first2.record.state.revision,
    )
    resumed2 = service2.acquire_lease(
        running2.specification.run_id,
        expected_revision=approved2.state.revision,
        owner_id="controller-owner",
    )
    second2 = request(
        service2,
        resumed2,
        selected_action=action("short.py"),
        lifetime_seconds=60,
    )
    clock2.advance(60)
    approved_wins = service2.expire_approvals(
        running2.specification.run_id,
        expected_revision=second2.record.state.revision,
    )
    assert [item.status for item in approved_wins.state.recent_approvals] == [
        ApprovalStatus.APPROVED,
        ApprovalStatus.EXPIRED,
    ]
    assert approved_wins.state.block_reason.value == "approval_granted"


def test_exact_match_cross_run_and_single_use_consumption(tmp_path: Path) -> None:
    service, _, running = setup_run(tmp_path)
    pending = request(service, running)
    approved = service.approve_request(
        running.specification.run_id,
        pending.request.request_id,
        expected_revision=3,
    )
    before = service.store.read(running.specification.run_id)
    with pytest.raises(RunServiceError, match="exact authorized action"):
        service.consume_approval(
            running.specification.run_id,
            pending.request.request_id,
            expected_revision=4,
            action=action("different.py"),
        )
    unchanged = service.store.read(running.specification.run_id)
    assert unchanged == before
    assert unchanged.state.recent_approvals[0].status is ApprovalStatus.APPROVED

    other_service, _, other = setup_run(tmp_path / "other", uuid_start=100)
    with pytest.raises(RunServiceError, match="not found for this run"):
        other_service.approve_request(
            other.specification.run_id,
            pending.request.request_id,
            expected_revision=2,
        )

    consumed = service.consume_approval(
        running.specification.run_id,
        pending.request.request_id,
        expected_revision=4,
        action=action(),
    )
    assert consumed.state.recent_approvals[0].status is ApprovalStatus.CONSUMED
    assert consumed.state.recent_audit[-1].event_type.value == "approval_consumed"
    with pytest.raises(RunServiceError, match="not approved"):
        service.consume_approval(
            running.specification.run_id,
            pending.request.request_id,
            expected_revision=5,
            action=action(),
        )


def test_approved_request_becomes_unusable_at_expiry_without_read_mutation(
    tmp_path: Path,
) -> None:
    service, clock, running = setup_run(tmp_path)
    pending = request(service, running)
    approved = service.approve_request(
        running.specification.run_id,
        pending.request.request_id,
        expected_revision=3,
    )
    path = service.store.runs_directory / f"{running.specification.run_id}.json"
    before = path.read_bytes()
    clock.advance(60)
    views = service.list_approvals(running.specification.run_id)
    assert views[0].expired_unusable
    assert views[0].request.status is ApprovalStatus.APPROVED
    status = service.status(running.specification.run_id)
    assert status.expired_approval_ids == (pending.request.request_id,)
    assert path.read_bytes() == before
    with pytest.raises(RunServiceError, match="expired"):
        service.consume_approval(
            running.specification.run_id,
            pending.request.request_id,
            expected_revision=approved.state.revision,
            action=action(),
        )
    assert service.store.read(running.specification.run_id) == approved

    expired = service.expire_approvals(
        running.specification.run_id,
        expected_revision=approved.state.revision,
    )
    resolved = expired.state.recent_approvals[0]
    assert resolved.status is ApprovalStatus.EXPIRED
    assert resolved.resolution_reason is ApprovalResolutionReason.LIFETIME_EXPIRED
    assert resolved.resolved_at_utc == resolved.expires_at_utc
    assert expired.state.revision == approved.state.revision + 1
    assert expired.state.lifecycle is Lifecycle.BLOCKED
    assert expired.state.block_reason.value == "approval_expired"


def test_approved_request_is_usable_immediately_before_expiry(tmp_path: Path) -> None:
    service, clock, running = setup_run(tmp_path)
    pending = request(service, running)
    approved = service.approve_request(
        running.specification.run_id,
        pending.request.request_id,
        expected_revision=pending.record.state.revision,
    )
    clock.advance(59)

    consumed = service.consume_approval(
        running.specification.run_id,
        pending.request.request_id,
        expected_revision=approved.state.revision,
        action=action(),
    )

    assert consumed.state.recent_approvals[0].status is ApprovalStatus.CONSUMED


def test_expiring_approved_request_stops_running_interval_without_resuming(
    tmp_path: Path,
) -> None:
    service, clock, running = setup_run(tmp_path)
    pending = request(service, running)
    approved = service.approve_request(
        running.specification.run_id,
        pending.request.request_id,
        expected_revision=pending.record.state.revision,
    )
    resumed = service.acquire_lease(
        running.specification.run_id,
        expected_revision=approved.state.revision,
        owner_id="controller-owner",
    )
    clock.advance(60)

    expired = service.expire_approvals(
        running.specification.run_id,
        expected_revision=resumed.state.revision,
    )

    assert expired.state.lifecycle is Lifecycle.BLOCKED
    assert expired.state.block_reason.value == "approval_expired"
    assert expired.state.lease is None
    assert expired.state.running_interval_started_at_utc is None
    assert expired.state.budget_usage.runtime_milliseconds == 60_000


def test_simultaneous_consume_and_expire_has_one_mutating_outcome(tmp_path: Path) -> None:
    service, clock, running = setup_run(tmp_path)
    pending = request(service, running)
    approved = service.approve_request(
        running.specification.run_id,
        pending.request.request_id,
        expected_revision=pending.record.state.revision,
    )
    clock.advance(60)
    successes: list[str] = []
    failures: list[BaseException] = []
    barrier = threading.Barrier(2)

    def consume() -> None:
        try:
            barrier.wait()
            service.consume_approval(
                running.specification.run_id,
                pending.request.request_id,
                expected_revision=approved.state.revision,
                action=action(),
            )
            successes.append("consumed")
        except BaseException as exc:  # thread results are asserted by the parent
            failures.append(exc)

    def expire() -> None:
        try:
            barrier.wait()
            service.expire_approvals(
                running.specification.run_id,
                expected_revision=approved.state.revision,
            )
            successes.append("expired")
        except BaseException as exc:  # thread results are asserted by the parent
            failures.append(exc)

    threads = [threading.Thread(target=consume), threading.Thread(target=expire)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert successes == ["expired"]
    assert len(failures) == 1
    assert isinstance(failures[0], (RunServiceError, RunConflictError))
    final = service.store.read(running.specification.run_id)
    assert final.state.revision == approved.state.revision + 1
    assert final.state.recent_approvals[0].status is ApprovalStatus.EXPIRED


def test_cancel_cancels_pending_and_approved_unconsumed_requests(tmp_path: Path) -> None:
    service, _, running = setup_run(tmp_path)
    first = request(service, running)
    approved = service.approve_request(
        running.specification.run_id,
        first.request.request_id,
        expected_revision=first.record.state.revision,
    )
    resumed = service.acquire_lease(
        running.specification.run_id,
        expected_revision=approved.state.revision,
        owner_id="controller-owner",
    )
    second = request(
        service,
        resumed,
        selected_action=action("second.py"),
    )
    cancelled = service.cancel_run(
        running.specification.run_id,
        expected_revision=second.record.state.revision,
    )
    assert cancelled.state.lifecycle is Lifecycle.CANCELLED
    assert [item.status for item in cancelled.state.recent_approvals] == [
        ApprovalStatus.CANCELLED,
        ApprovalStatus.CANCELLED,
    ]
    assert [item.event_type.value for item in cancelled.state.recent_audit[-2:]] == [
        "approval_cancelled",
        "approval_cancelled",
    ]
    with pytest.raises(RunServiceError, match="terminal"):
        service.approve_request(
            running.specification.run_id,
            second.request.request_id,
            expected_revision=cancelled.state.revision,
        )
    with pytest.raises(RunServiceError, match="terminal"):
        service.request_approval(
            running.specification.run_id,
            expected_revision=cancelled.state.revision,
            lease_id=running.state.lease.lease_id,
            owner_id=running.state.lease.owner_id,
            action=action(),
            safe_summary="No action is executed",
            risk_level=ApprovalRiskLevel.LOW,
        )


def test_other_terminal_transition_cancels_active_approval(tmp_path: Path) -> None:
    service, _, running = setup_run(tmp_path)
    pending = request(service, running)
    approved = service.approve_request(
        running.specification.run_id,
        pending.request.request_id,
        expected_revision=pending.record.state.revision,
    )
    resumed = service.acquire_lease(
        running.specification.run_id,
        expected_revision=approved.state.revision,
        owner_id="controller-owner",
    )

    outcome = service.controller_safe_point(
        running.specification.run_id,
        SafePointRequest(
            expected_revision=resumed.state.revision,
            lease_id=resumed.state.lease.lease_id,
            owner_id=resumed.state.lease.owner_id,
            goal_complete=True,
        ),
    )

    assert outcome.record.state.lifecycle is Lifecycle.SUCCEEDED
    assert outcome.record.state.recent_approvals[0].status is ApprovalStatus.CANCELLED
    assert outcome.record.state.recent_audit[-1].event_type.value == "approval_cancelled"


class MemoryStore:
    def __init__(self, record):
        self.record = record

    def mutate(self, run_id, expected_revision, update):
        assert run_id == self.record.specification.run_id
        if self.record.state.revision != expected_revision:
            raise RunConflictError("revision conflict")
        self.record = update(self.record)
        return self.record

    def mutate_optional(self, run_id, expected_revision, update):
        return self.mutate(run_id, expected_revision, update)

    def read(self, run_id):
        assert run_id == self.record.specification.run_id
        return self.record


def test_approval_retention_compaction_is_bounded_and_domain_separated(tmp_path: Path) -> None:
    service, _, current = setup_run(tmp_path)
    persistent_store = service.store
    memory = MemoryStore(current)
    service.store = memory  # type: ignore[assignment]
    for index in range(129):
        outcome = request(
            service,
            current,
            selected_action=action(f"file-{index}.py"),
            summary="s" * 512,
        )
        current = outcome.record
        if index == 128:
            break
        current = service.approve_request(
            current.specification.run_id,
            outcome.request.request_id,
            expected_revision=current.state.revision,
        )
        current = service.consume_approval(
            current.specification.run_id,
            outcome.request.request_id,
            expected_revision=current.state.revision,
            action=action(f"file-{index}.py"),
        )
        current = service.acquire_lease(
            current.specification.run_id,
            expected_revision=current.state.revision,
            owner_id="controller-owner",
        )
    assert len(current.state.recent_approvals) == 128
    assert current.state.approval_archive.archived_count == 1
    assert current.state.approval_archive.cumulative_sha256 != APPROVAL_ARCHIVE_INITIAL_HEX
    assert current.state.approval_archive.cumulative_sha256 not in {
        current.state.audit_archive.cumulative_sha256,
        current.state.progress_archive.cumulative_sha256,
    }
    first_request = memory.record.state.recent_approvals[0]
    assert first_request.sequence == 2
    assert persistent_store.serialized_size(current) < 2 * 1024 * 1024


def test_expired_approved_requests_are_compactable_and_do_not_exhaust_retention(
    tmp_path: Path,
) -> None:
    service, clock, current = setup_run(tmp_path)
    persistent_store = service.store
    memory = MemoryStore(current)
    service.store = memory  # type: ignore[assignment]

    for index in range(129):
        outcome = request(
            service,
            current,
            selected_action=action(f"unused-{index}.py"),
        )
        current = service.approve_request(
            current.specification.run_id,
            outcome.request.request_id,
            expected_revision=outcome.record.state.revision,
        )
        clock.advance(60)
        current = service.expire_approvals(
            current.specification.run_id,
            expected_revision=current.state.revision,
        )
        if index < 128:
            current = service.acquire_lease(
                current.specification.run_id,
                expected_revision=current.state.revision,
                owner_id="controller-owner",
            )

    assert len(current.state.recent_approvals) == 128
    assert current.state.approval_archive.archived_count == 1
    assert all(
        item.status is ApprovalStatus.EXPIRED
        for item in current.state.recent_approvals
    )
    assert persistent_store.serialized_size(current) < 2 * 1024 * 1024


def test_expiry_mutation_is_confined_to_run_state(
    monkeypatch,
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    git_directory = project / ".git"
    git_directory.mkdir(parents=True)
    sentinels = {
        project / "source.py": b"value = 1\n",
        project / "project-index.sqlite3": b"project-index-sentinel",
        project / "chat.db": b"chat-database-sentinel",
        git_directory / "HEAD": b"ref: refs/heads/main\n",
        git_directory / "index": b"git-index-sentinel",
        project / "command.marker": b"no command ran",
        project / "credential.sentinel": b"credential-not-read",
    }
    for path, payload in sentinels.items():
        path.write_bytes(payload)

    service, clock, running = setup_run(tmp_path / "control")
    pending = request(service, running)
    approved = service.approve_request(
        running.specification.run_id,
        pending.request.request_id,
        expected_revision=pending.record.state.revision,
    )
    clock.advance(60)

    def forbidden(*args, **kwargs):
        raise AssertionError("expiry crossed its persistence-only boundary")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(sqlite3, "connect", forbidden)

    expired = service.expire_approvals(
        running.specification.run_id,
        expected_revision=approved.state.revision,
    )

    assert expired.state.recent_approvals[0].status is ApprovalStatus.EXPIRED
    assert {path: path.read_bytes() for path in sentinels} == sentinels


def test_approval_archive_chain_algorithm_is_exact(tmp_path: Path) -> None:
    service, _, running = setup_run(tmp_path)
    pending = request(service, running)
    entry = pending.request.to_dict()
    folded = service._fold_archive(  # exact internal compaction primitive
        pending.record.state.approval_archive,
        entry,
        APPROVAL_ARCHIVE_DOMAIN,
    )
    expected = hashlib.sha256(
        APPROVAL_ARCHIVE_DOMAIN
        + bytes.fromhex(APPROVAL_ARCHIVE_INITIAL_HEX)
        + canonical_json_bytes(entry)
    ).hexdigest()
    assert folded.archived_count == 1
    assert folded.cumulative_sha256 == expected


runner = CliRunner()


def test_cli_redaction_approval_and_confirmation(monkeypatch, tmp_path: Path) -> None:
    service, _, running = setup_run(tmp_path)
    pending = request(
        service,
        running,
        selected_action=ApprovalAction(
            Capability.RESOURCE_WRITE,
            "workspace",
            "replace_file",
            (("resource", "hidden-action-metadata"),),
        ),
        summary="Replace the calculator implementation",
    )
    monkeypatch.setattr(run_cli, "_service", lambda: service)
    listed = runner.invoke(
        app, ["run", "approvals", running.specification.run_id]
    )
    assert listed.exit_code == 0, listed.output
    assert pending.request.request_id in listed.output
    assert "Replace the calculator implementation" in listed.output
    assert "opaque-private-locator" not in listed.output
    assert "hidden-action-metadata" not in listed.output
    assert pending.request.action_fingerprint not in listed.output
    assert "controller-owner" not in listed.output
    assert running.state.lease.lease_id not in listed.output
    assert "7890" not in listed.output

    status = runner.invoke(
        app, ["run", "status", running.specification.run_id]
    )
    assert status.exit_code == 0
    assert "Pending approvals    : 1" in status.output
    assert pending.request.request_id in status.output
    assert "Replace the calculator" not in status.output

    before = service.store.read(running.specification.run_id)
    declined = runner.invoke(
        app,
        [
            "run", "approve", running.specification.run_id,
            pending.request.request_id, "--if-revision", "3",
        ],
        input="n\n",
    )
    assert declined.exit_code == 0
    assert service.store.read(running.specification.run_id) == before

    approved = runner.invoke(
        app,
        [
            "run", "approve", running.specification.run_id,
            pending.request.request_id, "--if-revision", "3", "--yes",
        ],
    )
    assert approved.exit_code == 0, approved.output
    assert "Run remains blocked; no worker was started" in approved.output

    reject_service, _, reject_running = setup_run(tmp_path / "cli-reject", uuid_start=100)
    reject_pending = request(reject_service, reject_running)
    monkeypatch.setattr(run_cli, "_service", lambda: reject_service)
    rejected = runner.invoke(
        app,
        [
            "run", "reject", reject_running.specification.run_id,
            reject_pending.request.request_id, "--if-revision", "3", "--yes",
        ],
    )
    assert rejected.exit_code == 0, rejected.output
    assert "Approval request rejected" in rejected.output
    assert "Run remains blocked; no worker was started" in rejected.output


def test_missing_approval_list_is_read_only(monkeypatch, tmp_path: Path) -> None:
    service = RunService(RunStore(tmp_path / "absent" / "state"))
    monkeypatch.setattr(run_cli, "_service", lambda: service)
    result = runner.invoke(
        app,
        ["run", "approvals", "00000000-0000-0000-0000-000000000001"],
    )
    assert result.exit_code == 1
    assert not service.store.root.exists()
