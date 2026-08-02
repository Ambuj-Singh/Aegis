from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import threading
from uuid import UUID

import pytest

from aegis.runs.models import (
    APPROVAL_ARCHIVE_INITIAL_HEX,
    AUDIT_ARCHIVE_INITIAL_HEX,
    MAX_STATE_BYTES,
    PROGRESS_ARCHIVE_INITIAL_HEX,
    ApprovalAction,
    ApprovalRequest,
    ApprovalRiskLevel,
    AuthorizationGrant,
    BudgetLimits,
    Capability,
    CriterionEvaluation,
    CriterionStatus,
    ResourceScope,
    RunCreateRequest,
    RunValidationError,
    SafePointRequest,
    SuccessCriterionDefinition,
)
from aegis.runs.service import RunService
from aegis.runs.store import (
    MAX_LIST_LIMIT,
    RunConflictError,
    RunCorruptionError,
    RunNotFoundError,
    RunStore,
    RunStoreError,
    canonical_json_bytes,
)


NOW = datetime(2026, 1, 2, 3, 4, 5, 678900, tzinfo=timezone.utc)


def make_service(root: Path, start: int = 1) -> RunService:
    values = iter(UUID(int=value) for value in range(start, start + 10000))
    return RunService(RunStore(root), uuid_factory=values.__next__, clock=lambda: NOW)


def create(service: RunService, goal: str = "goal"):
    return service.create_run(RunCreateRequest(goal, "test"))


class MemoryStore:
    def __init__(self, record):
        self.record = record

    def mutate(self, run_id, expected_revision, update):
        assert run_id == self.record.specification.run_id
        if self.record.state.revision != expected_revision:
            raise RunConflictError("revision conflict")
        self.record = update(self.record)
        return self.record

    def read(self, run_id):
        assert run_id == self.record.specification.run_id
        return self.record


def test_missing_reads_are_strictly_read_only(tmp_path: Path) -> None:
    root = tmp_path / "missing" / "state"
    store = RunStore(root)
    with pytest.raises(RunNotFoundError):
        store.read("00000000-0000-0000-0000-000000000001")
    assert store.list() == ([], None)
    assert not root.exists()


def test_create_uses_canonical_json_checksum_and_restrictive_modes(tmp_path: Path) -> None:
    root = tmp_path / "state"
    record = create(make_service(root))
    path = root / "runs" / f"{record.specification.run_id}.json"
    encoded = path.read_bytes()
    envelope = json.loads(encoded)
    assert encoded == canonical_json_bytes(envelope) + b"\n"
    assert envelope["payload_sha256"] == hashlib.sha256(
        canonical_json_bytes(envelope["payload"])
    ).hexdigest()
    assert path.stat().st_mode & 0o777 == 0o600
    assert root.stat().st_mode & 0o777 == 0o700
    assert (root / "runs").stat().st_mode & 0o777 == 0o700


def test_checksum_detects_corruption_but_is_not_authentication(tmp_path: Path) -> None:
    root = tmp_path / "state"
    record = create(make_service(root))
    path = root / "runs" / f"{record.specification.run_id}.json"
    envelope = json.loads(path.read_bytes())
    envelope["payload"]["specification"]["goal"] = "changed"
    path.write_bytes(canonical_json_bytes(envelope) + b"\n")
    with pytest.raises(RunCorruptionError, match="not authentication"):
        RunStore(root).read(record.specification.run_id)


def test_noncanonical_json_and_duplicate_keys_are_rejected(tmp_path: Path) -> None:
    root = tmp_path / "state"
    record = create(make_service(root))
    path = root / "runs" / f"{record.specification.run_id}.json"
    path.write_bytes(path.read_bytes().replace(b'{"format_version":1,', b'{"format_version":1,"format_version":1,'))
    with pytest.raises(RunCorruptionError, match="duplicate JSON key"):
        RunStore(root).read(record.specification.run_id)


