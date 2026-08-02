from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
from pathlib import Path
from uuid import UUID

import pytest

from aegis.runs.models import (
    AUDIT_ARCHIVE_DOMAIN,
    AUDIT_ARCHIVE_INITIAL_HEX,
    ArchiveChain,
    PROGRESS_ARCHIVE_INITIAL_HEX,
    BlockReason,
    BudgetDeltas,
    BudgetLimits,
    CriterionEvaluation,
    CriterionStatus,
    FailureCode,
    Lifecycle,
    NextActionRequirements,
    RunCreateRequest,
    RunValidationError,
    SafePointRequest,
    SuccessCriterionDefinition,
)
from aegis.runs.service import (
    BudgetExceededError,
    ClockRegressionError,
    LeaseMismatchError,
    RunService,
    RunServiceError,
)
from aegis.runs.store import RunStore, canonical_json_bytes


@dataclass
class Clock:
    value: datetime

    def __call__(self) -> datetime:
        return self.value

    def advance(self, milliseconds: int) -> None:
        self.value += timedelta(milliseconds=milliseconds)


def setup_run(
    tmp_path: Path,
    *,
    runtime_ms: int = 60_000,
    required: bool = True,
    no_progress: int = 3,
):
    clock = Clock(datetime(2026, 2, 3, 4, 5, 6, 123456, tzinfo=timezone.utc))
    uuids = iter(UUID(int=value) for value in range(1, 10000))
    service = RunService(
        RunStore(tmp_path / "state"),
        uuid_factory=uuids.__next__,
        clock=clock,
    )
    criterion = SuccessCriterionDefinition(
        "done",
        "Work is complete",
        required=required,
        monotonic_counter_ids=("items",),
    )
    record = service.create_run(
        RunCreateRequest(
            "bounded goal",
            "test",
            success_criteria=(criterion,),
            budget_limits=BudgetLimits(
                runtime_milliseconds=runtime_ms,
                iterations=2,
                model_calls=2,
                execution_actions=2,
                changed_resources=3,
                written_bytes=100,
                consecutive_no_progress=no_progress,
            ),
        )
    )
    running = service.acquire_lease(
        record.specification.run_id,
        expected_revision=1,
        owner_id="controller",
        diagnostic_pid=4321,
        duration_seconds=300,
    )
    return service, clock, running


def safe_request(record, **changes):
    values = {
        "expected_revision": record.state.revision,
        "lease_id": record.state.lease.lease_id,
        "owner_id": record.state.lease.owner_id,
    }
    values.update(changes)
    return SafePointRequest(**values)


def progress_fields(*, passed: bool, counter: int):
    return {
        "criterion_evaluations": (
            CriterionEvaluation(
                "done", CriterionStatus.PASSED if passed else CriterionStatus.NOT_EVALUATED
            ),
        ),
        "completed_required_criterion_ids": ("done",) if passed else (),
        "remaining_required_criterion_ids": () if passed else ("done",),
        "monotonic_progress_counters": (("items", counter),),
    }


def test_service_assigns_uuid_timestamps_revision_sequence_and_iteration(tmp_path: Path) -> None:
    service, _, running = setup_run(tmp_path)
    assert running.specification.run_id == "00000000-0000-0000-0000-000000000001"
    assert running.specification.created_at_utc == "2026-02-03T04:05:06.123Z"
    assert running.state.lease.lease_id == "00000000-0000-0000-0000-000000000002"
    assert running.state.revision == 2
    result = service.controller_safe_point(
        running.specification.run_id,
        safe_request(running, **progress_fields(passed=False, counter=1)),
    ).record
    assert result.state.revision == 3
    assert result.state.recent_progress[-1].iteration == 1
    assert result.state.recent_audit[-1].sequence == 3


def test_clock_regression_is_rejected_atomically(tmp_path: Path) -> None:
    service, clock, running = setup_run(tmp_path)
    before = service.store.read(running.specification.run_id)
    clock.advance(-1)
    with pytest.raises(ClockRegressionError):
        service.heartbeat(
            running.specification.run_id,
            expected_revision=2,
            lease_id=running.state.lease.lease_id,
            owner_id="controller",
        )
    assert service.store.read(running.specification.run_id) == before


