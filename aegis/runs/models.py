"""Typed models for bounded run-control state."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
import hashlib
import re
from typing import Any


MAX_STATE_BYTES = 2 * 1024 * 1024
MAX_GOAL_BYTES = 8192
MAX_IDENTIFIER_BYTES = 128
MAX_SHORT_IDENTIFIER_BYTES = 64
MAX_DESCRIPTION_BYTES = 1024
MAX_EVIDENCE_BYTES = 512
MAX_LOCATOR_BYTES = 2048
MAX_SCOPES = 32
MAX_GRANTS = 128
MAX_CRITERIA = 64
MAX_COUNTERS = 64
MAX_CHANGED_FINGERPRINTS = 1024
MAX_RECENT_PROGRESS = 32
MAX_RECENT_AUDIT = 128
MAX_RECENT_APPROVALS = 128
MAX_PENDING_APPROVALS = 32
MAX_CONTROLLER_COMMITS = 32
MAX_RUNTIME_MILLISECONDS = 604_800_000
MAX_COUNTED_BUDGET = 5000
MAX_WRITTEN_BYTES = 1_073_741_824
MAX_ARCHIVED_ENTRIES = 2**63 - 1
MAX_ACTION_TYPE_BYTES = 64
MAX_ACTION_METADATA_FIELDS = 16
MAX_ACTION_METADATA_KEY_BYTES = 64
MAX_ACTION_METADATA_VALUE_BYTES = 256
MAX_ACTION_METADATA_BYTES = 4096
MAX_WORKER_PHASE_BYTES = 64
MAX_WORKER_OUTCOME_BYTES = 64
MAX_APPROVAL_SUMMARY_BYTES = 512
MIN_APPROVAL_LIFETIME_SECONDS = 60
MAX_APPROVAL_LIFETIME_SECONDS = 604_800

_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")

AUDIT_ARCHIVE_DOMAIN = b"AEGIS-RUN-AUDIT-ARCHIVE-V1\x00"
PROGRESS_ARCHIVE_DOMAIN = b"AEGIS-RUN-PROGRESS-ARCHIVE-V1\x00"
APPROVAL_ARCHIVE_DOMAIN = b"AEGIS-RUN-APPROVAL-ARCHIVE-V1\x00"
AUDIT_ARCHIVE_INITIAL_HEX = hashlib.sha256(AUDIT_ARCHIVE_DOMAIN).hexdigest()
PROGRESS_ARCHIVE_INITIAL_HEX = hashlib.sha256(PROGRESS_ARCHIVE_DOMAIN).hexdigest()
APPROVAL_ARCHIVE_INITIAL_HEX = hashlib.sha256(APPROVAL_ARCHIVE_DOMAIN).hexdigest()


class RunValidationError(ValueError):
    """A run request or stored model violates a fixed invariant."""


class Lifecycle(StrEnum):
    READY = "ready"
    RUNNING = "running"
    PAUSED = "paused"
    BLOCKED = "blocked"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    STAGNATED = "stagnated"
    BUDGET_EXHAUSTED = "budget_exhausted"
    CANCELLED = "cancelled"


TERMINAL_LIFECYCLES = frozenset(
    {
        Lifecycle.SUCCEEDED,
        Lifecycle.FAILED,
        Lifecycle.STAGNATED,
        Lifecycle.BUDGET_EXHAUSTED,
        Lifecycle.CANCELLED,
    }
)


class ControlIntent(StrEnum):
    NONE = "none"
    PAUSE = "pause"
    STOP = "stop"


class Capability(StrEnum):
    RESOURCE_READ = "resource_read"
    RESOURCE_WRITE = "resource_write"
    RESOURCE_DELETE = "resource_delete"
    LOCAL_COMMAND_EXECUTE = "local_command_execute"
    NETWORK_ACCESS = "network_access"
    EXTERNAL_COMMUNICATION = "external_communication"
    CREDENTIAL_ACCESS = "credential_access"
    DEPENDENCY_INSTALL = "dependency_install"
    GIT_MUTATION = "git_mutation"
    REMOTE_MUTATION = "remote_mutation"
    PUBLISH = "publish"


class CriterionStatus(StrEnum):
    NOT_EVALUATED = "not_evaluated"
    PASSED = "passed"
    FAILED = "failed"
    UNAVAILABLE = "unavailable"


class BudgetCategory(StrEnum):
    RUNTIME_MILLISECONDS = "runtime_milliseconds"
    ITERATIONS = "iterations"
    MODEL_CALLS = "model_calls"
    EXECUTION_ACTIONS = "execution_actions"
    CHANGED_RESOURCES = "changed_resources"
    WRITTEN_BYTES = "written_bytes"


class ActorCategory(StrEnum):
    USER = "user"
    CONTROLLER = "controller"
    WORKER = "worker"
    SYSTEM = "system"


class BlockReason(StrEnum):
    MISSING_USER_INFORMATION = "missing_user_information"
    RESOURCE_UNAVAILABLE = "resource_unavailable"
    TEMPORARY_SERVICE_FAILURE = "temporary_service_failure"
    APPROVAL_PENDING = "approval_pending"
    APPROVAL_GRANTED = "approval_granted"
    APPROVAL_REJECTED = "approval_rejected"
    APPROVAL_EXPIRED = "approval_expired"
    LEASE_EXPIRED = "lease_expired"


class FailureCode(StrEnum):
    INTERNAL_ERROR = "internal_error"
    DOMAIN_FAILURE = "domain_failure"
    RESOURCE_FAILURE = "resource_failure"
    POLICY_FAILURE = "policy_failure"


class AuditEventType(StrEnum):
    CREATED = "created"
    LIFECYCLE_CHANGED = "lifecycle_changed"
    CONTROL_INTENT_CHANGED = "control_intent_changed"
    LEASE_ACQUIRED = "lease_acquired"
    LEASE_RENEWED = "lease_renewed"
    LEASE_RELEASED = "lease_released"
    STALE_LEASE_RECOVERED = "stale_lease_recovered"
    SAFE_POINT_RECORDED = "safe_point_recorded"
    RUNTIME_EXPIRED = "runtime_expired"
    CANCELLED = "cancelled"
    APPROVAL_REQUESTED = "approval_requested"
    APPROVAL_APPROVED = "approval_approved"
    APPROVAL_REJECTED = "approval_rejected"
    APPROVAL_EXPIRED = "approval_expired"
    APPROVAL_CANCELLED = "approval_cancelled"
    APPROVAL_CONSUMED = "approval_consumed"
    WORKSPACE_CREATED = "workspace_created"
    WORKSPACE_CHECKPOINT_CREATED = "workspace_checkpoint_created"
    WORKSPACE_CHECKPOINT_VERIFIED = "workspace_checkpoint_verified"
    WORKSPACE_RESTORE_REQUESTED = "workspace_restore_requested"
    WORKSPACE_RESTORE_COMPLETED = "workspace_restore_completed"
    WORKSPACE_DISCARDED = "workspace_discarded"
    WORKSPACE_LEASE_RECOVERED = "workspace_lease_recovered"


class ReasonCode(StrEnum):
    RUN_CREATED = "run_created"
    CONTROLLER_STARTED = "controller_started"
    CONTROLLER_RESUMED = "controller_resumed"
    CONTROLLER_HEARTBEAT = "controller_heartbeat"
    CONTROLLER_SAFE_POINT = "controller_safe_point"
    USER_CANCELLED = "user_cancelled"
    USER_REQUESTED_STOP = "user_requested_stop"
    STOP_ACKNOWLEDGED = "stop_acknowledged"
    SUCCESS_CRITERIA_SATISFIED = "success_criteria_satisfied"
    UNRECOVERABLE_FAILURE = "unrecoverable_failure"
    FAILURE_INTERNAL_ERROR = "failure_internal_error"
    FAILURE_DOMAIN = "failure_domain"
    FAILURE_RESOURCE = "failure_resource"
    FAILURE_POLICY = "failure_policy"
    STAGNATION_LIMIT_REACHED = "stagnation_limit_reached"
    NEXT_ACTION_BUDGET_UNAVAILABLE = "next_action_budget_unavailable"
    RUNTIME_DEADLINE_EXCEEDED = "runtime_deadline_exceeded"
    TEMPORARILY_BLOCKED = "temporarily_blocked"
    LEASE_EXPIRED = "lease_expired"
    PAUSE_ACKNOWLEDGED = "pause_acknowledged"
    ACTION_REQUIRES_APPROVAL = "action_requires_approval"
    USER_APPROVED_ACTION = "user_approved_action"
    USER_REJECTED_ACTION = "user_rejected_action"
    APPROVAL_LIFETIME_EXPIRED = "approval_lifetime_expired"
    RUN_CANCELLED_APPROVAL = "run_cancelled_approval"
    AUTHORIZED_ACTION_CONSUMED = "authorized_action_consumed"
    WORKSPACE_CREATED = "workspace_created"
    WORKSPACE_CHECKPOINT_CREATED = "workspace_checkpoint_created"
    WORKSPACE_CHECKPOINT_VERIFIED = "workspace_checkpoint_verified"
    WORKSPACE_RESTORE_REQUESTED = "workspace_restore_requested"
    WORKSPACE_RESTORE_COMPLETED = "workspace_restore_completed"
    WORKSPACE_DISCARDED = "workspace_discarded"
    WORKSPACE_LEASE_RECOVERED = "workspace_lease_recovered"


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"
    CANCELLED = "cancelled"
    CONSUMED = "consumed"


FINAL_APPROVAL_STATUSES = frozenset(
    {
        ApprovalStatus.REJECTED,
        ApprovalStatus.EXPIRED,
        ApprovalStatus.CANCELLED,
        ApprovalStatus.CONSUMED,
    }
)


class ApprovalRiskLevel(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class ApprovalResolutionReason(StrEnum):
    USER_APPROVED = "user_approved"
    USER_REJECTED = "user_rejected"
    LIFETIME_EXPIRED = "lifetime_expired"
    RUN_CANCELLED = "run_cancelled"
    AUTHORIZED_ACTION_CONSUMED = "authorized_action_consumed"


def validate_text(
    value: str,
    name: str,
    maximum_bytes: int,
    *,
    allow_empty: bool = False,
    forbid_control_characters: bool = False,
) -> str:
    if not isinstance(value, str):
        raise RunValidationError(f"{name} must be a string")
    if not allow_empty and not value.strip():
        raise RunValidationError(f"{name} must not be empty")
    if forbid_control_characters and any(
        ord(character) < 32 or ord(character) == 127 for character in value
    ):
        raise RunValidationError(f"{name} must not contain control characters")
    if len(value.encode("utf-8")) > maximum_bytes:
        raise RunValidationError(f"{name} exceeds {maximum_bytes} UTF-8 bytes")
    return value


def validate_identifier(value: str, name: str, maximum: int = MAX_IDENTIFIER_BYTES) -> str:
    validate_text(value, name, maximum)
    if not _IDENTIFIER.fullmatch(value):
        raise RunValidationError(f"{name} contains unsupported characters")
    if value == "*":
        raise RunValidationError(f"{name} must not be a wildcard")
    return value


def validate_sha256(value: str, name: str) -> str:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise RunValidationError(f"{name} must be a lowercase SHA-256 fingerprint")
    return value


def _bounded_int(value: int, name: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise RunValidationError(f"{name} must be an integer")
    if value < minimum or value > maximum:
        raise RunValidationError(f"{name} must be between {minimum} and {maximum}")
    return value


@dataclass(frozen=True)
class ResourceScope:
    scope_id: str
    resource_type: str
    locator: str

    def __post_init__(self) -> None:
        validate_identifier(self.scope_id, "scope ID", MAX_SHORT_IDENTIFIER_BYTES)
        validate_identifier(self.resource_type, "resource type")
        validate_text(
            self.locator,
            "scope locator",
            MAX_LOCATOR_BYTES,
            forbid_control_characters=True,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "scope_id": self.scope_id,
            "resource_type": self.resource_type,
            "locator": self.locator,
        }


@dataclass(frozen=True)
class AuthorizationGrant:
    scope_id: str
    capability: Capability

    def __post_init__(self) -> None:
        validate_identifier(self.scope_id, "grant scope ID", MAX_SHORT_IDENTIFIER_BYTES)
        if not isinstance(self.capability, Capability):
            raise RunValidationError("grant capability must be a fixed capability")

    def to_dict(self) -> dict[str, Any]:
        return {"scope_id": self.scope_id, "capability": self.capability.value}


ApprovalMetadataValue = str | int | bool


@dataclass(frozen=True)
class ApprovalAction:
    """Trusted, non-persisted canonical metadata for one exact action."""

    capability: Capability
    scope_id: str
    action_type: str
    metadata: tuple[tuple[str, ApprovalMetadataValue], ...]

    def __post_init__(self) -> None:
        if not isinstance(self.capability, Capability):
            raise RunValidationError("approval action capability must be fixed")
        validate_identifier(self.scope_id, "approval action scope ID", MAX_SHORT_IDENTIFIER_BYTES)
        validate_identifier(self.action_type, "approval action type", MAX_ACTION_TYPE_BYTES)
        if type(self.metadata) is not tuple:
            raise RunValidationError("approval action metadata must be an immutable tuple")
        if not 1 <= len(self.metadata) <= MAX_ACTION_METADATA_FIELDS:
            raise RunValidationError(
                f"approval action metadata must contain 1 to {MAX_ACTION_METADATA_FIELDS} fields"
            )
        seen: set[str] = set()
        for item in self.metadata:
            if type(item) is not tuple or len(item) != 2:
                raise RunValidationError("approval action metadata entries must be key/value tuples")
            key, value = item
            validate_identifier(key, "approval metadata key", MAX_ACTION_METADATA_KEY_BYTES)
            if key in seen:
                raise RunValidationError(f"duplicate approval metadata key: {key}")
            seen.add(key)
            if isinstance(value, str):
                validate_text(
                    value,
                    "approval metadata value",
                    MAX_ACTION_METADATA_VALUE_BYTES,
                    forbid_control_characters=True,
                )
            elif isinstance(value, bool):
                pass
            elif isinstance(value, int):
                _bounded_int(value, "approval metadata integer", 0, 2**63 - 1)
            else:
                raise RunValidationError(
                    "approval metadata values must be bounded strings, integers, or booleans"
                )


@dataclass(frozen=True)
class SuccessCriterionDefinition:
    criterion_id: str
    description: str
    required: bool = True
    evaluator_id: str = "controller"
    monotonic_counter_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        validate_identifier(self.criterion_id, "criterion ID", MAX_SHORT_IDENTIFIER_BYTES)
        validate_text(self.description, "criterion description", MAX_DESCRIPTION_BYTES)
        if not isinstance(self.required, bool):
            raise RunValidationError("criterion required flag must be boolean")
        validate_identifier(self.evaluator_id, "evaluator ID")
        if type(self.monotonic_counter_ids) is not tuple:
            raise RunValidationError("criterion progress counter IDs must be a tuple")
        if len(self.monotonic_counter_ids) > MAX_COUNTERS:
            raise RunValidationError("criterion declares too many progress counters")
        seen: set[str] = set()
        for counter_id in self.monotonic_counter_ids:
            validate_identifier(counter_id, "progress counter ID", MAX_SHORT_IDENTIFIER_BYTES)
            if counter_id in seen:
                raise RunValidationError(f"duplicate progress counter ID: {counter_id}")
            seen.add(counter_id)

    def to_dict(self) -> dict[str, Any]:
        return {
            "criterion_id": self.criterion_id,
            "description": self.description,
            "required": self.required,
            "evaluator_id": self.evaluator_id,
            "monotonic_counter_ids": list(self.monotonic_counter_ids),
        }


@dataclass(frozen=True)
class BudgetLimits:
    runtime_milliseconds: int = 3_600_000
    iterations: int = 25
    model_calls: int = 50
    execution_actions: int = 25
    changed_resources: int = 100
    written_bytes: int = 10_485_760
    consecutive_no_progress: int = 3

    def __post_init__(self) -> None:
        _bounded_int(self.runtime_milliseconds, "runtime limit", 1000, MAX_RUNTIME_MILLISECONDS)
        _bounded_int(self.iterations, "iteration limit", 1, 1000)
        _bounded_int(self.model_calls, "model-call limit", 1, MAX_COUNTED_BUDGET)
        _bounded_int(self.execution_actions, "execution-action limit", 1, 1000)
        _bounded_int(self.changed_resources, "changed-resource limit", 1, MAX_CHANGED_FINGERPRINTS)
        _bounded_int(self.written_bytes, "written-byte limit", 1, MAX_WRITTEN_BYTES)
        _bounded_int(self.consecutive_no_progress, "stagnation limit", 1, 100)

    def to_dict(self) -> dict[str, int]:
        return {
            "runtime_milliseconds": self.runtime_milliseconds,
            "iterations": self.iterations,
            "model_calls": self.model_calls,
            "execution_actions": self.execution_actions,
            "changed_resources": self.changed_resources,
            "written_bytes": self.written_bytes,
            "consecutive_no_progress": self.consecutive_no_progress,
        }


@dataclass(frozen=True)
class BudgetUsage:
    runtime_milliseconds: int = 0
    iterations: int = 0
    model_calls: int = 0
    execution_actions: int = 0
    changed_resources: int = 0
    written_bytes: int = 0

    def __post_init__(self) -> None:
        _bounded_int(self.runtime_milliseconds, "runtime usage", 0, MAX_RUNTIME_MILLISECONDS)
        _bounded_int(self.iterations, "iteration usage", 0, 1000)
        _bounded_int(self.model_calls, "model-call usage", 0, MAX_COUNTED_BUDGET)
        _bounded_int(self.execution_actions, "execution-action usage", 0, 1000)
        _bounded_int(self.changed_resources, "changed-resource usage", 0, MAX_CHANGED_FINGERPRINTS)
        _bounded_int(self.written_bytes, "written-byte usage", 0, MAX_WRITTEN_BYTES)

    def to_dict(self) -> dict[str, int]:
        return {
            "runtime_milliseconds": self.runtime_milliseconds,
            "iterations": self.iterations,
            "model_calls": self.model_calls,
            "execution_actions": self.execution_actions,
            "changed_resources": self.changed_resources,
            "written_bytes": self.written_bytes,
        }


@dataclass(frozen=True)
class BudgetDeltas:
    iterations: int = 0
    model_calls: int = 0
    execution_actions: int = 0
    written_bytes: int = 0

    def __post_init__(self) -> None:
        _bounded_int(self.iterations, "iteration delta", 0, 1000)
        _bounded_int(self.model_calls, "model-call delta", 0, MAX_COUNTED_BUDGET)
        _bounded_int(self.execution_actions, "execution-action delta", 0, 1000)
        _bounded_int(self.written_bytes, "written-byte delta", 0, MAX_WRITTEN_BYTES)


@dataclass(frozen=True)
class NextActionRequirements:
    runtime_milliseconds: int = 0
    iterations: int = 0
    model_calls: int = 0
    execution_actions: int = 0
    changed_resources: int = 0
    written_bytes: int = 0

    def __post_init__(self) -> None:
        for name, maximum in (
            ("runtime_milliseconds", MAX_RUNTIME_MILLISECONDS),
            ("iterations", 1000),
            ("model_calls", MAX_COUNTED_BUDGET),
            ("execution_actions", 1000),
            ("changed_resources", MAX_CHANGED_FINGERPRINTS),
            ("written_bytes", MAX_WRITTEN_BYTES),
        ):
            _bounded_int(getattr(self, name), f"next-action {name}", 0, maximum)

    def to_dict(self) -> dict[str, int]:
        return {category.value: getattr(self, category.value) for category in BudgetCategory}


@dataclass(frozen=True)
class CriterionEvaluation:
    criterion_id: str
    status: CriterionStatus
    evidence_summary: str = ""

    def __post_init__(self) -> None:
        validate_identifier(self.criterion_id, "criterion ID", MAX_SHORT_IDENTIFIER_BYTES)
        if not isinstance(self.status, CriterionStatus):
            raise RunValidationError("criterion status must be a fixed status")
        validate_text(
            self.evidence_summary,
            "criterion evidence summary",
            MAX_EVIDENCE_BYTES,
            allow_empty=True,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "criterion_id": self.criterion_id,
            "status": self.status.value,
            "evidence_summary": self.evidence_summary,
        }


@dataclass(frozen=True)
class Lease:
    lease_id: str
    owner_id: str
    diagnostic_pid: int | None
    acquired_at_utc: str
    heartbeat_at_utc: str
    expires_at_utc: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "lease_id": self.lease_id,
            "owner_id": self.owner_id,
            "diagnostic_pid": self.diagnostic_pid,
            "acquired_at_utc": self.acquired_at_utc,
            "heartbeat_at_utc": self.heartbeat_at_utc,
            "expires_at_utc": self.expires_at_utc,
        }


@dataclass(frozen=True)
class ApprovalRequest:
    sequence: int
    request_id: str
    run_id: str
    created_at_utc: str
    capability: Capability
    scope_id: str
    action_type: str
    action_fingerprint: str
    safe_summary: str
    risk_level: ApprovalRiskLevel
    expires_at_utc: str
    status: ApprovalStatus
    resolved_at_utc: str | None
    resolution_reason: ApprovalResolutionReason | None
    revision_created: int

    def __post_init__(self) -> None:
        _bounded_int(self.sequence, "approval sequence", 1, 2**63 - 1)
        validate_identifier(self.scope_id, "approval scope ID", MAX_SHORT_IDENTIFIER_BYTES)
        validate_identifier(self.action_type, "approval action type", MAX_ACTION_TYPE_BYTES)
        validate_sha256(self.action_fingerprint, "approval action fingerprint")
        validate_text(
            self.safe_summary,
            "approval safe summary",
            MAX_APPROVAL_SUMMARY_BYTES,
            forbid_control_characters=True,
        )
        if not isinstance(self.capability, Capability):
            raise RunValidationError("approval capability must be fixed")
        if not isinstance(self.risk_level, ApprovalRiskLevel):
            raise RunValidationError("approval risk level must be fixed")
        if not isinstance(self.status, ApprovalStatus):
            raise RunValidationError("approval status must be fixed")
        _bounded_int(self.revision_created, "approval creation revision", 1, 2**63 - 1)
        if self.status is ApprovalStatus.PENDING:
            if self.resolved_at_utc is not None or self.resolution_reason is not None:
                raise RunValidationError("pending approval must not have resolution metadata")
        elif self.resolved_at_utc is None or self.resolution_reason is None:
            raise RunValidationError("resolved approval requires fixed resolution metadata")
        else:
            expected_reason = {
                ApprovalStatus.APPROVED: ApprovalResolutionReason.USER_APPROVED,
                ApprovalStatus.REJECTED: ApprovalResolutionReason.USER_REJECTED,
                ApprovalStatus.EXPIRED: ApprovalResolutionReason.LIFETIME_EXPIRED,
                ApprovalStatus.CANCELLED: ApprovalResolutionReason.RUN_CANCELLED,
                ApprovalStatus.CONSUMED: ApprovalResolutionReason.AUTHORIZED_ACTION_CONSUMED,
            }[self.status]
            if self.resolution_reason is not expected_reason:
                raise RunValidationError(
                    "approval status and fixed resolution reason are inconsistent"
                )

    def to_dict(self) -> dict[str, Any]:
        return {
            "sequence": self.sequence,
            "request_id": self.request_id,
            "run_id": self.run_id,
            "created_at_utc": self.created_at_utc,
            "capability": self.capability.value,
            "scope_id": self.scope_id,
            "action_type": self.action_type,
            "action_fingerprint": self.action_fingerprint,
            "safe_summary": self.safe_summary,
            "risk_level": self.risk_level.value,
            "expires_at_utc": self.expires_at_utc,
            "status": self.status.value,
            "resolved_at_utc": self.resolved_at_utc,
            "resolution_reason": (
                self.resolution_reason.value if self.resolution_reason else None
            ),
            "revision_created": self.revision_created,
        }


@dataclass(frozen=True)
class AuditEvent:
    sequence: int
    revision: int
    event_type: AuditEventType
    timestamp_utc: str
    actor: ActorCategory
    reason_code: ReasonCode
    previous_lifecycle: Lifecycle | None
    new_lifecycle: Lifecycle
    previous_control_intent: ControlIntent | None
    new_control_intent: ControlIntent

    def to_dict(self) -> dict[str, Any]:
        return {
            "sequence": self.sequence,
            "revision": self.revision,
            "event_type": self.event_type.value,
            "timestamp_utc": self.timestamp_utc,
            "actor": self.actor.value,
            "reason_code": self.reason_code.value,
            "previous_lifecycle": self.previous_lifecycle.value if self.previous_lifecycle else None,
            "new_lifecycle": self.new_lifecycle.value,
            "previous_control_intent": (
                self.previous_control_intent.value if self.previous_control_intent else None
            ),
            "new_control_intent": self.new_control_intent.value,
        }


@dataclass(frozen=True)
class ProgressObservation:
    iteration: int
    timestamp_utc: str
    newly_passed_required_ids: tuple[str, ...]
    increased_counters: tuple[tuple[str, int], ...]
    fingerprint: str
    made_progress: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "iteration": self.iteration,
            "timestamp_utc": self.timestamp_utc,
            "newly_passed_required_ids": list(self.newly_passed_required_ids),
            "increased_counters": dict(self.increased_counters),
            "fingerprint": self.fingerprint,
            "made_progress": self.made_progress,
        }


@dataclass(frozen=True)
class ArchiveChain:
    archived_count: int
    cumulative_sha256: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "archived_count": self.archived_count,
            "cumulative_sha256": self.cumulative_sha256,
        }


@dataclass(frozen=True)
class ControllerAttempt:
    attempt_id: str
    invocation_id: str
    sequence: int
    workspace_id: str
    source_identity_sha256: str
    baseline_checkpoint_id: str
    baseline_tree_fingerprint: str
    started_at_utc: str
    started_run_revision: int
    resulting_tree_fingerprint: str | None = None
    checkpoint_intent_fingerprint: str | None = None
    measured_written_bytes: int | None = None
    changed_resource_fingerprints: tuple[str, ...] = ()
    worker_policy_digest: str | None = None
    charged_model_calls: int = 0
    charged_execution_actions: int = 0
    application_transaction_id: str | None = None
    proposal_digest: str | None = None
    worker_phase: str | None = None
    worker_outcome_code: str | None = None
    final_evidence_digest: str | None = None
    validation_transaction_id: str | None = None
    sandbox_policy_digest: str | None = None
    validation_receipt_id: str | None = None
    charged_sandbox_creations: int = 0
    charged_validation_processes: int = 0

    def __post_init__(self) -> None:
        for value, name in (
            (self.attempt_id, "controller attempt ID"),
            (self.invocation_id, "controller invocation ID"),
            (self.workspace_id, "controller workspace ID"),
            (self.baseline_checkpoint_id, "controller baseline checkpoint ID"),
        ):
            if not isinstance(value, str) or not value:
                raise RunValidationError(f"{name} must be a non-empty string")
        _bounded_int(self.sequence, "controller attempt sequence", 1, 1000)
        _bounded_int(self.started_run_revision, "controller attempt revision", 1, 2**63 - 1)
        validate_sha256(self.source_identity_sha256, "controller source identity")
        validate_sha256(self.baseline_tree_fingerprint, "controller baseline tree")
        staged = self.resulting_tree_fingerprint is not None
        if staged != (self.checkpoint_intent_fingerprint is not None):
            raise RunValidationError("controller staged fingerprints must be complete")
        if staged != (self.measured_written_bytes is not None):
            raise RunValidationError("controller staged byte evidence must be complete")
        if staged:
            validate_sha256(self.resulting_tree_fingerprint or "", "controller resulting tree")
            validate_sha256(self.checkpoint_intent_fingerprint or "", "controller checkpoint intent")
            _bounded_int(
                self.measured_written_bytes,
                "controller measured written bytes",
                0,
                MAX_WRITTEN_BYTES,
            )
        elif self.changed_resource_fingerprints:
            raise RunValidationError("unstaged controller attempt cannot retain changed resources")
        if len(self.changed_resource_fingerprints) > MAX_CHANGED_FINGERPRINTS:
            raise RunValidationError("too many controller changed-resource fingerprints")
        if len(set(self.changed_resource_fingerprints)) != len(
            self.changed_resource_fingerprints
        ):
            raise RunValidationError("duplicate controller changed-resource fingerprint")
        for fingerprint in self.changed_resource_fingerprints:
            validate_sha256(fingerprint, "controller changed-resource fingerprint")
        if self.worker_policy_digest is not None:
            validate_sha256(self.worker_policy_digest, "worker policy digest")
        _bounded_int(self.charged_model_calls, "charged model calls", 0, 1)
        _bounded_int(
            self.charged_execution_actions,
            "charged execution actions",
            0,
            3,
        )
        _bounded_int(self.charged_sandbox_creations, "charged sandbox creations", 0, 1)
        _bounded_int(self.charged_validation_processes, "charged validation processes", 0, 2)
        if self.application_transaction_id is not None:
            try:
                from uuid import UUID

                if str(UUID(self.application_transaction_id)) != self.application_transaction_id:
                    raise ValueError
            except (ValueError, TypeError, AttributeError) as exc:
                raise RunValidationError(
                    "application transaction ID must be a canonical UUID"
                ) from exc
        for value, name in (
            (self.validation_transaction_id, "validation transaction ID"),
            (self.validation_receipt_id, "validation receipt ID"),
        ):
            if value is not None:
                try:
                    from uuid import UUID
                    if str(UUID(value)) != value:
                        raise ValueError
                except (ValueError, TypeError, AttributeError) as exc:
                    raise RunValidationError(f"{name} must be a canonical UUID") from exc
        if self.sandbox_policy_digest is not None:
            validate_sha256(self.sandbox_policy_digest, "sandbox policy digest")
        for value, name, maximum in (
            (self.worker_phase, "worker phase", MAX_WORKER_PHASE_BYTES),
            (self.worker_outcome_code, "worker outcome", MAX_WORKER_OUTCOME_BYTES),
        ):
            if value is not None:
                validate_identifier(value, name, maximum)
        for value, name in (
            (self.proposal_digest, "proposal digest"),
            (self.final_evidence_digest, "worker final evidence digest"),
        ):
            if value is not None:
                validate_sha256(value, name)
        production_fields = (
            self.charged_model_calls,
            self.charged_execution_actions,
            self.application_transaction_id,
            self.proposal_digest,
            self.worker_phase,
            self.worker_outcome_code,
            self.final_evidence_digest,
            self.validation_transaction_id,
            self.sandbox_policy_digest,
            self.validation_receipt_id,
            self.charged_sandbox_creations,
            self.charged_validation_processes,
        )
        if self.worker_policy_digest is None and any(
            value not in (0, None) for value in production_fields
        ):
            raise RunValidationError(
                "test controller attempt cannot retain production worker evidence"
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "attempt_id": self.attempt_id,
            "baseline_checkpoint_id": self.baseline_checkpoint_id,
            "baseline_tree_fingerprint": self.baseline_tree_fingerprint,
            "changed_resource_fingerprints": list(self.changed_resource_fingerprints),
            "checkpoint_intent_fingerprint": self.checkpoint_intent_fingerprint,
            "invocation_id": self.invocation_id,
            "measured_written_bytes": self.measured_written_bytes,
            "resulting_tree_fingerprint": self.resulting_tree_fingerprint,
            "sequence": self.sequence,
            "source_identity_sha256": self.source_identity_sha256,
            "started_at_utc": self.started_at_utc,
            "started_run_revision": self.started_run_revision,
            "workspace_id": self.workspace_id,
            "worker_policy_digest": self.worker_policy_digest,
            "charged_model_calls": self.charged_model_calls,
            "charged_execution_actions": self.charged_execution_actions,
            "charged_sandbox_creations": self.charged_sandbox_creations,
            "charged_validation_processes": self.charged_validation_processes,
            "application_transaction_id": self.application_transaction_id,
            "proposal_digest": self.proposal_digest,
            "worker_phase": self.worker_phase,
            "worker_outcome_code": self.worker_outcome_code,
            "final_evidence_digest": self.final_evidence_digest,
            "validation_transaction_id": self.validation_transaction_id,
            "sandbox_policy_digest": self.sandbox_policy_digest,
            "validation_receipt_id": self.validation_receipt_id,
        }


@dataclass(frozen=True)
class ControllerCommitEvidence:
    attempt_id: str
    iteration_sequence: int
    workspace_id: str
    workspace_revision: int
    checkpoint_id: str
    checkpoint_intent_fingerprint: str
    resulting_tree_fingerprint: str
    committed_run_revision: int

    def __post_init__(self) -> None:
        for value, name in (
            (self.attempt_id, "controller commit attempt ID"),
            (self.workspace_id, "controller commit workspace ID"),
            (self.checkpoint_id, "controller commit checkpoint ID"),
        ):
            if not isinstance(value, str) or not value:
                raise RunValidationError(f"{name} must be a non-empty string")
        _bounded_int(self.iteration_sequence, "controller commit iteration", 1, 1000)
        _bounded_int(self.workspace_revision, "controller workspace revision", 1, 2**63 - 1)
        _bounded_int(self.committed_run_revision, "controller run revision", 1, 2**63 - 1)
        validate_sha256(self.checkpoint_intent_fingerprint, "controller checkpoint intent")
        validate_sha256(self.resulting_tree_fingerprint, "controller resulting tree")

    def to_dict(self) -> dict[str, Any]:
        return {
            "attempt_id": self.attempt_id,
            "checkpoint_id": self.checkpoint_id,
            "checkpoint_intent_fingerprint": self.checkpoint_intent_fingerprint,
            "committed_run_revision": self.committed_run_revision,
            "iteration_sequence": self.iteration_sequence,
            "resulting_tree_fingerprint": self.resulting_tree_fingerprint,
            "workspace_id": self.workspace_id,
            "workspace_revision": self.workspace_revision,
        }


@dataclass(frozen=True)
class RunCreateRequest:
    goal: str
    domain_id: str
    scopes: tuple[ResourceScope, ...] = ()
    authorization_manifest: tuple[AuthorizationGrant, ...] = ()
    success_criteria: tuple[SuccessCriterionDefinition, ...] = ()
    budget_limits: BudgetLimits = field(default_factory=BudgetLimits)

    def __post_init__(self) -> None:
        for name in ("scopes", "authorization_manifest", "success_criteria"):
            if type(getattr(self, name)) is not tuple:
                raise RunValidationError(f"create request {name} must be an immutable tuple")


@dataclass(frozen=True)
class RunSpecification:
    run_id: str
    goal: str
    domain_id: str
    scopes: tuple[ResourceScope, ...]
    authorization_manifest: tuple[AuthorizationGrant, ...]
    success_criteria: tuple[SuccessCriterionDefinition, ...]
    budget_limits: BudgetLimits
    created_at_utc: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "goal": self.goal,
            "domain_id": self.domain_id,
            "scopes": [scope.to_dict() for scope in self.scopes],
            "authorization_manifest": [grant.to_dict() for grant in self.authorization_manifest],
            "success_criteria": [criterion.to_dict() for criterion in self.success_criteria],
            "budget_limits": self.budget_limits.to_dict(),
            "created_at_utc": self.created_at_utc,
        }


@dataclass(frozen=True)
class RunState:
    lifecycle: Lifecycle
    block_reason: BlockReason | None
    control_intent: ControlIntent
    revision: int
    budget_usage: BudgetUsage
    running_interval_started_at_utc: str | None
    last_accepted_clock_utc: str
    criterion_evaluations: tuple[CriterionEvaluation, ...]
    monotonic_progress_counters: tuple[tuple[str, int], ...]
    latest_progress_fingerprint: str
    consecutive_no_progress: int
    progress_archive: ArchiveChain
    recent_progress: tuple[ProgressObservation, ...]
    changed_resource_fingerprints: tuple[str, ...]
    approval_archive: ArchiveChain
    recent_approvals: tuple[ApprovalRequest, ...]
    next_approval_sequence: int
    lease: Lease | None
    audit_archive: ArchiveChain
    recent_audit: tuple[AuditEvent, ...]
    next_audit_sequence: int
    next_progress_iteration: int
    controller_attempt: ControllerAttempt | None
    last_resolved_controller_attempt: ControllerAttempt | None
    controller_commits: tuple[ControllerCommitEvidence, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "lifecycle": self.lifecycle.value,
            "block_reason": self.block_reason.value if self.block_reason else None,
            "control_intent": self.control_intent.value,
            "revision": self.revision,
            "budget_usage": self.budget_usage.to_dict(),
            "running_interval_started_at_utc": self.running_interval_started_at_utc,
            "last_accepted_clock_utc": self.last_accepted_clock_utc,
            "criterion_evaluations": [item.to_dict() for item in self.criterion_evaluations],
            "monotonic_progress_counters": dict(self.monotonic_progress_counters),
            "latest_progress_fingerprint": self.latest_progress_fingerprint,
            "consecutive_no_progress": self.consecutive_no_progress,
            "progress_archive": self.progress_archive.to_dict(),
            "recent_progress": [item.to_dict() for item in self.recent_progress],
            "changed_resource_fingerprints": list(self.changed_resource_fingerprints),
            "approval_archive": self.approval_archive.to_dict(),
            "recent_approvals": [item.to_dict() for item in self.recent_approvals],
            "next_approval_sequence": self.next_approval_sequence,
            "lease": self.lease.to_dict() if self.lease else None,
            "audit_archive": self.audit_archive.to_dict(),
            "recent_audit": [item.to_dict() for item in self.recent_audit],
            "next_audit_sequence": self.next_audit_sequence,
            "next_progress_iteration": self.next_progress_iteration,
            "controller_attempt": (
                self.controller_attempt.to_dict() if self.controller_attempt else None
            ),
            "last_resolved_controller_attempt": (
                self.last_resolved_controller_attempt.to_dict()
                if self.last_resolved_controller_attempt
                else None
            ),
            "controller_commits": [item.to_dict() for item in self.controller_commits],
        }


@dataclass(frozen=True)
class RunRecord:
    specification: RunSpecification
    state: RunState

    def to_dict(self) -> dict[str, Any]:
        return {
            "specification": self.specification.to_dict(),
            "state": self.state.to_dict(),
        }


@dataclass(frozen=True)
class SafePointRequest:
    expected_revision: int
    lease_id: str
    owner_id: str
    budget_deltas: BudgetDeltas = field(default_factory=BudgetDeltas)
    changed_resource_fingerprints: tuple[str, ...] = ()
    criterion_evaluations: tuple[CriterionEvaluation, ...] = ()
    completed_required_criterion_ids: tuple[str, ...] | None = None
    remaining_required_criterion_ids: tuple[str, ...] | None = None
    monotonic_progress_counters: tuple[tuple[str, int], ...] | None = None
    unrecoverable_failure_code: FailureCode | None = None
    blocking_reason: BlockReason | None = None
    next_action_requirements: NextActionRequirements | None = None
    lease_renewal_seconds: int | None = None
    goal_complete: bool = False
    controller_attempt_id: str | None = None
    controller_commit_evidence: ControllerCommitEvidence | None = None

    def __post_init__(self) -> None:
        _bounded_int(self.expected_revision, "expected revision", 1, 2**63 - 1)
        validate_identifier(self.owner_id, "lease owner ID")
        if not isinstance(self.lease_id, str) or not self.lease_id:
            raise RunValidationError("lease ID must be a non-empty string")
        if self.lease_renewal_seconds is not None:
            _bounded_int(self.lease_renewal_seconds, "lease renewal", 5, 300)
        if not isinstance(self.goal_complete, bool):
            raise RunValidationError("goal_complete must be boolean")
        if self.controller_attempt_id is not None and not self.controller_attempt_id:
            raise RunValidationError("controller attempt ID must be non-empty")
        if self.controller_commit_evidence is not None and not isinstance(
            self.controller_commit_evidence, ControllerCommitEvidence
        ):
            raise RunValidationError("controller commit evidence must be typed")
        for name in (
            "changed_resource_fingerprints",
            "criterion_evaluations",
        ):
            if type(getattr(self, name)) is not tuple:
                raise RunValidationError(f"safe-point {name} must be an immutable tuple")
        for name in (
            "completed_required_criterion_ids",
            "remaining_required_criterion_ids",
            "monotonic_progress_counters",
        ):
            value = getattr(self, name)
            if value is not None and type(value) is not tuple:
                raise RunValidationError(f"safe-point {name} must be an immutable tuple")


def run_record_from_dict(data: dict[str, Any]) -> RunRecord:
    """Decode the exact persisted schema. Unknown fields are rejected."""

    _require_keys(data, {"specification", "state"}, "run record")
    specification = _specification_from_dict(_mapping(data["specification"], "specification"))
    state = _state_from_dict(_mapping(data["state"], "state"))
    return RunRecord(specification=specification, state=state)


def _specification_from_dict(data: dict[str, Any]) -> RunSpecification:
    _require_keys(
        data,
        {
            "run_id", "goal", "domain_id", "scopes", "authorization_manifest",
            "success_criteria", "budget_limits", "created_at_utc",
        },
        "run specification",
    )
    scopes = tuple(ResourceScope(**_mapping(item, "scope")) for item in _list(data["scopes"], "scopes"))
    grants = tuple(
        AuthorizationGrant(
            scope_id=_mapping(item, "grant")["scope_id"],
            capability=Capability(_mapping(item, "grant")["capability"]),
        )
        for item in _list(data["authorization_manifest"], "authorization manifest")
    )
    criteria = tuple(_criterion_definition_from_dict(_mapping(item, "criterion")) for item in _list(data["success_criteria"], "success criteria"))
    return RunSpecification(
        run_id=data["run_id"], goal=data["goal"], domain_id=data["domain_id"],
        scopes=scopes, authorization_manifest=grants, success_criteria=criteria,
        budget_limits=BudgetLimits(**_mapping(data["budget_limits"], "budget limits")),
        created_at_utc=data["created_at_utc"],
    )


def _criterion_definition_from_dict(data: dict[str, Any]) -> SuccessCriterionDefinition:
    _require_keys(data, {"criterion_id", "description", "required", "evaluator_id", "monotonic_counter_ids"}, "criterion definition")
    return SuccessCriterionDefinition(
        criterion_id=data["criterion_id"], description=data["description"],
        required=data["required"], evaluator_id=data["evaluator_id"],
        monotonic_counter_ids=tuple(_list(data["monotonic_counter_ids"], "counter IDs")),
    )


def _state_from_dict(data: dict[str, Any]) -> RunState:
    expected = {
        "lifecycle", "block_reason", "control_intent", "revision", "budget_usage",
        "running_interval_started_at_utc", "last_accepted_clock_utc",
        "criterion_evaluations", "monotonic_progress_counters",
        "latest_progress_fingerprint", "consecutive_no_progress", "progress_archive",
        "recent_progress", "changed_resource_fingerprints", "lease", "audit_archive",
        "recent_audit", "next_audit_sequence", "next_progress_iteration",
        "approval_archive", "recent_approvals", "next_approval_sequence",
        "controller_attempt", "controller_commits",
        "last_resolved_controller_attempt",
    }
    _require_keys(data, expected, "run state")
    evaluations = tuple(_evaluation_from_dict(_mapping(item, "criterion evaluation")) for item in _list(data["criterion_evaluations"], "criterion evaluations"))
    counters = tuple(sorted(_mapping(data["monotonic_progress_counters"], "progress counters").items()))
    recent_progress = tuple(_progress_from_dict(_mapping(item, "progress observation")) for item in _list(data["recent_progress"], "recent progress"))
    recent_audit = tuple(_audit_from_dict(_mapping(item, "audit event")) for item in _list(data["recent_audit"], "recent audit"))
    recent_approvals = tuple(
        _approval_from_dict(_mapping(item, "approval request"))
        for item in _list(data["recent_approvals"], "recent approvals")
    )
    lease_data = data["lease"]
    controller_attempt_data = data["controller_attempt"]
    resolved_attempt_data = data["last_resolved_controller_attempt"]
    return RunState(
        lifecycle=Lifecycle(data["lifecycle"]),
        block_reason=BlockReason(data["block_reason"]) if data["block_reason"] else None,
        control_intent=ControlIntent(data["control_intent"]), revision=data["revision"],
        budget_usage=BudgetUsage(**_mapping(data["budget_usage"], "budget usage")),
        running_interval_started_at_utc=data["running_interval_started_at_utc"],
        last_accepted_clock_utc=data["last_accepted_clock_utc"],
        criterion_evaluations=evaluations, monotonic_progress_counters=counters,
        latest_progress_fingerprint=data["latest_progress_fingerprint"],
        consecutive_no_progress=data["consecutive_no_progress"],
        progress_archive=_archive_from_dict(_mapping(data["progress_archive"], "progress archive")),
        recent_progress=recent_progress,
        changed_resource_fingerprints=tuple(_list(data["changed_resource_fingerprints"], "changed fingerprints")),
        approval_archive=_archive_from_dict(
            _mapping(data["approval_archive"], "approval archive")
        ),
        recent_approvals=recent_approvals,
        next_approval_sequence=data["next_approval_sequence"],
        lease=Lease(**_mapping(lease_data, "lease")) if lease_data is not None else None,
        audit_archive=_archive_from_dict(_mapping(data["audit_archive"], "audit archive")),
        recent_audit=recent_audit, next_audit_sequence=data["next_audit_sequence"],
        next_progress_iteration=data["next_progress_iteration"],
        controller_attempt=(
            _controller_attempt_from_dict(
                _mapping(controller_attempt_data, "controller attempt")
            )
            if controller_attempt_data is not None
            else None
        ),
        last_resolved_controller_attempt=(
            _controller_attempt_from_dict(
                _mapping(resolved_attempt_data, "resolved controller attempt")
            )
            if resolved_attempt_data is not None
            else None
        ),
        controller_commits=tuple(
            _controller_commit_from_dict(_mapping(item, "controller commit"))
            for item in _list(data["controller_commits"], "controller commits")
        ),
    )


def _controller_attempt_from_dict(data: dict[str, Any]) -> ControllerAttempt:
    required = {
            "attempt_id", "invocation_id", "sequence", "workspace_id",
            "source_identity_sha256", "baseline_checkpoint_id",
            "baseline_tree_fingerprint", "started_at_utc", "started_run_revision",
            "resulting_tree_fingerprint", "checkpoint_intent_fingerprint",
            "measured_written_bytes", "changed_resource_fingerprints",
    }
    production = {
        "worker_policy_digest", "charged_model_calls",
        "charged_execution_actions", "application_transaction_id",
        "proposal_digest", "worker_phase", "worker_outcome_code",
        "final_evidence_digest",
    }
    sandbox = {
        "validation_transaction_id", "sandbox_policy_digest",
        "validation_receipt_id", "charged_sandbox_creations",
        "charged_validation_processes",
    }
    actual = set(data)
    if frozenset(actual) not in {
        frozenset(required),
        frozenset(required | production),
        frozenset(required | production | sandbox),
    }:
        raise RunValidationError("controller attempt fields are invalid")
    return ControllerAttempt(
        attempt_id=data["attempt_id"],
        invocation_id=data["invocation_id"],
        sequence=data["sequence"],
        workspace_id=data["workspace_id"],
        source_identity_sha256=data["source_identity_sha256"],
        baseline_checkpoint_id=data["baseline_checkpoint_id"],
        baseline_tree_fingerprint=data["baseline_tree_fingerprint"],
        started_at_utc=data["started_at_utc"],
        started_run_revision=data["started_run_revision"],
        resulting_tree_fingerprint=data["resulting_tree_fingerprint"],
        checkpoint_intent_fingerprint=data["checkpoint_intent_fingerprint"],
        measured_written_bytes=data["measured_written_bytes"],
        changed_resource_fingerprints=tuple(
            _list(data["changed_resource_fingerprints"], "controller changed resources")
        ),
        worker_policy_digest=data.get("worker_policy_digest"),
        charged_model_calls=data.get("charged_model_calls", 0),
        charged_execution_actions=data.get("charged_execution_actions", 0),
        application_transaction_id=data.get("application_transaction_id"),
        proposal_digest=data.get("proposal_digest"),
        worker_phase=data.get("worker_phase"),
        worker_outcome_code=data.get("worker_outcome_code"),
        final_evidence_digest=data.get("final_evidence_digest"),
        validation_transaction_id=data.get("validation_transaction_id"),
        sandbox_policy_digest=data.get("sandbox_policy_digest"),
        validation_receipt_id=data.get("validation_receipt_id"),
        charged_sandbox_creations=data.get("charged_sandbox_creations", 0),
        charged_validation_processes=data.get("charged_validation_processes", 0),
    )


def _controller_commit_from_dict(data: dict[str, Any]) -> ControllerCommitEvidence:
    _require_keys(
        data,
        {
            "attempt_id", "iteration_sequence", "workspace_id", "workspace_revision",
            "checkpoint_id", "checkpoint_intent_fingerprint",
            "resulting_tree_fingerprint", "committed_run_revision",
        },
        "controller commit",
    )
    return ControllerCommitEvidence(**data)


def _evaluation_from_dict(data: dict[str, Any]) -> CriterionEvaluation:
    _require_keys(data, {"criterion_id", "status", "evidence_summary"}, "criterion evaluation")
    return CriterionEvaluation(data["criterion_id"], CriterionStatus(data["status"]), data["evidence_summary"])


def _archive_from_dict(data: dict[str, Any]) -> ArchiveChain:
    _require_keys(data, {"archived_count", "cumulative_sha256"}, "archive chain")
    return ArchiveChain(data["archived_count"], data["cumulative_sha256"])


def _progress_from_dict(data: dict[str, Any]) -> ProgressObservation:
    _require_keys(data, {"iteration", "timestamp_utc", "newly_passed_required_ids", "increased_counters", "fingerprint", "made_progress"}, "progress observation")
    return ProgressObservation(
        iteration=data["iteration"], timestamp_utc=data["timestamp_utc"],
        newly_passed_required_ids=tuple(_list(data["newly_passed_required_ids"], "newly passed IDs")),
        increased_counters=tuple(sorted(_mapping(data["increased_counters"], "increased counters").items())),
        fingerprint=data["fingerprint"], made_progress=data["made_progress"],
    )


def _audit_from_dict(data: dict[str, Any]) -> AuditEvent:
    _require_keys(data, {"sequence", "revision", "event_type", "timestamp_utc", "actor", "reason_code", "previous_lifecycle", "new_lifecycle", "previous_control_intent", "new_control_intent"}, "audit event")
    return AuditEvent(
        sequence=data["sequence"], revision=data["revision"],
        event_type=AuditEventType(data["event_type"]), timestamp_utc=data["timestamp_utc"],
        actor=ActorCategory(data["actor"]), reason_code=ReasonCode(data["reason_code"]),
        previous_lifecycle=Lifecycle(data["previous_lifecycle"]) if data["previous_lifecycle"] else None,
        new_lifecycle=Lifecycle(data["new_lifecycle"]),
        previous_control_intent=ControlIntent(data["previous_control_intent"]) if data["previous_control_intent"] else None,
        new_control_intent=ControlIntent(data["new_control_intent"]),
    )


def _approval_from_dict(data: dict[str, Any]) -> ApprovalRequest:
    _require_keys(
        data,
        {
            "sequence", "request_id", "run_id", "created_at_utc", "capability",
            "scope_id", "action_type", "action_fingerprint", "safe_summary",
            "risk_level", "expires_at_utc", "status", "resolved_at_utc",
            "resolution_reason", "revision_created",
        },
        "approval request",
    )
    return ApprovalRequest(
        sequence=data["sequence"],
        request_id=data["request_id"],
        run_id=data["run_id"],
        created_at_utc=data["created_at_utc"],
        capability=Capability(data["capability"]),
        scope_id=data["scope_id"],
        action_type=data["action_type"],
        action_fingerprint=data["action_fingerprint"],
        safe_summary=data["safe_summary"],
        risk_level=ApprovalRiskLevel(data["risk_level"]),
        expires_at_utc=data["expires_at_utc"],
        status=ApprovalStatus(data["status"]),
        resolved_at_utc=data["resolved_at_utc"],
        resolution_reason=(
            ApprovalResolutionReason(data["resolution_reason"])
            if data["resolution_reason"] is not None
            else None
        ),
        revision_created=data["revision_created"],
    )


def _mapping(value: Any, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise RunValidationError(f"{name} must be an object")
    return value


def _list(value: Any, name: str) -> list[Any]:
    if not isinstance(value, list):
        raise RunValidationError(f"{name} must be a list")
    return value


def _require_keys(data: dict[str, Any], expected: set[str], name: str) -> None:
    actual = set(data)
    if actual != expected:
        unknown = sorted(actual - expected)
        missing = sorted(expected - actual)
        details = []
        if unknown:
            details.append(f"unknown fields: {', '.join(unknown)}")
        if missing:
            details.append(f"missing fields: {', '.join(missing)}")
        raise RunValidationError(f"invalid {name} ({'; '.join(details)})")
