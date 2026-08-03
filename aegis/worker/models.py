"""Bounded contracts for one production coding iteration."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
import hashlib
import ipaddress
from urllib.parse import urlsplit
from typing import Protocol, TYPE_CHECKING

from aegis.runs.models import ApprovalAction, Capability, CriterionEvaluation, validate_identifier
from aegis.runs.store import canonical_json_bytes

if TYPE_CHECKING:
    from aegis.workspaces.capability import WorkspaceRootCapability


MAX_CONTEXT_FILES = 8
MAX_CONTEXT_BYTES = 48 * 1024
MAX_CONTEXT_FILE_BYTES = 32 * 1024
MAX_CONTEXT_CANDIDATES = 1_000
MAX_PROPOSAL_RESPONSE_BYTES = 256 * 1024
MAX_PROPOSAL_DECODED_BYTES = 256 * 1024
MAX_PROPOSAL_JSON_DEPTH = 8
MAX_PROPOSAL_JSON_OBJECTS = 64
MAX_PROPOSAL_JSON_ARRAY_ITEMS = 128
MAX_PROPOSAL_JSON_STRINGS = 128
MAX_PROPOSAL_STRING_BYTES = 192 * 1024
MAX_PROPOSAL_CHANGES = 10
MAX_PROPOSAL_PATH_BYTES = 512
MAX_FILE_CONTENT_BYTES = 64 * 1024
MAX_TOTAL_CONTENT_BYTES = 192 * 1024
MAX_FILE_DIFF_BYTES = 128 * 1024
MAX_TOTAL_DIFF_BYTES = 512 * 1024
MAX_SUMMARY_BYTES = 2 * 1024
MAX_REASON_BYTES = 1 * 1024
MAX_RISKS = 20
MAX_RISK_BYTES = 1 * 1024
MAX_VALIDATION_REQUESTS = 2
MAX_WORKER_RESULT_BYTES = 16 * 1024
MAX_PROPOSAL_EVIDENCE_BYTES = 8 * 1024
MAX_VALIDATION_EVIDENCE_BYTES = 8 * 1024
MAX_APPLICATION_TRANSACTION_METADATA_BYTES = 8 * 1024
MAX_ROLLBACK_RESERVATION_BYTES = 512 * 1024 * 1024
MAX_CONTEXT_SECONDS = 15
MAX_MODEL_SECONDS = 120
MAX_PARSE_ANALYSIS_SECONDS = 15
MAX_APPLICATION_SECONDS = 30
MAX_VALIDATION_SECONDS = 60
MAX_ROLLBACK_SECONDS = 30
CONTROLLER_RECONCILIATION_MARGIN_SECONDS = 10
LEASE_SAFETY_MARGIN_SECONDS = 10
MAX_WORKER_SECONDS = 280
PRODUCTION_LEASE_SECONDS = 300


class WorkerOutcome(StrEnum):
    SUCCESS = "success"
    MODEL_UNAVAILABLE = "model_unavailable"
    MODEL_TIMEOUT = "model_timeout"
    INVALID_MODEL_RESPONSE = "invalid_model_response"
    PROPOSAL_CONTRACT_VIOLATION = "proposal_contract_violation"
    CONTEXT_LIMIT_EXCEEDED = "context_limit_exceeded"
    STATIC_ANALYSIS_FAILED = "static_analysis_failed"
    CHANGE_LIMIT_EXCEEDED = "change_limit_exceeded"
    APPLICATION_FAILED = "application_failed"
    ROLLBACK_FAILED = "rollback_failed"
    VALIDATION_NOT_PERMITTED = "validation_not_permitted"
    VALIDATION_FAILED = "validation_failed"
    VALIDATION_TIMEOUT = "validation_timeout"
    SANDBOX_UNAVAILABLE = "sandbox_unavailable"
    DEPENDENCY_UNAVAILABLE = "dependency_unavailable"
    REVIEWER_REJECTED = "reviewer_rejected"
    APPROVAL_REQUIRED = "approval_required"
    WORKER_CONTRACT_VIOLATION = "worker_contract_violation"


class WorkerPhase(StrEnum):
    CONTEXT = "context"
    MODEL_CHARGED = "model_charged"
    MODEL_STARTED = "model_started"
    MODEL_RECEIVED = "model_received"
    PARSED = "parsed"
    APPLICATION_CHARGED = "application_charged"
    APPLICATION = "application"
    SANDBOX = "sandbox"
    VALIDATION_CHARGED = "validation_charged"
    VALIDATION = "validation"
    REVIEW = "review"
    COMPLETE = "complete"


class ProposalOperation(StrEnum):
    CREATE = "create"
    MODIFY = "modify"
    DELETE = "delete"


@dataclass(frozen=True, slots=True)
class WorkerPolicy:
    provider_kind: str
    provider_endpoint: str
    model_name: str
    workspace_scope_id: str
    allow_unanalyzed_extensions: tuple[str, ...] = ()
    require_validation: bool = True
    model_timeout_seconds: int = MAX_MODEL_SECONDS
    allowed_validation_recipes: tuple[str, ...] = ("python_syntax",)

    def __post_init__(self) -> None:
        if self.provider_kind != "local_ollama":
            raise ValueError("production worker supports only explicit local_ollama")
        parsed = urlsplit(self.provider_endpoint)
        if (
            parsed.scheme != "http"
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
            or parsed.port is None
        ):
            raise ValueError("production provider endpoint is not credential-free loopback HTTP")
        try:
            address = ipaddress.ip_address(parsed.hostname or "")
        except ValueError as exc:
            raise ValueError("production provider endpoint must use a literal IP") from exc
        if not address.is_loopback:
            raise ValueError("production provider endpoint is not loopback")
        if not self.model_name or len(self.model_name.encode("utf-8")) > 128:
            raise ValueError("production model name is empty or oversized")
        if any(ord(c) < 32 or ord(c) == 127 for c in self.model_name):
            raise ValueError("production model name contains control characters")
        validate_identifier(self.workspace_scope_id, "worker workspace scope", 64)
        if not 1 <= self.model_timeout_seconds <= MAX_MODEL_SECONDS:
            raise ValueError("production model timeout is out of bounds")
        if len(self.allow_unanalyzed_extensions) > 16:
            raise ValueError("too many unanalyzed extension grants")
        if tuple(sorted(set(self.allow_unanalyzed_extensions))) != self.allow_unanalyzed_extensions:
            raise ValueError("unanalyzed extensions must be unique and sorted")
        for suffix in self.allow_unanalyzed_extensions:
            if not suffix.startswith(".") or len(suffix.encode("utf-8")) > 32:
                raise ValueError("unanalyzed extension grant is invalid")
        if (
            not self.allowed_validation_recipes
            or len(self.allowed_validation_recipes) > 2
            or tuple(sorted(set(self.allowed_validation_recipes)))
            != self.allowed_validation_recipes
            or any(
                item not in {"python_syntax", "python_pytest_explicit_v1"}
                for item in self.allowed_validation_recipes
            )
        ):
            raise ValueError("worker validation recipes are invalid")

    @property
    def digest(self) -> str:
        endpoint = self.provider_endpoint
        return hashlib.sha256(
            b"AEGIS-WORKER-POLICY-V1\x00"
            + canonical_json_bytes(
                {
                    "allow_unanalyzed_extensions": list(self.allow_unanalyzed_extensions),
                    "allowed_validation_recipes": list(self.allowed_validation_recipes),
                    "model_name_sha256": hashlib.sha256(self.model_name.encode()).hexdigest(),
                    "model_timeout_seconds": self.model_timeout_seconds,
                    "provider_endpoint_sha256": hashlib.sha256(endpoint.encode()).hexdigest(),
                    "provider_kind": self.provider_kind,
                    "require_validation": self.require_validation,
                    "workspace_scope_id": self.workspace_scope_id,
                }
            )
        ).hexdigest()


@dataclass(frozen=True, slots=True)
class ProposedChange:
    path: str
    operation: ProposalOperation
    reason: str
    content: bytes | None
    preimage_sha256: str | None
    diff: str


@dataclass(frozen=True, slots=True)
class ValidationRequest:
    recipe: str
    paths: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ProductionProposal:
    summary: str
    changes: tuple[ProposedChange, ...]
    validation_requests: tuple[ValidationRequest, ...]
    risks: tuple[str, ...]
    digest: str


@dataclass(frozen=True, slots=True)
class ValidationObservation:
    recipe: str
    classification: str
    result_code: str
    output_bytes: int = 0
    output_truncated: bool = False


@dataclass(frozen=True, slots=True)
class WorkerIterationResult:
    outcome: WorkerOutcome
    proposal_digest: str | None = None
    criterion_evaluations: tuple[CriterionEvaluation, ...] = ()
    progress_made: bool = False
    validation: tuple[ValidationObservation, ...] = ()
    reviewer_decision: str = "not_run"
    observed_model_calls: int = 0
    observed_execution_actions: int = 0
    observed_logical_written_bytes: int = 0
    observed_physical_written_bytes: int = 0
    approval_action: ApprovalAction | None = None
    evidence_digest: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.outcome, WorkerOutcome):
            raise ValueError("worker result outcome must be fixed")
        for value, name, maximum in (
            (self.observed_model_calls, "model calls", 1),
            (self.observed_execution_actions, "execution actions", 3),
            (self.observed_logical_written_bytes, "logical bytes", MAX_TOTAL_CONTENT_BYTES),
            (self.observed_physical_written_bytes, "physical bytes", MAX_ROLLBACK_RESERVATION_BYTES),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= maximum:
                raise ValueError(f"worker result {name} is out of bounds")
        if self.proposal_digest is not None and len(self.proposal_digest) != 64:
            raise ValueError("worker result proposal digest is invalid")
        if self.evidence_digest is not None and len(self.evidence_digest) != 64:
            raise ValueError("worker result evidence digest is invalid")
        if len(canonical_json_bytes(self.safe_payload())) > MAX_WORKER_RESULT_BYTES:
            raise ValueError("worker result exceeds its encoded limit")

    def safe_payload(self) -> dict[str, object]:
        return {
            "approval_action": None if self.approval_action is None else {
                "action_type": self.approval_action.action_type,
                "capability": self.approval_action.capability.value,
                "metadata": list(self.approval_action.metadata),
                "scope_id": self.approval_action.scope_id,
            },
            "criterion_evaluations": [item.to_dict() for item in self.criterion_evaluations],
            "evidence_digest": self.evidence_digest,
            "observed_execution_actions": self.observed_execution_actions,
            "observed_logical_written_bytes": self.observed_logical_written_bytes,
            "observed_model_calls": self.observed_model_calls,
            "observed_physical_written_bytes": self.observed_physical_written_bytes,
            "outcome": self.outcome.value,
            "progress_made": self.progress_made,
            "proposal_digest": self.proposal_digest,
            "reviewer_decision": self.reviewer_decision,
            "validation": [
                {
                    "classification": item.classification,
                    "output_bytes": item.output_bytes,
                    "output_truncated": item.output_truncated,
                    "recipe": item.recipe,
                    "result_code": item.result_code,
                }
                for item in self.validation
            ],
        }


class ProductionIterationWorker(Protocol):
    policy: WorkerPolicy

    def run(self, request: "ProductionWorkerRequest") -> WorkerIterationResult: ...


class ActionMeter(Protocol):
    def charge(self, action: str) -> None: ...

    def record_phase(
        self,
        phase: WorkerPhase,
        *,
        outcome: WorkerOutcome | None = None,
        transaction_id: str | None = None,
        proposal_digest: str | None = None,
        evidence_digest: str | None = None,
        validation_transaction_id: str | None = None,
        sandbox_policy_digest: str | None = None,
        validation_receipt_id: str | None = None,
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class ProductionWorkerRequest:
    goal: str
    capability: "WorkspaceRootCapability"
    meter: ActionMeter
    policy: WorkerPolicy
    deadline_monotonic: float
    authorized_capabilities: tuple[Capability, ...] = ()
