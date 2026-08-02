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
MAX_RUNTIME_MILLISECONDS = 604_800_000
MAX_COUNTED_BUDGET = 5000
MAX_WRITTEN_BYTES = 1_073_741_824
MAX_ARCHIVED_ENTRIES = 2**63 - 1

_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")

AUDIT_ARCHIVE_DOMAIN = b"AEGIS-RUN-AUDIT-ARCHIVE-V1\x00"
PROGRESS_ARCHIVE_DOMAIN = b"AEGIS-RUN-PROGRESS-ARCHIVE-V1\x00"
AUDIT_ARCHIVE_INITIAL_HEX = hashlib.sha256(AUDIT_ARCHIVE_DOMAIN).hexdigest()
PROGRESS_ARCHIVE_INITIAL_HEX = hashlib.sha256(PROGRESS_ARCHIVE_DOMAIN).hexdigest()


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
    APPROVAL_REQUIRED = "approval_required"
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
    lease: Lease | None
    audit_archive: ArchiveChain
    recent_audit: tuple[AuditEvent, ...]
    next_audit_sequence: int
    next_progress_iteration: int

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
            "lease": self.lease.to_dict() if self.lease else None,
            "audit_archive": self.audit_archive.to_dict(),
            "recent_audit": [item.to_dict() for item in self.recent_audit],
            "next_audit_sequence": self.next_audit_sequence,
            "next_progress_iteration": self.next_progress_iteration,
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

    def __post_init__(self) -> None:
        _bounded_int(self.expected_revision, "expected revision", 1, 2**63 - 1)
        validate_identifier(self.owner_id, "lease owner ID")
        if not isinstance(self.lease_id, str) or not self.lease_id:
            raise RunValidationError("lease ID must be a non-empty string")
        if self.lease_renewal_seconds is not None:
            _bounded_int(self.lease_renewal_seconds, "lease renewal", 5, 300)
        if not isinstance(self.goal_complete, bool):
            raise RunValidationError("goal_complete must be boolean")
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
    }
    _require_keys(data, expected, "run state")
    evaluations = tuple(_evaluation_from_dict(_mapping(item, "criterion evaluation")) for item in _list(data["criterion_evaluations"], "criterion evaluations"))
    counters = tuple(sorted(_mapping(data["monotonic_progress_counters"], "progress counters").items()))
    recent_progress = tuple(_progress_from_dict(_mapping(item, "progress observation")) for item in _list(data["recent_progress"], "recent progress"))
    recent_audit = tuple(_audit_from_dict(_mapping(item, "audit event")) for item in _list(data["recent_audit"], "recent audit"))
    lease_data = data["lease"]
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
        lease=Lease(**_mapping(lease_data, "lease")) if lease_data is not None else None,
        audit_archive=_archive_from_dict(_mapping(data["audit_archive"], "audit archive")),
        recent_audit=recent_audit, next_audit_sequence=data["next_audit_sequence"],
        next_progress_iteration=data["next_progress_iteration"],
    )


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