def test_revision_compare_and_swap(tmp_path: Path) -> None:
    service = make_service(tmp_path / "state")
    record = create(service)
    service.cancel_run(record.specification.run_id, expected_revision=1)
    with pytest.raises(RunConflictError, match="revision conflict"):
        service.cancel_run(record.specification.run_id, expected_revision=1)


def test_list_is_ordered_bounded_and_paginated(tmp_path: Path) -> None:
    service = make_service(tmp_path / "state", start=10)
    created = [create(service, f"goal {number}") for number in range(4)]
    first, cursor = service.list_runs(limit=2)
    second, final_cursor = service.list_runs(limit=2, after=cursor)
    assert [item.specification.run_id for item in first + second] == sorted(
        item.specification.run_id for item in created
    )
    assert cursor == first[-1].specification.run_id
    assert final_cursor is None
    with pytest.raises(RunStoreError, match="between"):
        service.list_runs(limit=MAX_LIST_LIMIT + 1)


def test_list_ignores_symlinks_temporary_and_unrelated_files(tmp_path: Path) -> None:
    root = tmp_path / "state"
    service = make_service(root)
    record = create(service)
    runs = root / "runs"
    (runs / "notes.txt").write_text("ignored")
    (runs / ".temporary.tmp").write_text("ignored")
    (runs / "00000000-0000-0000-0000-000000000099.json").symlink_to(
        runs / f"{record.specification.run_id}.json"
    )
    records, _ = service.list_runs()
    assert [item.specification.run_id for item in records] == [record.specification.run_id]


def test_symlinked_state_root_and_runs_directory_fail_closed(tmp_path: Path) -> None:
    actual = tmp_path / "actual"
    actual.mkdir()
    root_link = tmp_path / "root-link"
    root_link.symlink_to(actual, target_is_directory=True)
    with pytest.raises(RunStoreError, match="no-follow"):
        RunStore(root_link).list()

    root = tmp_path / "state"
    root.mkdir(mode=0o700)
    target = tmp_path / "target"
    target.mkdir()
    (root / "runs").symlink_to(target, target_is_directory=True)
    with pytest.raises(RunStoreError, match="no-follow"):
        RunStore(root).list()


def test_state_size_limit_and_worst_case_legal_shape(tmp_path: Path) -> None:
    service = make_service(tmp_path / "state")
    scopes = tuple(
        ResourceScope(f"s{i}", "opaque", "x" * 2048) for i in range(32)
    )
    criteria = tuple(
        SuccessCriterionDefinition(
            f"c{i}", "d" * 1024, monotonic_counter_ids=((f"m{i}",) if i < 64 else ())
        )
        for i in range(64)
    )
    request = RunCreateRequest(
        "g" * 8192,
        "domain",
        scopes=scopes,
        authorization_manifest=tuple(
            AuthorizationGrant(
                f"s{index // len(Capability)}",
                list(Capability)[index % len(Capability)],
            )
            for index in range(128)
        ),
        success_criteria=criteria,
        budget_limits=BudgetLimits(changed_resources=1024),
    )
    record = service.create_run(request)
    persistent_store = service.store
    service.store = MemoryStore(record)  # type: ignore[assignment]
    record = service.acquire_lease(
        record.specification.run_id,
        expected_revision=record.state.revision,
        owner_id="controller",
        duration_seconds=300,
    )
    fingerprints = tuple(
        hashlib.sha256(str(index).encode()).hexdigest() for index in range(1024)
    )
    evaluations = tuple(
        CriterionEvaluation(item.criterion_id, CriterionStatus.NOT_EVALUATED, "é" * 256)
        for item in criteria
    )
    for value in range(1, 134):
        record = service.controller_safe_point(
            record.specification.run_id,
            SafePointRequest(
                expected_revision=record.state.revision,
                lease_id=record.state.lease.lease_id,
                owner_id="controller",
                changed_resource_fingerprints=fingerprints if value == 1 else (),
                criterion_evaluations=evaluations,
                completed_required_criterion_ids=(),
                remaining_required_criterion_ids=tuple(item.criterion_id for item in criteria),
                monotonic_progress_counters=tuple(
                    (f"m{index}", value) for index in range(64)
                ),
            ),
        ).record
    assert len(record.state.changed_resource_fingerprints) == 1024
    assert len(record.state.recent_audit) == 128
    assert len(record.state.recent_progress) == 32
    for index in range(129):
        selected_action = ApprovalAction(
                capability=Capability.RESOURCE_WRITE,
                scope_id="s31",
            action_type="replace_resource",
            metadata=(("resource", f"resource-{index}"),),
        )
        approval = service.request_approval(
            record.specification.run_id,
            expected_revision=record.state.revision,
            lease_id=record.state.lease.lease_id,
            owner_id=record.state.lease.owner_id,
            action=selected_action,
            safe_summary="s" * 512,
            risk_level=ApprovalRiskLevel.HIGH,
            lifetime_seconds=60,
        )
        record = approval.record
        if index == 128:
            break
        record = service.approve_request(
            record.specification.run_id,
            approval.request.request_id,
            expected_revision=record.state.revision,
        )
        record = service.consume_approval(
            record.specification.run_id,
            approval.request.request_id,
            expected_revision=record.state.revision,
            action=selected_action,
        )
        record = service.acquire_lease(
            record.specification.run_id,
            expected_revision=record.state.revision,
            owner_id="controller",
            duration_seconds=300,
        )
    assert len(record.state.recent_approvals) == 128
    assert record.state.approval_archive.archived_count == 1
    assert record.state.approval_archive.cumulative_sha256 != APPROVAL_ARCHIVE_INITIAL_HEX
    assert persistent_store.serialized_size(record) == 461_865
    assert 461_865 < MAX_STATE_BYTES