def test_atomic_safe_point_rolls_back_every_field_on_invalid_tail_field(tmp_path: Path) -> None:
    service, _, running = setup_run(tmp_path)
    before_path = service.store.runs_directory / f"{running.specification.run_id}.json"
    before_bytes = before_path.read_bytes()
    request = safe_request(
        running,
        budget_deltas=BudgetDeltas(iterations=1, model_calls=1),
        changed_resource_fingerprints=(hashlib.sha256(b"one").hexdigest(), "invalid"),
        **progress_fields(passed=False, counter=1),
    )
    with pytest.raises(RunValidationError, match="SHA-256"):
        service.controller_safe_point(running.specification.run_id, request)
    assert before_path.read_bytes() == before_bytes


def test_exact_budget_limit_is_valid_and_success_can_follow_final_action(tmp_path: Path) -> None:
    service, _, running = setup_run(tmp_path)
    outcome = service.controller_safe_point(
        running.specification.run_id,
        safe_request(
            running,
            budget_deltas=BudgetDeltas(
                iterations=2, model_calls=2, execution_actions=2, written_bytes=100
            ),
            **progress_fields(passed=True, counter=1),
        ),
    )
    assert outcome.record.state.lifecycle is Lifecycle.SUCCEEDED
    assert outcome.record.state.budget_usage.iterations == 2


def test_exceeding_budget_is_atomic(tmp_path: Path) -> None:
    service, _, running = setup_run(tmp_path)
    before = service.store.read(running.specification.run_id)
    with pytest.raises(BudgetExceededError, match="iterations"):
        service.controller_safe_point(
            running.specification.run_id,
            safe_request(running, budget_deltas=BudgetDeltas(iterations=3)),
        )
    assert service.store.read(running.specification.run_id) == before


def test_next_action_requirement_is_typed_and_exhaustion_is_explicit(tmp_path: Path) -> None:
    service, _, running = setup_run(tmp_path)
    with pytest.raises(RunServiceError, match="trusted typed"):
        service.controller_safe_point(
            running.specification.run_id,
            {"expected_revision": 2},  # type: ignore[arg-type]
        )
    request = safe_request(
        running,
        next_action_requirements=NextActionRequirements(iterations=3),
    )
    outcome = service.controller_safe_point(running.specification.run_id, request)
    assert outcome.record.state.lifecycle is Lifecycle.BUDGET_EXHAUSTED


def test_absent_next_requirement_does_not_imply_success_or_exhaustion(tmp_path: Path) -> None:
    service, _, running = setup_run(tmp_path)
    outcome = service.controller_safe_point(
        running.specification.run_id,
        safe_request(running),
    )
    assert outcome.record.state.lifecycle is Lifecycle.RUNNING


def test_terminal_precedence_stop_then_success_then_failure_then_stagnation(tmp_path: Path) -> None:
    service, _, running = setup_run(tmp_path)
    stopped = service.cancel_run(running.specification.run_id, expected_revision=2)
    outcome = service.controller_safe_point(
        stopped.specification.run_id,
        safe_request(
            stopped,
            unrecoverable_failure_code=FailureCode.INTERNAL_ERROR,
            next_action_requirements=NextActionRequirements(iterations=3),
            **progress_fields(passed=True, counter=1),
        ),
    )
    assert outcome.record.state.lifecycle is Lifecycle.CANCELLED

    service2, _, running2 = setup_run(tmp_path / "second", no_progress=1)
    outcome2 = service2.controller_safe_point(
        running2.specification.run_id,
        safe_request(
            running2,
            unrecoverable_failure_code=FailureCode.INTERNAL_ERROR,
            **progress_fields(passed=True, counter=0),
        ),
    )
    assert outcome2.record.state.lifecycle is Lifecycle.SUCCEEDED


