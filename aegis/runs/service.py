"""Run-control invariants and atomic controller safe points."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import hashlib
from typing import Callable
from uuid import UUID, uuid4

from aegis.runs.models import (
    APPROVAL_ARCHIVE_DOMAIN,
    APPROVAL_ARCHIVE_INITIAL_HEX,
    AUDIT_ARCHIVE_DOMAIN,
    AUDIT_ARCHIVE_INITIAL_HEX,
    MAX_ARCHIVED_ENTRIES,
    MAX_ACTION_METADATA_BYTES,
    MAX_APPROVAL_LIFETIME_SECONDS,
    MAX_CHANGED_FINGERPRINTS,
    MAX_CONTROLLER_COMMITS,
    MAX_COUNTERS,
    MAX_CRITERIA,
    MAX_GRANTS,
    MAX_RECENT_AUDIT,
    MAX_RECENT_APPROVALS,
    MAX_RECENT_PROGRESS,
    MAX_SCOPES,
    MAX_PENDING_APPROVALS,
    MIN_APPROVAL_LIFETIME_SECONDS,
    PROGRESS_ARCHIVE_DOMAIN,
    PROGRESS_ARCHIVE_INITIAL_HEX,
    ActorCategory,
    ApprovalAction,
    ApprovalRequest,
    ApprovalResolutionReason,
    ApprovalRiskLevel,
    ApprovalStatus,
    ArchiveChain,
    AuditEvent,
    AuditEventType,
    AuthorizationGrant,
    BlockReason,
    BudgetDeltas,
    BudgetLimits,
    BudgetUsage,
    ControlIntent,
    ControllerAttempt,
    ControllerCommitEvidence,
    CriterionEvaluation,
    CriterionStatus,
    FINAL_APPROVAL_STATUSES,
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
from aegis.runs.store import (
    RunConflictError,
    RunStore,
    canonical_json_bytes,
    canonical_run_id,
)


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
    pending_approval_ids: tuple[str, ...]
    expired_pending_approval_ids: tuple[str, ...]
    expired_approval_ids: tuple[str, ...]


@dataclass(frozen=True)
class ApprovalView:
    request: ApprovalRequest
    expired_pending: bool
    expired_unusable: bool


@dataclass(frozen=True)
class ApprovalCreationOutcome:
    record: RunRecord
    request: ApprovalRequest | None
    runtime_expired: bool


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
            approval_archive=ArchiveChain(0, APPROVAL_ARCHIVE_INITIAL_HEX),
            recent_approvals=(),
            next_approval_sequence=1,
            lease=None,
            audit_archive=ArchiveChain(0, AUDIT_ARCHIVE_INITIAL_HEX),
            recent_audit=(audit,),
            next_audit_sequence=2,
            next_progress_iteration=1,
            controller_attempt=None,
            last_resolved_controller_attempt=None,
            controller_commits=(),
        )
        record = RunRecord(specification, state)
        self.store.create(record)
        return record

    def record_workspace_event(
        self,
        run_id: str,
        *,
        expected_revision: int,
        receipt: object,
    ) -> RunRecord:
        """Record one completed workspace receipt without coupling the stores."""

        from aegis.workspaces.models import WorkspaceEventKind, WorkspaceReceipt

        if type(receipt) is not WorkspaceReceipt:
            raise RunServiceError("workspace event requires a trusted typed receipt")
        expected_fingerprint = hashlib.sha256(
            b"AEGIS-WORKSPACE-OPERATION-V1\x00"
            + canonical_json_bytes(
                {
                    "checkpoint_id": receipt.checkpoint_id,
                    "kind": receipt.kind.value,
                    "revision": receipt.workspace_revision,
                    "workspace_id": receipt.workspace_id,
                }
            )
        ).hexdigest()
        if receipt.operation_result_fingerprint != expected_fingerprint:
            raise RunServiceError("workspace receipt fingerprint is inconsistent")
        mappings = {
            WorkspaceEventKind.WORKSPACE_CREATED: (
                AuditEventType.WORKSPACE_CREATED,
                ReasonCode.WORKSPACE_CREATED,
            ),
            WorkspaceEventKind.CHECKPOINT_CREATED: (
                AuditEventType.WORKSPACE_CHECKPOINT_CREATED,
                ReasonCode.WORKSPACE_CHECKPOINT_CREATED,
            ),
            WorkspaceEventKind.CHECKPOINT_VERIFIED: (
                AuditEventType.WORKSPACE_CHECKPOINT_VERIFIED,
                ReasonCode.WORKSPACE_CHECKPOINT_VERIFIED,
            ),
            WorkspaceEventKind.RESTORE_REQUESTED: (
                AuditEventType.WORKSPACE_RESTORE_REQUESTED,
                ReasonCode.WORKSPACE_RESTORE_REQUESTED,
            ),
            WorkspaceEventKind.RESTORE_COMPLETED: (
                AuditEventType.WORKSPACE_RESTORE_COMPLETED,
                ReasonCode.WORKSPACE_RESTORE_COMPLETED,
            ),
            WorkspaceEventKind.WORKSPACE_DISCARDED: (
                AuditEventType.WORKSPACE_DISCARDED,
                ReasonCode.WORKSPACE_DISCARDED,
            ),
            WorkspaceEventKind.LEASE_RECOVERED: (
                AuditEventType.WORKSPACE_LEASE_RECOVERED,
                ReasonCode.WORKSPACE_LEASE_RECOVERED,
            ),
        }
        event_type, reason = mappings[receipt.kind]

        def update(record: RunRecord) -> RunRecord:
            timestamp_dt = self._parse_timestamp(receipt.timestamp_utc)
            previous_dt = self._parse_timestamp(record.state.last_accepted_clock_utc)
            if timestamp_dt < previous_dt:
                raise ClockRegressionError(
                    "workspace receipt timestamp precedes persisted run time"
                )
            return self._replace_with_audit(
                record,
                timestamp=receipt.timestamp_utc,
                actor=ActorCategory.CONTROLLER,
                event_type=event_type,
                reason=reason,
                last_accepted_clock_utc=receipt.timestamp_utc,
            )

        return self.store.mutate(run_id, expected_revision, update)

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
            if any(
                item.status is ApprovalStatus.PENDING
                for item in state.recent_approvals
            ):
                raise RunServiceError(
                    "run cannot resume while approval requests remain pending"
                )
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

    def release_lease(
        self,
        run_id: str,
        *,
        expected_revision: int,
        lease_id: str,
        owner_id: str,
    ) -> RunRecord:
        """End a synchronous controller invocation without implying completion."""

        def update(record: RunRecord) -> RunRecord:
            state = record.state
            if state.lifecycle is not Lifecycle.RUNNING:
                raise RunServiceError("run lease release requires a running run")
            if state.controller_attempt is not None:
                raise RunServiceError("run lease cannot be released with a pending attempt")
            self._validate_lease_identity(state, lease_id, owner_id)
            now_dt, now = self._now_parts(state.last_accepted_clock_utc)
            usage = self._accrue_runtime(record, now_dt)
            return self._replace_with_audit(
                record,
                timestamp=now,
                actor=ActorCategory.CONTROLLER,
                event_type=AuditEventType.LEASE_RELEASED,
                reason=ReasonCode.PAUSE_ACKNOWLEDGED,
                lifecycle=Lifecycle.PAUSED,
                block_reason=None,
                control_intent=ControlIntent.NONE,
                budget_usage=usage,
                running_interval_started_at_utc=None,
                last_accepted_clock_utc=now,
                lease=None,
            )

        return self.store.mutate(run_id, expected_revision, update)

    def begin_controller_attempt(
        self,
        run_id: str,
        *,
        expected_revision: int,
        lease_id: str,
        owner_id: str,
        invocation_id: str,
        workspace_id: str,
        source_identity_sha256: str,
        baseline_checkpoint_id: str,
        baseline_tree_fingerprint: str,
        worker_policy_digest: str | None = None,
    ) -> RunRecord:
        """Charge and persist one controller attempt before workspace mutation."""

        for value in (invocation_id, workspace_id, baseline_checkpoint_id):
            canonical_run_id(value)
        validate_sha256(source_identity_sha256, "controller source identity")
        validate_sha256(baseline_tree_fingerprint, "controller baseline tree")
        if worker_policy_digest is not None:
            validate_sha256(worker_policy_digest, "worker policy digest")

        def update(record: RunRecord) -> RunRecord:
            state = record.state
            if state.lifecycle is not Lifecycle.RUNNING:
                raise RunServiceError("controller attempt requires a running run")
            self._validate_lease_identity(state, lease_id, owner_id)
            if state.controller_attempt is not None:
                raise RunServiceError("run already has a pending controller attempt")
            if state.last_resolved_controller_attempt is not None:
                raise RunServiceError("resolved controller attempt requires checkpoint reconciliation")
            now_dt, now = self._now_parts(state.last_accepted_clock_utc)
            if now_dt > self._parse_timestamp(state.lease.expires_at_utc):  # type: ignore[union-attr]
                raise LeaseMismatchError("worker lease is stale; explicit recovery is required")
            usage = self._accrue_runtime(record, now_dt)
            usage = self._apply_budget_deltas(
                usage,
                BudgetDeltas(iterations=1),
                record.specification.budget_limits,
            )
            revision = state.revision + 1
            attempt = ControllerAttempt(
                attempt_id=str(self._new_uuid("controller attempt ID")),
                invocation_id=invocation_id,
                sequence=usage.iterations,
                workspace_id=workspace_id,
                source_identity_sha256=source_identity_sha256,
                baseline_checkpoint_id=baseline_checkpoint_id,
                baseline_tree_fingerprint=baseline_tree_fingerprint,
                started_at_utc=now,
                started_run_revision=revision,
                worker_policy_digest=worker_policy_digest,
            )
            replacement = replace(
                state,
                budget_usage=usage,
                running_interval_started_at_utc=now,
                last_accepted_clock_utc=now,
                controller_attempt=attempt,
            )
            return self._replace_with_audit_state(
                record,
                replacement,
                timestamp=now,
                actor=ActorCategory.CONTROLLER,
                event_type=AuditEventType.SAFE_POINT_RECORDED,
                reason=ReasonCode.CONTROLLER_SAFE_POINT,
            )

        return self.store.mutate(run_id, expected_revision, update)

    def charge_controller_attempt_action(
        self,
        run_id: str,
        *,
        expected_revision: int,
        lease_id: str,
        owner_id: str,
        attempt_id: str,
        action: str,
    ) -> RunRecord:
        """Durably charge one production action before it can begin."""

        canonical_run_id(attempt_id)
        if action not in {
            "model_call", "application", "validation_sandbox", "validation_process"
        }:
            raise RunServiceError("controller action category is invalid")

        def update(record: RunRecord) -> RunRecord:
            state = record.state
            self._validate_lease_identity(state, lease_id, owner_id)
            attempt = state.controller_attempt
            if attempt is None or attempt.attempt_id != attempt_id:
                raise RunServiceError("controller attempt identity mismatch")
            if attempt.worker_policy_digest is None:
                raise RunServiceError("test controller attempt cannot precharge actions")
            if action == "model_call":
                if attempt.charged_model_calls != 0:
                    raise RunServiceError("production iteration model call is already charged")
                deltas = BudgetDeltas(model_calls=1)
                charged = replace(attempt, charged_model_calls=1, worker_phase="model_charged")
            else:
                maximum = 1 if action == "application" else 3
                if action == "application" and attempt.charged_execution_actions != 0:
                    raise RunServiceError("application action is already charged")
                if attempt.charged_execution_actions >= maximum:
                    raise RunServiceError("production execution-action bound is exhausted")
                deltas = BudgetDeltas(execution_actions=1)
                charged = replace(
                    attempt,
                    charged_execution_actions=attempt.charged_execution_actions + 1,
                    charged_sandbox_creations=(
                        attempt.charged_sandbox_creations + 1
                        if action == "validation_sandbox"
                        else attempt.charged_sandbox_creations
                    ),
                    charged_validation_processes=(
                        attempt.charged_validation_processes + 1
                        if action == "validation_process"
                        else attempt.charged_validation_processes
                    ),
                    worker_phase=(
                        "application_charged"
                        if action == "application"
                        else (
                            "validation_sandbox_charged"
                            if action == "validation_sandbox"
                            else "validation_charged"
                        )
                    ),
                )
            now_dt, now = self._now_parts(state.last_accepted_clock_utc)
            usage = self._accrue_runtime(record, now_dt)
            usage = self._apply_budget_deltas(
                usage,
                deltas,
                record.specification.budget_limits,
            )
            return self._replace_with_audit_state(
                record,
                replace(
                    state,
                    budget_usage=usage,
                    running_interval_started_at_utc=now,
                    last_accepted_clock_utc=now,
                    controller_attempt=charged,
                ),
                timestamp=now,
                actor=ActorCategory.CONTROLLER,
                event_type=AuditEventType.SAFE_POINT_RECORDED,
                reason=ReasonCode.CONTROLLER_SAFE_POINT,
            )

        return self.store.mutate(run_id, expected_revision, update)

    def record_controller_attempt_evidence(
        self,
        run_id: str,
        *,
        expected_revision: int,
        lease_id: str,
        owner_id: str,
        attempt_id: str,
        worker_phase: str,
        worker_outcome_code: str | None = None,
        application_transaction_id: str | None = None,
        proposal_digest: str | None = None,
        final_evidence_digest: str | None = None,
        validation_transaction_id: str | None = None,
        sandbox_policy_digest: str | None = None,
        validation_receipt_id: str | None = None,
    ) -> RunRecord:
        """Record only bounded production reconciliation evidence."""

        canonical_run_id(attempt_id)
        if proposal_digest is not None:
            validate_sha256(proposal_digest, "proposal digest")
        if final_evidence_digest is not None:
            validate_sha256(final_evidence_digest, "worker final evidence digest")
        if sandbox_policy_digest is not None:
            validate_sha256(sandbox_policy_digest, "sandbox policy digest")
        for value in (validation_transaction_id, validation_receipt_id):
            if value is not None:
                canonical_run_id(value)

        def update(record: RunRecord) -> RunRecord:
            state = record.state
            self._validate_lease_identity(state, lease_id, owner_id)
            attempt = state.controller_attempt
            if attempt is None or attempt.attempt_id != attempt_id:
                raise RunServiceError("controller attempt identity mismatch")
            if attempt.worker_policy_digest is None:
                raise RunServiceError("test controller attempt cannot record worker evidence")
            now = self._now(state.last_accepted_clock_utc)
            updated = replace(
                attempt,
                worker_phase=worker_phase,
                worker_outcome_code=worker_outcome_code,
                application_transaction_id=(
                    application_transaction_id or attempt.application_transaction_id
                ),
                proposal_digest=proposal_digest or attempt.proposal_digest,
                final_evidence_digest=final_evidence_digest or attempt.final_evidence_digest,
                validation_transaction_id=(
                    validation_transaction_id or attempt.validation_transaction_id
                ),
                sandbox_policy_digest=sandbox_policy_digest or attempt.sandbox_policy_digest,
                validation_receipt_id=validation_receipt_id or attempt.validation_receipt_id,
            )
            return self._replace_with_audit_state(
                record,
                replace(state, last_accepted_clock_utc=now, controller_attempt=updated),
                timestamp=now,
                actor=ActorCategory.CONTROLLER,
                event_type=AuditEventType.SAFE_POINT_RECORDED,
                reason=ReasonCode.CONTROLLER_SAFE_POINT,
            )

        return self.store.mutate(run_id, expected_revision, update)

    def stage_controller_attempt(
        self,
        run_id: str,
        *,
        expected_revision: int,
        lease_id: str,
        owner_id: str,
        attempt_id: str,
        resulting_tree_fingerprint: str,
        checkpoint_intent_fingerprint: str,
        measured_written_bytes: int,
        changed_resource_fingerprints: tuple[str, ...],
    ) -> RunRecord:
        """Persist Aegis-measured workspace evidence before checkpoint creation."""

        canonical_run_id(attempt_id)
        validate_sha256(resulting_tree_fingerprint, "controller resulting tree")
        validate_sha256(checkpoint_intent_fingerprint, "controller checkpoint intent")

        def update(record: RunRecord) -> RunRecord:
            state = record.state
            self._validate_lease_identity(state, lease_id, owner_id)
            attempt = state.controller_attempt
            if attempt is None or attempt.attempt_id != attempt_id:
                raise RunServiceError("controller attempt identity mismatch")
            if attempt.resulting_tree_fingerprint is not None:
                expected = (
                    attempt.resulting_tree_fingerprint,
                    attempt.checkpoint_intent_fingerprint,
                    attempt.measured_written_bytes,
                    attempt.changed_resource_fingerprints,
                )
                supplied = (
                    resulting_tree_fingerprint,
                    checkpoint_intent_fingerprint,
                    measured_written_bytes,
                    changed_resource_fingerprints,
                )
                if supplied != expected:
                    raise RunServiceError("staged controller evidence is immutable")
                return record
            now = self._now(state.last_accepted_clock_utc)
            staged = replace(
                attempt,
                resulting_tree_fingerprint=resulting_tree_fingerprint,
                checkpoint_intent_fingerprint=checkpoint_intent_fingerprint,
                measured_written_bytes=measured_written_bytes,
                changed_resource_fingerprints=changed_resource_fingerprints,
            )
            return self._replace_with_audit_state(
                record,
                replace(
                    state,
                    last_accepted_clock_utc=now,
                    controller_attempt=staged,
                ),
                timestamp=now,
                actor=ActorCategory.CONTROLLER,
                event_type=AuditEventType.SAFE_POINT_RECORDED,
                reason=ReasonCode.CONTROLLER_SAFE_POINT,
            )

        return self.store.mutate_optional(run_id, expected_revision, update)

    def clear_resolved_controller_attempt(
        self,
        run_id: str,
        *,
        expected_revision: int,
        attempt_id: str,
    ) -> RunRecord:
        """Clear bounded resolved-attempt evidence after workspace retirement is durable."""

        canonical_run_id(attempt_id)

        def update(record: RunRecord) -> RunRecord:
            resolved = record.state.last_resolved_controller_attempt
            if resolved is None:
                return record
            if resolved.attempt_id != attempt_id:
                raise RunServiceError("resolved controller attempt identity mismatch")
            now = self._now(record.state.last_accepted_clock_utc)
            return self._replace_with_audit_state(
                record,
                replace(
                    record.state,
                    last_accepted_clock_utc=now,
                    last_resolved_controller_attempt=None,
                ),
                timestamp=now,
                actor=ActorCategory.CONTROLLER,
                event_type=AuditEventType.SAFE_POINT_RECORDED,
                reason=ReasonCode.CONTROLLER_SAFE_POINT,
            )

        return self.store.mutate_optional(run_id, expected_revision, update)

    def request_approval(
        self,
        run_id: str,
        *,
        expected_revision: int,
        lease_id: str,
        owner_id: str,
        action: ApprovalAction,
        safe_summary: str,
        risk_level: ApprovalRiskLevel,
        lifetime_seconds: int = 86_400,
    ) -> ApprovalCreationOutcome:
        if type(action) is not ApprovalAction:
            raise RunServiceError("approval action must be trusted typed controller data")
        if not isinstance(risk_level, ApprovalRiskLevel):
            raise RunValidationError("approval risk level must be fixed")
        validate_text(
            safe_summary,
            "approval safe summary",
            512,
            forbid_control_characters=True,
        )
        if (
            isinstance(lifetime_seconds, bool)
            or not isinstance(lifetime_seconds, int)
            or not MIN_APPROVAL_LIFETIME_SECONDS
            <= lifetime_seconds
            <= MAX_APPROVAL_LIFETIME_SECONDS
        ):
            raise RunValidationError(
                "approval lifetime must be between "
                f"{MIN_APPROVAL_LIFETIME_SECONDS} and "
                f"{MAX_APPROVAL_LIFETIME_SECONDS} seconds"
            )
        created: ApprovalRequest | None = None
        runtime_expired = False

        def update(record: RunRecord) -> RunRecord:
            nonlocal created, runtime_expired
            state = record.state
            if state.lifecycle in TERMINAL_LIFECYCLES:
                raise RunServiceError("terminal runs cannot create approval requests")
            if state.lifecycle is not Lifecycle.RUNNING:
                raise RunServiceError("approval requests require a running run")
            now_dt, now = self._now_parts(state.last_accepted_clock_utc)
            self._validate_lease_identity(state, lease_id, owner_id)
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
                runtime_expired = True
                return self._expire_runtime(record, now)
            if now_dt > lease_expiry:
                raise LeaseMismatchError("worker lease is stale; explicit recovery is required")

            fingerprint = self._action_fingerprint(record, action)
            grants = {
                (item.scope_id, item.capability)
                for item in record.specification.authorization_manifest
            }
            if (action.scope_id, action.capability) in grants:
                raise RunServiceError(
                    "action capability is already authorized for the selected scope"
                )
            pending_count = sum(
                item.status is ApprovalStatus.PENDING
                for item in state.recent_approvals
            )
            if pending_count >= MAX_PENDING_APPROVALS:
                raise RunServiceError(
                    f"run already has the maximum {MAX_PENDING_APPROVALS} pending approvals"
                )
            revision = state.revision + 1
            created = ApprovalRequest(
                sequence=state.next_approval_sequence,
                request_id=str(self._new_uuid("approval request ID")),
                run_id=record.specification.run_id,
                created_at_utc=now,
                capability=action.capability,
                scope_id=action.scope_id,
                action_type=action.action_type,
                action_fingerprint=fingerprint,
                safe_summary=safe_summary,
                risk_level=risk_level,
                expires_at_utc=self._format_timestamp(
                    now_dt + timedelta(seconds=lifetime_seconds)
                ),
                status=ApprovalStatus.PENDING,
                resolved_at_utc=None,
                resolution_reason=None,
                revision_created=revision,
            )
            approval_archive, approvals = self._append_approval(
                state.approval_archive, state.recent_approvals, created
            )
            replacement = replace(
                state,
                lifecycle=Lifecycle.BLOCKED,
                block_reason=BlockReason.APPROVAL_PENDING,
                control_intent=ControlIntent.NONE,
                budget_usage=self._accrue_runtime(record, now_dt),
                running_interval_started_at_utc=None,
                last_accepted_clock_utc=now,
                approval_archive=approval_archive,
                recent_approvals=approvals,
                next_approval_sequence=state.next_approval_sequence + 1,
                lease=None,
            )
            return self._replace_with_audit_state(
                record,
                replacement,
                timestamp=now,
                actor=ActorCategory.CONTROLLER,
                event_type=AuditEventType.APPROVAL_REQUESTED,
                reason=ReasonCode.ACTION_REQUIRES_APPROVAL,
            )

        result = self.store.mutate(run_id, expected_revision, update)
        return ApprovalCreationOutcome(result, created, runtime_expired)

    def approve_request(
        self,
        run_id: str,
        request_id: str,
        *,
        expected_revision: int,
    ) -> RunRecord:
        return self._resolve_approval(
            run_id,
            request_id,
            expected_revision=expected_revision,
            approved=True,
        )

    def reject_request(
        self,
        run_id: str,
        request_id: str,
        *,
        expected_revision: int,
    ) -> RunRecord:
        return self._resolve_approval(
            run_id,
            request_id,
            expected_revision=expected_revision,
            approved=False,
        )

    def _resolve_approval(
        self,
        run_id: str,
        request_id: str,
        *,
        expected_revision: int,
        approved: bool,
    ) -> RunRecord:
        request_id = self._canonical_request_id(request_id)

        def update(record: RunRecord) -> RunRecord:
            if record.state.lifecycle in TERMINAL_LIFECYCLES:
                raise RunServiceError("terminal runs cannot resolve approval requests")
            now_dt, now = self._now_parts(record.state.last_accepted_clock_utc)
            target = self._find_approval(record, request_id)
            if target.status is not ApprovalStatus.PENDING:
                raise RunServiceError(
                    f"approval request is not pending: {target.status.value}"
                )
            if now_dt >= self._parse_timestamp(target.expires_at_utc):
                raise RunServiceError(
                    "approval request has expired; explicit expiry processing is required"
                )
            status = ApprovalStatus.APPROVED if approved else ApprovalStatus.REJECTED
            resolution = (
                ApprovalResolutionReason.USER_APPROVED
                if approved
                else ApprovalResolutionReason.USER_REJECTED
            )
            updated = replace(
                target,
                status=status,
                resolved_at_utc=now,
                resolution_reason=resolution,
            )
            approvals = tuple(
                updated if item.request_id == request_id else item
                for item in record.state.recent_approvals
            )
            still_pending = any(item.status is ApprovalStatus.PENDING for item in approvals)
            block_reason = (
                BlockReason.APPROVAL_REJECTED
                if not approved
                else (
                    BlockReason.APPROVAL_PENDING
                    if still_pending
                    else BlockReason.APPROVAL_GRANTED
                )
            )
            replacement = replace(
                record.state,
                lifecycle=Lifecycle.BLOCKED,
                block_reason=block_reason,
                control_intent=ControlIntent.NONE,
                last_accepted_clock_utc=now,
                recent_approvals=approvals,
                lease=None,
                running_interval_started_at_utc=None,
            )
            return self._replace_with_audit_state(
                record,
                replacement,
                timestamp=now,
                actor=ActorCategory.USER,
                event_type=(
                    AuditEventType.APPROVAL_APPROVED
                    if approved
                    else AuditEventType.APPROVAL_REJECTED
                ),
                reason=(
                    ReasonCode.USER_APPROVED_ACTION
                    if approved
                    else ReasonCode.USER_REJECTED_ACTION
                ),
            )

        return self.store.mutate(run_id, expected_revision, update)

    def expire_approvals(self, run_id: str, *, expected_revision: int) -> RunRecord:
        def update(record: RunRecord) -> RunRecord:
            if record.state.lifecycle in TERMINAL_LIFECYCLES:
                raise RunServiceError("terminal runs cannot expire approval requests")
            now_dt, now = self._now_parts(record.state.last_accepted_clock_utc)
            expired_ids = {
                item.request_id
                for item in record.state.recent_approvals
                if item.status in {ApprovalStatus.PENDING, ApprovalStatus.APPROVED}
                and now_dt >= self._parse_timestamp(item.expires_at_utc)
            }
            if not expired_ids:
                return record
            approvals = tuple(
                replace(
                    item,
                    status=ApprovalStatus.EXPIRED,
                    resolved_at_utc=now,
                    resolution_reason=ApprovalResolutionReason.LIFETIME_EXPIRED,
                )
                if item.request_id in expired_ids
                else item
                for item in record.state.recent_approvals
            )
            still_pending = any(item.status is ApprovalStatus.PENDING for item in approvals)
            usable_approved = any(
                item.status is ApprovalStatus.APPROVED
                and now_dt < self._parse_timestamp(item.expires_at_utc)
                for item in approvals
            )
            usage = record.state.budget_usage
            if record.state.lifecycle is Lifecycle.RUNNING:
                usage = self._accrue_runtime(record, now_dt)
            replacement = replace(
                record.state,
                lifecycle=Lifecycle.BLOCKED,
                block_reason=(
                    BlockReason.APPROVAL_PENDING
                    if still_pending
                    else (
                        BlockReason.APPROVAL_GRANTED
                        if usable_approved
                        else BlockReason.APPROVAL_EXPIRED
                    )
                ),
                control_intent=ControlIntent.NONE,
                budget_usage=usage,
                last_accepted_clock_utc=now,
                recent_approvals=approvals,
                lease=None,
                running_interval_started_at_utc=None,
            )
            return self._replace_with_audit_state(
                record,
                replacement,
                timestamp=now,
                actor=ActorCategory.SYSTEM,
                event_type=AuditEventType.APPROVAL_EXPIRED,
                reason=ReasonCode.APPROVAL_LIFETIME_EXPIRED,
                additional_audit=tuple(
                    (
                        AuditEventType.APPROVAL_EXPIRED,
                        ActorCategory.SYSTEM,
                        ReasonCode.APPROVAL_LIFETIME_EXPIRED,
                    )
                    for _ in range(len(expired_ids) - 1)
                ),
            )

        return self.store.mutate_optional(run_id, expected_revision, update)

    def consume_approval(
        self,
        run_id: str,
        request_id: str,
        *,
        expected_revision: int,
        action: ApprovalAction,
    ) -> RunRecord:
        if type(action) is not ApprovalAction:
            raise RunServiceError("approval action must be trusted typed controller data")
        request_id = self._canonical_request_id(request_id)

        def update(record: RunRecord) -> RunRecord:
            if record.state.lifecycle in TERMINAL_LIFECYCLES:
                raise RunServiceError("terminal runs cannot consume approval requests")
            now_dt, now = self._now_parts(record.state.last_accepted_clock_utc)
            target = self._find_approval(record, request_id)
            if target.status is not ApprovalStatus.APPROVED:
                raise RunServiceError(
                    f"approval request is not approved: {target.status.value}"
                )
            if now_dt >= self._parse_timestamp(target.expires_at_utc):
                raise RunServiceError("approved request has expired and cannot be consumed")
            fingerprint = self._action_fingerprint(record, action)
            if (
                target.capability is not action.capability
                or target.scope_id != action.scope_id
                or target.action_type != action.action_type
                or target.action_fingerprint != fingerprint
            ):
                raise RunServiceError("approval does not match the exact authorized action")
            consumed = replace(
                target,
                status=ApprovalStatus.CONSUMED,
                resolved_at_utc=now,
                resolution_reason=ApprovalResolutionReason.AUTHORIZED_ACTION_CONSUMED,
            )
            approvals = tuple(
                consumed if item.request_id == request_id else item
                for item in record.state.recent_approvals
            )
            replacement = replace(
                record.state,
                last_accepted_clock_utc=now,
                recent_approvals=approvals,
            )
            return self._replace_with_audit_state(
                record,
                replacement,
                timestamp=now,
                actor=ActorCategory.CONTROLLER,
                event_type=AuditEventType.APPROVAL_CONSUMED,
                reason=ReasonCode.AUTHORIZED_ACTION_CONSUMED,
            )

        return self.store.mutate(run_id, expected_revision, update)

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
        pending = tuple(
            item.request_id
            for item in record.state.recent_approvals
            if item.status is ApprovalStatus.PENDING
            and now_dt < self._parse_timestamp(item.expires_at_utc)
        )
        expired_pending = tuple(
            item.request_id
            for item in record.state.recent_approvals
            if item.status is ApprovalStatus.PENDING
            and now_dt >= self._parse_timestamp(item.expires_at_utc)
        )
        expired_approvals = tuple(
            item.request_id
            for item in record.state.recent_approvals
            if item.status in {ApprovalStatus.PENDING, ApprovalStatus.APPROVED}
            and now_dt >= self._parse_timestamp(item.expires_at_utc)
        )
        return RunStatus(
            record=record,
            active_runtime_milliseconds=runtime,
            runtime_deadline_reached=runtime >= limit,
            lease_stale=lease_stale,
            goal_sha256=hashlib.sha256(goal_bytes).hexdigest(),
            goal_utf8_bytes=len(goal_bytes),
            pending_approval_ids=pending,
            expired_pending_approval_ids=expired_pending,
            expired_approval_ids=expired_approvals,
        )

    def list_runs(self, *, limit: int = 50, after: str | None = None) -> tuple[list[RunRecord], str | None]:
        return self.store.list(limit=limit, after=after)

    def list_approvals(self, run_id: str) -> tuple[ApprovalView, ...]:
        record = self.store.read(run_id)
        now_dt, _ = self._now_parts(record.state.last_accepted_clock_utc)
        return tuple(
            ApprovalView(
                request=item,
                expired_pending=(
                    item.status is ApprovalStatus.PENDING
                    and now_dt >= self._parse_timestamp(item.expires_at_utc)
                ),
                expired_unusable=(
                    item.status in {ApprovalStatus.PENDING, ApprovalStatus.APPROVED}
                    and now_dt >= self._parse_timestamp(item.expires_at_utc)
                ),
            )
            for item in sorted(record.state.recent_approvals, key=lambda value: value.sequence)
        )

    def _apply_safe_point(
        self,
        record: RunRecord,
        request: SafePointRequest,
        now_dt: datetime,
        now: str,
    ) -> RunRecord:
        state = record.state
        limits = record.specification.budget_limits
        attempt = state.controller_attempt
        commit = request.controller_commit_evidence
        if attempt is None:
            if request.controller_attempt_id is not None or commit is not None:
                raise RunServiceError("run has no pending controller attempt")
        else:
            if request.controller_attempt_id != attempt.attempt_id:
                raise RunServiceError("controller safe point attempt identity mismatch")
            if request.budget_deltas.iterations != 0:
                raise RunServiceError("controller iteration attempt was already charged")
            if commit is not None:
                if attempt.resulting_tree_fingerprint is None:
                    raise RunServiceError("controller attempt has no staged workspace evidence")
                expected_commit = (
                    attempt.attempt_id,
                    attempt.sequence,
                    attempt.workspace_id,
                    attempt.checkpoint_intent_fingerprint,
                    attempt.resulting_tree_fingerprint,
                    state.revision + 1,
                )
                supplied_commit = (
                    commit.attempt_id,
                    commit.iteration_sequence,
                    commit.workspace_id,
                    commit.checkpoint_intent_fingerprint,
                    commit.resulting_tree_fingerprint,
                    commit.committed_run_revision,
                )
                if supplied_commit != expected_commit:
                    raise RunServiceError("controller commit evidence does not match staged attempt")
                if request.budget_deltas.written_bytes != attempt.measured_written_bytes:
                    raise RunServiceError("controller written-byte evidence mismatch")
                if request.changed_resource_fingerprints != attempt.changed_resource_fingerprints:
                    raise RunServiceError("controller changed-resource evidence mismatch")
            elif (
                request.changed_resource_fingerprints
                or request.budget_deltas.model_calls
                or request.budget_deltas.execution_actions
                or request.budget_deltas.written_bytes
            ):
                raise RunServiceError("aborted controller attempt cannot charge result budgets")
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
            controller_attempt=None if attempt is not None else state.controller_attempt,
            last_resolved_controller_attempt=(
                None
                if commit is not None
                else attempt
                if attempt is not None
                else state.last_resolved_controller_attempt
            ),
            controller_commits=(
                (*state.controller_commits, commit)
                if commit is not None
                else state.controller_commits
            ),
        )
        if len(replacement.controller_commits) > MAX_CONTROLLER_COMMITS:
            raise RunServiceError("controller commit evidence reached its fixed limit")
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
        additional_audit: tuple[
            tuple[AuditEventType, ActorCategory, ReasonCode], ...
        ] = (),
        **changes: object,
    ) -> RunRecord:
        replacement = replace(record.state, **changes)
        return self._replace_with_audit_state(
            record, replacement, timestamp=timestamp, actor=actor,
            event_type=event_type, reason=reason,
            additional_audit=additional_audit,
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
        additional_audit: tuple[
            tuple[AuditEventType, ActorCategory, ReasonCode], ...
        ] = (),
    ) -> RunRecord:
        old = record.state
        if replacement.lifecycle in TERMINAL_LIFECYCLES:
            replacement = replace(
                replacement,
                last_resolved_controller_attempt=(
                    replacement.controller_attempt
                    or replacement.last_resolved_controller_attempt
                ),
                controller_attempt=None,
            )
            active_approval_count = sum(
                item.status in {ApprovalStatus.PENDING, ApprovalStatus.APPROVED}
                for item in replacement.recent_approvals
            )
            if active_approval_count:
                replacement = replace(
                    replacement,
                    recent_approvals=tuple(
                        replace(
                            item,
                            status=ApprovalStatus.CANCELLED,
                            resolved_at_utc=timestamp,
                            resolution_reason=ApprovalResolutionReason.RUN_CANCELLED,
                        )
                        if item.status in {
                            ApprovalStatus.PENDING,
                            ApprovalStatus.APPROVED,
                        }
                        else item
                        for item in replacement.recent_approvals
                    ),
                )
                additional_audit += tuple(
                    (
                        AuditEventType.APPROVAL_CANCELLED,
                        actor,
                        ReasonCode.RUN_CANCELLED_APPROVAL,
                    )
                    for _ in range(active_approval_count)
                )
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
        next_sequence = old.next_audit_sequence + 1
        for extra_type, extra_actor, extra_reason in additional_audit:
            extra = AuditEvent(
                sequence=next_sequence,
                revision=revision,
                event_type=extra_type,
                timestamp_utc=timestamp,
                actor=extra_actor,
                reason_code=extra_reason,
                previous_lifecycle=old.lifecycle,
                new_lifecycle=replacement.lifecycle,
                previous_control_intent=old.control_intent,
                new_control_intent=replacement.control_intent,
            )
            archive, recent = self._append_audit(archive, recent, extra)
            next_sequence += 1
        replacement = replace(
            replacement,
            revision=revision,
            audit_archive=archive,
            recent_audit=recent,
            next_audit_sequence=next_sequence,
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

    def _append_approval(
        self,
        archive: ArchiveChain,
        recent: tuple[ApprovalRequest, ...],
        request: ApprovalRequest,
    ) -> tuple[ArchiveChain, tuple[ApprovalRequest, ...]]:
        values = list(recent)
        if len(values) >= MAX_RECENT_APPROVALS:
            archive_index = next(
                (
                    index
                    for index, item in enumerate(values)
                    if item.status in FINAL_APPROVAL_STATUSES
                ),
                None,
            )
            if archive_index is None:
                raise RunServiceError(
                    "approval retention limit reached with no final request available for compaction"
                )
            archived = values.pop(archive_index)
            archive = self._fold_archive(
                archive,
                archived.to_dict(),
                APPROVAL_ARCHIVE_DOMAIN,
            )
        values.append(request)
        return archive, tuple(values)

    def _action_fingerprint(
        self,
        record: RunRecord,
        action: ApprovalAction,
    ) -> str:
        scope_ids = {item.scope_id for item in record.specification.scopes}
        if action.scope_id not in scope_ids:
            raise RunValidationError(
                f"approval action references unknown scope ID: {action.scope_id}"
            )
        metadata = dict(action.metadata)
        encoded = canonical_json_bytes(metadata)
        if len(encoded) > MAX_ACTION_METADATA_BYTES:
            raise RunValidationError(
                f"canonical approval metadata exceeds {MAX_ACTION_METADATA_BYTES} UTF-8 bytes"
            )
        canonical_action = {
            "action_type": action.action_type,
            "capability": action.capability.value,
            "metadata": metadata,
            "run_id": record.specification.run_id,
            "scope_id": action.scope_id,
        }
        return hashlib.sha256(canonical_json_bytes(canonical_action)).hexdigest()

    @staticmethod
    def _find_approval(record: RunRecord, request_id: str) -> ApprovalRequest:
        for item in record.state.recent_approvals:
            if item.request_id == request_id:
                if item.run_id != record.specification.run_id:
                    break
                return item
        raise RunServiceError("approval request not found for this run")

    @staticmethod
    def _canonical_request_id(value: str) -> str:
        try:
            parsed = UUID(value)
        except (ValueError, TypeError, AttributeError) as exc:
            raise RunServiceError("approval request ID must be a canonical UUID") from exc
        canonical = str(parsed)
        if value != canonical:
            raise RunServiceError("approval request ID must be a canonical lowercase UUID")
        return canonical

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