def test_concurrent_reads_observe_complete_old_or_new_records(tmp_path: Path) -> None:
    root = tmp_path / "state"
    service = make_service(root)
    record = create(service)
    failures: list[BaseException] = []

    def reader() -> None:
        try:
            for _ in range(100):
                observed = service.store.read(record.specification.run_id)
                assert observed.state.revision in {1, 2}
        except BaseException as exc:  # test thread must return failures to the parent
            failures.append(exc)

    thread = threading.Thread(target=reader)
    thread.start()
    service.cancel_run(record.specification.run_id, expected_revision=1)
    thread.join()
    assert failures == []


def test_archive_initial_digests_are_domain_separated() -> None:
    assert len(
        {
            AUDIT_ARCHIVE_INITIAL_HEX,
            PROGRESS_ARCHIVE_INITIAL_HEX,
            APPROVAL_ARCHIVE_INITIAL_HEX,
        }
    ) == 3


def test_pending_approval_limit_is_enforced_by_persistence(tmp_path: Path) -> None:
    service = make_service(tmp_path / "state")
    scope = ResourceScope("scope", "resource", "opaque")
    created = service.create_run(RunCreateRequest("goal", "test", scopes=(scope,)))
    running = service.acquire_lease(
        created.specification.run_id,
        expected_revision=1,
        owner_id="controller",
    )
    pending = service.request_approval(
        running.specification.run_id,
        expected_revision=2,
        lease_id=running.state.lease.lease_id,
        owner_id=running.state.lease.owner_id,
        action=ApprovalAction(
            Capability.RESOURCE_WRITE,
            "scope",
            "change",
            (("resource", "one"),),
        ),
        safe_summary="One bounded change",
        risk_level=ApprovalRiskLevel.LOW,
    ).record
    base = pending.state.recent_approvals[0]
    approvals: tuple[ApprovalRequest, ...] = tuple(
        replace(
            base,
            sequence=index,
            request_id=str(UUID(int=1000 + index)),
        )
        for index in range(1, 34)
    )
    invalid = replace(
        pending,
        state=replace(
            pending.state,
            recent_approvals=approvals,
            next_approval_sequence=34,
        ),
    )
    with pytest.raises(RunValidationError, match="too many pending"):
        service.store.serialized_size(invalid)