def test_blocked_is_nonterminal_and_can_reacquire(tmp_path: Path) -> None:
    service, _, running = setup_run(tmp_path)
    blocked = service.controller_safe_point(
        running.specification.run_id,
        safe_request(running, blocking_reason=BlockReason.RESOURCE_UNAVAILABLE),
    ).record
    assert blocked.state.lifecycle is Lifecycle.BLOCKED
    assert blocked.state.lease is None
    resumed = service.acquire_lease(
        blocked.specification.run_id,
        expected_revision=blocked.state.revision,
        owner_id="controller",
    )
    assert resumed.state.lifecycle is Lifecycle.RUNNING
    assert resumed.state.block_reason is None


def test_zero_required_criteria_need_explicit_goal_completion(tmp_path: Path) -> None:
    service, _, running = setup_run(tmp_path, required=False)
    unchanged = service.controller_safe_point(
        running.specification.run_id, safe_request(running)
    ).record
    assert unchanged.state.lifecycle is Lifecycle.RUNNING
    completed = service.controller_safe_point(
        unchanged.specification.run_id,
        safe_request(unchanged, goal_complete=True),
    ).record
    assert completed.state.lifecycle is Lifecycle.SUCCEEDED


def test_unknown_overlap_and_decreasing_progress_are_rejected(tmp_path: Path) -> None:
    service, _, running = setup_run(tmp_path)
    with pytest.raises(RunValidationError, match="unknown required"):
        service.controller_safe_point(
            running.specification.run_id,
            safe_request(
                running,
                completed_required_criterion_ids=("missing",),
                remaining_required_criterion_ids=("done",),
                monotonic_progress_counters=(("items", 0),),
            ),
        )
    with pytest.raises(RunValidationError, match="overlap"):
        service.controller_safe_point(
            running.specification.run_id,
            safe_request(
                running,
                completed_required_criterion_ids=("done",),
                remaining_required_criterion_ids=("done",),
                monotonic_progress_counters=(("items", 0),),
            ),
        )
    advanced = service.controller_safe_point(
        running.specification.run_id,
        safe_request(running, **progress_fields(passed=False, counter=2)),
    ).record
    with pytest.raises(RunValidationError, match="decreased"):
        service.controller_safe_point(
            advanced.specification.run_id,
            safe_request(advanced, **progress_fields(passed=False, counter=1)),
        )


def test_exact_runtime_deadline_accepts_success(tmp_path: Path) -> None:
    service, clock, running = setup_run(tmp_path, runtime_ms=1000)
    clock.advance(1000)
    outcome = service.controller_safe_point(
        running.specification.run_id,
        safe_request(running, **progress_fields(passed=True, counter=1)),
    )
    assert outcome.payload_accepted
    assert outcome.record.state.lifecycle is Lifecycle.SUCCEEDED
    assert outcome.record.state.budget_usage.runtime_milliseconds == 1000


def test_exact_deadline_incomplete_can_exhaust_only_with_next_action(tmp_path: Path) -> None:
    service, clock, running = setup_run(tmp_path, runtime_ms=1000)
    clock.advance(1000)
    outcome = service.controller_safe_point(
        running.specification.run_id,
        safe_request(
            running,
            next_action_requirements=NextActionRequirements(runtime_milliseconds=1),
            **progress_fields(passed=False, counter=1),
        ),
    )
    assert outcome.payload_accepted
    assert outcome.record.state.lifecycle is Lifecycle.BUDGET_EXHAUSTED
    assert outcome.record.state.budget_usage.runtime_milliseconds == 1000


@pytest.mark.parametrize("kind", ["heartbeat", "progress"])
def test_worker_mutation_after_runtime_deadline_rejects_payload_but_persists_expiry(
    tmp_path: Path,
    kind: str,
) -> None:
    service, clock, running = setup_run(tmp_path, runtime_ms=1000)
    clock.advance(1001)
    if kind == "heartbeat":
        outcome = service.heartbeat(
            running.specification.run_id,
            expected_revision=2,
            lease_id=running.state.lease.lease_id,
            owner_id="controller",
        )
    else:
        outcome = service.controller_safe_point(
            running.specification.run_id,
            safe_request(
                running,
                budget_deltas=BudgetDeltas(iterations=1),
                **progress_fields(passed=True, counter=1),
            ),
        )
    assert not outcome.payload_accepted
    assert outcome.runtime_expired
    assert outcome.record.state.lifecycle is Lifecycle.BUDGET_EXHAUSTED
    assert outcome.record.state.budget_usage.runtime_milliseconds == 1000
    assert outcome.record.state.budget_usage.iterations == 0
    assert outcome.record.state.criterion_evaluations[0].status is CriterionStatus.NOT_EVALUATED
    assert outcome.record.state.recent_progress == ()
    assert outcome.record.state.lease is None


