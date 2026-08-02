"""Run-control invariants and atomic controller safe points."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import hashlib
from typing import Callable
from uuid import UUID, uuid4

from aegis.runs.models import (
    AUDIT_ARCHIVE_DOMAIN,
    AUDIT_ARCHIVE_INITIAL_HEX,
    MAX_ARCHIVED_ENTRIES,
    MAX_CHANGED_FINGERPRINTS,
    MAX_COUNTERS,
    MAX_CRITERIA,
    MAX_GRANTS,
    MAX_RECENT_AUDIT,
    MAX_RECENT_PROGRESS,
    MAX_SCOPES,
    PROGRESS_ARCHIVE_DOMAIN,
    PROGRESS_ARCHIVE_INITIAL_HEX,
    ActorCategory,
    ArchiveChain,
    AuditEvent,
    AuditEventType,
    AuthorizationGrant,
    BlockReason,
    BudgetDeltas,
    BudgetLimits,
    BudgetUsage,
    ControlIntent,
    CriterionEvaluation,
    CriterionStatus,
    FailureCode,
    Lease,
    Lifecycle,
    NextActionRequirements,
    ProgressObservation,
    ReasonCode,
    RunCreateRequest,
    RunRecord,
    RunSpecification,
    RunState,
    RunValidationError,
    SafePointRequest,
    TERMINAL_LIFECYCLES,
    validate_identifier,
    validate_sha256,
    validate_text,
    MAX_GOAL_BYTES,
)
from aegis.runs.store import RunConflictError, RunStore, canonical_json_bytes


UTC_TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"


class RunServiceError(RuntimeError):
    """A run-control operation is invalid for the current state."""


class LeaseMismatchError(RunServiceError):
    """Worker mutation lacks the matching active lease identity."""


class ClockRegressionError(RunServiceError):
    """The injected service clock moved behind persisted time."""


class BudgetExceededError(RunServiceError):
    """A requested usage delta would exceed a configured maximum."""


@dataclass(frozen=True)
class SafePointOutcome:
    record: RunRecord
    payload_accepted: bool
    runtime_expired: bool


@dataclass(frozen=True)
class RunStatus:
    record: RunRecord
    active_runtime_milliseconds: int
    runtime_deadline_reached: bool
    lease_stale: bool
    goal_sha256: str
    goal_utf8_bytes: int


def _system_clock() -> datetime:
    return datetime.now(timezone.utc)


class RunService:
    """Trusted service boundary for persistent run-control records."""

    def __init__(
        self,
        store: RunStore | None = None,
        *,
        uuid_factory: Callable[[], UUID] = uuid4,
        clock: Callable[[], datetime] = _system_clock,
    ) -> None:
        self.store = store or RunStore()
        self._uuid_factory = uuid_factory
        self._clock = clock

    def create_run(self, request: RunCreateRequest) -> RunRecord:
        if type(request) is not RunCreateRequest:
            raise RunServiceError("create request must be a trusted RunCreateRequest")
        self._validate_create_request(request)
        run_id = str(self._new_uuid("run ID"))
        now = self._now(None)
        specification = RunSpecification(
            run_id=run_id,
            goal=request.goal,
            domain_id=request.domain_id,
            scopes=request.scopes,
            authorization_manifest=request.authorization_manifest,
            success_criteria=request.success_criteria,
            budget_limits=request.budget_limits,
            created_at_utc=now,
        )
        evaluations = tuple(
            CriterionEvaluation(item.criterion_id, CriterionStatus.NOT_EVALUATED)
            for item in sorted(request.success_criteria, key=lambda item: item.criterion_id)
        )
        counters = tuple(
            (counter_id, 0)
            for counter_id in sorted(self._allowed_counter_ids(specification))
        )
        fingerprint = self._progress_fingerprint(evaluations, counters)
        audit = AuditEvent(
            sequence=1,
            revision=1,
            event_type=AuditEventType.CREATED,
            timestamp_utc=now,
            actor=ActorCategory.USER,
            reason_code=ReasonCode.RUN_CREATED,
            previous_lifecycle=None,
            new_lifecycle=Lifecycle.READY,
            previous_control_intent=None,
            new_control_intent=ControlIntent.NONE,
        )
        state = RunState(
            lifecycle=Lifecycle.READY,
            block_reason=None,
            control_intent=ControlIntent.NONE,
            revision=1,
            budget_usage=BudgetUsage(),
            running_interval_started_at_utc=None,
            last_accepted_clock_utc=now,
            criterion_evaluations=evaluations,
            monotonic_progress_counters=counters,
            latest_progress_fingerprint=fingerprint,
            consecutive_no_progress=0,
            progress_archive=ArchiveChain(0, PROGRESS_ARCHIVE_INITIAL_HEX),
            recent_progress=(),
            changed_resource_fingerprints=(),
            lease=None,
            audit_archive=ArchiveChain(0, AUDIT_ARCHIVE_INITIAL_HEX),
            recent_audit=(audit,),
            next_audit_sequence=2,
            next_progress_iteration=1,
        )
        record = RunRecord(specification, state)
        self.store.create(record)
        return record

    def acquire_lease(
        self,
        run_id: str,
        *,
        expected_revision: int,
        owner_id: str,
        duration_seconds: int = 60,
        diagnostic_pid: int | None = None,
    ) -> RunRecord:
        validate_identifier(owner_id, "lease owner ID")
        self._lease_duration(duration_seconds)
        if diagnostic_pid is not None and (
            isinstance(diagnostic_pid, bool) or not isinstance(diagnostic_pid, int) or diagnostic_pid <= 0
        ):
            raise RunServiceError("diagnostic PID must be a positive integer")

        def update(record: RunRecord) -> RunRecord:
            state = record.state
            if state.lifecycle not in {Lifecycle.READY, Lifecycle.PAUSED, Lifecycle.BLOCKED}:
                raise RunServiceError(f"cannot acquire a lease while run is {state.lifecycle.value}")
            if state.lease is not None:
                raise RunServiceError("run already has a lease")
            if state.budget_usage.runtime_milliseconds >= record.specification.budget_limits.runtime_milliseconds:
                raise BudgetExceededError("no active runtime remains for a new action")
            now = self._now(state.last_accepted_clock_utc)
            expires = self._lease_expiry(record, now, duration_seconds)
            lease = Lease(
                lease_id=str(self._new_uuid("lease ID")),
                owner_id=owner_id,
                diagnostic_pid=diagnostic_pid,
                acquired_at_utc=now,
                heartbeat_at_utc=now,
                expires_at_utc=expires,
            )
            reason = (
                ReasonCode.CONTROLLER_STARTED
                if state.lifecycle is Lifecycle.READY
                else ReasonCode.CONTROLLER_RESUMED
            )
            return self._replace_with_audit(
                record,
                timestamp=now,
                actor=ActorCategory.CONTROLLER,
                event_type=AuditEventType.LEASE_ACQUIRED,
                reason=reason,
                lifecycle=Lifecycle.RUNNING,
                block_reason=None,
                control_intent=ControlIntent.NONE,
                lease=lease,
                running_interval_started_at_utc=now,
                last_accepted_clock_utc=now,
            )

        return self.store.mutate(run_id, expected_revision, update)

    def heartbeat(
        self,
        run_id: str,
        *,
        expected_revision: int,
        lease_id: str,
        owner_id: str,
        duration_seconds: int = 60,
    ) -> SafePointOutcome:
        return self.controller_safe_point(
            run_id,
            SafePointRequest(
                expected_revision=expected_revision,
                lease_id=lease_id,
                owner_id=owner_id,
                lease_renewal_seconds=duration_seconds,
            ),
        )

    def controller_safe_point(
        self,
        run_id: str,
        request: SafePointRequest,
    ) -> SafePointOutcome:
        if type(request) is not SafePointRequest:
            raise RunServiceError("safe point requires a trusted typed SafePointRequest")
        if type(request.budget_deltas) is not BudgetDeltas:
            raise RunServiceError("budget deltas must be a trusted typed BudgetDeltas")
        if request.next_action_requirements is not None and type(
            request.next_action_requirements
        ) is not NextActionRequirements:
            raise RunServiceError(
                "next-action requirements must be trusted typed controller data"
            )

        expired = False

        def update(record: RunRecord) -> RunRecord:
            nonlocal expired
            state = record.state
            if state.lifecycle is not Lifecycle.RUNNING:
                raise RunServiceError("controller safe point requires a running run")
            now_dt, now = self._now_parts(state.last_accepted_clock_utc)
            self._validate_lease_identity(state, request.lease_id, request.owner_id)
            deadline = self._runtime_deadline(record)
            lease_expiry = self._parse_timestamp(state.lease.expires_at_utc)  # type: ignore[union-attr]
            runtime_already_spent = (
                state.budget_usage.runtime_milliseconds
                >= record.specification.budget_limits.runtime_milliseconds
            )
            if (
                (now_dt > deadline or (runtime_already_spent and now_dt >= deadline))
                and deadline <= lease_expiry
            ):
                expired = True
                return self._expire_runtime(record, now)
            if now_dt > lease_expiry:
                raise LeaseMismatchError("worker lease is stale; explicit recovery is required")

            return self._apply_safe_point(record, request, now_dt, now)

        result = self.store.mutate(run_id, request.expected_revision, update)
        return SafePointOutcome(result, payload_accepted=not expired, runtime_expired=expired)

    def cancel_run(self, run_id: str, *, expected_revision: int) -> RunRecord:
        def update(record: RunRecord) -> RunRecord:
            state = record.state
            if state.lifecycle in TERMINAL_LIFECYCLES:
                raise RunServiceError(f"terminal run cannot be cancelled: {state.lifecycle.value}")
            now_dt, now = self._now_parts(state.last_accepted_clock_utc)
            usage = state.budget_usage
            interval_start = state.running_interval_started_at_utc
            if state.lifecycle is Lifecycle.RUNNING:
                usage = self._accrue_runtime(record, now_dt)
                lifecycle = Lifecycle.RUNNING
                intent = ControlIntent.STOP
                reason = ReasonCode.USER_REQUESTED_STOP
            else:
                lifecycle = Lifecycle.CANCELLED
                intent = ControlIntent.NONE
                interval_start = None
                reason = ReasonCode.USER_CANCELLED
            return self._replace_with_audit(
                record,
                timestamp=now,
                actor=ActorCategory.USER,
                event_type=(
                    AuditEventType.CONTROL_INTENT_CHANGED
                    if lifecycle is Lifecycle.RUNNING
                    else AuditEventType.CANCELLED
                ),
                reason=reason,
                lifecycle=lifecycle,
                control_intent=intent,
                block_reason=None if lifecycle is Lifecycle.CANCELLED else state.block_reason,
                budget_usage=usage,
                running_interval_started_at_utc=(now if lifecycle is Lifecycle.RUNNING else interval_start),
                last_accepted_clock_utc=now,
                lease=None if lifecycle is Lifecycle.CANCELLED else state.lease,
            )

        return self.store.mutate(run_id, expected_revision, update)

    def recover_stale_lease(self, run_id: str, *, expected_revision: int) -> RunRecord:
        def update(record: RunRecord) -> RunRecord:
            state = record.state
            if state.lifecycle is not Lifecycle.RUNNING or state.lease is None:
                raise RunServiceError("run has no running lease to recover")
            now_dt, now = self._now_parts(state.last_accepted_clock_utc)
            expires = self._parse_timestamp(state.lease.expires_at_utc)
            if now_dt <= expires:
                raise RunServiceError("lease is not stale")
            usage = self._accrue_runtime(record, now_dt)
            if state.control_intent is ControlIntent.STOP:
                lifecycle = Lifecycle.CANCELLED
                reason = ReasonCode.STOP_ACKNOWLEDGED
            elif usage.runtime_milliseconds >= record.specification.budget_limits.runtime_milliseconds:
                lifecycle = Lifecycle.BUDGET_EXHAUSTED
                reason = ReasonCode.RUNTIME_DEADLINE_EXCEEDED
            else:
                lifecycle = Lifecycle.BLOCKED
                reason = ReasonCode.LEASE_EXPIRED
            return self._replace_with_audit(
                record,
                timestamp=now,
                actor=ActorCategory.SYSTEM,
                event_type=AuditEventType.STALE_LEASE_RECOVERED,
                reason=reason,
                lifecycle=lifecycle,
                block_reason=BlockReason.LEASE_EXPIRED if lifecycle is Lifecycle.BLOCKED else None,
                control_intent=ControlIntent.NONE,
                budget_usage=usage,
                running_interval_started_at_utc=None,
                last_accepted_clock_utc=now,
                lease=None,
            )

        return self.store.mutate(run_id, expected_revision, update)

    def status(self, run_id: str) -> RunStatus:
        record = self.store.read(run_id)
        now_dt, _ = self._now_parts(record.state.last_accepted_clock_utc)
        runtime = record.state.budget_usage.runtime_milliseconds
        if record.state.lifecycle is Lifecycle.RUNNING:
            runtime = self._runtime_at(record, now_dt)
        limit = record.specification.budget_limits.runtime_milliseconds
        lease_stale = bool(
            record.state.lease
            and now_dt > self._parse_timestamp(record.state.lease.expires_at_utc)
        )
        goal_bytes = record.specification.goal.encode("utf-8")
        return RunStatus(
            record=record,
            active_runtime_milliseconds=runtime,
            runtime_deadline_reached=runtime >= limit,
            lease_stale=lease_stale,
            goal_sha256=hashlib.sha256(goal_bytes).hexdigest(),
            goal_utf8_bytes=len(goal_bytes),
        )

    def list_runs(self, *, limit: int = 50, after: str | None = None) -> tuple[list[RunRecord], str | None]:
        return self.store.list(limit=limit, after=after)

    def _apply_safe_point(
        self,
        record: RunRecord,
        request: SafePointRequest,
        now_dt: datetime,
        now: str,
    ) -> RunRecord:
        state = record.state
        limits = record.specification.budget_limits
        usage = self._accrue_runtime(record, now_dt)
        usage = self._apply_budget_deltas(usage, request.budget_deltas, limits)

        fingerprints = list(state.changed_resource_fingerprints)
        existing_fingerprints = set(fingerprints)
        request_fingerprints: set[str] = set()
        for fingerprint in request.changed_resource_fingerprints:
            validate_sha256(fingerprint, "changed-resource fingerprint")
            if fingerprint in request_fingerprints:
                raise RunValidationError("duplicate changed-resource fingerprint in safe point")
            request_fingerprints.add(fingerprint)
            if fingerprint not in existing_fingerprints:
                fingerprints.append(fingerprint)
                existing_fingerprints.add(fingerprint)
        if len(fingerprints) > limits.changed_resources:
            raise BudgetExceededError("changed-resource usage would exceed its maximum")
        usage = replace(usage, changed_resources=len(fingerprints))

        evaluations = {item.criterion_id: item for item in state.criterion_evaluations}
        definitions = {item.criterion_id: item for item in record.specification.success_criteria}
        seen_evaluations: set[str] = set()
        for evaluation in request.criterion_evaluations:
            if type(evaluation) is not CriterionEvaluation:
                raise RunValidationError("criterion evaluations must be typed values")
            if evaluation.criterion_id not in definitions:
                raise RunValidationError(f"unknown criterion ID: {evaluation.criterion_id}")
            if evaluation.criterion_id in seen_evaluations:
                raise RunValidationError(f"duplicate criterion ID: {evaluation.criterion_id}")
            seen_evaluations.add(evaluation.criterion_id)
            evaluations[evaluation.criterion_id] = evaluation

        previous_passed = self._passed_required(record.specification, state.criterion_evaluations)
        counters = dict(state.monotonic_progress_counters)
        observation_requested = any(
            value is not None
            for value in (
                request.completed_required_criterion_ids,
                request.remaining_required_criterion_ids,
                request.monotonic_progress_counters,
            )
        )
        newly_passed: tuple[str, ...] = ()
        increased: tuple[tuple[str, int], ...] = ()
        progress_observation: ProgressObservation | None = None
        consecutive = state.consecutive_no_progress
        fingerprint = state.latest_progress_fingerprint

        if observation_requested:
            if request.completed_required_criterion_ids is None or request.remaining_required_criterion_ids is None or request.monotonic_progress_counters is None:
                raise RunValidationError(
                    "progress requires completed IDs, remaining IDs, and monotonic counters"
                )
            completed = self._validated_id_set(request.completed_required_criterion_ids, "completed criterion")
            remaining = self._validated_id_set(request.remaining_required_criterion_ids, "remaining criterion")
            required = {item.criterion_id for item in record.specification.success_criteria if item.required}
            unknown = (completed | remaining) - required
            if unknown:
                raise RunValidationError(f"unknown required criterion IDs: {', '.join(sorted(unknown))}")
            overlap = completed & remaining
            if overlap:
                raise RunValidationError(f"completed and remaining criteria overlap: {', '.join(sorted(overlap))}")
            if completed | remaining != required:
                raise RunValidationError("completed and remaining IDs must partition required criteria")
            resulting_evaluations = tuple(evaluations.values())
            passed = self._passed_required(record.specification, resulting_evaluations)
            if passed != completed:
                raise RunValidationError("required criterion partition disagrees with evaluations")

            supplied_counters = self._validated_counters(
                request.monotonic_progress_counters,
                self._allowed_counter_ids(record.specification),
            )
            decreases = [key for key, value in supplied_counters.items() if value < counters[key]]
            if decreases:
                raise RunValidationError(
                    f"monotonic progress counters decreased: {', '.join(sorted(decreases))}"
                )
            increased = tuple(
                (key, supplied_counters[key])
                for key in sorted(supplied_counters)
                if supplied_counters[key] > counters[key]
            )
            counters = supplied_counters
            newly_passed = tuple(sorted(passed - previous_passed))
            made_progress = bool(newly_passed or increased)
            consecutive = 0 if made_progress else state.consecutive_no_progress + 1
            fingerprint = self._progress_fingerprint(tuple(evaluations.values()), tuple(sorted(counters.items())))
            progress_observation = ProgressObservation(
                iteration=state.next_progress_iteration,
                timestamp_utc=now,
                newly_passed_required_ids=newly_passed,
                increased_counters=increased,
                fingerprint=fingerprint,
                made_progress=made_progress,
            )

        if request.goal_complete and any(item.required for item in record.specification.success_criteria):
            raise RunValidationError("goal_complete is permitted only when no required criteria exist")
        if request.unrecoverable_failure_code is not None and not isinstance(
            request.unrecoverable_failure_code, FailureCode
        ):
            raise RunValidationError("unrecoverable failure must use a fixed code")
        if request.blocking_reason is not None and not isinstance(request.blocking_reason, BlockReason):
            raise RunValidationError("blocking reason must use a fixed code")
        if request.unrecoverable_failure_code and request.blocking_reason:
            raise RunValidationError("safe point cannot be both failed and temporarily blocked")

        resulting_evaluations = tuple(sorted(evaluations.values(), key=lambda item: item.criterion_id))
        all_required_passed = self._all_required_passed(
            record.specification,
            resulting_evaluations,
            explicit_empty_completion=request.goal_complete,
        )
        lifecycle = Lifecycle.RUNNING
        block_reason = None
        reason = ReasonCode.CONTROLLER_SAFE_POINT
        if state.control_intent is ControlIntent.STOP:
            lifecycle = Lifecycle.CANCELLED
            reason = ReasonCode.STOP_ACKNOWLEDGED
        elif all_required_passed:
            lifecycle = Lifecycle.SUCCEEDED
            reason = ReasonCode.SUCCESS_CRITERIA_SATISFIED
        elif request.unrecoverable_failure_code is not None:
            lifecycle = Lifecycle.FAILED
            reason = {
                FailureCode.INTERNAL_ERROR: ReasonCode.FAILURE_INTERNAL_ERROR,
                FailureCode.DOMAIN_FAILURE: ReasonCode.FAILURE_DOMAIN,
                FailureCode.RESOURCE_FAILURE: ReasonCode.FAILURE_RESOURCE,
                FailureCode.POLICY_FAILURE: ReasonCode.FAILURE_POLICY,
            }[request.unrecoverable_failure_code]
        elif progress_observation is not None and consecutive >= limits.consecutive_no_progress:
            lifecycle = Lifecycle.STAGNATED
            reason = ReasonCode.STAGNATION_LIMIT_REACHED
        elif request.next_action_requirements is not None and not self._requirements_fit(
            request.next_action_requirements, usage, limits
        ):
            lifecycle = Lifecycle.BUDGET_EXHAUSTED
            reason = ReasonCode.NEXT_ACTION_BUDGET_UNAVAILABLE
        elif request.blocking_reason is not None:
            lifecycle = Lifecycle.BLOCKED
            block_reason = request.blocking_reason
            reason = ReasonCode.TEMPORARILY_BLOCKED

        lease = state.lease
        interval_start: str | None = now
        control_intent = state.control_intent
        if lifecycle is Lifecycle.RUNNING:
            renewal = request.lease_renewal_seconds
            if renewal is not None:
                self._lease_duration(renewal)
                lease = replace(
                    lease,
                    heartbeat_at_utc=now,
                    expires_at_utc=self._lease_expiry_with_usage(record, usage, now, renewal),
                )
            else:
                lease = replace(lease, heartbeat_at_utc=now)  # type: ignore[arg-type]
        else:
            lease = None
            interval_start = None
            control_intent = ControlIntent.NONE

        progress_archive = state.progress_archive
        recent_progress = state.recent_progress
        next_iteration = state.next_progress_iteration
        if progress_observation is not None:
            progress_archive, recent_progress = self._append_progress(
                progress_archive, recent_progress, progress_observation
            )
            next_iteration += 1

        replacement = replace(
            state,
            lifecycle=lifecycle,
            block_reason=block_reason,
            control_intent=control_intent,
            budget_usage=usage,
            running_interval_started_at_utc=interval_start,
            last_accepted_clock_utc=now,
            criterion_evaluations=resulting_evaluations,
            monotonic_progress_counters=tuple(sorted(counters.items())),
            latest_progress_fingerprint=fingerprint,
            consecutive_no_progress=consecutive,
            progress_archive=progress_archive,
            recent_progress=recent_progress,
            changed_resource_fingerprints=tuple(fingerprints),
            lease=lease,
            next_progress_iteration=next_iteration,
        )
        return self._replace_with_audit_state(
            record,
            replacement,
            timestamp=now,
            actor=ActorCategory.CONTROLLER,
            event_type=AuditEventType.SAFE_POINT_RECORDED,
            reason=reason,
        )

    def _expire_runtime(self, record: RunRecord, now: str) -> RunRecord:
        state = record.state
        usage = replace(
            state.budget_usage,
            runtime_milliseconds=record.specification.budget_limits.runtime_milliseconds,
        )
        if state.control_intent is ControlIntent.STOP:
            lifecycle = Lifecycle.CANCELLED
            reason = ReasonCode.STOP_ACKNOWLEDGED
        elif self._all_required_passed(record.specification, state.criterion_evaluations):
            lifecycle = Lifecycle.SUCCEEDED
            reason = ReasonCode.SUCCESS_CRITERIA_SATISFIED
        else:
            lifecycle = Lifecycle.BUDGET_EXHAUSTED
            reason = ReasonCode.RUNTIME_DEADLINE_EXCEEDED
        replacement = replace(
            state,
            lifecycle=lifecycle,
            block_reason=None,
            control_intent=ControlIntent.NONE,
            budget_usage=usage,
            running_interval_started_at_utc=None,
            last_accepted_clock_utc=now,
            lease=None,
        )
        return self._replace_with_audit_state(
            record,
            replacement,
            timestamp=now,
            actor=ActorCategory.SYSTEM,
            event_type=AuditEventType.RUNTIME_EXPIRED,
            reason=reason,
        )

    def _replace_with_audit(
        self,
        record: RunRecord,
        *,
        timestamp: str,
        actor: ActorCategory,
        event_type: AuditEventType,
        reason: ReasonCode,
        **changes: object,
    ) -> RunRecord:
        replacement = replace(record.state, **changes)
        return self._replace_with_audit_state(
            record, replacement, timestamp=timestamp, actor=actor,
            event_type=event_type, reason=reason,
        )

    def _replace_with_audit_state(
        self,
        record: RunRecord,
        replacement: RunState,
        *,
        timestamp: str,
        actor: ActorCategory,
        event_type: AuditEventType,
        reason: ReasonCode,
    ) -> RunRecord:
        old = record.state
        revision = old.revision + 1
        event = AuditEvent(
            sequence=old.next_audit_sequence,
            revision=revision,
            event_type=event_type,
            timestamp_utc=timestamp,
            actor=actor,
            reason_code=reason,
            previous_lifecycle=old.lifecycle,
            new_lifecycle=replacement.lifecycle,
            previous_control_intent=old.control_intent,
            new_control_intent=replacement.control_intent,
        )
        archive, recent = self._append_audit(old.audit_archive, old.recent_audit, event)
        replacement = replace(
            replacement,
            revision=revision,
            audit_archive=archive,
            recent_audit=recent,
            next_audit_sequence=old.next_audit_sequence + 1,
        )
        return RunRecord(record.specification, replacement)

    def _append_audit(
        self,
        archive: ArchiveChain,
        recent: tuple[AuditEvent, ...],
        event: AuditEvent,
    ) -> tuple[ArchiveChain, tuple[AuditEvent, ...]]:
        values = list(recent)
        if len(values) >= MAX_RECENT_AUDIT:
            archive = self._fold_archive(archive, values.pop(0).to_dict(), AUDIT_ARCHIVE_DOMAIN)
        values.append(event)
        return archive, tuple(values)

    def _append_progress(
        self,
        archive: ArchiveChain,
        recent: tuple[ProgressObservation, ...],
        observation: ProgressObservation,
    ) -> tuple[ArchiveChain, tuple[ProgressObservation, ...]]:
        values = list(recent)
        if len(values) >= MAX_RECENT_PROGRESS:
            archive = self._fold_archive(
                archive, values.pop(0).to_dict(), PROGRESS_ARCHIVE_DOMAIN
            )
        values.append(observation)
        return archive, tuple(values)

    @staticmethod
    def _fold_archive(
        archive: ArchiveChain,
        entry: dict[str, object],
        domain: bytes,
    ) -> ArchiveChain:
        if archive.archived_count >= MAX_ARCHIVED_ENTRIES:
            raise RunServiceError("archive counter is exhausted")
        previous = bytes.fromhex(archive.cumulative_sha256)
        digest = hashlib.sha256(domain + previous + canonical_json_bytes(entry)).hexdigest()
        return ArchiveChain(archive.archived_count + 1, digest)

    @staticmethod
    def _apply_budget_deltas(
        usage: BudgetUsage,
        deltas: BudgetDeltas,
        limits: BudgetLimits,
    ) -> BudgetUsage:
        values = usage.to_dict()
        for name in ("iterations", "model_calls", "execution_actions", "written_bytes"):
            proposed = values[name] + getattr(deltas, name)
            if proposed > getattr(limits, name):
                raise BudgetExceededError(f"{name} usage would exceed its maximum")
            values[name] = proposed
        return BudgetUsage(**values)

    @staticmethod
    def _requirements_fit(
        requirements: NextActionRequirements,
        usage: BudgetUsage,
        limits: BudgetLimits,
    ) -> bool:
        for name, amount in requirements.to_dict().items():
            if getattr(usage, name) + amount > getattr(limits, name):
                return False
        return True

    def _accrue_runtime(self, record: RunRecord, now: datetime) -> BudgetUsage:
        return replace(
            record.state.budget_usage,
            runtime_milliseconds=self._runtime_at(record, now),
        )

    def _runtime_at(self, record: RunRecord, now: datetime) -> int:
        state = record.state
        current = state.budget_usage.runtime_milliseconds
        if state.lifecycle is not Lifecycle.RUNNING or state.running_interval_started_at_utc is None:
            return current
        start = self._parse_timestamp(state.running_interval_started_at_utc)
        end = now
        if state.lease is not None:
            end = min(end, self._parse_timestamp(state.lease.expires_at_utc))
        delta = max(0, int((end - start).total_seconds() * 1000))
        return min(record.specification.budget_limits.runtime_milliseconds, current + delta)

    def _runtime_deadline(self, record: RunRecord) -> datetime:
        start = record.state.running_interval_started_at_utc
        if start is None:
            raise RunServiceError("running run has no active-runtime interval")
        remaining = (
            record.specification.budget_limits.runtime_milliseconds
            - record.state.budget_usage.runtime_milliseconds
        )
        return self._parse_timestamp(start) + timedelta(milliseconds=remaining)

    def _lease_expiry(self, record: RunRecord, now: str, duration: int) -> str:
        return self._lease_expiry_with_usage(
            record, record.state.budget_usage, now, duration
        )

    def _lease_expiry_with_usage(
        self,
        record: RunRecord,
        usage: BudgetUsage,
        now: str,
        duration: int,
    ) -> str:
        now_dt = self._parse_timestamp(now)
        remaining = record.specification.budget_limits.runtime_milliseconds - usage.runtime_milliseconds
        expiry = min(
            now_dt + timedelta(seconds=duration),
            now_dt + timedelta(milliseconds=remaining),
        )
        return self._format_timestamp(expiry)

    @staticmethod
    def _validate_lease_identity(state: RunState, lease_id: str, owner_id: str) -> None:
        if state.lease is None:
            raise LeaseMismatchError("run has no active worker lease")
        if state.lease.lease_id != lease_id or state.lease.owner_id != owner_id:
            raise LeaseMismatchError("lease ID and owner ID must both match")

    @staticmethod
    def _lease_duration(value: int) -> None:
        if isinstance(value, bool) or not isinstance(value, int) or not 5 <= value <= 300:
            raise RunServiceError("lease duration must be between 5 and 300 seconds")

    def _validate_create_request(self, request: RunCreateRequest) -> None:
        validate_text(request.goal, "goal", MAX_GOAL_BYTES)
        validate_identifier(request.domain_id, "domain ID")
        if len(request.scopes) > MAX_SCOPES:
            raise RunValidationError(f"at most {MAX_SCOPES} scopes are allowed")
        if len(request.authorization_manifest) > MAX_GRANTS:
            raise RunValidationError(f"at most {MAX_GRANTS} grants are allowed")
        if len(request.success_criteria) > MAX_CRITERIA:
            raise RunValidationError(f"at most {MAX_CRITERIA} criteria are allowed")
        scope_ids = self._unique_ids(
            (scope.scope_id for scope in request.scopes), "scope ID"
        )
        grants: set[tuple[str, object]] = set()
        for grant in request.authorization_manifest:
            if type(grant) is not AuthorizationGrant:
                raise RunValidationError("authorization grants must be typed values")
            if grant.scope_id not in scope_ids:
                raise RunValidationError(f"grant references unknown scope ID: {grant.scope_id}")
            key = (grant.scope_id, grant.capability)
            if key in grants:
                raise RunValidationError("duplicate authorization grant")
            grants.add(key)
        self._unique_ids(
            (criterion.criterion_id for criterion in request.success_criteria),
            "criterion ID",
        )
        counters: set[str] = set()
        for criterion in request.success_criteria:
            for counter in criterion.monotonic_counter_ids:
                if counter in counters:
                    raise RunValidationError(f"duplicate progress counter ID: {counter}")
                counters.add(counter)
        if len(counters) > MAX_COUNTERS:
            raise RunValidationError(f"at most {MAX_COUNTERS} progress counters are allowed")

    @staticmethod
    def _unique_ids(values: object, name: str) -> set[str]:
        result: set[str] = set()
        for value in values:  # type: ignore[union-attr]
            if value in result:
                raise RunValidationError(f"duplicate {name}: {value}")
            result.add(value)
        return result

    @staticmethod
    def _validated_id_set(values: tuple[str, ...], name: str) -> set[str]:
        result: set[str] = set()
        for value in values:
            validate_identifier(value, name)
            if value in result:
                raise RunValidationError(f"duplicate {name} ID: {value}")
            result.add(value)
        return result

    @staticmethod
    def _validated_counters(
        values: tuple[tuple[str, int], ...], allowed: set[str]
    ) -> dict[str, int]:
        if len(values) > MAX_COUNTERS:
            raise RunValidationError("too many monotonic progress counters")
        result: dict[str, int] = {}
        for key, value in values:
            validate_identifier(key, "progress counter ID")
            if key in result:
                raise RunValidationError(f"duplicate progress counter ID: {key}")
            if key not in allowed:
                raise RunValidationError(f"unknown progress counter ID: {key}")
            if isinstance(value, bool) or not isinstance(value, int) or value < 0 or value > 2**63 - 1:
                raise RunValidationError(f"progress counter {key} must be a bounded non-negative integer")
            result[key] = value
        if set(result) != allowed:
            raise RunValidationError("progress counter submission must include every declared counter")
        return result

    @staticmethod
    def _allowed_counter_ids(specification: RunSpecification) -> set[str]:
        return {
            counter
            for criterion in specification.success_criteria
            for counter in criterion.monotonic_counter_ids
        }

    @staticmethod
    def _passed_required(
        specification: RunSpecification,
        evaluations: tuple[CriterionEvaluation, ...],
    ) -> set[str]:
        required = {item.criterion_id for item in specification.success_criteria if item.required}
        return {
            item.criterion_id
            for item in evaluations
            if item.criterion_id in required and item.status is CriterionStatus.PASSED
        }

    def _all_required_passed(
        self,
        specification: RunSpecification,
        evaluations: tuple[CriterionEvaluation, ...],
        *,
        explicit_empty_completion: bool = False,
    ) -> bool:
        required = {item.criterion_id for item in specification.success_criteria if item.required}
        if not required:
            return explicit_empty_completion
        return self._passed_required(specification, evaluations) == required

    @staticmethod
    def _progress_fingerprint(
        evaluations: tuple[CriterionEvaluation, ...],
        counters: tuple[tuple[str, int], ...],
    ) -> str:
        normalized = {
            "criteria": {
                item.criterion_id: item.status.value
                for item in sorted(evaluations, key=lambda item: item.criterion_id)
            },
            "monotonic_progress_counters": dict(sorted(counters)),
        }
        return hashlib.sha256(canonical_json_bytes(normalized)).hexdigest()

    def _new_uuid(self, name: str) -> UUID:
        value = self._uuid_factory()
        if type(value) is not UUID:
            raise RunServiceError(f"injected UUID factory returned an invalid {name}")
        return value

    def _now(self, previous: str | None) -> str:
        return self._now_parts(previous)[1]

    def _now_parts(self, previous: str | None) -> tuple[datetime, str]:
        value = self._clock()
        if not isinstance(value, datetime) or value.tzinfo is None:
            raise RunServiceError("service clock must return a timezone-aware datetime")
        normalized = value.astimezone(timezone.utc).replace(
            microsecond=(value.astimezone(timezone.utc).microsecond // 1000) * 1000
        )
        if previous is not None and normalized < self._parse_timestamp(previous):
            raise ClockRegressionError("service clock regressed behind persisted run time")
        return normalized, self._format_timestamp(normalized)

    @staticmethod
    def _format_timestamp(value: datetime) -> str:
        return value.astimezone(timezone.utc).strftime(UTC_TIMESTAMP_FORMAT)[:-4] + "Z"

    @staticmethod
    def _parse_timestamp(value: str) -> datetime:
        try:
            parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ")
        except (ValueError, TypeError) as exc:
            raise RunServiceError(f"invalid canonical UTC timestamp: {value!r}") from exc
        canonical = parsed.replace(tzinfo=timezone.utc)
        if RunService._format_timestamp(canonical) != value:
            raise RunServiceError(f"timestamp is not canonical UTC milliseconds: {value!r}")
        return canonical
