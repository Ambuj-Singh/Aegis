"""Atomic metadata and quota storage for disposable workspaces."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
from typing import Any
from uuid import uuid4

from aegis import config
from aegis.runs.locking import existing_lock, exclusive_lock, require_supported_platform
from aegis.runs.store import canonical_json_bytes
from aegis.sandbox.models import (
    MAX_AGGREGATE_VALIDATION_RESERVATION_BYTES,
    MAX_ACTIVE_SANDBOXES,
    ValidationReceiptArchive,
    finalized_receipt_from_dict,
    validation_transaction_from_dict,
)
from aegis.workspaces.models import (
    DEFAULT_LIST_LIMIT,
    FORMAT_VERSION,
    MAX_AGGREGATE_RESERVED_BYTES,
    CATALOG_ARCHIVE_DOMAIN,
    CATALOG_ARCHIVE_INITIAL_HEX,
    MAX_CHECKPOINTS_PER_WORKSPACE,
    MAX_CATALOG_RECORD_BYTES,
    MAX_CATALOG_ARCHIVE_SUMMARY_BYTES,
    MAX_LIST_LIMIT,
    MAX_METADATA_RECORD_BYTES,
    MAX_SCAN_ENTRIES,
    MAX_WORKSPACES,
    MAX_RECENT_DISCARDED_WORKSPACES,
    CheckpointDescriptor,
    CheckpointKind,
    CheckpointLifecycle,
    CheckpointRuntime,
    CatalogArchiveStatus,
    DiscardPhase,
    DiscardTransaction,
    ApplicationPhase,
    ApplicationTransaction,
    IntegrityStatus,
    ProjectionLimits,
    RestorePhase,
    RestoreStatus,
    RestoreTransaction,
    RetiredControllerCheckpointArchive,
    RetiredControllerCheckpointSummary,
    ControllerCheckpointRetirementReason,
    SourceIdentity,
    WorkspaceAuditEvent,
    WorkspaceError,
    WorkspaceEventKind,
    WorkspaceLease,
    WorkspaceLifecycle,
    WorkspaceRecord,
    WorkspaceValidationError,
    validate_sha256,
    validate_uuid,
)


_RECORD_NAME = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.json$"
)
_CATALOG_FILENAME = "workspace-catalog.json"
_ACTIVE_LIFECYCLES = frozenset(
    {
        WorkspaceLifecycle.PREPARING,
        WorkspaceLifecycle.READY,
        WorkspaceLifecycle.LEASED,
        WorkspaceLifecycle.RESTORING,
        WorkspaceLifecycle.RECOVERY_REQUIRED,
        WorkspaceLifecycle.FAILED,
        WorkspaceLifecycle.ABANDONED,
        WorkspaceLifecycle.DISCARDING,
    }
)


@dataclass(frozen=True, slots=True)
class _CatalogRecord:
    archived_discarded_count: int
    cumulative_sha256: str
    pending_delete_workspace_id: str | None = None

    def __post_init__(self) -> None:
        if (
            isinstance(self.archived_discarded_count, bool)
            or not isinstance(self.archived_discarded_count, int)
            or not 0 <= self.archived_discarded_count <= 2**63 - 1
        ):
            raise WorkspaceCorruptionError(
                "workspace catalog archived count is invalid"
            )
        validate_sha256(
            self.cumulative_sha256,
            "workspace catalog archive digest",
        )
        if self.pending_delete_workspace_id is not None:
            validate_uuid(
                self.pending_delete_workspace_id,
                "workspace catalog pending deletion ID",
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "archived_discarded_count": self.archived_discarded_count,
            "cumulative_sha256": self.cumulative_sha256,
            "pending_delete_workspace_id": self.pending_delete_workspace_id,
        }


class WorkspaceStoreError(WorkspaceError):
    """Workspace metadata cannot be safely persisted or read."""


class WorkspaceNotFoundError(WorkspaceStoreError):
    """A workspace record does not exist."""


class WorkspaceConflictError(WorkspaceStoreError):
    """A workspace revision compare-and-swap failed."""


class WorkspaceCorruptionError(WorkspaceStoreError):
    """Workspace metadata or ownership evidence is corrupt."""


class WorkspaceStore:
    def __init__(
        self,
        root: Path | None = None,
        *,
        catalog_phase_hook: Callable[[str], None] | None = None,
    ) -> None:
        configured = config.get_run_state_root() if root is None else Path(root)
        configured = configured.expanduser()
        if not configured.is_absolute():
            raise WorkspaceStoreError("workspace state root must be absolute")
        self.root = Path(os.path.abspath(configured))
        self.records_directory = self.root / "workspace-records"
        self.data_directory = self.root / "workspace-data"
        self.locks_directory = self.root / "workspace-locks"
        self.catalog_path = self.root / _CATALOG_FILENAME
        self._catalog_phase_hook = catalog_phase_hook or (lambda phase: None)

    def create(self, record: WorkspaceRecord) -> None:
        """Create a visible reservation and owned data directory atomically enough to recover."""

        if record.lifecycle is not WorkspaceLifecycle.PREPARING:
            raise WorkspaceStoreError("new workspace record must be preparing")
        self._ensure_layout()
        with exclusive_lock(self.locks_directory, "catalog.lock"):
            self._ensure_catalog()
            self._reconcile_pending_compaction()
            validate_sha256(record.source_identity.identity_sha256, "source identity")
            with exclusive_lock(
                self.locks_directory,
                f"source-{record.source_identity.identity_sha256}.lock",
            ):
                records = self._read_all_records()
                active_count = sum(
                    item.lifecycle in _ACTIVE_LIFECYCLES for item in records
                )
                if active_count >= MAX_WORKSPACES:
                    raise WorkspaceStoreError(
                        f"workspace catalog reached its {MAX_WORKSPACES}-workspace limit"
                    )
                if any(item.workspace_id == record.workspace_id for item in records):
                    raise WorkspaceConflictError("workspace ID already exists")
                self._check_reservation(
                    records,
                    record.reserved_bytes,
                    free_required=record.reserved_bytes,
                )
                workspace_dir = self.workspace_directory(record.workspace_id)
                created_data = False
                lock_created = False
                try:
                    workspace_dir.mkdir(mode=0o700)
                    created_data = True
                    (workspace_dir / "checkpoints").mkdir(mode=0o700)
                    (workspace_dir / "applications").mkdir(mode=0o700)
                    (workspace_dir / "validations").mkdir(mode=0o700)
                    self._write_owner_marker(record)
                    lock_path = self.locks_directory / f"{record.workspace_id}.lock"
                    descriptor = os.open(
                        lock_path,
                        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                        0o600,
                    )
                    os.close(descriptor)
                    lock_created = True
                    self._write_record(record, create=True)
                except BaseException:
                    if lock_created:
                        (self.locks_directory / f"{record.workspace_id}.lock").unlink(missing_ok=True)
                    if created_data:
                        self._delete_owned_tree_path(workspace_dir)
                    raise

    def read(self, workspace_id: str) -> WorkspaceRecord:
        require_supported_platform()
        workspace_id = validate_uuid(workspace_id, "workspace ID")
        if not self._read_layout_exists():
            raise WorkspaceNotFoundError(f"workspace not found: {workspace_id}")
        return self._read_record(workspace_id)

    def list(
        self,
        *,
        limit: int = DEFAULT_LIST_LIMIT,
        after: str | None = None,
        include_discarded: bool = False,
    ) -> tuple[list[WorkspaceRecord], str | None]:
        require_supported_platform()
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_LIST_LIMIT:
            raise WorkspaceStoreError(f"list limit must be between 1 and {MAX_LIST_LIMIT}")
        cursor = validate_uuid(after, "workspace cursor") if after else None
        if not self._read_layout_exists():
            return [], None
        if type(include_discarded) is not bool:
            raise WorkspaceStoreError("include_discarded must be boolean")
        catalog = self._read_catalog()
        pending = catalog.pending_delete_workspace_id
        names = self._record_names()
        ids = [name[:-5] for name in names if cursor is None or name[:-5] > cursor]
        selected: list[WorkspaceRecord] = []
        for workspace_id in ids:
            if workspace_id == pending:
                continue
            record = self._read_record(workspace_id)
            if record.lifecycle is WorkspaceLifecycle.DISCARDED:
                if not include_discarded:
                    continue
            elif record.lifecycle not in _ACTIVE_LIFECYCLES:
                raise WorkspaceCorruptionError(
                    "workspace record has an unsupported catalog lifecycle"
                )
            selected.append(record)
            if len(selected) > limit:
                break
        next_cursor = (
            selected[limit - 1].workspace_id if len(selected) > limit else None
        )
        return selected[:limit], next_cursor

    def mutate(
        self,
        workspace_id: str,
        expected_revision: int,
        update: Callable[[WorkspaceRecord], WorkspaceRecord],
        *,
        source_identity_hash: str | None = None,
    ) -> WorkspaceRecord:
        workspace_id = validate_uuid(workspace_id, "workspace ID")
        self._require_existing_layout()
        with exclusive_lock(self.locks_directory, "catalog.lock"):
            self._ensure_catalog()
            self._reconcile_pending_compaction()
            if source_identity_hash is not None:
                validate_sha256(source_identity_hash, "source identity")
            source_context = (
                exclusive_lock(self.locks_directory, f"source-{source_identity_hash}.lock")
                if source_identity_hash is not None
                else _null_context()
            )
            with source_context:
                with existing_lock(
                    self.locks_directory,
                    f"{workspace_id}.lock",
                    shared=False,
                ):
                    current = self._read_record(workspace_id)
                    if current.revision != expected_revision:
                        raise WorkspaceConflictError(
                            f"workspace revision conflict: expected {expected_revision}, "
                            f"found {current.revision}"
                        )
                    self.verify_ownership(current)
                    replacement = update(current)
                    immutable_fields = (
                        "workspace_id",
                        "run_id",
                        "source_path",
                        "source_identity",
                        "source_fingerprint",
                        "ownership_nonce",
                        "policy_version",
                        "limits",
                        "created_at_utc",
                    )
                    if any(
                        getattr(replacement, field) != getattr(current, field)
                        for field in immutable_fields
                    ):
                        raise WorkspaceStoreError(
                            "workspace identity and source snapshot metadata are immutable"
                        )
                    replacement_descriptors = {
                        item.checkpoint_id: item for item in replacement.checkpoints
                    }
                    for descriptor in current.checkpoints:
                        if (
                            descriptor.lifecycle
                            in {
                                CheckpointLifecycle.FINALIZED,
                                CheckpointLifecycle.COMMITTED,
                                CheckpointLifecycle.FAILED,
                                CheckpointLifecycle.PAYLOAD_DISCARDED,
                            }
                            and replacement_descriptors.get(descriptor.checkpoint_id)
                            != descriptor
                        ):
                            raise WorkspaceStoreError(
                                "terminal checkpoint descriptors are immutable"
                            )
                    if replacement.revision != current.revision + 1:
                        raise WorkspaceStoreError("workspace mutation must advance one revision")
                    records = self._read_all_records()
                    validation_reserved = sum(
                        item.validation_transaction.reservation_bytes
                        for item in records
                        if item.workspace_id != workspace_id
                        and item.validation_transaction is not None
                    ) + (
                        0
                        if replacement.validation_transaction is None
                        else replacement.validation_transaction.reservation_bytes
                    )
                    if validation_reserved > MAX_AGGREGATE_VALIDATION_RESERVATION_BYTES:
                        raise WorkspaceStoreError(
                            "aggregate validation reservation exceeds 768 MiB"
                        )
                    active_validations = sum(
                        item.validation_transaction is not None
                        for item in records
                        if item.workspace_id != workspace_id
                    ) + (replacement.validation_transaction is not None)
                    if active_validations > MAX_ACTIVE_SANDBOXES:
                        raise WorkspaceStoreError("active validation sandbox limit is exhausted")
                    increase = replacement.reserved_bytes - current.reserved_bytes
                    if increase > 0:
                        self._check_reservation(
                            [item for item in records if item.workspace_id != workspace_id],
                            replacement.reserved_bytes,
                            free_required=increase,
                        )
                    self._write_record(replacement)
                    return replacement

    @contextmanager
    def shared_workspace_lock(self, workspace_id: str) -> Iterator[WorkspaceRecord]:
        workspace_id = validate_uuid(workspace_id, "workspace ID")
        self._require_existing_layout()
        with existing_lock(
            self.locks_directory,
            f"{workspace_id}.lock",
            shared=True,
        ):
            record = self._read_record(workspace_id)
            self.verify_ownership(record)
            yield record

    def catalog_archive_status(self) -> CatalogArchiveStatus:
        """Read bounded archive state without creating or repairing storage."""

        require_supported_platform()
        if not self._read_layout_exists():
            return CatalogArchiveStatus(0, CATALOG_ARCHIVE_INITIAL_HEX, False)
        catalog = self._read_catalog()
        return CatalogArchiveStatus(
            catalog.archived_discarded_count,
            catalog.cumulative_sha256,
            catalog.pending_delete_workspace_id is not None,
        )

    def aggregate_reserved_bytes(self) -> int:
        """Return the bounded persisted reservation sum without mutation."""

        require_supported_platform()
        if not self._read_layout_exists():
            return 0
        return sum(record.reserved_bytes for record in self._read_all_records())

    def finalize_discard(
        self,
        workspace_id: str,
        expected_revision: int,
        update: Callable[[WorkspaceRecord], WorkspaceRecord],
    ) -> WorkspaceRecord:
        """Compact history if required, then durably release one discard reservation."""

        workspace_id = validate_uuid(workspace_id, "workspace ID")
        self._require_existing_layout()
        with exclusive_lock(self.locks_directory, "catalog.lock"):
            self._ensure_catalog()
            self._reconcile_pending_compaction()
            with existing_lock(
                self.locks_directory,
                f"{workspace_id}.lock",
                shared=False,
            ):
                current = self._read_record(workspace_id)
                if current.revision != expected_revision:
                    raise WorkspaceConflictError(
                        f"workspace revision conflict: expected {expected_revision}, "
                        f"found {current.revision}"
                    )
                if (
                    current.lifecycle is not WorkspaceLifecycle.DISCARDING
                    or current.discard_transaction is None
                    or current.discard_transaction.phase
                    is not DiscardPhase.CONTROL_CLEANUP_STARTED
                ):
                    raise WorkspaceStoreError(
                        "workspace discard is not ready for finalization"
                    )
                if os.path.lexists(self.workspace_directory(workspace_id)):
                    raise WorkspaceStoreError(
                        "workspace data remains before discard finalization"
                    )
                records = self._read_all_records()
                discarded = sorted(
                    (
                        item
                        for item in records
                        if item.lifecycle is WorkspaceLifecycle.DISCARDED
                    ),
                    key=self._discard_sort_key,
                )
                if len(discarded) >= MAX_RECENT_DISCARDED_WORKSPACES:
                    self._archive_discarded_record(discarded[0])
                replacement = update(current)
                if (
                    replacement.workspace_id != current.workspace_id
                    or replacement.run_id != current.run_id
                    or replacement.revision != current.revision + 1
                    or replacement.lifecycle is not WorkspaceLifecycle.DISCARDED
                    or replacement.reserved_bytes != 0
                    or replacement.discard_transaction is not None
                ):
                    raise WorkspaceStoreError(
                        "discard finalization produced invalid metadata"
                    )
                self._write_record(replacement)
                self._catalog_phase_hook("metadata_discarded")
                return replacement

    def verify_ownership(self, record: WorkspaceRecord) -> None:
        directory = self.workspace_directory(record.workspace_id)
        try:
            state = directory.lstat()
        except OSError as exc:
            raise WorkspaceCorruptionError(f"workspace data directory is missing: {exc}") from exc
        if stat.S_ISLNK(state.st_mode) or not stat.S_ISDIR(state.st_mode):
            raise WorkspaceCorruptionError("workspace data path is not a no-follow directory")
        marker = directory / "OWNER"
        descriptor = os.open(marker, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        try:
            marker_state = os.fstat(descriptor)
            if not stat.S_ISREG(marker_state.st_mode) or marker_state.st_mode & 0o077:
                raise WorkspaceCorruptionError("workspace ownership marker is unsafe")
            encoded = _read_bounded(descriptor, 4096)
        finally:
            os.close(descriptor)
        try:
            value = json.loads(encoded)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise WorkspaceCorruptionError("workspace ownership marker is invalid") from exc
        expected = {
            "nonce_sha256": hashlib.sha256(bytes.fromhex(record.ownership_nonce)).hexdigest(),
            "workspace_id": record.workspace_id,
        }
        if value != expected or canonical_json_bytes(value) + b"\n" != encoded:
            raise WorkspaceCorruptionError("workspace ownership marker does not match metadata")

    def workspace_directory(self, workspace_id: str) -> Path:
        return self.data_directory / validate_uuid(workspace_id, "workspace ID")

    def tree_directory(self, workspace_id: str) -> Path:
        return self.workspace_directory(workspace_id) / "tree"

    def checkpoints_directory(self, workspace_id: str) -> Path:
        return self.workspace_directory(workspace_id) / "checkpoints"

    def applications_directory(self, workspace_id: str) -> Path:
        return self.workspace_directory(workspace_id) / "applications"

    def application_directory(self, workspace_id: str, staging_name: str) -> Path:
        if re.fullmatch(r"application-[0-9a-f-]{36}", staging_name) is None:
            raise WorkspaceValidationError("application staging name is invalid")
        return self.applications_directory(workspace_id) / staging_name

    def validations_directory(self, workspace_id: str) -> Path:
        return self.workspace_directory(workspace_id) / "validations"

    def validation_directory(self, workspace_id: str, staging_name: str) -> Path:
        if re.fullmatch(r"validation-[0-9a-f-]{36}", staging_name) is None:
            raise WorkspaceValidationError("validation staging name is invalid")
        return self.validations_directory(workspace_id) / staging_name

    def checkpoint_directory(self, workspace_id: str, checkpoint_id: str) -> Path:
        return self.checkpoints_directory(workspace_id) / validate_uuid(
            checkpoint_id, "checkpoint ID"
        )

    def serialized_size(self, record: WorkspaceRecord) -> int:
        return len(self._serialize(record))

    def catalog_serialized_size(self) -> int:
        return len(self._serialize_catalog(self._read_catalog()))

    def delete_workspace_payload(self, record: WorkspaceRecord) -> None:
        self.verify_ownership(record)
        directory = self.workspace_directory(record.workspace_id)
        self._delete_directory_contents(directory, preserve_names={"OWNER"})

    def confirm_workspace_payload_deleted(self, record: WorkspaceRecord) -> None:
        self.verify_ownership(record)
        directory = self.workspace_directory(record.workspace_id)
        descriptor = os.open(
            directory,
            os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0),
        )
        try:
            if sorted(os.listdir(descriptor)) != ["OWNER"]:
                raise WorkspaceStoreError(
                    "workspace payload remains after contained deletion"
                )
        finally:
            os.close(descriptor)

    def delete_workspace_control_directory(self, record: WorkspaceRecord) -> None:
        directory = self.workspace_directory(record.workspace_id)
        try:
            state = directory.lstat()
        except FileNotFoundError:
            return
        if stat.S_ISLNK(state.st_mode) or not stat.S_ISDIR(state.st_mode):
            raise WorkspaceStoreError(
                "workspace control cleanup path is not a safe directory"
            )
        data_state = self.data_directory.lstat()
        if state.st_dev != data_state.st_dev:
            raise WorkspaceStoreError(
                "workspace control cleanup refuses a mount crossing"
            )
        descriptor = os.open(
            directory,
            os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0),
        )
        try:
            opened = os.fstat(descriptor)
            if (opened.st_dev, opened.st_ino) != (state.st_dev, state.st_ino):
                raise WorkspaceStoreError(
                    "workspace control directory identity changed"
                )
            names = sorted(os.listdir(descriptor))
        finally:
            os.close(descriptor)
        if names == ["OWNER"]:
            self.confirm_workspace_payload_deleted(record)
        elif names:
            raise WorkspaceStoreError(
                "workspace payload remains during control cleanup recovery"
            )
        # An empty directory is the explicit recoverable state after OWNER was
        # removed but before the final rmdir completed.
        self._delete_owned_tree_path(directory)
        if os.path.lexists(directory):
            raise WorkspaceStoreError("workspace control directory deletion failed")

    def delete_discarded_workspace_lock(self, record: WorkspaceRecord) -> None:
        if (
            record.lifecycle is not WorkspaceLifecycle.DISCARDED
            or record.reserved_bytes != 0
            or os.path.lexists(self.workspace_directory(record.workspace_id))
        ):
            raise WorkspaceStoreError(
                "workspace lock cleanup requires a fully discarded record"
            )
        lock = self.locks_directory / f"{record.workspace_id}.lock"
        lock.unlink(missing_ok=True)
        directory_fd = os.open(
            self.locks_directory,
            os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0),
        )
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)

    def delete_path_safely(self, path: Path) -> None:
        try:
            path.relative_to(self.data_directory)
        except ValueError as exc:
            raise WorkspaceStoreError("refusing to delete outside workspace-data root") from exc
        self._delete_owned_tree_path(path)

    def _serialize(self, record: WorkspaceRecord) -> bytes:
        payload = record.to_dict()
        payload_bytes = canonical_json_bytes(payload)
        envelope = {
            "format_version": FORMAT_VERSION,
            "payload": payload,
            "payload_sha256": hashlib.sha256(payload_bytes).hexdigest(),
        }
        encoded = canonical_json_bytes(envelope) + b"\n"
        if len(encoded) > MAX_METADATA_RECORD_BYTES:
            raise WorkspaceStoreError(
                f"workspace record exceeds {MAX_METADATA_RECORD_BYTES} bytes"
            )
        return encoded

    def _serialize_catalog(self, catalog: _CatalogRecord) -> bytes:
        payload = catalog.to_dict()
        payload_bytes = canonical_json_bytes(payload)
        envelope = {
            "format_version": FORMAT_VERSION,
            "payload": payload,
            "payload_sha256": hashlib.sha256(payload_bytes).hexdigest(),
        }
        encoded = canonical_json_bytes(envelope) + b"\n"
        if len(encoded) > MAX_CATALOG_RECORD_BYTES:
            raise WorkspaceStoreError(
                f"workspace catalog exceeds {MAX_CATALOG_RECORD_BYTES} bytes"
            )
        return encoded

    def _read_catalog(self) -> _CatalogRecord:
        if not self.catalog_path.exists():
            raise WorkspaceCorruptionError(
                "workspace catalog is missing from an existing storage layout"
            )
        try:
            descriptor = os.open(
                self.catalog_path,
                os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
            )
        except FileNotFoundError:
            raise WorkspaceCorruptionError(
                "workspace catalog disappeared during read"
            )
        try:
            state = os.fstat(descriptor)
            if not stat.S_ISREG(state.st_mode):
                raise WorkspaceCorruptionError(
                    "workspace catalog is not a regular file"
                )
            encoded = _read_bounded(descriptor, MAX_CATALOG_RECORD_BYTES)
        finally:
            os.close(descriptor)
        try:
            envelope = json.loads(encoded, object_pairs_hook=_reject_duplicates)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise WorkspaceCorruptionError(
                f"invalid workspace catalog JSON: {exc}"
            ) from exc
        if not isinstance(envelope, dict) or set(envelope) != {
            "format_version",
            "payload",
            "payload_sha256",
        }:
            raise WorkspaceCorruptionError("workspace catalog envelope is invalid")
        if envelope["format_version"] != FORMAT_VERSION:
            raise WorkspaceCorruptionError("workspace catalog version is unsupported")
        if canonical_json_bytes(envelope) + b"\n" != encoded:
            raise WorkspaceCorruptionError("workspace catalog JSON is not canonical")
        payload = envelope["payload"]
        if envelope["payload_sha256"] != hashlib.sha256(
            canonical_json_bytes(payload)
        ).hexdigest():
            raise WorkspaceCorruptionError("workspace catalog checksum mismatch")
        if not isinstance(payload, dict) or set(payload) != {
            "archived_discarded_count",
            "cumulative_sha256",
            "pending_delete_workspace_id",
        }:
            raise WorkspaceCorruptionError("workspace catalog fields are invalid")
        return _CatalogRecord(**payload)

    def _write_catalog(self, catalog: _CatalogRecord, *, create: bool = False) -> None:
        encoded = self._serialize_catalog(catalog)
        directory_fd = os.open(
            self.root,
            os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0),
        )
        temporary = f".{_CATALOG_FILENAME}.{uuid4()}.tmp"
        descriptor = -1
        try:
            descriptor = os.open(
                temporary,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                0o600,
                dir_fd=directory_fd,
            )
            _write_all(descriptor, encoded)
            os.fsync(descriptor)
            os.close(descriptor)
            descriptor = -1
            if create:
                os.link(
                    temporary,
                    _CATALOG_FILENAME,
                    src_dir_fd=directory_fd,
                    dst_dir_fd=directory_fd,
                    follow_symlinks=False,
                )
                os.unlink(temporary, dir_fd=directory_fd)
            else:
                os.replace(
                    temporary,
                    _CATALOG_FILENAME,
                    src_dir_fd=directory_fd,
                    dst_dir_fd=directory_fd,
                )
            os.fsync(directory_fd)
        except BaseException:
            try:
                os.unlink(temporary, dir_fd=directory_fd)
            except FileNotFoundError:
                pass
            raise
        finally:
            if descriptor >= 0:
                os.close(descriptor)
            os.close(directory_fd)

    def _ensure_catalog(self) -> None:
        if not self.catalog_path.exists():
            self._write_catalog(
                _CatalogRecord(0, CATALOG_ARCHIVE_INITIAL_HEX),
                create=True,
            )

    def _reconcile_pending_compaction(self) -> None:
        catalog = self._read_catalog()
        pending = catalog.pending_delete_workspace_id
        if pending is None:
            return
        try:
            record = self._read_record(pending)
        except WorkspaceNotFoundError:
            pass
        else:
            self._validate_compactable(record)
            self._unlink_record(pending)
            self._catalog_phase_hook("compacted_metadata_deleted")
        self._write_catalog(replace(catalog, pending_delete_workspace_id=None))
        self._catalog_phase_hook("compaction_pending_cleared")

    def _archive_discarded_record(self, record: WorkspaceRecord) -> None:
        self._validate_compactable(record)
        catalog = self._read_catalog()
        if catalog.pending_delete_workspace_id is not None:
            raise WorkspaceStoreError("workspace catalog compaction is already pending")
        summary = self._discarded_summary(record)
        summary_bytes = canonical_json_bytes(summary)
        if len(summary_bytes) > MAX_CATALOG_ARCHIVE_SUMMARY_BYTES:
            raise WorkspaceStoreError(
                "discarded workspace archive summary exceeds its byte limit"
            )
        digest = hashlib.sha256(
            CATALOG_ARCHIVE_DOMAIN
            + bytes.fromhex(catalog.cumulative_sha256)
            + summary_bytes
        ).hexdigest()
        archived = replace(
            catalog,
            archived_discarded_count=catalog.archived_discarded_count + 1,
            cumulative_sha256=digest,
            pending_delete_workspace_id=record.workspace_id,
        )
        self._write_catalog(archived)
        self._catalog_phase_hook("archive_updated")
        self._unlink_record(record.workspace_id)
        self._catalog_phase_hook("compacted_metadata_deleted")
        self._write_catalog(replace(archived, pending_delete_workspace_id=None))
        self._catalog_phase_hook("compaction_pending_cleared")

    def _validate_compactable(self, record: WorkspaceRecord) -> None:
        if (
            record.lifecycle is not WorkspaceLifecycle.DISCARDED
            or record.reserved_bytes != 0
            or record.restore_transaction is not None
            or record.discard_transaction is not None
            or os.path.lexists(self.workspace_directory(record.workspace_id))
        ):
            raise WorkspaceStoreError(
                "workspace record is not a fully discarded compactable record"
            )

    def _unlink_record(self, workspace_id: str) -> None:
        directory_fd = os.open(
            self.records_directory,
            os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0),
        )
        try:
            try:
                os.unlink(f"{workspace_id}.json", dir_fd=directory_fd)
            except FileNotFoundError:
                pass
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        lock_path = self.locks_directory / f"{workspace_id}.lock"
        lock_path.unlink(missing_ok=True)

    @staticmethod
    def _discard_sort_key(record: WorkspaceRecord) -> tuple[str, str]:
        event = next(
            (
                item
                for item in reversed(record.audit)
                if item.kind is WorkspaceEventKind.WORKSPACE_DISCARDED
            ),
            None,
        )
        if event is None:
            raise WorkspaceCorruptionError(
                "discarded workspace lacks its fixed audit event"
            )
        return event.timestamp_utc, record.workspace_id

    @staticmethod
    def _discarded_summary(record: WorkspaceRecord) -> dict[str, Any]:
        discard_timestamp, _ = WorkspaceStore._discard_sort_key(record)
        origin = next(
            (
                item
                for item in record.checkpoints
                if item.kind is CheckpointKind.ORIGIN
            ),
            None,
        )
        return {
            "backend_source_kind": record.source_identity.kind,
            "created_at_utc": record.created_at_utc,
            "discard_result": "discarded",
            "discarded_at_utc": discard_timestamp,
            "final_tree_fingerprint": record.current_tree_fingerprint,
            "final_workspace_revision": record.revision,
            "origin_directory_count": 0 if origin is None else origin.directory_count,
            "origin_file_count": 0 if origin is None else origin.file_count,
            "origin_projected_bytes": 0 if origin is None else origin.projected_bytes,
            "run_id": record.run_id,
            "workspace_id": record.workspace_id,
        }

    def _read_record(self, workspace_id: str) -> WorkspaceRecord:
        path = self.records_directory / f"{workspace_id}.json"
        try:
            descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        except FileNotFoundError as exc:
            raise WorkspaceNotFoundError(f"workspace not found: {workspace_id}") from exc
        try:
            state = os.fstat(descriptor)
            if not stat.S_ISREG(state.st_mode):
                raise WorkspaceCorruptionError("workspace record is not a regular file")
            encoded = _read_bounded(descriptor, MAX_METADATA_RECORD_BYTES)
        finally:
            os.close(descriptor)
        try:
            envelope = json.loads(encoded, object_pairs_hook=_reject_duplicates)
        except (json.JSONDecodeError, UnicodeDecodeError, WorkspaceCorruptionError) as exc:
            if isinstance(exc, WorkspaceCorruptionError):
                raise
            raise WorkspaceCorruptionError(f"invalid workspace record JSON: {exc}") from exc
        if not isinstance(envelope, dict) or set(envelope) != {
            "format_version", "payload", "payload_sha256"
        }:
            raise WorkspaceCorruptionError("workspace record envelope is invalid")
        if envelope["format_version"] != FORMAT_VERSION:
            raise WorkspaceCorruptionError("workspace record version is unsupported")
        if canonical_json_bytes(envelope) + b"\n" != encoded:
            raise WorkspaceCorruptionError("workspace record JSON is not canonical")
        payload = envelope["payload"]
        if envelope["payload_sha256"] != hashlib.sha256(canonical_json_bytes(payload)).hexdigest():
            raise WorkspaceCorruptionError("workspace record checksum mismatch")
        try:
            record = workspace_record_from_dict(payload)
        except (WorkspaceValidationError, TypeError, KeyError, ValueError) as exc:
            raise WorkspaceCorruptionError(f"workspace record payload is invalid: {exc}") from exc
        if record.workspace_id != workspace_id:
            raise WorkspaceCorruptionError("workspace record ID mismatches its filename")
        return record

    def _write_record(self, record: WorkspaceRecord, *, create: bool = False) -> None:
        encoded = self._serialize(record)
        directory_fd = os.open(
            self.records_directory,
            os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0),
        )
        temporary = f".{record.workspace_id}.{uuid4()}.tmp"
        descriptor = -1
        try:
            if create and (self.records_directory / f"{record.workspace_id}.json").exists():
                raise WorkspaceConflictError("workspace record already exists")
            descriptor = os.open(
                temporary,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                0o600,
                dir_fd=directory_fd,
            )
            _write_all(descriptor, encoded)
            os.fsync(descriptor)
            os.close(descriptor)
            descriptor = -1
            if create:
                os.link(
                    temporary,
                    f"{record.workspace_id}.json",
                    src_dir_fd=directory_fd,
                    dst_dir_fd=directory_fd,
                    follow_symlinks=False,
                )
                os.unlink(temporary, dir_fd=directory_fd)
            else:
                os.replace(
                    temporary,
                    f"{record.workspace_id}.json",
                    src_dir_fd=directory_fd,
                    dst_dir_fd=directory_fd,
                )
            os.fsync(directory_fd)
        except BaseException:
            try:
                os.unlink(temporary, dir_fd=directory_fd)
            except FileNotFoundError:
                pass
            raise
        finally:
            if descriptor >= 0:
                os.close(descriptor)
            os.close(directory_fd)

    def _ensure_layout(self) -> None:
        require_supported_platform()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        _verify_directory(self.root, restrictive=True)
        for path in (self.records_directory, self.data_directory, self.locks_directory):
            path.mkdir(mode=0o700, exist_ok=True)
            _verify_directory(path, restrictive=True)

    def _require_existing_layout(self) -> None:
        if not self._read_layout_exists():
            raise WorkspaceStoreError("workspace storage layout is missing")
        _verify_directory(self.data_directory, restrictive=False)
        _verify_directory(self.locks_directory, restrictive=False)

    def _read_layout_exists(self) -> bool:
        try:
            _verify_directory(self.root, restrictive=False)
            _verify_directory(self.records_directory, restrictive=False)
        except FileNotFoundError:
            return False
        return True

    def _read_all_records(self) -> list[WorkspaceRecord]:
        return [self._read_record(name[:-5]) for name in self._record_names()]

    def _record_names(self) -> list[str]:
        names: list[str] = []
        scanned = 0
        with os.scandir(self.records_directory) as entries:
            for entry in entries:
                scanned += 1
                if scanned > MAX_SCAN_ENTRIES:
                    raise WorkspaceStoreError("workspace catalog exceeds its scan ceiling")
                if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                    continue
                if _RECORD_NAME.fullmatch(entry.name):
                    names.append(entry.name)
        names.sort()
        return names

    def _check_reservation(
        self,
        records: list[WorkspaceRecord],
        requested: int,
        *,
        free_required: int,
    ) -> None:
        used = sum(item.reserved_bytes for item in records)
        if used + requested > MAX_AGGREGATE_RESERVED_BYTES:
            raise WorkspaceStoreError(
                "aggregate workspace reservation would exceed "
                f"{MAX_AGGREGATE_RESERVED_BYTES} bytes"
            )
        available = shutil.disk_usage(self.root).free
        # Free space is advisory only; the catalog reservation above is authoritative.
        if free_required > available:
            raise WorkspaceStoreError("insufficient observed filesystem space for reservation")

    def _write_owner_marker(self, record: WorkspaceRecord) -> None:
        marker = self.workspace_directory(record.workspace_id) / "OWNER"
        value = {
            "nonce_sha256": hashlib.sha256(bytes.fromhex(record.ownership_nonce)).hexdigest(),
            "workspace_id": record.workspace_id,
        }
        descriptor = os.open(
            marker,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        try:
            _write_all(descriptor, canonical_json_bytes(value) + b"\n")
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    def _delete_owned_tree_path(self, path: Path) -> None:
        if not path.exists():
            return
        state = path.lstat()
        if stat.S_ISLNK(state.st_mode):
            path.unlink()
            return
        if not stat.S_ISDIR(state.st_mode):
            path.unlink()
            return
        self._delete_directory_contents(path)
        path.rmdir()
        parent_fd = os.open(
            path.parent,
            os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0),
        )
        try:
            os.fsync(parent_fd)
        finally:
            os.close(parent_fd)

    def _delete_directory_contents(
        self,
        path: Path,
        *,
        preserve_names: set[str] | None = None,
    ) -> None:
        preserve = preserve_names or set()
        root_state = path.lstat()
        descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0))
        try:
            opened = os.fstat(descriptor)
            if (opened.st_dev, opened.st_ino) != (root_state.st_dev, root_state.st_ino):
                raise WorkspaceStoreError("workspace directory identity changed before deletion")
            self._delete_fd_contents(descriptor, opened.st_dev, preserve)
            lexical = path.lstat()
            if (lexical.st_dev, lexical.st_ino) != (opened.st_dev, opened.st_ino):
                raise WorkspaceStoreError("workspace directory identity changed during deletion")
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    def _delete_fd_contents(self, directory_fd: int, root_device: int, preserve: set[str]) -> None:
        # Owned checkpoint directories are intentionally finalized read-only.
        # Re-enable owner writes only on the already-open no-follow descriptor
        # immediately before contained deletion.
        os.fchmod(directory_fd, 0o700)
        for name in sorted(os.listdir(directory_fd)):
            if name in preserve:
                continue
            state = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
            if state.st_dev != root_device:
                raise WorkspaceStoreError("refusing to delete a workspace mount crossing")
            if stat.S_ISDIR(state.st_mode):
                child = os.open(
                    name,
                    os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0),
                    dir_fd=directory_fd,
                )
                try:
                    opened = os.fstat(child)
                    if (opened.st_dev, opened.st_ino) != (state.st_dev, state.st_ino):
                        raise WorkspaceStoreError("workspace directory changed during deletion")
                    self._delete_fd_contents(child, root_device, set())
                    lexical = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
                    if (lexical.st_dev, lexical.st_ino) != (opened.st_dev, opened.st_ino):
                        raise WorkspaceStoreError("workspace directory was replaced during deletion")
                finally:
                    os.close(child)
                os.rmdir(name, dir_fd=directory_fd)
            else:
                os.unlink(name, dir_fd=directory_fd)


def workspace_record_from_dict(raw: Any) -> WorkspaceRecord:
    expected = {
        "audit",
        "application_transaction",
        "validation_transaction",
        "validation_receipt_archive",
        "recent_validation_receipts",
        "checkpoint_runtime",
        "checkpoints",
        "created_at_utc",
        "discard_transaction",
        "current_tree_fingerprint",
        "lease",
        "lifecycle",
        "limits",
        "next_audit_sequence",
        "ownership_nonce",
        "policy_version",
        "reserved_bytes",
        "restore_transaction",
        "revision",
        "run_id",
        "source_fingerprint",
        "source_identity",
        "source_path",
        "workspace_id",
        "retired_controller_checkpoint_archive",
        "recent_retired_controller_checkpoints",
    }
    legacy_optional = {
        "application_transaction", "validation_transaction",
        "validation_receipt_archive", "recent_validation_receipts",
    }
    if not isinstance(raw, dict) or not set(raw).issubset(expected) or not (
        expected - legacy_optional
    ).issubset(raw):
        raise WorkspaceValidationError("workspace record fields are invalid")
    source = _mapping(raw["source_identity"], "source identity")
    limits = _mapping(raw["limits"], "projection limits")
    lease_raw = raw["lease"]
    transaction_raw = raw["restore_transaction"]
    discard_raw = raw["discard_transaction"]
    application_raw = raw.get("application_transaction")
    validation_raw = raw.get("validation_transaction")
    return WorkspaceRecord(
        workspace_id=raw["workspace_id"],
        run_id=raw["run_id"],
        source_path=raw["source_path"],
        source_identity=SourceIdentity(**source),
        source_fingerprint=raw["source_fingerprint"],
        ownership_nonce=raw["ownership_nonce"],
        policy_version=raw["policy_version"],
        limits=ProjectionLimits(**limits),
        created_at_utc=raw["created_at_utc"],
        revision=raw["revision"],
        lifecycle=WorkspaceLifecycle(raw["lifecycle"]),
        reserved_bytes=raw["reserved_bytes"],
        current_tree_fingerprint=raw["current_tree_fingerprint"],
        checkpoints=tuple(
            CheckpointDescriptor(
                checkpoint_id=item["checkpoint_id"],
                kind=CheckpointKind(item["kind"]),
                created_at_utc=item["created_at_utc"],
                expected_tree_fingerprint=item["expected_tree_fingerprint"],
                manifest_sha256=item["manifest_sha256"],
                payload_sha256=item["payload_sha256"],
                file_count=item["file_count"],
                directory_count=item["directory_count"],
                projected_bytes=item["projected_bytes"],
                lifecycle=CheckpointLifecycle(item["lifecycle"]),
                safe_metadata=tuple(tuple(pair) for pair in item["safe_metadata"]),
            )
            for item in _list(raw["checkpoints"], "checkpoints")
        ),
        checkpoint_runtime=tuple(
            CheckpointRuntime(
                checkpoint_id=item["checkpoint_id"],
                integrity_status=IntegrityStatus(item["integrity_status"]),
                restore_status=RestoreStatus(item["restore_status"]),
                last_verified_at_utc=item["last_verified_at_utc"],
            )
            for item in _list(raw["checkpoint_runtime"], "checkpoint runtime")
        ),
        lease=None if lease_raw is None else WorkspaceLease(**_mapping(lease_raw, "workspace lease")),
        restore_transaction=(
            None
            if transaction_raw is None
            else RestoreTransaction(
                transaction_id=transaction_raw["transaction_id"],
                checkpoint_id=transaction_raw["checkpoint_id"],
                phase=RestorePhase(transaction_raw["phase"]),
                staging_name=transaction_raw["staging_name"],
                rollback_name=transaction_raw["rollback_name"],
                expected_current_fingerprint=transaction_raw["expected_current_fingerprint"],
                reserved_bytes=transaction_raw["reserved_bytes"],
                started_at_utc=transaction_raw["started_at_utc"],
            )
        ),
        discard_transaction=(
            None
            if discard_raw is None
            else DiscardTransaction(
                phase=DiscardPhase(discard_raw["phase"]),
                started_at_utc=discard_raw["started_at_utc"],
            )
        ),
        application_transaction=(
            None
            if application_raw is None
            else ApplicationTransaction(
                transaction_id=application_raw["transaction_id"],
                attempt_id=application_raw["attempt_id"],
                baseline_checkpoint_id=application_raw["baseline_checkpoint_id"],
                baseline_tree_fingerprint=application_raw["baseline_tree_fingerprint"],
                worker_policy_digest=application_raw["worker_policy_digest"],
                proposal_digest=application_raw["proposal_digest"],
                phase=ApplicationPhase(application_raw["phase"]),
                staging_name=application_raw["staging_name"],
                logical_written_bytes=application_raw["logical_written_bytes"],
                physical_written_bytes=application_raw["physical_written_bytes"],
                rollback_reserved_bytes=application_raw["rollback_reserved_bytes"],
                changed_path_digests=tuple(application_raw["changed_path_digests"]),
            )
        ),
        validation_transaction=(
            None if validation_raw is None else validation_transaction_from_dict(validation_raw)
        ),
        validation_receipt_archive=ValidationReceiptArchive(
            **raw.get(
                "validation_receipt_archive",
                {"archived_count": 0, "cumulative_sha256": ValidationReceiptArchive().cumulative_sha256},
            )
        ),
        recent_validation_receipts=tuple(
            finalized_receipt_from_dict(item)
            for item in raw.get("recent_validation_receipts", ())
        ),
        audit=tuple(
            WorkspaceAuditEvent(
                sequence=item["sequence"],
                revision=item["revision"],
                kind=WorkspaceEventKind(item["kind"]),
                timestamp_utc=item["timestamp_utc"],
                operation_fingerprint=item["operation_fingerprint"],
            )
            for item in _list(raw["audit"], "workspace audit")
        ),
        next_audit_sequence=raw["next_audit_sequence"],
        retired_controller_checkpoint_archive=RetiredControllerCheckpointArchive(
            **_mapping(
                raw["retired_controller_checkpoint_archive"],
                "retired controller checkpoint archive",
            )
        ),
        recent_retired_controller_checkpoints=tuple(
            RetiredControllerCheckpointSummary(
                checkpoint_id=item["checkpoint_id"],
                intent_fingerprint=item["intent_fingerprint"],
                attempt_id=item["attempt_id"],
                iteration_sequence=item["iteration_sequence"],
                created_at_utc=item["created_at_utc"],
                finalized_at_utc=item["finalized_at_utc"],
                retired_at_utc=item["retired_at_utc"],
                resulting_tree_fingerprint=item["resulting_tree_fingerprint"],
                reason=ControllerCheckpointRetirementReason(item["reason"]),
            )
            for item in _list(
                raw["recent_retired_controller_checkpoints"],
                "recent retired controller checkpoints",
            )
        ),
    )


def _mapping(value: Any, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise WorkspaceValidationError(f"{name} must be an object")
    return value


def _list(value: Any, name: str) -> list[Any]:
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise WorkspaceValidationError(f"{name} must be an object list")
    return value


def _verify_directory(path: Path, *, restrictive: bool) -> None:
    state = path.lstat()
    if stat.S_ISLNK(state.st_mode) or not stat.S_ISDIR(state.st_mode):
        raise WorkspaceStoreError(f"workspace storage path is unsafe: {path}")
    if restrictive and state.st_mode & 0o077:
        raise WorkspaceStoreError(f"workspace storage permissions are not restrictive: {path}")


def _reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise WorkspaceCorruptionError(f"duplicate workspace JSON key: {key}")
        result[key] = value
    return result


def _read_bounded(descriptor: int, maximum: int) -> bytes:
    data = bytearray()
    while len(data) <= maximum:
        chunk = os.read(descriptor, min(1024 * 1024, maximum + 1 - len(data)))
        if not chunk:
            return bytes(data)
        data.extend(chunk)
    raise WorkspaceCorruptionError("workspace control file exceeds its limit")


def _write_all(descriptor: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        count = os.write(descriptor, view)
        if count <= 0:
            raise WorkspaceStoreError("workspace metadata write made no progress")
        view = view[count:]


@contextmanager
def _null_context() -> Iterator[None]:
    yield
