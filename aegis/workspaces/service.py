"""Typed lifecycle service for checkpoints and disposable workspaces."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import os
from pathlib import Path
import secrets
import stat
from uuid import UUID, uuid4

from aegis.project.safety import reject_symlink_components
from aegis.runs.store import canonical_json_bytes
from aegis.workspaces.models import (
    MAX_AGGREGATE_RESERVED_BYTES,
    MAX_AUDIT_EVENTS,
    MAX_CHECKPOINTS_PER_WORKSPACE,
    MAX_RECENT_RETIRED_CONTROLLER_CHECKPOINTS,
    MAX_METADATA_RECORD_BYTES,
    CHANGED_RESOURCE_DOMAIN,
    CheckpointDescriptor,
    CheckpointKind,
    CheckpointLifecycle,
    CheckpointRuntime,
    CatalogArchiveStatus,
    DiscardPhase,
    DiscardTransaction,
    IntegrityStatus,
    ProjectionLimits,
    RestorePhase,
    RestoreStatus,
    RestoreTransaction,
    RetiredControllerCheckpointArchive,
    RetiredControllerCheckpointSummary,
    ControllerCheckpointRetirementReason,
    RETIRED_CONTROLLER_CHECKPOINT_ARCHIVE_DOMAIN,
    RETIRED_CONTROLLER_CHECKPOINT_ARCHIVE_INITIAL_HEX,
    SourceIdentity,
    VerificationResult,
    WorkspaceAuditEvent,
    WorkspaceError,
    WorkspaceEventKind,
    WorkspaceLease,
    WorkspaceLifecycle,
    WorkspaceOperationOutcome,
    WorkspaceReceipt,
    WorkspaceRecord,
    WorkspaceStatus,
    WorkspaceTreeCapture,
    WorkspaceValidationError,
    operation_fingerprint,
    validate_sha256,
    validate_uuid,
)
from aegis.workspaces.snapshot import ProjectionResult, SnapshotBackend, SnapshotManifest
from aegis.workspaces.store import (
    WorkspaceConflictError,
    WorkspaceCorruptionError,
    WorkspaceNotFoundError,
    WorkspaceStore,
    WorkspaceStoreError,
)


UTC_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"
SOURCE_IDENTITY_DOMAIN = b"AEGIS-WORKSPACE-SOURCE-IDENTITY-V1\x00"
MAX_STATUS_MESSAGE_BYTES = 512
DEFAULT_LEASE_SECONDS = 60
MAX_LEASE_SECONDS = 300


class WorkspaceServiceError(WorkspaceError):
    """A workspace operation is invalid for its persisted lifecycle."""


class WorkspaceClockRegressionError(WorkspaceServiceError):
    """The injected workspace clock regressed."""


class SimulatedWorkspaceCrash(BaseException):
    """Test-only crash signal; normal rollback deliberately does not catch it."""


class WorkspaceService:
    def __init__(
        self,
        store: WorkspaceStore | None = None,
        *,
        clock: Callable[[], datetime] | None = None,
        uuid_factory: Callable[[], UUID] = uuid4,
        nonce_factory: Callable[[], str] | None = None,
        phase_hook: Callable[[RestorePhase], None] | None = None,
        discard_hook: Callable[[str], None] | None = None,
        controller_checkpoint_hook: Callable[[str], None] | None = None,
    ) -> None:
        self.store = store or WorkspaceStore()
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._uuid_factory = uuid_factory
        self._nonce_factory = nonce_factory or (lambda: secrets.token_hex(32))
        self._phase_hook = phase_hook or (lambda phase: None)
        self._discard_hook = discard_hook or (lambda phase: None)
        self._controller_checkpoint_hook = controller_checkpoint_hook or (lambda phase: None)

    def create_workspace(
        self,
        run_id: str,
        source_root: str | Path,
        *,
        limits: ProjectionLimits | None = None,
    ) -> WorkspaceOperationOutcome:
        run_id = validate_uuid(run_id, "workspace run ID")
        projection_limits = limits or ProjectionLimits()
        source = self._validate_source_and_state_separation(source_root)
        backend = SnapshotBackend(projection_limits)
        initial = backend.project(source)
        source_identity = self._source_identity(source, initial)
        workspace_id = str(self._uuid_factory())
        checkpoint_id = str(self._uuid_factory())
        ownership_nonce = self._nonce_factory()
        validate_sha256(ownership_nonce, "workspace ownership nonce")
        now = self._now(None)
        manifest_bytes = len(initial.manifest.encoded())
        preparing_reservation = self._checked_reservation(
            MAX_METADATA_RECORD_BYTES
            + 4 * (initial.manifest.projected_bytes + manifest_bytes)
        )
        record = WorkspaceRecord(
            workspace_id=workspace_id,
            run_id=run_id,
            source_path=str(source),
            source_identity=source_identity,
            source_fingerprint=initial.manifest.tree_fingerprint,
            ownership_nonce=ownership_nonce,
            policy_version=1,
            limits=projection_limits,
            created_at_utc=now,
            revision=1,
            lifecycle=WorkspaceLifecycle.PREPARING,
            reserved_bytes=preparing_reservation,
            current_tree_fingerprint=None,
            checkpoints=(),
            checkpoint_runtime=(),
            lease=None,
            restore_transaction=None,
            discard_transaction=None,
            audit=(),
            next_audit_sequence=1,
            retired_controller_checkpoint_archive=RetiredControllerCheckpointArchive(
                0, RETIRED_CONTROLLER_CHECKPOINT_ARCHIVE_INITIAL_HEX
            ),
            recent_retired_controller_checkpoints=(),
        )
        self.store.create(record)
        try:
            checkpoint_directory = self.store.checkpoint_directory(
                workspace_id, checkpoint_id
            )
            checkpoint_directory.mkdir(mode=0o700)
            checkpoint_tree = checkpoint_directory / "tree"
            checkpoint_tree.mkdir(mode=0o700)
            copied = backend.project(source, checkpoint_tree)
            if (
                copied.manifest != initial.manifest
                or copied.git_evidence != initial.git_evidence
                or (copied.root_device, copied.root_inode)
                != (initial.root_device, initial.root_inode)
            ):
                raise WorkspaceServiceError(
                    "source changed between workspace projection and checkpoint copy"
                )
            backend.write_manifest(checkpoint_directory / "manifest.json", copied.manifest)
            backend.verify_checkpoint_payload(checkpoint_tree, copied.manifest)
            backend.finalize_checkpoint(checkpoint_tree)

            workspace_tree = self.store.tree_directory(workspace_id)
            workspace_tree.mkdir(mode=0o700)
            backend.materialize(checkpoint_tree, copied.manifest, workspace_tree)
            verified_workspace = backend.verify(workspace_tree, copied.manifest)
            self._verify_inode_independence(
                checkpoint_tree,
                workspace_tree,
                copied.manifest,
            )
            git_metadata = self._git_safe_metadata(copied)
            descriptor = CheckpointDescriptor(
                checkpoint_id=checkpoint_id,
                kind=CheckpointKind.ORIGIN,
                created_at_utc=now,
                expected_tree_fingerprint=copied.manifest.tree_fingerprint,
                manifest_sha256=copied.manifest.manifest_sha256,
                payload_sha256=copied.manifest.tree_fingerprint,
                file_count=copied.manifest.file_count,
                directory_count=copied.manifest.directory_count,
                projected_bytes=copied.manifest.projected_bytes,
                lifecycle=CheckpointLifecycle.FINALIZED,
                safe_metadata=git_metadata,
            )
            persistent_reservation = self._checked_reservation(
                MAX_METADATA_RECORD_BYTES
                + 2 * copied.manifest.projected_bytes
                + manifest_bytes
            )

            def finalize(current: WorkspaceRecord) -> WorkspaceRecord:
                if current.lifecycle is not WorkspaceLifecycle.PREPARING:
                    raise WorkspaceServiceError("workspace creation state changed")
                return self._record_event(
                    replace(
                        current,
                        revision=current.revision + 1,
                        lifecycle=WorkspaceLifecycle.READY,
                        reserved_bytes=persistent_reservation,
                        current_tree_fingerprint=verified_workspace.manifest.tree_fingerprint,
                        checkpoints=(descriptor,),
                        checkpoint_runtime=(
                            CheckpointRuntime(
                                checkpoint_id,
                                IntegrityStatus.VERIFIED,
                                RestoreStatus.NOT_REQUESTED,
                                now,
                            ),
                        ),
                    ),
                    WorkspaceEventKind.WORKSPACE_CREATED,
                    now,
                    checkpoint_id,
                )

            final = self.store.mutate(
                workspace_id,
                1,
                finalize,
                source_identity_hash=source_identity.identity_sha256,
            )
            receipt = self._receipt(
                final,
                WorkspaceEventKind.WORKSPACE_CREATED,
                checkpoint_id,
                now,
            )
            return WorkspaceOperationOutcome(final, (receipt,))
        except Exception:
            self._fail_preparation(record)
            raise

    def create_checkpoint(
        self,
        workspace_id: str,
        *,
        expected_revision: int,
        expected_current_fingerprint: str,
    ) -> WorkspaceOperationOutcome:
        validate_sha256(expected_current_fingerprint, "expected workspace fingerprint")
        workspace_id = validate_uuid(workspace_id, "workspace ID")
        with self.store.shared_workspace_lock(workspace_id) as observed_record:
            self._require_ready(observed_record)
            if len(observed_record.checkpoints) >= MAX_CHECKPOINTS_PER_WORKSPACE:
                raise WorkspaceServiceError("workspace reached its checkpoint limit")
            backend = SnapshotBackend(observed_record.limits)
            observed = backend.project(self.store.tree_directory(workspace_id))
        if observed.manifest.tree_fingerprint != expected_current_fingerprint:
            raise WorkspaceConflictError("workspace fingerprint changed before checkpoint")
        checkpoint_id = str(self._uuid_factory())
        now = self._now(observed_record.created_at_utc)
        manifest_bytes = len(observed.manifest.encoded())
        transient_reservation = self._checked_reservation(
            2 * (observed.manifest.projected_bytes + manifest_bytes)
        )
        preparing_descriptor = CheckpointDescriptor(
            checkpoint_id=checkpoint_id,
            kind=CheckpointKind.INTERNAL,
            created_at_utc=now,
            expected_tree_fingerprint=observed.manifest.tree_fingerprint,
            manifest_sha256=observed.manifest.manifest_sha256,
            payload_sha256=observed.manifest.tree_fingerprint,
            file_count=observed.manifest.file_count,
            directory_count=observed.manifest.directory_count,
            projected_bytes=observed.manifest.projected_bytes,
            lifecycle=CheckpointLifecycle.PREPARING,
        )

        def reserve(current: WorkspaceRecord) -> WorkspaceRecord:
            self._require_ready(current)
            if current.revision != expected_revision:
                raise WorkspaceConflictError("workspace revision changed before checkpoint")
            return replace(
                current,
                revision=current.revision + 1,
                lifecycle=WorkspaceLifecycle.PREPARING,
                reserved_bytes=self._checked_reservation(
                    current.reserved_bytes + transient_reservation
                ),
                checkpoints=(*current.checkpoints, preparing_descriptor),
                checkpoint_runtime=(
                    *current.checkpoint_runtime,
                    CheckpointRuntime(checkpoint_id),
                ),
            )

        reserved = self.store.mutate(workspace_id, expected_revision, reserve)
        checkpoint_directory = self.store.checkpoint_directory(workspace_id, checkpoint_id)
        try:
            checkpoint_directory.mkdir(mode=0o700)
            checkpoint_tree = checkpoint_directory / "tree"
            checkpoint_tree.mkdir(mode=0o700)

            def copy_and_finalize(current: WorkspaceRecord) -> WorkspaceRecord:
                if current.lifecycle is not WorkspaceLifecycle.PREPARING:
                    raise WorkspaceServiceError("checkpoint preparation state changed")
                copied = backend.project(
                    self.store.tree_directory(workspace_id),
                    checkpoint_tree,
                )
                if copied.manifest != observed.manifest:
                    raise WorkspaceConflictError("workspace changed during checkpoint creation")
                backend.write_manifest(checkpoint_directory / "manifest.json", copied.manifest)
                backend.verify_checkpoint_payload(checkpoint_tree, copied.manifest)
                backend.finalize_checkpoint(checkpoint_tree)
                finalized = replace(
                    preparing_descriptor,
                    lifecycle=CheckpointLifecycle.FINALIZED,
                )
                descriptors = tuple(
                    finalized if item.checkpoint_id == checkpoint_id else item
                    for item in current.checkpoints
                )
                runtime = tuple(
                    replace(
                        item,
                        integrity_status=IntegrityStatus.VERIFIED,
                        last_verified_at_utc=now,
                    )
                    if item.checkpoint_id == checkpoint_id
                    else item
                    for item in current.checkpoint_runtime
                )
                persistent_increment = copied.manifest.projected_bytes + manifest_bytes
                replacement = replace(
                    current,
                    revision=current.revision + 1,
                    lifecycle=WorkspaceLifecycle.READY,
                    reserved_bytes=current.reserved_bytes - transient_reservation + persistent_increment,
                    current_tree_fingerprint=copied.manifest.tree_fingerprint,
                    checkpoints=descriptors,
                    checkpoint_runtime=runtime,
                )
                return self._record_event(
                    replacement,
                    WorkspaceEventKind.CHECKPOINT_CREATED,
                    now,
                    checkpoint_id,
                )

            final = self.store.mutate(
                workspace_id,
                reserved.revision,
                copy_and_finalize,
            )
            return WorkspaceOperationOutcome(
                final,
                (
                    self._receipt(
                        final,
                        WorkspaceEventKind.CHECKPOINT_CREATED,
                        checkpoint_id,
                        now,
                    ),
                ),
            )
        except Exception:
            self.store.delete_path_safely(checkpoint_directory)
            self._mark_checkpoint_failed(workspace_id, reserved.revision, transient_reservation)
            raise

    def status(self, workspace_id: str) -> WorkspaceStatus:
        record = self.store.read(workspace_id)
        now = self._now_datetime(record.created_at_utc)
        lease_stale = bool(
            record.lease
            and now >= self._parse_timestamp(record.lease.expires_at_utc)
        )
        try:
            source = Path(record.source_path)
            observed = SnapshotBackend(record.limits).project(source)
            source_stale: bool | None = (
                observed.manifest.tree_fingerprint != record.source_fingerprint
            )
            source_status = "stale" if source_stale else "unchanged"
        except (OSError, WorkspaceError) as exc:
            source_stale = None
            source_status = self._bounded_status(f"unavailable: {exc}")
        return WorkspaceStatus(record, lease_stale, source_stale, source_status)

    def list_workspaces(
        self,
        *,
        limit: int = 50,
        after: str | None = None,
        include_discarded: bool = False,
    ) -> tuple[list[WorkspaceRecord], str | None]:
        return self.store.list(
            limit=limit,
            after=after,
            include_discarded=include_discarded,
        )

    def catalog_archive_status(self) -> CatalogArchiveStatus:
        return self.store.catalog_archive_status()

    def list_checkpoints(
        self,
        workspace_id: str,
        *,
        limit: int = 50,
        after: str | None = None,
    ) -> tuple[list[CheckpointDescriptor], str | None]:
        record = self.store.read(workspace_id)
        if record.lifecycle is WorkspaceLifecycle.DISCARDED:
            raise WorkspaceServiceError(
                "checkpoint payloads are unavailable for a discarded workspace"
            )
        if not 1 <= limit <= 200:
            raise WorkspaceValidationError("checkpoint list limit must be between 1 and 200")
        cursor = validate_uuid(after, "checkpoint cursor") if after else None
        values = sorted(record.checkpoints, key=lambda item: item.checkpoint_id)
        values = [item for item in values if cursor is None or item.checkpoint_id > cursor]
        selected = values[: limit + 1]
        next_cursor = selected[limit - 1].checkpoint_id if len(selected) > limit else None
        return selected[:limit], next_cursor

    def checkpoint_status(
        self,
        workspace_id: str,
        checkpoint_id: str,
    ) -> tuple[CheckpointDescriptor, CheckpointRuntime]:
        record = self.store.read(workspace_id)
        if record.lifecycle is WorkspaceLifecycle.DISCARDED:
            raise WorkspaceServiceError(
                "checkpoint payloads are unavailable for a discarded workspace"
            )
        return self._checkpoint(record, checkpoint_id)

    def verify_workspace(self, workspace_id: str) -> VerificationResult:
        record = self.store.read(workspace_id)
        if record.lifecycle in {
            WorkspaceLifecycle.LEASED,
            WorkspaceLifecycle.RESTORING,
            WorkspaceLifecycle.DISCARDING,
            WorkspaceLifecycle.RECOVERY_REQUIRED,
            WorkspaceLifecycle.DISCARDED,
        }:
            return VerificationResult(
                workspace_id,
                None,
                False,
                None,
                ("stable verification is unavailable for this workspace lifecycle",),
            )
        try:
            with self.store.shared_workspace_lock(workspace_id) as locked:
                if locked.lease is not None:
                    raise WorkspaceServiceError("active worker lease prevents verification")
                observed = SnapshotBackend(locked.limits).project(
                    self.store.tree_directory(workspace_id)
                )
                expected = locked.current_tree_fingerprint
                if expected is None or observed.manifest.tree_fingerprint != expected:
                    return VerificationResult(
                        workspace_id,
                        None,
                        False,
                        observed.manifest.tree_fingerprint,
                        ("workspace tree differs from its recorded fingerprint",),
                    )
                return VerificationResult(
                    workspace_id,
                    None,
                    True,
                    observed.manifest.tree_fingerprint,
                )
        except (OSError, WorkspaceError) as exc:
            return VerificationResult(
                workspace_id,
                None,
                False,
                None,
                (self._bounded_status(str(exc)),),
            )

    def verify_checkpoint(
        self,
        workspace_id: str,
        checkpoint_id: str,
    ) -> VerificationResult:
        record = self.store.read(workspace_id)
        if record.lifecycle is WorkspaceLifecycle.DISCARDED:
            return VerificationResult(
                workspace_id,
                checkpoint_id,
                False,
                None,
                ("checkpoint payload is unavailable for a discarded workspace",),
            )
        if record.lifecycle in {
            WorkspaceLifecycle.LEASED,
            WorkspaceLifecycle.RESTORING,
            WorkspaceLifecycle.DISCARDING,
            WorkspaceLifecycle.RECOVERY_REQUIRED,
            WorkspaceLifecycle.DISCARDED,
        }:
            return VerificationResult(
                workspace_id,
                checkpoint_id,
                False,
                None,
                ("stable verification is unavailable for this workspace lifecycle",),
            )
        try:
            with self.store.shared_workspace_lock(workspace_id) as locked:
                descriptor, _ = self._checkpoint(locked, checkpoint_id)
                if descriptor.lifecycle not in {
                    CheckpointLifecycle.FINALIZED,
                    CheckpointLifecycle.COMMITTED,
                }:
                    raise WorkspaceServiceError("checkpoint is not finalized")
                backend = SnapshotBackend(locked.limits)
                directory = self.store.checkpoint_directory(workspace_id, checkpoint_id)
                manifest = backend.read_manifest(directory / "manifest.json")
                if manifest.manifest_sha256 != descriptor.manifest_sha256:
                    raise WorkspaceServiceError("checkpoint manifest digest mismatch")
                if (
                    manifest.tree_fingerprint
                    != descriptor.expected_tree_fingerprint
                    or manifest.tree_fingerprint != descriptor.payload_sha256
                ):
                    raise WorkspaceServiceError(
                        "checkpoint tree fingerprint mismatches its descriptor"
                    )
                backend.verify_checkpoint_payload(directory / "tree", manifest)
                return VerificationResult(
                    workspace_id,
                    checkpoint_id,
                    True,
                    manifest.tree_fingerprint,
                )
        except (OSError, WorkspaceError) as exc:
            return VerificationResult(
                workspace_id,
                checkpoint_id,
                False,
                None,
                (self._bounded_status(str(exc)),),
            )

    def checkpoint_verification_receipt(
        self,
        workspace_id: str,
        checkpoint_id: str,
    ) -> WorkspaceReceipt:
        """Return a typed receipt after a successful read-only verification."""

        result = self.verify_checkpoint(workspace_id, checkpoint_id)
        if not result.valid:
            raise WorkspaceServiceError(
                "checkpoint verification failed: " + "; ".join(result.warnings)
            )
        record = self.store.read(workspace_id)
        timestamp = self._now(record.created_at_utc)
        fingerprint = operation_fingerprint(
            {
                "checkpoint_id": checkpoint_id,
                "kind": WorkspaceEventKind.CHECKPOINT_VERIFIED.value,
                "revision": record.revision,
                "workspace_id": workspace_id,
            }
        )
        return WorkspaceReceipt(
            workspace_id,
            checkpoint_id,
            record.revision,
            WorkspaceEventKind.CHECKPOINT_VERIFIED,
            timestamp,
            fingerprint,
        )

    def acquire_lease(
        self,
        workspace_id: str,
        *,
        expected_revision: int,
        owner_id: str,
        duration_seconds: int = DEFAULT_LEASE_SECONDS,
    ) -> WorkspaceRecord:
        if not 1 <= duration_seconds <= MAX_LEASE_SECONDS:
            raise WorkspaceValidationError("workspace lease duration is out of bounds")

        def acquire(current: WorkspaceRecord) -> WorkspaceRecord:
            self._require_ready(current)
            now_dt = self._now_datetime(current.created_at_utc)
            now = self._format_timestamp(now_dt)
            lease = WorkspaceLease(
                str(self._uuid_factory()),
                owner_id,
                now,
                self._format_timestamp(now_dt + timedelta(seconds=duration_seconds)),
            )
            return replace(
                current,
                revision=current.revision + 1,
                lifecycle=WorkspaceLifecycle.LEASED,
                lease=lease,
            )

        return self.store.mutate(workspace_id, expected_revision, acquire)

    def release_lease(
        self,
        workspace_id: str,
        *,
        expected_revision: int,
        lease_id: str,
        owner_id: str,
    ) -> WorkspaceRecord:
        def release(current: WorkspaceRecord) -> WorkspaceRecord:
            if current.lifecycle is not WorkspaceLifecycle.LEASED or current.lease is None:
                raise WorkspaceServiceError("workspace has no active lease")
            if current.lease.lease_id != lease_id or current.lease.owner_id != owner_id:
                raise WorkspaceServiceError("workspace lease identity mismatch")
            return replace(
                current,
                revision=current.revision + 1,
                lifecycle=WorkspaceLifecycle.READY,
                lease=None,
            )

        return self.store.mutate(workspace_id, expected_revision, release)

    def recover_stale_lease(
        self,
        workspace_id: str,
        *,
        expected_revision: int,
        expected_lease_id: str | None = None,
        expected_owner_id: str | None = None,
    ) -> WorkspaceOperationOutcome:
        """Explicitly recover one expired workspace lease with a single CAS write."""

        if (expected_lease_id is None) != (expected_owner_id is None):
            raise WorkspaceValidationError(
                "workspace recovery lease identity must be complete"
            )

        def recover(current: WorkspaceRecord) -> WorkspaceRecord:
            if current.lifecycle is not WorkspaceLifecycle.LEASED or current.lease is None:
                raise WorkspaceServiceError("workspace has no active lease to recover")
            if current.restore_transaction is not None or current.discard_transaction is not None:
                raise WorkspaceServiceError("workspace transaction prevents lease recovery")
            if expected_lease_id is not None and (
                current.lease.lease_id != expected_lease_id
                or current.lease.owner_id != expected_owner_id
            ):
                raise WorkspaceServiceError("workspace lease identity mismatch")
            now_dt = self._now_datetime(current.created_at_utc)
            if now_dt < self._parse_timestamp(current.lease.expires_at_utc):
                raise WorkspaceServiceError("workspace lease is not stale")
            now = self._format_timestamp(now_dt)
            replacement = replace(
                current,
                revision=current.revision + 1,
                lifecycle=WorkspaceLifecycle.READY,
                lease=None,
            )
            return self._record_event(
                replacement,
                WorkspaceEventKind.LEASE_RECOVERED,
                now,
                None,
            )

        record = self.store.mutate(workspace_id, expected_revision, recover)
        timestamp = record.audit[-1].timestamp_utc
        return WorkspaceOperationOutcome(
            record,
            (
                self._receipt(
                    record,
                    WorkspaceEventKind.LEASE_RECOVERED,
                    None,
                    timestamp,
                ),
            ),
        )

    def capture_leased_tree(
        self,
        workspace_id: str,
        *,
        lease_id: str,
        owner_id: str,
        baseline_checkpoint_id: str,
    ) -> WorkspaceTreeCapture:
        """Capture verified, path-free change evidence while the mutation lease is held."""

        workspace_id = validate_uuid(workspace_id, "workspace ID")
        with self.store.shared_workspace_lock(workspace_id) as record:
            if record.lifecycle is not WorkspaceLifecycle.LEASED or record.lease is None:
                raise WorkspaceServiceError("workspace capture requires an active lease")
            if record.lease.lease_id != lease_id or record.lease.owner_id != owner_id:
                raise WorkspaceServiceError("workspace lease identity mismatch")
            descriptor, runtime = self._checkpoint(record, baseline_checkpoint_id)
            if descriptor.lifecycle not in {
                CheckpointLifecycle.FINALIZED,
                CheckpointLifecycle.COMMITTED,
            }:
                raise WorkspaceServiceError("baseline checkpoint is not finalized")
            if runtime.integrity_status is not IntegrityStatus.VERIFIED:
                raise WorkspaceServiceError("baseline checkpoint is not verified")
            backend = SnapshotBackend(record.limits)
            baseline = backend.read_manifest(
                self.store.checkpoint_directory(workspace_id, baseline_checkpoint_id)
                / "manifest.json"
            )
            if baseline.manifest_sha256 != descriptor.manifest_sha256:
                raise WorkspaceServiceError("baseline checkpoint manifest is inconsistent")
            current = backend.project(self.store.tree_directory(workspace_id)).manifest
            before = {item.relative_path: item for item in baseline.entries}
            after = {item.relative_path: item for item in current.entries}
            changed: list[str] = []
            written_bytes = 0
            for relative_path in sorted(set(before) | set(after)):
                old = before.get(relative_path)
                new = after.get(relative_path)
                if old == new:
                    continue
                if new is not None and new.entry_type == "file":
                    written_bytes += new.size
                changed.append(
                    hashlib.sha256(
                        CHANGED_RESOURCE_DOMAIN
                        + canonical_json_bytes(
                            {
                                "after": None if new is None else new.to_dict(),
                                "before": None if old is None else old.to_dict(),
                                "workspace_id": workspace_id,
                            }
                        )
                    ).hexdigest()
                )
            return WorkspaceTreeCapture(
                workspace_id=workspace_id,
                workspace_revision=record.revision,
                tree_fingerprint=current.tree_fingerprint,
                measured_written_bytes=written_bytes,
                changed_resource_fingerprints=tuple(changed),
            )

    def create_controller_checkpoint(
        self,
        workspace_id: str,
        *,
        expected_revision: int,
        lease_id: str,
        owner_id: str,
        expected_current_fingerprint: str,
        intent_fingerprint: str,
        attempt_id: str,
        iteration_sequence: int,
    ) -> WorkspaceOperationOutcome:
        """Idempotently checkpoint a leased tree for one exact controller intent."""

        workspace_id = validate_uuid(workspace_id, "workspace ID")
        validate_sha256(expected_current_fingerprint, "expected workspace fingerprint")
        validate_sha256(intent_fingerprint, "controller checkpoint intent")
        validate_uuid(attempt_id, "controller checkpoint attempt ID")
        if (
            isinstance(iteration_sequence, bool)
            or not isinstance(iteration_sequence, int)
            or not 1 <= iteration_sequence <= 1000
        ):
            raise WorkspaceValidationError("controller checkpoint iteration is invalid")
        checkpoint_id = str(UUID(hex=intent_fingerprint[:32]))
        observed_record = self.store.read(workspace_id)
        if (
            observed_record.revision != expected_revision
            or observed_record.lifecycle is not WorkspaceLifecycle.LEASED
            or observed_record.lease is None
            or observed_record.lease.lease_id != lease_id
            or observed_record.lease.owner_id != owner_id
        ):
            raise WorkspaceConflictError("controller checkpoint lease or revision changed")
        existing = next(
            (
                item
                for item in observed_record.checkpoints
                if dict(item.safe_metadata).get("controller_intent_sha256")
                == intent_fingerprint
            ),
            None,
        )
        if existing is not None:
            if existing.lifecycle is CheckpointLifecycle.PREPARING:
                return self.recover_preparing_controller_checkpoint(
                    workspace_id,
                    existing.checkpoint_id,
                    expected_revision=expected_revision,
                    intent_fingerprint=intent_fingerprint,
                    attempt_id=attempt_id,
                    iteration_sequence=iteration_sequence,
                )
            if (
                existing.checkpoint_id != checkpoint_id
                or existing.lifecycle
                not in {
                    CheckpointLifecycle.FINALIZED_UNCOMMITTED,
                    CheckpointLifecycle.COMMITTED,
                }
                or existing.expected_tree_fingerprint != expected_current_fingerprint
                or dict(existing.safe_metadata).get("controller_attempt_id") != attempt_id
                or dict(existing.safe_metadata).get("controller_iteration_sequence")
                != str(iteration_sequence)
            ):
                raise WorkspaceServiceError("controller checkpoint intent is inconsistent")
            return WorkspaceOperationOutcome(observed_record, ())
        if any(item.checkpoint_id == checkpoint_id for item in observed_record.checkpoints):
            raise WorkspaceServiceError("controller checkpoint identity collision")
        if len(observed_record.checkpoints) >= MAX_CHECKPOINTS_PER_WORKSPACE:
            raise WorkspaceServiceError("workspace reached its checkpoint limit")
        if (
            observed_record.lifecycle is not WorkspaceLifecycle.LEASED
            or observed_record.lease is None
            or observed_record.lease.lease_id != lease_id
            or observed_record.lease.owner_id != owner_id
        ):
            raise WorkspaceServiceError("controller checkpoint requires its workspace lease")
        backend = SnapshotBackend(observed_record.limits)
        observed = backend.project(self.store.tree_directory(workspace_id))
        if observed.manifest.tree_fingerprint != expected_current_fingerprint:
            raise WorkspaceConflictError("workspace fingerprint changed before checkpoint")
        now = self._now(observed_record.created_at_utc)
        manifest_bytes = len(observed.manifest.encoded())
        transient_reservation = self._checked_reservation(
            2 * (observed.manifest.projected_bytes + manifest_bytes)
        )
        persistent_reservation = observed.manifest.projected_bytes + manifest_bytes
        metadata = (
            ("controller_attempt_id", attempt_id),
            ("controller_intent_sha256", intent_fingerprint),
            ("controller_iteration_sequence", str(iteration_sequence)),
            ("controller_persistent_reserved_bytes", str(persistent_reservation)),
            ("controller_transient_reserved_bytes", str(transient_reservation)),
        )
        preparing = CheckpointDescriptor(
            checkpoint_id=checkpoint_id,
            kind=CheckpointKind.INTERNAL,
            created_at_utc=now,
            expected_tree_fingerprint=expected_current_fingerprint,
            manifest_sha256=observed.manifest.manifest_sha256,
            payload_sha256=expected_current_fingerprint,
            file_count=observed.manifest.file_count,
            directory_count=observed.manifest.directory_count,
            projected_bytes=observed.manifest.projected_bytes,
            lifecycle=CheckpointLifecycle.PREPARING,
            safe_metadata=metadata,
        )

        def reserve(current: WorkspaceRecord) -> WorkspaceRecord:
            if (
                current.lifecycle is not WorkspaceLifecycle.LEASED
                or current.lease is None
                or current.lease.lease_id != lease_id
                or current.lease.owner_id != owner_id
            ):
                raise WorkspaceServiceError("controller workspace lease changed")
            return replace(
                current,
                revision=current.revision + 1,
                reserved_bytes=self._checked_reservation(
                    current.reserved_bytes + transient_reservation
                ),
                checkpoints=(*current.checkpoints, preparing),
                checkpoint_runtime=(
                    *current.checkpoint_runtime,
                    CheckpointRuntime(checkpoint_id),
                ),
            )

        reserved = self.store.mutate(workspace_id, expected_revision, reserve)
        self._controller_checkpoint_hook("metadata_created")
        directory = self.store.checkpoint_directory(workspace_id, checkpoint_id)
        try:
            directory.mkdir(mode=0o700)
            tree = directory / "tree"
            tree.mkdir(mode=0o700)
            copied = backend.project(self.store.tree_directory(workspace_id), tree)
            self._controller_checkpoint_hook("payload_written")
            if copied.manifest != observed.manifest:
                raise WorkspaceConflictError("workspace changed during checkpoint creation")
            backend.write_manifest(directory / "manifest.json", copied.manifest)
            backend.verify_checkpoint_payload(tree, copied.manifest)
            self._controller_checkpoint_hook("payload_verified")
            backend.finalize_checkpoint(tree)

            def finalize(current: WorkspaceRecord) -> WorkspaceRecord:
                if (
                    current.lifecycle is not WorkspaceLifecycle.LEASED
                    or current.lease is None
                    or current.lease.lease_id != lease_id
                    or current.lease.owner_id != owner_id
                ):
                    raise WorkspaceServiceError("controller workspace lease changed")
                descriptor = replace(
                    preparing,
                    lifecycle=CheckpointLifecycle.FINALIZED_UNCOMMITTED,
                    safe_metadata=(
                        *metadata,
                        ("controller_finalized_at_utc", now),
                    ),
                )
                descriptors = tuple(
                    descriptor if item.checkpoint_id == checkpoint_id else item
                    for item in current.checkpoints
                )
                runtime = tuple(
                    replace(
                        item,
                        integrity_status=IntegrityStatus.VERIFIED,
                        last_verified_at_utc=now,
                    )
                    if item.checkpoint_id == checkpoint_id
                    else item
                    for item in current.checkpoint_runtime
                )
                replacement = replace(
                    current,
                    revision=current.revision + 1,
                    reserved_bytes=(
                        current.reserved_bytes
                        - transient_reservation
                        + copied.manifest.projected_bytes
                        + manifest_bytes
                    ),
                    current_tree_fingerprint=copied.manifest.tree_fingerprint,
                    checkpoints=descriptors,
                    checkpoint_runtime=runtime,
                )
                return self._record_event(
                    replacement,
                    WorkspaceEventKind.CHECKPOINT_CREATED,
                    now,
                    checkpoint_id,
                )

            final = self.store.mutate(workspace_id, reserved.revision, finalize)
            self._controller_checkpoint_hook("finalized")
            return WorkspaceOperationOutcome(
                final,
                (
                    self._receipt(
                        final,
                        WorkspaceEventKind.CHECKPOINT_CREATED,
                        checkpoint_id,
                        now,
                    ),
                ),
            )
        except Exception:
            self.store.delete_path_safely(directory)
            retired_at = self._now(reserved.created_at_utc)

            def fail(current: WorkspaceRecord) -> WorkspaceRecord:
                descriptors = tuple(
                    replace(
                        item,
                        lifecycle=CheckpointLifecycle.RETIRED_UNCOMMITTED,
                        safe_metadata=(
                            *item.safe_metadata,
                            (
                                "controller_retirement_reason",
                                ControllerCheckpointRetirementReason.INCOMPLETE_PREPARATION.value,
                            ),
                            (
                                "controller_retirement_reserved_bytes",
                                str(transient_reservation),
                            ),
                            ("controller_retirement_started_at_utc", retired_at),
                        ),
                    )
                    if item.checkpoint_id == checkpoint_id
                    else item
                    for item in current.checkpoints
                )
                return replace(
                    current,
                    revision=current.revision + 1,
                    checkpoints=descriptors,
                )

            failed = self.store.mutate(workspace_id, reserved.revision, fail)
            self.retire_controller_checkpoint(
                workspace_id,
                checkpoint_id,
                expected_revision=failed.revision,
                intent_fingerprint=intent_fingerprint,
                attempt_id=attempt_id,
                iteration_sequence=iteration_sequence,
                resulting_tree_fingerprint=expected_current_fingerprint,
                reason=ControllerCheckpointRetirementReason.INCOMPLETE_PREPARATION,
            )
            raise

    def mark_controller_checkpoint_committed(
        self,
        workspace_id: str,
        checkpoint_id: str,
        *,
        expected_revision: int,
        lease_id: str,
        owner_id: str,
        intent_fingerprint: str,
        attempt_id: str,
        iteration_sequence: int,
        resulting_tree_fingerprint: str,
    ) -> WorkspaceRecord:
        """Mark workspace classification after exact run commit evidence is durable."""

        validate_sha256(intent_fingerprint, "controller checkpoint intent")
        validate_sha256(resulting_tree_fingerprint, "controller committed tree")
        observed_record = self.store.read(workspace_id)
        if observed_record.revision != expected_revision:
            raise WorkspaceConflictError("workspace revision changed before commitment")
        observed_descriptor, _ = self._checkpoint(observed_record, checkpoint_id)
        if observed_descriptor.lifecycle is CheckpointLifecycle.COMMITTED:
            metadata = self._controller_checkpoint_metadata(observed_descriptor)
            if (
                metadata["intent_fingerprint"] != intent_fingerprint
                or metadata["attempt_id"] != attempt_id
                or metadata["iteration_sequence"] != iteration_sequence
                or observed_descriptor.expected_tree_fingerprint
                != resulting_tree_fingerprint
            ):
                raise WorkspaceServiceError("controller commitment evidence mismatch")
            return observed_record

        def commit(current: WorkspaceRecord) -> WorkspaceRecord:
            if (
                current.lifecycle is not WorkspaceLifecycle.LEASED
                or current.lease is None
                or current.lease.lease_id != lease_id
                or current.lease.owner_id != owner_id
            ):
                raise WorkspaceServiceError("controller commitment requires its workspace lease")
            descriptor, _ = self._checkpoint(current, checkpoint_id)
            metadata = self._controller_checkpoint_metadata(descriptor)
            expected = (
                intent_fingerprint,
                attempt_id,
                iteration_sequence,
                resulting_tree_fingerprint,
            )
            observed = (
                metadata["intent_fingerprint"],
                metadata["attempt_id"],
                metadata["iteration_sequence"],
                descriptor.expected_tree_fingerprint,
            )
            if observed != expected:
                raise WorkspaceServiceError("controller commitment evidence mismatch")
            if descriptor.lifecycle is not CheckpointLifecycle.FINALIZED_UNCOMMITTED:
                raise WorkspaceServiceError("controller checkpoint is not committable")
            descriptors = tuple(
                replace(item, lifecycle=CheckpointLifecycle.COMMITTED)
                if item.checkpoint_id == checkpoint_id
                else item
                for item in current.checkpoints
            )
            now = self._now(current.created_at_utc)
            return self._record_event(
                replace(current, revision=current.revision + 1, checkpoints=descriptors),
                WorkspaceEventKind.CONTROLLER_CHECKPOINT_COMMITTED,
                now,
                checkpoint_id,
            )

        return self.store.mutate(workspace_id, expected_revision, commit)

    def recover_preparing_controller_checkpoint(
        self,
        workspace_id: str,
        checkpoint_id: str,
        *,
        expected_revision: int,
        intent_fingerprint: str,
        attempt_id: str,
        iteration_sequence: int,
    ) -> WorkspaceOperationOutcome:
        """Complete an exact preparing payload only when its integrity is provable."""

        record = self.store.read(workspace_id)
        if record.revision != expected_revision:
            raise WorkspaceConflictError("workspace revision changed before checkpoint recovery")
        descriptor, _ = self._checkpoint(record, checkpoint_id)
        metadata = self._controller_checkpoint_metadata(descriptor)
        if (
            metadata["intent_fingerprint"] != intent_fingerprint
            or metadata["attempt_id"] != attempt_id
            or metadata["iteration_sequence"] != iteration_sequence
        ):
            raise WorkspaceServiceError("preparing checkpoint identity mismatch")
        if descriptor.lifecycle in {
            CheckpointLifecycle.FINALIZED_UNCOMMITTED,
            CheckpointLifecycle.COMMITTED,
        }:
            return WorkspaceOperationOutcome(record, ())
        if descriptor.lifecycle is not CheckpointLifecycle.PREPARING:
            raise WorkspaceServiceError("controller checkpoint is not preparing")
        directory = self.store.checkpoint_directory(workspace_id, checkpoint_id)
        backend = SnapshotBackend(record.limits)
        manifest = backend.read_manifest(directory / "manifest.json")
        if (
            manifest.manifest_sha256 != descriptor.manifest_sha256
            or manifest.tree_fingerprint != descriptor.expected_tree_fingerprint
        ):
            raise WorkspaceServiceError("preparing checkpoint manifest is inconsistent")
        backend.verify_checkpoint_payload(directory / "tree", manifest)
        backend.finalize_checkpoint(directory / "tree")
        now = self._now(record.created_at_utc)

        def finalize(current: WorkspaceRecord) -> WorkspaceRecord:
            target, _ = self._checkpoint(current, checkpoint_id)
            if target.lifecycle is not CheckpointLifecycle.PREPARING:
                raise WorkspaceServiceError("preparing checkpoint state changed")
            finalized = replace(
                target,
                lifecycle=CheckpointLifecycle.FINALIZED_UNCOMMITTED,
                safe_metadata=(
                    *target.safe_metadata,
                    ("controller_finalized_at_utc", now),
                ),
            )
            descriptors = tuple(
                finalized if item.checkpoint_id == checkpoint_id else item
                for item in current.checkpoints
            )
            runtime = tuple(
                replace(
                    item,
                    integrity_status=IntegrityStatus.VERIFIED,
                    last_verified_at_utc=now,
                )
                if item.checkpoint_id == checkpoint_id
                else item
                for item in current.checkpoint_runtime
            )
            replacement = replace(
                current,
                revision=current.revision + 1,
                reserved_bytes=(
                    current.reserved_bytes
                    - metadata["transient_reserved_bytes"]
                    + metadata["persistent_reserved_bytes"]
                ),
                checkpoints=descriptors,
                checkpoint_runtime=runtime,
            )
            return self._record_event(
                replacement,
                WorkspaceEventKind.CHECKPOINT_CREATED,
                now,
                checkpoint_id,
            )

        final = self.store.mutate(workspace_id, expected_revision, finalize)
        return WorkspaceOperationOutcome(
            final,
            (
                self._receipt(
                    final,
                    WorkspaceEventKind.CHECKPOINT_CREATED,
                    checkpoint_id,
                    now,
                ),
            ),
        )

    def retire_controller_checkpoint(
        self,
        workspace_id: str,
        checkpoint_id: str,
        *,
        expected_revision: int,
        intent_fingerprint: str,
        attempt_id: str,
        iteration_sequence: int,
        resulting_tree_fingerprint: str,
        reason: ControllerCheckpointRetirementReason,
    ) -> WorkspaceRecord:
        """Durably retire one proven, resolved, uncommitted controller checkpoint."""

        if not isinstance(reason, ControllerCheckpointRetirementReason):
            raise WorkspaceValidationError("controller retirement reason must be fixed")
        record = self.store.read(workspace_id)
        if record.revision != expected_revision:
            raise WorkspaceConflictError("workspace revision changed before retirement")
        descriptor, _ = self._checkpoint(record, checkpoint_id)
        if descriptor.kind is CheckpointKind.ORIGIN:
            raise WorkspaceServiceError("origin checkpoint cannot be retired")
        metadata = self._controller_checkpoint_metadata(descriptor)
        if (
            metadata["intent_fingerprint"] != intent_fingerprint
            or metadata["attempt_id"] != attempt_id
            or metadata["iteration_sequence"] != iteration_sequence
            or descriptor.expected_tree_fingerprint != resulting_tree_fingerprint
        ):
            raise WorkspaceServiceError("controller retirement evidence mismatch")
        if descriptor.lifecycle is CheckpointLifecycle.COMMITTED:
            raise WorkspaceServiceError("committed checkpoint cannot be retired")
        now = self._now(record.created_at_utc)
        current = record
        if descriptor.lifecycle is not CheckpointLifecycle.RETIRED_UNCOMMITTED:
            if descriptor.lifecycle not in {
                CheckpointLifecycle.PREPARING,
                CheckpointLifecycle.FINALIZED_UNCOMMITTED,
            }:
                raise WorkspaceServiceError("controller checkpoint is not retireable")
            release_bytes = (
                metadata["transient_reserved_bytes"]
                if descriptor.lifecycle is CheckpointLifecycle.PREPARING
                else metadata["persistent_reserved_bytes"]
            )
            retirement_metadata = (
                *descriptor.safe_metadata,
                ("controller_retirement_reason", reason.value),
                ("controller_retirement_reserved_bytes", str(release_bytes)),
                ("controller_retirement_started_at_utc", now),
            )

            def begin(value: WorkspaceRecord) -> WorkspaceRecord:
                target, _ = self._checkpoint(value, checkpoint_id)
                if target.lifecycle is CheckpointLifecycle.COMMITTED:
                    raise WorkspaceServiceError("committed checkpoint cannot be retired")
                descriptors = tuple(
                    replace(
                        item,
                        lifecycle=CheckpointLifecycle.RETIRED_UNCOMMITTED,
                        safe_metadata=retirement_metadata,
                    )
                    if item.checkpoint_id == checkpoint_id
                    else item
                    for item in value.checkpoints
                )
                return replace(value, revision=value.revision + 1, checkpoints=descriptors)

            current = self.store.mutate(workspace_id, expected_revision, begin)
            self._controller_checkpoint_hook("retirement_started")
        descriptor, _ = self._checkpoint(current, checkpoint_id)
        metadata = self._controller_checkpoint_metadata(descriptor)
        directory = self.store.checkpoint_directory(workspace_id, checkpoint_id)
        self.store.delete_path_safely(directory)
        self._controller_checkpoint_hook("retirement_payload_deleted")
        retired_at = self._now(current.created_at_utc)
        summary = RetiredControllerCheckpointSummary(
            checkpoint_id=checkpoint_id,
            intent_fingerprint=intent_fingerprint,
            attempt_id=attempt_id,
            iteration_sequence=iteration_sequence,
            created_at_utc=descriptor.created_at_utc,
            finalized_at_utc=metadata.get("finalized_at_utc"),
            retired_at_utc=retired_at,
            resulting_tree_fingerprint=resulting_tree_fingerprint,
            reason=ControllerCheckpointRetirementReason(
                metadata["retirement_reason"]
            ),
        )

        def finish(value: WorkspaceRecord) -> WorkspaceRecord:
            target, _ = self._checkpoint(value, checkpoint_id)
            if target.lifecycle is not CheckpointLifecycle.RETIRED_UNCOMMITTED:
                raise WorkspaceServiceError("checkpoint retirement state changed")
            if directory.exists():
                raise WorkspaceServiceError("checkpoint payload cleanup is incomplete")
            recent = (*value.recent_retired_controller_checkpoints, summary)
            archive = value.retired_controller_checkpoint_archive
            if len(recent) > MAX_RECENT_RETIRED_CONTROLLER_CHECKPOINTS:
                oldest = recent[0]
                digest = hashlib.sha256(
                    RETIRED_CONTROLLER_CHECKPOINT_ARCHIVE_DOMAIN
                    + bytes.fromhex(archive.cumulative_sha256)
                    + canonical_json_bytes(oldest.to_dict())
                ).hexdigest()
                archive = RetiredControllerCheckpointArchive(
                    archive.archived_count + 1,
                    digest,
                )
                recent = recent[1:]
            replacement = replace(
                value,
                revision=value.revision + 1,
                reserved_bytes=(
                    value.reserved_bytes - metadata["retirement_reserved_bytes"]
                ),
                checkpoints=tuple(
                    item for item in value.checkpoints if item.checkpoint_id != checkpoint_id
                ),
                checkpoint_runtime=tuple(
                    item
                    for item in value.checkpoint_runtime
                    if item.checkpoint_id != checkpoint_id
                ),
                retired_controller_checkpoint_archive=archive,
                recent_retired_controller_checkpoints=recent,
            )
            return self._record_event(
                replacement,
                WorkspaceEventKind.CONTROLLER_CHECKPOINT_RETIRED,
                retired_at,
                checkpoint_id,
            )

        return self.store.mutate(workspace_id, current.revision, finish)

    @staticmethod
    def _controller_checkpoint_metadata(
        descriptor: CheckpointDescriptor,
    ) -> dict[str, object]:
        values = dict(descriptor.safe_metadata)
        required = {
            "controller_attempt_id",
            "controller_intent_sha256",
            "controller_iteration_sequence",
            "controller_persistent_reserved_bytes",
            "controller_transient_reserved_bytes",
        }
        if not required.issubset(values):
            raise WorkspaceServiceError("checkpoint is not a controller checkpoint")
        try:
            iteration = int(values["controller_iteration_sequence"])
            persistent = int(values["controller_persistent_reserved_bytes"])
            transient = int(values["controller_transient_reserved_bytes"])
            retirement_reserved = int(values.get("controller_retirement_reserved_bytes", "0"))
        except (TypeError, ValueError) as exc:
            raise WorkspaceServiceError("controller checkpoint metadata is invalid") from exc
        validate_uuid(values["controller_attempt_id"], "controller checkpoint attempt ID")
        validate_sha256(values["controller_intent_sha256"], "controller checkpoint intent")
        return {
            "attempt_id": values["controller_attempt_id"],
            "intent_fingerprint": values["controller_intent_sha256"],
            "iteration_sequence": iteration,
            "persistent_reserved_bytes": persistent,
            "transient_reserved_bytes": transient,
            "finalized_at_utc": values.get("controller_finalized_at_utc"),
            "retirement_reason": values.get("controller_retirement_reason"),
            "retirement_reserved_bytes": retirement_reserved,
        }

    def restore_workspace(
        self,
        workspace_id: str,
        checkpoint_id: str,
        *,
        expected_revision: int,
        expected_current_fingerprint: str,
    ) -> WorkspaceOperationOutcome:
        validate_sha256(expected_current_fingerprint, "expected workspace fingerprint")
        record = self.store.read(workspace_id)
        descriptor, runtime = self._checkpoint(record, checkpoint_id)
        self._require_ready(record)
        if descriptor.lifecycle not in {
            CheckpointLifecycle.FINALIZED,
            CheckpointLifecycle.COMMITTED,
        }:
            raise WorkspaceServiceError("restore requires a finalized checkpoint")
        if runtime.integrity_status is not IntegrityStatus.VERIFIED:
            raise WorkspaceServiceError("restore requires verified checkpoint integrity")
        if record.restore_transaction is not None:
            raise WorkspaceServiceError("workspace has an unresolved restore transaction")
        backend = SnapshotBackend(record.limits)
        current = backend.project(self.store.tree_directory(workspace_id))
        if current.manifest.tree_fingerprint != expected_current_fingerprint:
            raise WorkspaceConflictError("workspace fingerprint changed before restore")
        checkpoint_directory = self.store.checkpoint_directory(workspace_id, checkpoint_id)
        manifest = backend.read_manifest(checkpoint_directory / "manifest.json")
        if manifest.manifest_sha256 != descriptor.manifest_sha256:
            raise WorkspaceServiceError("checkpoint manifest digest mismatch")
        if (
            manifest.tree_fingerprint != descriptor.expected_tree_fingerprint
            or manifest.tree_fingerprint != descriptor.payload_sha256
        ):
            raise WorkspaceServiceError(
                "checkpoint tree fingerprint mismatches its descriptor"
            )
        backend.verify_checkpoint_payload(checkpoint_directory / "tree", manifest)
        transaction_id = str(self._uuid_factory())
        staging_name = f"staging-{transaction_id}"
        rollback_name = f"rollback-{transaction_id}"
        now = self._now(record.created_at_utc)
        restore_reservation = self._checked_reservation(
            current.manifest.projected_bytes + manifest.projected_bytes
        )
        transaction = RestoreTransaction(
            transaction_id,
            checkpoint_id,
            RestorePhase.STAGING_CREATED,
            staging_name,
            rollback_name,
            expected_current_fingerprint,
            restore_reservation,
            now,
        )

        def begin(value: WorkspaceRecord) -> WorkspaceRecord:
            self._require_ready(value)
            if value.restore_transaction is not None:
                raise WorkspaceServiceError("workspace has an unresolved restore transaction")
            runtime_values = tuple(
                replace(item, restore_status=RestoreStatus.REQUESTED)
                if item.checkpoint_id == checkpoint_id
                else item
                for item in value.checkpoint_runtime
            )
            replacement = replace(
                value,
                revision=value.revision + 1,
                lifecycle=WorkspaceLifecycle.RESTORING,
                reserved_bytes=self._checked_reservation(
                    value.reserved_bytes + restore_reservation
                ),
                restore_transaction=transaction,
                checkpoint_runtime=runtime_values,
            )
            return self._record_event(
                replacement,
                WorkspaceEventKind.RESTORE_REQUESTED,
                now,
                checkpoint_id,
            )

        begun = self.store.mutate(workspace_id, expected_revision, begin)
        requested_receipt = self._receipt(
            begun,
            WorkspaceEventKind.RESTORE_REQUESTED,
            checkpoint_id,
            now,
        )
        workspace_directory = self.store.workspace_directory(workspace_id)
        staging = workspace_directory / staging_name
        rollback = workspace_directory / rollback_name
        try:
            staged_record = self._set_restore_phase(
                begun,
                RestorePhase.STAGING_CREATED,
            )
            staging.mkdir(mode=0o700)
            backend.materialize(checkpoint_directory / "tree", manifest, staging)
            backend.verify(staging, manifest)
            self._phase_hook(RestorePhase.STAGING_CREATED)

            moved = self._set_restore_phase(
                staged_record,
                RestorePhase.CURRENT_TREE_MOVED,
            )
            self._rename_workspace_tree(
                record,
                self.store.tree_directory(workspace_id),
                rollback,
            )
            self._fsync_workspace_directory(workspace_directory)
            self._phase_hook(RestorePhase.CURRENT_TREE_MOVED)

            installing = self._set_restore_phase(moved, RestorePhase.REPLACEMENT_INSTALLED)
            self._rename_workspace_tree(record, staging, self.store.tree_directory(workspace_id))
            self._fsync_workspace_directory(workspace_directory)
            self._phase_hook(RestorePhase.REPLACEMENT_INSTALLED)

            installed = backend.verify(self.store.tree_directory(workspace_id), manifest)
            verified = self._set_restore_phase(
                installing,
                RestorePhase.REPLACEMENT_VERIFIED,
                current_fingerprint=installed.manifest.tree_fingerprint,
            )
            self._phase_hook(RestorePhase.REPLACEMENT_VERIFIED)

            self.store.delete_path_safely(rollback)
            completed_at = self._now(verified.created_at_utc)

            def complete(value: WorkspaceRecord) -> WorkspaceRecord:
                if value.restore_transaction is None or value.restore_transaction.phase is not RestorePhase.REPLACEMENT_VERIFIED:
                    raise WorkspaceServiceError("restore completion phase is inconsistent")
                runtime_values = tuple(
                    replace(item, restore_status=RestoreStatus.COMPLETED)
                    if item.checkpoint_id == checkpoint_id
                    else item
                    for item in value.checkpoint_runtime
                )
                replacement = replace(
                    value,
                    revision=value.revision + 1,
                    lifecycle=WorkspaceLifecycle.READY,
                    reserved_bytes=value.reserved_bytes - restore_reservation,
                    current_tree_fingerprint=manifest.tree_fingerprint,
                    restore_transaction=None,
                    checkpoint_runtime=runtime_values,
                )
                return self._record_event(
                    replacement,
                    WorkspaceEventKind.RESTORE_COMPLETED,
                    completed_at,
                    checkpoint_id,
                )

            final = self.store.mutate(workspace_id, verified.revision, complete)
            completed_receipt = self._receipt(
                final,
                WorkspaceEventKind.RESTORE_COMPLETED,
                checkpoint_id,
                completed_at,
            )
            return WorkspaceOperationOutcome(
                final,
                (requested_receipt, completed_receipt),
            )
        except Exception as exc:
            self._rollback_restore(workspace_id, exc)
            raise

    def recover_restore(
        self,
        workspace_id: str,
        *,
        expected_revision: int,
    ) -> WorkspaceRecord:
        record = self.store.read(workspace_id)
        if record.revision != expected_revision:
            raise WorkspaceConflictError("workspace revision changed before recovery")
        transaction = record.restore_transaction
        if transaction is None:
            raise WorkspaceServiceError("workspace has no restore transaction to recover")
        workspace_directory = self.store.workspace_directory(workspace_id)
        tree = self.store.tree_directory(workspace_id)
        staging = workspace_directory / transaction.staging_name
        rollback = workspace_directory / transaction.rollback_name
        try:
            completed = transaction.phase is RestorePhase.REPLACEMENT_VERIFIED
            if completed:
                descriptor, _ = self._checkpoint(record, transaction.checkpoint_id)
                checkpoint_directory = self.store.checkpoint_directory(
                    workspace_id,
                    transaction.checkpoint_id,
                )
                backend = SnapshotBackend(record.limits)
                manifest = backend.read_manifest(
                    checkpoint_directory / "manifest.json"
                )
                if (
                    manifest.manifest_sha256 != descriptor.manifest_sha256
                    or manifest.tree_fingerprint
                    != descriptor.expected_tree_fingerprint
                ):
                    raise WorkspaceServiceError(
                        "verified restore recovery checkpoint is inconsistent"
                    )
                observed = backend.verify(tree, manifest)
                if os.path.lexists(rollback):
                    self.store.delete_path_safely(rollback)
            elif os.path.lexists(rollback):
                if os.path.lexists(tree):
                    quarantine = workspace_directory / f"failed-{transaction.transaction_id}"
                    self._rename_workspace_tree(record, tree, quarantine)
                self._rename_workspace_tree(record, rollback, tree)
                self._fsync_workspace_directory(workspace_directory)
            if os.path.lexists(staging):
                self.store.delete_path_safely(staging)
            failed = workspace_directory / f"failed-{transaction.transaction_id}"
            if os.path.lexists(failed):
                self.store.delete_path_safely(failed)
            if not completed:
                observed = SnapshotBackend(record.limits).project(tree)
            completed_at = self._now(record.created_at_utc)

            def finalize(value: WorkspaceRecord) -> WorkspaceRecord:
                if value.restore_transaction is None:
                    raise WorkspaceServiceError("restore transaction disappeared")
                runtime = tuple(
                    replace(
                        item,
                        restore_status=(
                            RestoreStatus.COMPLETED
                            if completed
                            else RestoreStatus.FAILED
                        ),
                    )
                    if item.checkpoint_id == transaction.checkpoint_id
                    else item
                    for item in value.checkpoint_runtime
                )
                replacement = replace(
                    value,
                    revision=value.revision + 1,
                    lifecycle=WorkspaceLifecycle.READY,
                    reserved_bytes=value.reserved_bytes - transaction.reserved_bytes,
                    current_tree_fingerprint=observed.manifest.tree_fingerprint,
                    restore_transaction=None,
                    checkpoint_runtime=runtime,
                )
                if completed:
                    return self._record_event(
                        replacement,
                        WorkspaceEventKind.RESTORE_COMPLETED,
                        completed_at,
                        transaction.checkpoint_id,
                    )
                return replacement

            return self.store.mutate(workspace_id, expected_revision, finalize)
        except Exception:
            self._mark_recovery_required(workspace_id)
            raise

    def mark_abandoned(
        self,
        workspace_id: str,
        *,
        expected_revision: int,
    ) -> WorkspaceRecord:
        def abandon(current: WorkspaceRecord) -> WorkspaceRecord:
            if current.lifecycle not in {
                WorkspaceLifecycle.PREPARING,
                WorkspaceLifecycle.FAILED,
                WorkspaceLifecycle.RECOVERY_REQUIRED,
                WorkspaceLifecycle.LEASED,
            }:
                raise WorkspaceServiceError("workspace is not eligible for abandonment")
            if current.lease is not None:
                now = self._now_datetime(current.created_at_utc)
                if now < self._parse_timestamp(current.lease.expires_at_utc):
                    raise WorkspaceServiceError("workspace lease is not stale")
            return replace(
                current,
                revision=current.revision + 1,
                lifecycle=WorkspaceLifecycle.ABANDONED,
                lease=None,
            )

        return self.store.mutate(workspace_id, expected_revision, abandon)

    def discard_workspace(
        self,
        workspace_id: str,
        *,
        expected_revision: int,
    ) -> WorkspaceOperationOutcome:
        def begin(current: WorkspaceRecord) -> WorkspaceRecord:
            if current.lifecycle in {
                WorkspaceLifecycle.LEASED,
                WorkspaceLifecycle.RESTORING,
                WorkspaceLifecycle.RECOVERY_REQUIRED,
                WorkspaceLifecycle.DISCARDING,
                WorkspaceLifecycle.DISCARDED,
            }:
                raise WorkspaceServiceError(
                    f"workspace cannot be discarded while {current.lifecycle.value}"
                )
            if current.restore_transaction is not None:
                raise WorkspaceServiceError("unresolved restore transaction prevents discard")
            now = self._now(current.created_at_utc)
            return replace(
                current,
                revision=current.revision + 1,
                lifecycle=WorkspaceLifecycle.DISCARDING,
                discard_transaction=DiscardTransaction(
                    DiscardPhase.DELETION_STARTED,
                    now,
                ),
            )

        discarding = self.store.mutate(workspace_id, expected_revision, begin)
        return self._continue_discard(discarding)

    def recover_discard(
        self,
        workspace_id: str,
        *,
        expected_revision: int,
    ) -> WorkspaceOperationOutcome:
        """Explicitly continue one persisted incomplete discard."""

        record = self.store.read(workspace_id)
        if record.revision != expected_revision:
            raise WorkspaceConflictError(
                "workspace revision changed before discard recovery"
            )
        if record.lifecycle is WorkspaceLifecycle.DISCARDED:
            self.store.delete_discarded_workspace_lock(record)
            return WorkspaceOperationOutcome(record, ())
        if (
            record.lifecycle is not WorkspaceLifecycle.DISCARDING
            or record.discard_transaction is None
        ):
            raise WorkspaceServiceError(
                "workspace has no discard transaction to recover"
            )
        return self._continue_discard(record)

    def _continue_discard(
        self,
        record: WorkspaceRecord,
    ) -> WorkspaceOperationOutcome:
        transaction = record.discard_transaction
        if transaction is None:
            raise WorkspaceServiceError("workspace discard transaction disappeared")
        current = record
        if transaction.phase is DiscardPhase.DELETION_STARTED:
            self._discard_hook("payload_deletion_begun")
            self.store.delete_workspace_payload(current)
            self.store.confirm_workspace_payload_deleted(current)
            self._discard_hook("payload_deletion_completed")
            current = self._set_discard_phase(
                current,
                DiscardPhase.PAYLOAD_DELETED,
            )
            transaction = current.discard_transaction
            assert transaction is not None
        if transaction.phase is DiscardPhase.PAYLOAD_DELETED:
            current = self._set_discard_phase(
                current,
                DiscardPhase.CONTROL_CLEANUP_STARTED,
            )
            self._discard_hook("control_cleanup_started")
            self.store.delete_workspace_control_directory(current)
            transaction = current.discard_transaction
            assert transaction is not None
        if transaction.phase is not DiscardPhase.CONTROL_CLEANUP_STARTED:
            raise WorkspaceServiceError("workspace discard phase is inconsistent")
        if os.path.lexists(self.store.workspace_directory(current.workspace_id)):
            self.store.delete_workspace_control_directory(current)
        now = self._now(transaction.started_at_utc)

        def finish(current: WorkspaceRecord) -> WorkspaceRecord:
            if (
                current.lifecycle is not WorkspaceLifecycle.DISCARDING
                or current.discard_transaction is None
                or current.discard_transaction.phase
                is not DiscardPhase.CONTROL_CLEANUP_STARTED
            ):
                raise WorkspaceServiceError("workspace discard state changed")
            runtime = tuple(
                replace(
                    item,
                    integrity_status=IntegrityStatus.UNAVAILABLE,
                    restore_status=RestoreStatus.PAYLOAD_DISCARDED,
                )
                for item in current.checkpoint_runtime
            )
            replacement = replace(
                current,
                revision=current.revision + 1,
                lifecycle=WorkspaceLifecycle.DISCARDED,
                reserved_bytes=0,
                checkpoint_runtime=runtime,
                discard_transaction=None,
            )
            return self._record_event(
                replacement,
                WorkspaceEventKind.WORKSPACE_DISCARDED,
                now,
                None,
            )

        final = self.store.finalize_discard(
            current.workspace_id,
            current.revision,
            finish,
        )
        self._discard_hook("reservation_released")
        self.store.delete_discarded_workspace_lock(final)
        return WorkspaceOperationOutcome(
            final,
            (
                self._receipt(
                    final,
                    WorkspaceEventKind.WORKSPACE_DISCARDED,
                    None,
                    now,
                ),
            ),
        )

    def _set_discard_phase(
        self,
        record: WorkspaceRecord,
        phase: DiscardPhase,
    ) -> WorkspaceRecord:
        def update(current: WorkspaceRecord) -> WorkspaceRecord:
            transaction = current.discard_transaction
            if (
                current.lifecycle is not WorkspaceLifecycle.DISCARDING
                or transaction is None
            ):
                raise WorkspaceServiceError("workspace discard transaction disappeared")
            return replace(
                current,
                revision=current.revision + 1,
                discard_transaction=replace(transaction, phase=phase),
            )

        return self.store.mutate(record.workspace_id, record.revision, update)

    def _set_restore_phase(
        self,
        record: WorkspaceRecord,
        phase: RestorePhase,
        *,
        current_fingerprint: str | None = None,
    ) -> WorkspaceRecord:
        def update(current: WorkspaceRecord) -> WorkspaceRecord:
            transaction = current.restore_transaction
            if transaction is None:
                raise WorkspaceServiceError("restore transaction disappeared")
            return replace(
                current,
                revision=current.revision + 1,
                lifecycle=WorkspaceLifecycle.RECOVERY_REQUIRED,
                restore_transaction=replace(transaction, phase=phase),
                current_tree_fingerprint=(
                    current.current_tree_fingerprint
                    if current_fingerprint is None
                    else current_fingerprint
                ),
            )

        return self.store.mutate(record.workspace_id, record.revision, update)

    def _rollback_restore(self, workspace_id: str, cause: Exception) -> None:
        try:
            record = self.store.read(workspace_id)
            transaction = record.restore_transaction
            if transaction is None:
                return
            rolling = self._set_restore_phase(record, RestorePhase.ROLLBACK_STARTED)
            workspace_directory = self.store.workspace_directory(workspace_id)
            tree = self.store.tree_directory(workspace_id)
            rollback = workspace_directory / transaction.rollback_name
            staging = workspace_directory / transaction.staging_name
            quarantine = workspace_directory / f"failed-{transaction.transaction_id}"
            if rollback.exists():
                if tree.exists():
                    self._rename_workspace_tree(rolling, tree, quarantine)
                self._rename_workspace_tree(rolling, rollback, tree)
                self._fsync_workspace_directory(workspace_directory)
            rolled = self._set_restore_phase(rolling, RestorePhase.ROLLBACK_COMPLETED)
            if staging.exists():
                self.store.delete_path_safely(staging)
            if quarantine.exists():
                self.store.delete_path_safely(quarantine)
            observed = SnapshotBackend(rolled.limits).project(tree)

            def finish(value: WorkspaceRecord) -> WorkspaceRecord:
                tx = value.restore_transaction
                if tx is None:
                    raise WorkspaceServiceError("rollback transaction disappeared")
                runtime = tuple(
                    replace(item, restore_status=RestoreStatus.FAILED)
                    if item.checkpoint_id == tx.checkpoint_id
                    else item
                    for item in value.checkpoint_runtime
                )
                return replace(
                    value,
                    revision=value.revision + 1,
                    lifecycle=WorkspaceLifecycle.READY,
                    reserved_bytes=value.reserved_bytes - tx.reserved_bytes,
                    current_tree_fingerprint=observed.manifest.tree_fingerprint,
                    restore_transaction=None,
                    checkpoint_runtime=runtime,
                )

            self.store.mutate(workspace_id, rolled.revision, finish)
        except Exception:
            self._mark_recovery_required(workspace_id)

    def _mark_recovery_required(self, workspace_id: str) -> None:
        record = self.store.read(workspace_id)
        if record.restore_transaction is None:
            return

        def mark(current: WorkspaceRecord) -> WorkspaceRecord:
            if current.restore_transaction is None:
                return replace(current, revision=current.revision + 1)
            return replace(
                current,
                revision=current.revision + 1,
                lifecycle=WorkspaceLifecycle.RECOVERY_REQUIRED,
                restore_transaction=replace(
                    current.restore_transaction,
                    phase=RestorePhase.RECOVERY_REQUIRED,
                ),
            )

        try:
            self.store.mutate(workspace_id, record.revision, mark)
        except WorkspaceConflictError:
            pass

    def _fail_preparation(self, original: WorkspaceRecord) -> None:
        try:
            current = self.store.read(original.workspace_id)
            if current.lifecycle is not WorkspaceLifecycle.PREPARING:
                return
            self.store.delete_workspace_payload(current)

            def fail(value: WorkspaceRecord) -> WorkspaceRecord:
                return replace(
                    value,
                    revision=value.revision + 1,
                    lifecycle=WorkspaceLifecycle.FAILED,
                    reserved_bytes=0,
                    current_tree_fingerprint=None,
                )

            self.store.mutate(original.workspace_id, current.revision, fail)
        except Exception:
            # A crash-like cleanup failure deliberately leaves the visible reservation.
            return

    def _mark_checkpoint_failed(
        self,
        workspace_id: str,
        expected_revision: int,
        transient_reservation: int,
    ) -> None:
        try:
            def fail(current: WorkspaceRecord) -> WorkspaceRecord:
                descriptors = tuple(
                    replace(item, lifecycle=CheckpointLifecycle.FAILED)
                    if item.lifecycle is CheckpointLifecycle.PREPARING
                    else item
                    for item in current.checkpoints
                )
                return replace(
                    current,
                    revision=current.revision + 1,
                    lifecycle=WorkspaceLifecycle.FAILED,
                    reserved_bytes=current.reserved_bytes - transient_reservation,
                    checkpoints=descriptors,
                )

            self.store.mutate(workspace_id, expected_revision, fail)
        except Exception:
            return

    @staticmethod
    def _require_ready(record: WorkspaceRecord) -> None:
        if record.lifecycle is not WorkspaceLifecycle.READY:
            raise WorkspaceServiceError(
                f"workspace operation requires ready state, found {record.lifecycle.value}"
            )
        if record.lease is not None:
            raise WorkspaceServiceError("active workspace lease prevents this operation")
        if record.restore_transaction is not None:
            raise WorkspaceServiceError("unresolved restore transaction prevents this operation")

    @staticmethod
    def _checkpoint(
        record: WorkspaceRecord,
        checkpoint_id: str,
    ) -> tuple[CheckpointDescriptor, CheckpointRuntime]:
        checkpoint_id = validate_uuid(checkpoint_id, "checkpoint ID")
        descriptor = next(
            (item for item in record.checkpoints if item.checkpoint_id == checkpoint_id),
            None,
        )
        runtime = next(
            (item for item in record.checkpoint_runtime if item.checkpoint_id == checkpoint_id),
            None,
        )
        if descriptor is None or runtime is None:
            raise WorkspaceNotFoundError(
                f"checkpoint not found in workspace {record.workspace_id}: {checkpoint_id}"
            )
        return descriptor, runtime

    def _record_event(
        self,
        record: WorkspaceRecord,
        kind: WorkspaceEventKind,
        timestamp: str,
        checkpoint_id: str | None,
    ) -> WorkspaceRecord:
        fingerprint = operation_fingerprint(
            {
                "checkpoint_id": checkpoint_id,
                "kind": kind.value,
                "revision": record.revision,
                "workspace_id": record.workspace_id,
            }
        )
        event = WorkspaceAuditEvent(
            record.next_audit_sequence,
            record.revision,
            kind,
            timestamp,
            fingerprint,
        )
        audit = (*record.audit, event)
        if len(audit) > MAX_AUDIT_EVENTS:
            audit = audit[-MAX_AUDIT_EVENTS:]
        return replace(
            record,
            audit=audit,
            next_audit_sequence=record.next_audit_sequence + 1,
        )

    @staticmethod
    def _receipt(
        record: WorkspaceRecord,
        kind: WorkspaceEventKind,
        checkpoint_id: str | None,
        timestamp: str,
    ) -> WorkspaceReceipt:
        event = next(
            item
            for item in reversed(record.audit)
            if item.kind is kind and item.timestamp_utc == timestamp
        )
        return WorkspaceReceipt(
            record.workspace_id,
            checkpoint_id,
            record.revision,
            kind,
            timestamp,
            event.operation_fingerprint,
        )

    @staticmethod
    def _source_identity(source: Path, projected: ProjectionResult) -> SourceIdentity:
        identity = {
            "canonical_path": str(source),
            "root_device": projected.root_device,
            "root_inode": projected.root_inode,
        }
        digest = hashlib.sha256(
            SOURCE_IDENTITY_DOMAIN + canonical_json_bytes(identity)
        ).hexdigest()
        return SourceIdentity(
            digest,
            "git" if projected.git_evidence is not None else "filesystem",
            projected.root_device,
            projected.root_inode,
        )

    def _validate_source_and_state_separation(self, source_root: str | Path) -> Path:
        requested_source = Path(source_root).expanduser()
        try:
            reject_symlink_components(
                requested_source,
                lambda: WorkspaceServiceError(
                    f"source root cannot traverse a symlink: {requested_source}"
                ),
            )
            reject_symlink_components(
                self.store.root,
                lambda: WorkspaceServiceError(
                    f"state root cannot traverse a symlink: {self.store.root}"
                ),
            )
            source = requested_source.resolve(strict=True)
            state = self.store.root.resolve(strict=False)
            data = self.store.data_directory.resolve(strict=False)
        except (OSError, RuntimeError) as exc:
            raise WorkspaceServiceError(
                f"unable to validate canonical source/state ancestors: {exc}"
            ) from exc
        if not source.is_dir():
            raise WorkspaceServiceError("source root must be a directory")
        for character in str(source):
            if ord(character) < 32 or ord(character) == 127:
                raise WorkspaceServiceError("source root contains control characters")
        try:
            str(source).encode("utf-8", errors="strict")
        except UnicodeEncodeError as exc:
            raise WorkspaceServiceError("source root is not valid UTF-8") from exc
        if self._overlaps(source, state) or self._overlaps(source, data):
            raise WorkspaceServiceError("source and workspace state roots must not overlap")
        return source

    @staticmethod
    def _overlaps(left: Path, right: Path) -> bool:
        return left == right or left in right.parents or right in left.parents

    @staticmethod
    def _git_safe_metadata(projected: ProjectionResult) -> tuple[tuple[str, str], ...]:
        evidence = projected.git_evidence
        if evidence is None:
            return (("source_kind", "filesystem"),)
        values: list[tuple[str, str]] = [("source_kind", evidence.kind)]
        for key, value in (
            ("git_file_sha256", evidence.git_file_sha256),
            ("git_head_sha256", evidence.head_sha256),
            ("git_index_sha256", evidence.index_sha256),
        ):
            if value is not None:
                values.append((key, value))
        return tuple(values)

    @staticmethod
    def _verify_inode_independence(
        checkpoint_tree: Path,
        workspace_tree: Path,
        manifest: SnapshotManifest,
    ) -> None:
        for entry in manifest.entries:
            if entry.entry_type != "file":
                continue
            checkpoint = checkpoint_tree.joinpath(*Path(entry.relative_path).parts)
            workspace = workspace_tree.joinpath(*Path(entry.relative_path).parts)
            checkpoint_state = checkpoint.stat(follow_symlinks=False)
            workspace_state = workspace.stat(follow_symlinks=False)
            if (checkpoint_state.st_dev, checkpoint_state.st_ino) == (
                workspace_state.st_dev,
                workspace_state.st_ino,
            ):
                raise WorkspaceServiceError(
                    "checkpoint and workspace files must have independent inodes"
                )

    def _rename_workspace_tree(
        self,
        record: WorkspaceRecord,
        source: Path,
        destination: Path,
    ) -> None:
        parent = self.store.workspace_directory(record.workspace_id)
        for path in (source, destination):
            if path.parent != parent:
                raise WorkspaceServiceError("restore rename escaped the workspace directory")
        parent_fd = os.open(
            parent,
            os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0),
        )
        source_fd = -1
        try:
            parent_state = os.fstat(parent_fd)
            lexical_source = os.stat(
                source.name,
                dir_fd=parent_fd,
                follow_symlinks=False,
            )
            if stat.S_ISLNK(lexical_source.st_mode) or not stat.S_ISDIR(
                lexical_source.st_mode
            ):
                raise WorkspaceServiceError(
                    "restore source tree is not a safe directory"
                )
            if lexical_source.st_dev != parent_state.st_dev:
                raise WorkspaceServiceError("restore refuses a mount crossing")
            source_fd = os.open(
                source.name,
                os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0),
                dir_fd=parent_fd,
            )
            opened_source = os.fstat(source_fd)
            if (opened_source.st_dev, opened_source.st_ino) != (
                lexical_source.st_dev,
                lexical_source.st_ino,
            ):
                raise WorkspaceServiceError(
                    "restore source directory identity changed"
                )
            try:
                os.stat(
                    destination.name,
                    dir_fd=parent_fd,
                    follow_symlinks=False,
                )
            except FileNotFoundError:
                pass
            else:
                raise WorkspaceServiceError(
                    "restore destination unexpectedly exists"
                )
            os.rename(
                source.name,
                destination.name,
                src_dir_fd=parent_fd,
                dst_dir_fd=parent_fd,
            )
            installed = os.stat(
                destination.name,
                dir_fd=parent_fd,
                follow_symlinks=False,
            )
            if (installed.st_dev, installed.st_ino) != (
                opened_source.st_dev,
                opened_source.st_ino,
            ):
                raise WorkspaceServiceError(
                    "restore directory identity changed during rename"
                )
        finally:
            if source_fd >= 0:
                os.close(source_fd)
            os.close(parent_fd)

    @staticmethod
    def _fsync_workspace_directory(path: Path) -> None:
        descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0))
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    @staticmethod
    def _checked_reservation(value: int) -> int:
        if value < 0 or value > MAX_AGGREGATE_RESERVED_BYTES:
            raise WorkspaceServiceError("workspace reservation exceeds aggregate quota")
        return value

    def _now(self, previous: str | None) -> str:
        return self._format_timestamp(self._now_datetime(previous))

    def _now_datetime(self, previous: str | None) -> datetime:
        value = self._clock()
        if value.tzinfo is None or value.utcoffset() is None:
            raise WorkspaceValidationError("workspace clock must be timezone-aware")
        value = value.astimezone(timezone.utc)
        if previous is not None and value < self._parse_timestamp(previous):
            raise WorkspaceClockRegressionError("workspace clock regressed")
        return value

    @staticmethod
    def _format_timestamp(value: datetime) -> str:
        return value.astimezone(timezone.utc).isoformat(
            timespec="milliseconds"
        ).replace("+00:00", "Z")

    @staticmethod
    def _parse_timestamp(value: str) -> datetime:
        return datetime.strptime(value, UTC_FORMAT).replace(tzinfo=timezone.utc)

    @staticmethod
    def _bounded_status(value: str) -> str:
        encoded = value.encode("utf-8", errors="replace")
        if len(encoded) <= MAX_STATUS_MESSAGE_BYTES:
            return value
        return encoded[:MAX_STATUS_MESSAGE_BYTES].decode("utf-8", errors="ignore")