def test_stop_intent_wins_when_runtime_is_crossed(tmp_path: Path) -> None:
    service, clock, running = setup_run(tmp_path, runtime_ms=1000)
    stopped = service.cancel_run(running.specification.run_id, expected_revision=2)
    clock.advance(1001)
    outcome = service.heartbeat(
        stopped.specification.run_id,
        expected_revision=3,
        lease_id=stopped.state.lease.lease_id,
        owner_id="controller",
    )
    assert outcome.record.state.lifecycle is Lifecycle.CANCELLED


def test_status_deadline_is_ephemeral_and_never_exceeds_limit(tmp_path: Path) -> None:
    service, clock, running = setup_run(tmp_path, runtime_ms=1000)
    path = service.store.runs_directory / f"{running.specification.run_id}.json"
    before = path.read_bytes()
    clock.advance(10_000)
    status = service.status(running.specification.run_id)
    assert status.runtime_deadline_reached
    assert status.active_runtime_milliseconds == 1000
    assert path.read_bytes() == before


def test_pid_cannot_impersonate_lease_identity(tmp_path: Path) -> None:
    service, _, running = setup_run(tmp_path)
    with pytest.raises(LeaseMismatchError, match="both match"):
        service.controller_safe_point(
            running.specification.run_id,
            SafePointRequest(
                expected_revision=2,
                lease_id=running.state.lease.lease_id,
                owner_id="wrong-owner",
            ),
        )


def test_stale_status_does_not_recover_and_explicit_recovery_blocks(tmp_path: Path) -> None:
    service, clock, running = setup_run(tmp_path, runtime_ms=600_000)
    path = service.store.runs_directory / f"{running.specification.run_id}.json"
    before = path.read_bytes()
    clock.advance(300_001)
    status = service.status(running.specification.run_id)
    assert status.lease_stale
    assert path.read_bytes() == before
    recovered = service.recover_stale_lease(
        running.specification.run_id, expected_revision=2
    )
    assert recovered.state.lifecycle is Lifecycle.BLOCKED
    assert recovered.state.lease is None


def test_progress_and_audit_compaction_are_bounded_and_domain_separated(tmp_path: Path) -> None:
    service, _, running = setup_run(tmp_path, no_progress=100)
    current = running
    for counter in range(1, 134):
        current = service.controller_safe_point(
            current.specification.run_id,
            safe_request(current, **progress_fields(passed=False, counter=counter)),
        ).record
    assert len(current.state.recent_progress) == 32
    assert current.state.progress_archive.archived_count == 101
    assert len(current.state.recent_audit) == 128
    assert current.state.audit_archive.archived_count == 7
    assert current.state.progress_archive.cumulative_sha256 != PROGRESS_ARCHIVE_INITIAL_HEX
    assert current.state.audit_archive.cumulative_sha256 != AUDIT_ARCHIVE_INITIAL_HEX
    assert current.state.progress_archive.cumulative_sha256 != current.state.audit_archive.cumulative_sha256


def test_compaction_chain_algorithm_is_exact_and_versioned(tmp_path: Path) -> None:
    service, _, running = setup_run(tmp_path)
    entry = running.state.recent_audit[0].to_dict()
    folded = service._fold_archive(  # deterministic internal primitive
        ArchiveChain(0, AUDIT_ARCHIVE_INITIAL_HEX),
        entry,
        AUDIT_ARCHIVE_DOMAIN,
    )
    expected = hashlib.sha256(
        AUDIT_ARCHIVE_DOMAIN
        + bytes.fromhex(AUDIT_ARCHIVE_INITIAL_HEX)
        + canonical_json_bytes(entry)
    ).hexdigest()
    assert folded.archived_count == 1
    assert folded.cumulative_sha256 == expected
