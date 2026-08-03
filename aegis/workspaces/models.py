"""Bounded models for disposable workspaces and immutable checkpoints."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
import hashlib
import re
from typing import Any

from aegis.sandbox.models import (
    FinalizedValidationReceipt,
    MAX_RECENT_RECEIPTS,
    ValidationReceiptArchive,
    ValidationTransaction,
)
from uuid import UUID


FORMAT_VERSION = 1
WORKSPACE_POLICY_VERSION = 1
TREE_FINGERPRINT_DOMAIN = b"AEGIS-WORKSPACE-TREE-V1\x00"
OPERATION_FINGERPRINT_DOMAIN = b"AEGIS-WORKSPACE-OPERATION-V1\x00"
CHANGED_RESOURCE_DOMAIN = b"AEGIS-CONTROLLER-CHANGED-RESOURCE-V1\x00"
CATALOG_ARCHIVE_DOMAIN = b"AEGIS-WORKSPACE-CATALOG-ARCHIVE-V1\x00"
RETIRED_CONTROLLER_CHECKPOINT_ARCHIVE_DOMAIN = (
    b"AEGIS-RETIRED-CONTROLLER-CHECKPOINT-ARCHIVE-V1\x00"
)
CATALOG_ARCHIVE_INITIAL_HEX = hashlib.sha256(CATALOG_ARCHIVE_DOMAIN).hexdigest()
RETIRED_CONTROLLER_CHECKPOINT_ARCHIVE_INITIAL_HEX = hashlib.sha256(
    RETIRED_CONTROLLER_CHECKPOINT_ARCHIVE_DOMAIN
).hexdigest()

MAX_WORKSPACES = 128
MAX_RECENT_DISCARDED_WORKSPACES = 128
MAX_CHECKPOINTS_PER_WORKSPACE = 32
MAX_PROJECTED_FILES = 5_000
MAX_PROJECTED_DIRECTORIES = 2_000
MAX_FILE_BYTES = 16 * 1024 * 1024
MAX_PROJECTION_BYTES = 256 * 1024 * 1024
MAX_MANIFEST_BYTES = 4 * 1024 * 1024
MAX_METADATA_RECORD_BYTES = 2 * 1024 * 1024
MAX_AGGREGATE_RESERVED_BYTES = 2 * 1024 * 1024 * 1024
MAX_PATH_BYTES = 1_024
MAX_EXCLUDED_ENTRIES = 2_048
MAX_EXCLUDED_PATH_BYTES = 1_024
MAX_LIST_LIMIT = 200
DEFAULT_LIST_LIMIT = 50
MAX_SCAN_ENTRIES = 10_000
MAX_AUDIT_EVENTS = 128
MAX_CATALOG_RECORD_BYTES = 4 * 1024
MAX_CATALOG_ARCHIVE_SUMMARY_BYTES = 2 * 1024
MAX_SAFE_METADATA_FIELDS = 16
MAX_SAFE_METADATA_KEY_BYTES = 64
MAX_SAFE_METADATA_VALUE_BYTES = 256
MAX_RECENT_RETIRED_CONTROLLER_CHECKPOINTS = 16
MAX_APPLICATION_TRANSACTION_METADATA_BYTES = 8 * 1024
MAX_APPLICATION_ROLLBACK_RESERVED_BYTES = 512 * 1024 * 1024

_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_UTC_TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")


class WorkspaceError(RuntimeError):
    """A workspace operation violates a safety or lifecycle invariant."""


class WorkspaceValidationError(ValueError):
    """Workspace metadata is malformed or exceeds a fixed bound."""


class WorkspaceLifecycle(StrEnum):
    PREPARING = "preparing"
    READY = "ready"
    LEASED = "leased"
    RESTORING = "restoring"
    RECOVERY_REQUIRED = "recovery_required"
    FAILED = "failed"
    ABANDONED = "abandoned"
    DISCARDING = "discarding"
    DISCARDED = "discarded"


class CheckpointKind(StrEnum):
    ORIGIN = "origin"
    INTERNAL = "internal"


class CheckpointLifecycle(StrEnum):
    PREPARING = "preparing"
    FINALIZED = "finalized"
    FINALIZED_UNCOMMITTED = "finalized_uncommitted"
    COMMITTED = "committed"
    RETIRED_UNCOMMITTED = "retired_uncommitted"
    FAILED = "failed"
    PAYLOAD_DISCARDED = "payload_discarded"


class RestoreStatus(StrEnum):
    NOT_REQUESTED = "not_requested"
    REQUESTED = "requested"
    COMPLETED = "completed"
    FAILED = "failed"
    PAYLOAD_DISCARDED = "payload_discarded"


class IntegrityStatus(StrEnum):
    UNVERIFIED = "unverified"
    VERIFIED = "verified"
    FAILED = "failed"
    UNAVAILABLE = "unavailable"


class RestorePhase(StrEnum):
    STAGING_CREATED = "staging_created"
    CURRENT_TREE_MOVED = "current_tree_moved"
    REPLACEMENT_INSTALLED = "replacement_installed"
    REPLACEMENT_VERIFIED = "replacement_verified"
    ROLLBACK_STARTED = "rollback_started"
    ROLLBACK_COMPLETED = "rollback_completed"
    RECOVERY_REQUIRED = "recovery_required"


class DiscardPhase(StrEnum):
    DELETION_STARTED = "deletion_started"
    PAYLOAD_DELETED = "payload_deleted"
    CONTROL_CLEANUP_STARTED = "control_cleanup_started"


class ApplicationPhase(StrEnum):
    PREIMAGES_CAPTURED = "preimages_captured"
    STAGING_COMPLETE = "staging_complete"
    INSTALL_STARTED = "install_started"
    WRITES_INSTALLED = "writes_installed"
    DELETES_APPLIED = "deletes_applied"
    APPLICATION_VERIFIED = "application_verified"
    ROLLBACK_STARTED = "rollback_started"
    ROLLBACK_VERIFIED = "rollback_verified"
    RECOVERY_REQUIRED = "recovery_required"


class WorkspaceEventKind(StrEnum):
    WORKSPACE_CREATED = "workspace_created"
    CHECKPOINT_CREATED = "checkpoint_created"
    CHECKPOINT_VERIFIED = "checkpoint_verified"
    RESTORE_REQUESTED = "restore_requested"
    RESTORE_COMPLETED = "restore_completed"
    WORKSPACE_DISCARDED = "workspace_discarded"
    LEASE_RECOVERED = "lease_recovered"
    CONTROLLER_CHECKPOINT_COMMITTED = "controller_checkpoint_committed"
    CONTROLLER_CHECKPOINT_RETIRED = "controller_checkpoint_retired"


class ControllerCheckpointRetirementReason(StrEnum):
    ATTEMPT_RESOLVED_UNCOMMITTED = "attempt_resolved_uncommitted"
    INCOMPLETE_PREPARATION = "incomplete_preparation"


@dataclass(frozen=True, slots=True)
class RetiredControllerCheckpointSummary:
    checkpoint_id: str
    intent_fingerprint: str
    attempt_id: str
    iteration_sequence: int
    created_at_utc: str
    finalized_at_utc: str | None
    retired_at_utc: str
    resulting_tree_fingerprint: str
    reason: ControllerCheckpointRetirementReason

    def __post_init__(self) -> None:
        validate_uuid(self.checkpoint_id, "retired checkpoint ID")
        validate_uuid(self.attempt_id, "retired attempt ID")
        validate_sha256(self.intent_fingerprint, "retired checkpoint intent")
        validate_sha256(self.resulting_tree_fingerprint, "retired checkpoint tree")
        _positive_int(self.iteration_sequence, "retired checkpoint iteration")
        validate_timestamp(self.created_at_utc, "retired checkpoint creation")
        if self.finalized_at_utc is not None:
            validate_timestamp(self.finalized_at_utc, "retired checkpoint finalization")
        validate_timestamp(self.retired_at_utc, "retired checkpoint retirement")
        if not isinstance(self.reason, ControllerCheckpointRetirementReason):
            raise WorkspaceValidationError("checkpoint retirement reason must be fixed")

    def to_dict(self) -> dict[str, Any]:
        return {
            "attempt_id": self.attempt_id,
            "checkpoint_id": self.checkpoint_id,
            "created_at_utc": self.created_at_utc,
            "finalized_at_utc": self.finalized_at_utc,
            "intent_fingerprint": self.intent_fingerprint,
            "iteration_sequence": self.iteration_sequence,
            "reason": self.reason.value,
            "resulting_tree_fingerprint": self.resulting_tree_fingerprint,
            "retired_at_utc": self.retired_at_utc,
        }


@dataclass(frozen=True, slots=True)
class RetiredControllerCheckpointArchive:
    archived_count: int
    cumulative_sha256: str

    def __post_init__(self) -> None:
        _bounded_count(self.archived_count, "retired checkpoint archive count", 2**63 - 1)
        validate_sha256(self.cumulative_sha256, "retired checkpoint archive digest")

    def to_dict(self) -> dict[str, Any]:
        return {
            "archived_count": self.archived_count,
            "cumulative_sha256": self.cumulative_sha256,
        }


@dataclass(frozen=True, slots=True)
class DiscardTransaction:
    phase: DiscardPhase
    started_at_utc: str

    def __post_init__(self) -> None:
        if not isinstance(self.phase, DiscardPhase):
            raise WorkspaceValidationError("discard phase must be fixed")
        validate_timestamp(self.started_at_utc, "discard start timestamp")

    def to_dict(self) -> dict[str, str]:
        return {
            "phase": self.phase.value,
            "started_at_utc": self.started_at_utc,
        }


@dataclass(frozen=True, slots=True)
class ApplicationTransaction:
    transaction_id: str
    attempt_id: str
    baseline_checkpoint_id: str
    baseline_tree_fingerprint: str
    worker_policy_digest: str
    proposal_digest: str
    phase: ApplicationPhase
    staging_name: str
    logical_written_bytes: int
    physical_written_bytes: int
    rollback_reserved_bytes: int
    changed_path_digests: tuple[str, ...]

    def __post_init__(self) -> None:
        validate_uuid(self.transaction_id, "application transaction ID")
        validate_uuid(self.attempt_id, "application attempt ID")
        validate_uuid(self.baseline_checkpoint_id, "application baseline checkpoint ID")
        validate_sha256(self.baseline_tree_fingerprint, "application baseline tree")
        validate_sha256(self.worker_policy_digest, "application worker policy")
        validate_sha256(self.proposal_digest, "application proposal")
        if not isinstance(self.phase, ApplicationPhase):
            raise WorkspaceValidationError("application phase must be fixed")
        validate_identifier(self.staging_name, "application staging name")
        _bounded_count(self.logical_written_bytes, "application logical bytes", MAX_PROJECTION_BYTES)
        _bounded_count(
            self.physical_written_bytes,
            "application physical bytes",
            MAX_APPLICATION_ROLLBACK_RESERVED_BYTES,
        )
        _bounded_count(
            self.rollback_reserved_bytes,
            "application rollback reservation",
            MAX_APPLICATION_ROLLBACK_RESERVED_BYTES,
        )
        if len(self.changed_path_digests) > 10:
            raise WorkspaceValidationError("application has too many changed paths")
        if len(set(self.changed_path_digests)) != len(self.changed_path_digests):
            raise WorkspaceValidationError("application changed paths are duplicated")
        for digest in self.changed_path_digests:
            validate_sha256(digest, "application changed path digest")
        from aegis.runs.store import canonical_json_bytes

        if len(canonical_json_bytes(self.to_dict())) > MAX_APPLICATION_TRANSACTION_METADATA_BYTES:
            raise WorkspaceValidationError("application transaction metadata exceeds its limit")

    def to_dict(self) -> dict[str, Any]:
        return {
            "attempt_id": self.attempt_id,
            "baseline_checkpoint_id": self.baseline_checkpoint_id,
            "baseline_tree_fingerprint": self.baseline_tree_fingerprint,
            "changed_path_digests": list(self.changed_path_digests),
            "logical_written_bytes": self.logical_written_bytes,
            "phase": self.phase.value,
            "physical_written_bytes": self.physical_written_bytes,
            "proposal_digest": self.proposal_digest,
            "rollback_reserved_bytes": self.rollback_reserved_bytes,
            "staging_name": self.staging_name,
            "transaction_id": self.transaction_id,
            "worker_policy_digest": self.worker_policy_digest,
        }


@dataclass(frozen=True, slots=True)
class ProjectionLimits:
    max_files: int = MAX_PROJECTED_FILES
    max_directories: int = MAX_PROJECTED_DIRECTORIES
    max_file_bytes: int = MAX_FILE_BYTES
    max_projection_bytes: int = MAX_PROJECTION_BYTES
    max_manifest_bytes: int = MAX_MANIFEST_BYTES

    def __post_init__(self) -> None:
        for name, ceiling in (
            ("max_files", MAX_PROJECTED_FILES),
            ("max_directories", MAX_PROJECTED_DIRECTORIES),
            ("max_file_bytes", MAX_FILE_BYTES),
            ("max_projection_bytes", MAX_PROJECTION_BYTES),
            ("max_manifest_bytes", MAX_MANIFEST_BYTES),
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= ceiling:
                raise WorkspaceValidationError(
                    f"{name} must be between 1 and {ceiling}"
                )

    def to_dict(self) -> dict[str, int]:
        return {
            "max_file_bytes": self.max_file_bytes,
            "max_files": self.max_files,
            "max_directories": self.max_directories,
            "max_manifest_bytes": self.max_manifest_bytes,
            "max_projection_bytes": self.max_projection_bytes,
        }


@dataclass(frozen=True, slots=True)
class SourceIdentity:
    identity_sha256: str
    kind: str
    root_device: int
    root_inode: int

    def __post_init__(self) -> None:
        validate_sha256(self.identity_sha256, "source identity")
        if self.kind not in {"git", "filesystem"}:
            raise WorkspaceValidationError("source kind must be git or filesystem")
        _positive_int(self.root_device, "source device", allow_zero=True)
        _positive_int(self.root_inode, "source inode")

    def to_dict(self) -> dict[str, Any]:
        return {
            "identity_sha256": self.identity_sha256,
            "kind": self.kind,
            "root_device": self.root_device,
            "root_inode": self.root_inode,
        }


@dataclass(frozen=True, slots=True)
class CheckpointDescriptor:
    checkpoint_id: str
    kind: CheckpointKind
    created_at_utc: str
    expected_tree_fingerprint: str
    manifest_sha256: str
    payload_sha256: str
    file_count: int
    directory_count: int
    projected_bytes: int
    lifecycle: CheckpointLifecycle
    safe_metadata: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        validate_uuid(self.checkpoint_id, "checkpoint ID")
        if not isinstance(self.kind, CheckpointKind):
            raise WorkspaceValidationError("checkpoint kind must be fixed")
        validate_timestamp(self.created_at_utc, "checkpoint creation timestamp")
        validate_sha256(self.expected_tree_fingerprint, "checkpoint tree fingerprint")
        validate_sha256(self.manifest_sha256, "checkpoint manifest digest")
        validate_sha256(self.payload_sha256, "checkpoint payload digest")
        _bounded_count(self.file_count, "checkpoint file count", MAX_PROJECTED_FILES)
        _bounded_count(
            self.directory_count,
            "checkpoint directory count",
            MAX_PROJECTED_DIRECTORIES,
        )
        _bounded_count(
            self.projected_bytes,
            "checkpoint projected bytes",
            MAX_PROJECTION_BYTES,
        )
        if not isinstance(self.lifecycle, CheckpointLifecycle):
            raise WorkspaceValidationError("checkpoint lifecycle must be fixed")
        validate_safe_metadata(self.safe_metadata)

    def to_dict(self) -> dict[str, Any]:
        return {
            "checkpoint_id": self.checkpoint_id,
            "created_at_utc": self.created_at_utc,
            "directory_count": self.directory_count,
            "expected_tree_fingerprint": self.expected_tree_fingerprint,
            "file_count": self.file_count,
            "kind": self.kind.value,
            "lifecycle": self.lifecycle.value,
            "manifest_sha256": self.manifest_sha256,
            "payload_sha256": self.payload_sha256,
            "projected_bytes": self.projected_bytes,
            "safe_metadata": [list(item) for item in self.safe_metadata],
        }


@dataclass(frozen=True, slots=True)
class CheckpointRuntime:
    checkpoint_id: str
    integrity_status: IntegrityStatus = IntegrityStatus.UNVERIFIED
    restore_status: RestoreStatus = RestoreStatus.NOT_REQUESTED
    last_verified_at_utc: str | None = None

    def __post_init__(self) -> None:
        validate_uuid(self.checkpoint_id, "checkpoint ID")
        if not isinstance(self.integrity_status, IntegrityStatus):
            raise WorkspaceValidationError("checkpoint integrity status must be fixed")
        if not isinstance(self.restore_status, RestoreStatus):
            raise WorkspaceValidationError("checkpoint restore status must be fixed")
        if self.last_verified_at_utc is not None:
            validate_timestamp(self.last_verified_at_utc, "checkpoint verification timestamp")

    def to_dict(self) -> dict[str, Any]:
        return {
            "checkpoint_id": self.checkpoint_id,
            "integrity_status": self.integrity_status.value,
            "last_verified_at_utc": self.last_verified_at_utc,
            "restore_status": self.restore_status.value,
        }


@dataclass(frozen=True, slots=True)
class WorkspaceLease:
    lease_id: str
    owner_id: str
    acquired_at_utc: str
    expires_at_utc: str

    def __post_init__(self) -> None:
        validate_uuid(self.lease_id, "workspace lease ID")
        validate_identifier(self.owner_id, "workspace lease owner")
        validate_timestamp(self.acquired_at_utc, "workspace lease acquisition")
        validate_timestamp(self.expires_at_utc, "workspace lease expiry")
        if self.acquired_at_utc >= self.expires_at_utc:
            raise WorkspaceValidationError("workspace lease expiry must follow acquisition")

    def to_dict(self) -> dict[str, str]:
        return {
            "acquired_at_utc": self.acquired_at_utc,
            "expires_at_utc": self.expires_at_utc,
            "lease_id": self.lease_id,
            "owner_id": self.owner_id,
        }


@dataclass(frozen=True, slots=True)
class RestoreTransaction:
    transaction_id: str
    checkpoint_id: str
    phase: RestorePhase
    staging_name: str
    rollback_name: str
    expected_current_fingerprint: str
    reserved_bytes: int
    started_at_utc: str

    def __post_init__(self) -> None:
        validate_uuid(self.transaction_id, "restore transaction ID")
        validate_uuid(self.checkpoint_id, "restore checkpoint ID")
        if not isinstance(self.phase, RestorePhase):
            raise WorkspaceValidationError("restore phase must be fixed")
        for value, name in (
            (self.staging_name, "restore staging name"),
            (self.rollback_name, "restore rollback name"),
        ):
            validate_identifier(value, name)
        validate_sha256(self.expected_current_fingerprint, "restore expected fingerprint")
        _bounded_count(
            self.reserved_bytes,
            "restore reserved bytes",
            MAX_AGGREGATE_RESERVED_BYTES,
        )
        validate_timestamp(self.started_at_utc, "restore start timestamp")

    def to_dict(self) -> dict[str, Any]:
        return {
            "checkpoint_id": self.checkpoint_id,
            "expected_current_fingerprint": self.expected_current_fingerprint,
            "phase": self.phase.value,
            "reserved_bytes": self.reserved_bytes,
            "rollback_name": self.rollback_name,
            "staging_name": self.staging_name,
            "started_at_utc": self.started_at_utc,
            "transaction_id": self.transaction_id,
        }


@dataclass(frozen=True, slots=True)
class WorkspaceAuditEvent:
    sequence: int
    revision: int
    kind: WorkspaceEventKind
    timestamp_utc: str
    operation_fingerprint: str

    def __post_init__(self) -> None:
        _positive_int(self.sequence, "workspace audit sequence")
        _positive_int(self.revision, "workspace audit revision")
        if not isinstance(self.kind, WorkspaceEventKind):
            raise WorkspaceValidationError("workspace audit kind must be fixed")
        validate_timestamp(self.timestamp_utc, "workspace audit timestamp")
        validate_sha256(self.operation_fingerprint, "workspace operation fingerprint")

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind.value,
            "operation_fingerprint": self.operation_fingerprint,
            "revision": self.revision,
            "sequence": self.sequence,
            "timestamp_utc": self.timestamp_utc,
        }


@dataclass(frozen=True, slots=True)
class WorkspaceRecord:
    workspace_id: str
    run_id: str
    source_path: str
    source_identity: SourceIdentity
    source_fingerprint: str
    ownership_nonce: str
    policy_version: int
    limits: ProjectionLimits
    created_at_utc: str
    revision: int
    lifecycle: WorkspaceLifecycle
    reserved_bytes: int
    current_tree_fingerprint: str | None
    checkpoints: tuple[CheckpointDescriptor, ...]
    checkpoint_runtime: tuple[CheckpointRuntime, ...]
    lease: WorkspaceLease | None
    restore_transaction: RestoreTransaction | None
    discard_transaction: DiscardTransaction | None
    application_transaction: ApplicationTransaction | None
    validation_transaction: ValidationTransaction | None
    validation_receipt_archive: ValidationReceiptArchive
    recent_validation_receipts: tuple[FinalizedValidationReceipt, ...]
    audit: tuple[WorkspaceAuditEvent, ...]
    next_audit_sequence: int
    retired_controller_checkpoint_archive: RetiredControllerCheckpointArchive
    recent_retired_controller_checkpoints: tuple[
        RetiredControllerCheckpointSummary, ...
    ]

    def __post_init__(self) -> None:
        validate_uuid(self.workspace_id, "workspace ID")
        validate_uuid(self.run_id, "workspace run ID")
        if not isinstance(self.source_path, str) or not self.source_path.startswith("/"):
            raise WorkspaceValidationError("workspace source path must be absolute")
        if len(self.source_path.encode("utf-8")) > MAX_PATH_BYTES:
            raise WorkspaceValidationError("workspace source path exceeds its byte limit")
        if any(ord(character) < 32 or ord(character) == 127 for character in self.source_path):
            raise WorkspaceValidationError("workspace source path contains control characters")
        if not isinstance(self.source_identity, SourceIdentity):
            raise WorkspaceValidationError("workspace source identity must be typed")
        validate_sha256(self.source_fingerprint, "workspace source fingerprint")
        validate_sha256(self.ownership_nonce, "workspace ownership nonce")
        if self.policy_version != WORKSPACE_POLICY_VERSION:
            raise WorkspaceValidationError("unsupported workspace projection policy")
        if not isinstance(self.limits, ProjectionLimits):
            raise WorkspaceValidationError("workspace limits must be typed")
        validate_timestamp(self.created_at_utc, "workspace creation timestamp")
        _positive_int(self.revision, "workspace revision")
        if not isinstance(self.lifecycle, WorkspaceLifecycle):
            raise WorkspaceValidationError("workspace lifecycle must be fixed")
        _bounded_count(
            self.reserved_bytes,
            "workspace reservation",
            MAX_AGGREGATE_RESERVED_BYTES,
        )
        if self.current_tree_fingerprint is not None:
            validate_sha256(self.current_tree_fingerprint, "workspace tree fingerprint")
        if (
            self.lifecycle is WorkspaceLifecycle.DISCARDED
            and self.reserved_bytes != 0
        ):
            raise WorkspaceValidationError(
                "discarded workspace must not retain a reservation"
            )
        if len(self.checkpoints) > MAX_CHECKPOINTS_PER_WORKSPACE:
            raise WorkspaceValidationError("too many workspace checkpoints")
        checkpoint_ids = [item.checkpoint_id for item in self.checkpoints]
        if len(checkpoint_ids) != len(set(checkpoint_ids)):
            raise WorkspaceValidationError("duplicate checkpoint IDs")
        runtime_ids = [item.checkpoint_id for item in self.checkpoint_runtime]
        if runtime_ids != checkpoint_ids:
            raise WorkspaceValidationError("checkpoint runtime entries are inconsistent")
        if self.lease is not None and not isinstance(self.lease, WorkspaceLease):
            raise WorkspaceValidationError("workspace lease must be typed")
        if self.lifecycle is WorkspaceLifecycle.LEASED and self.lease is None:
            raise WorkspaceValidationError("leased workspace requires a lease")
        if self.lifecycle is not WorkspaceLifecycle.LEASED and self.lease is not None:
            raise WorkspaceValidationError("only leased workspaces may retain a lease")
        if self.restore_transaction is not None and not isinstance(
            self.restore_transaction, RestoreTransaction
        ):
            raise WorkspaceValidationError("restore transaction must be typed")
        if self.discard_transaction is not None and not isinstance(
            self.discard_transaction,
            DiscardTransaction,
        ):
            raise WorkspaceValidationError("discard transaction must be typed")
        if (
            self.discard_transaction is not None
            and self.lifecycle is not WorkspaceLifecycle.DISCARDING
        ):
            raise WorkspaceValidationError(
                "only discarding workspaces may retain a discard transaction"
            )
        if (
            self.lifecycle is WorkspaceLifecycle.DISCARDING
            and self.discard_transaction is None
        ):
            raise WorkspaceValidationError(
                "discarding workspace requires a discard transaction"
            )
        if self.application_transaction is not None and not isinstance(
            self.application_transaction,
            ApplicationTransaction,
        ):
            raise WorkspaceValidationError("application transaction must be typed")
        if self.application_transaction is not None and self.lifecycle not in {
            WorkspaceLifecycle.READY,
            WorkspaceLifecycle.LEASED,
            WorkspaceLifecycle.RESTORING,
            WorkspaceLifecycle.RECOVERY_REQUIRED,
        }:
            raise WorkspaceValidationError(
                "application transaction requires leased or recovery lifecycle"
            )
        if self.validation_transaction is not None and not isinstance(
            self.validation_transaction, ValidationTransaction
        ):
            raise WorkspaceValidationError("validation transaction must be typed")
        if self.validation_transaction is not None and self.lifecycle not in {
            WorkspaceLifecycle.LEASED,
            WorkspaceLifecycle.RECOVERY_REQUIRED,
        }:
            raise WorkspaceValidationError(
                "validation transaction requires leased or recovery lifecycle"
            )
        if not isinstance(self.validation_receipt_archive, ValidationReceiptArchive):
            raise WorkspaceValidationError("validation receipt archive must be typed")
        if len(self.recent_validation_receipts) > MAX_RECENT_RECEIPTS:
            raise WorkspaceValidationError("too many recent validation receipts")
        receipt_ids = [item.receipt_id for item in self.recent_validation_receipts]
        if len(receipt_ids) != len(set(receipt_ids)):
            raise WorkspaceValidationError("duplicate recent validation receipt")
        if len(self.audit) > MAX_AUDIT_EVENTS:
            raise WorkspaceValidationError("too many workspace audit events")
        if self.next_audit_sequence < len(self.audit) + 1:
            raise WorkspaceValidationError("workspace audit sequence is inconsistent")
        if not isinstance(
            self.retired_controller_checkpoint_archive,
            RetiredControllerCheckpointArchive,
        ):
            raise WorkspaceValidationError("retired checkpoint archive must be typed")
        if (
            len(self.recent_retired_controller_checkpoints)
            > MAX_RECENT_RETIRED_CONTROLLER_CHECKPOINTS
        ):
            raise WorkspaceValidationError("too many recent retired checkpoints")
        retired_ids = [item.checkpoint_id for item in self.recent_retired_controller_checkpoints]
        if len(retired_ids) != len(set(retired_ids)):
            raise WorkspaceValidationError("duplicate recent retired checkpoint")

    def to_dict(self) -> dict[str, Any]:
        return {
            "audit": [item.to_dict() for item in self.audit],
            "checkpoint_runtime": [item.to_dict() for item in self.checkpoint_runtime],
            "checkpoints": [item.to_dict() for item in self.checkpoints],
            "created_at_utc": self.created_at_utc,
            "current_tree_fingerprint": self.current_tree_fingerprint,
            "lease": None if self.lease is None else self.lease.to_dict(),
            "lifecycle": self.lifecycle.value,
            "limits": self.limits.to_dict(),
            "next_audit_sequence": self.next_audit_sequence,
            "ownership_nonce": self.ownership_nonce,
            "policy_version": self.policy_version,
            "reserved_bytes": self.reserved_bytes,
            "restore_transaction": (
                None if self.restore_transaction is None else self.restore_transaction.to_dict()
            ),
            "discard_transaction": (
                None
                if self.discard_transaction is None
                else self.discard_transaction.to_dict()
            ),
            "application_transaction": (
                None
                if self.application_transaction is None
                else self.application_transaction.to_dict()
            ),
            "validation_transaction": (
                None
                if self.validation_transaction is None
                else self.validation_transaction.to_dict()
            ),
            "validation_receipt_archive": self.validation_receipt_archive.to_dict(),
            "recent_validation_receipts": [
                item.to_dict() for item in self.recent_validation_receipts
            ],
            "revision": self.revision,
            "run_id": self.run_id,
            "source_fingerprint": self.source_fingerprint,
            "source_identity": self.source_identity.to_dict(),
            "source_path": self.source_path,
            "workspace_id": self.workspace_id,
            "retired_controller_checkpoint_archive": (
                self.retired_controller_checkpoint_archive.to_dict()
            ),
            "recent_retired_controller_checkpoints": [
                item.to_dict() for item in self.recent_retired_controller_checkpoints
            ],
        }


@dataclass(frozen=True, slots=True)
class WorkspaceReceipt:
    workspace_id: str
    checkpoint_id: str | None
    workspace_revision: int
    kind: WorkspaceEventKind
    timestamp_utc: str
    operation_result_fingerprint: str

    def __post_init__(self) -> None:
        validate_uuid(self.workspace_id, "receipt workspace ID")
        if self.checkpoint_id is not None:
            validate_uuid(self.checkpoint_id, "receipt checkpoint ID")
        _positive_int(self.workspace_revision, "receipt workspace revision")
        if not isinstance(self.kind, WorkspaceEventKind):
            raise WorkspaceValidationError("receipt event kind must be fixed")
        validate_timestamp(self.timestamp_utc, "receipt timestamp")
        validate_sha256(
            self.operation_result_fingerprint,
            "receipt operation fingerprint",
        )


@dataclass(frozen=True, slots=True)
class WorkspaceStatus:
    record: WorkspaceRecord
    effective_lease_stale: bool
    source_stale: bool | None
    source_status: str


@dataclass(frozen=True, slots=True)
class VerificationResult:
    workspace_id: str
    checkpoint_id: str | None
    valid: bool
    observed_fingerprint: str | None
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class WorkspaceOperationOutcome:
    record: WorkspaceRecord
    receipts: tuple[WorkspaceReceipt, ...]


@dataclass(frozen=True, slots=True)
class WorkspaceTreeCapture:
    workspace_id: str
    workspace_revision: int
    tree_fingerprint: str
    measured_written_bytes: int
    changed_resource_fingerprints: tuple[str, ...]

    def __post_init__(self) -> None:
        validate_uuid(self.workspace_id, "capture workspace ID")
        _positive_int(self.workspace_revision, "capture workspace revision")
        validate_sha256(self.tree_fingerprint, "capture tree fingerprint")
        _bounded_count(
            self.measured_written_bytes,
            "capture written bytes",
            MAX_PROJECTION_BYTES,
        )
        if len(self.changed_resource_fingerprints) > MAX_PROJECTED_FILES:
            raise WorkspaceValidationError("too many captured changed resources")
        if len(set(self.changed_resource_fingerprints)) != len(
            self.changed_resource_fingerprints
        ):
            raise WorkspaceValidationError("duplicate captured changed resource")
        for fingerprint in self.changed_resource_fingerprints:
            validate_sha256(fingerprint, "captured changed resource")


@dataclass(frozen=True, slots=True)
class CatalogArchiveStatus:
    archived_discarded_count: int
    cumulative_sha256: str
    compaction_pending: bool

    def __post_init__(self) -> None:
        _bounded_count(
            self.archived_discarded_count,
            "archived discarded workspace count",
            2**63 - 1,
        )
        validate_sha256(self.cumulative_sha256, "workspace catalog archive digest")


def operation_fingerprint(value: dict[str, Any]) -> str:
    from aegis.runs.store import canonical_json_bytes

    return hashlib.sha256(
        OPERATION_FINGERPRINT_DOMAIN + canonical_json_bytes(value)
    ).hexdigest()


def validate_uuid(value: str, name: str) -> str:
    try:
        parsed = UUID(value)
    except (ValueError, TypeError, AttributeError) as exc:
        raise WorkspaceValidationError(f"{name} must be a canonical UUID") from exc
    if value != str(parsed):
        raise WorkspaceValidationError(f"{name} must be a canonical lowercase UUID")
    return value


def validate_sha256(value: str, name: str) -> str:
    if not isinstance(value, str) or _SHA256.fullmatch(value) is None:
        raise WorkspaceValidationError(f"{name} must be a lowercase SHA-256")
    return value


def validate_timestamp(value: str, name: str) -> str:
    if not isinstance(value, str) or _UTC_TIMESTAMP.fullmatch(value) is None:
        raise WorkspaceValidationError(f"{name} must be canonical UTC milliseconds")
    return value


def validate_identifier(value: str, name: str) -> str:
    if not isinstance(value, str) or _IDENTIFIER.fullmatch(value) is None:
        raise WorkspaceValidationError(f"{name} contains unsupported characters")
    if len(value.encode("utf-8")) > 128:
        raise WorkspaceValidationError(f"{name} exceeds 128 UTF-8 bytes")
    return value


def validate_safe_metadata(value: tuple[tuple[str, str], ...]) -> None:
    if type(value) is not tuple or len(value) > MAX_SAFE_METADATA_FIELDS:
        raise WorkspaceValidationError("checkpoint safe metadata exceeds its field limit")
    seen: set[str] = set()
    for item in value:
        if type(item) is not tuple or len(item) != 2:
            raise WorkspaceValidationError("checkpoint safe metadata must be key/value pairs")
        key, field_value = item
        validate_identifier(key, "checkpoint metadata key")
        if key in seen:
            raise WorkspaceValidationError("duplicate checkpoint metadata key")
        seen.add(key)
        if len(key.encode("utf-8")) > MAX_SAFE_METADATA_KEY_BYTES:
            raise WorkspaceValidationError("checkpoint metadata key exceeds its byte limit")
        if not isinstance(field_value, str) or any(
            ord(character) < 32 or ord(character) == 127 for character in field_value
        ):
            raise WorkspaceValidationError("checkpoint metadata value is unsafe")
        if len(field_value.encode("utf-8")) > MAX_SAFE_METADATA_VALUE_BYTES:
            raise WorkspaceValidationError("checkpoint metadata value exceeds its byte limit")


def _positive_int(value: int, name: str, *, allow_zero: bool = False) -> None:
    minimum = 0 if allow_zero else 1
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise WorkspaceValidationError(f"{name} must be a bounded integer")


def _bounded_count(value: int, name: str, maximum: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= maximum:
        raise WorkspaceValidationError(f"{name} exceeds its configured bound")
