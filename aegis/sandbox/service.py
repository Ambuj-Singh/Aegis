"""Durable orchestration for one behavioral-validation sandbox."""

from __future__ import annotations

from dataclasses import dataclass, replace
import hashlib
import os
from pathlib import Path
import stat
from typing import Callable, Protocol
from uuid import UUID, uuid4

from aegis.runs.store import canonical_json_bytes
from aegis.workspaces.capability import WorkspaceRootCapability
from aegis.workspaces.models import ApplicationPhase, WorkspaceLifecycle
from aegis.workspaces.service import WorkspaceService, WorkspaceServiceError

from .models import (
    FinalizedValidationReceipt,
    MAX_PROJECTED_BYTES,
    MAX_RECENT_RECEIPTS,
    MAX_SANDBOX_RESERVATION_BYTES,
    MAX_WRITABLE_BYTES,
    RECEIPT_ARCHIVE_DOMAIN,
    SandboxCapabilityResult,
    SandboxResultCode,
    ValidationPhase,
    ValidationReceiptArchive,
    ValidationResourceEvidence,
    ValidationTransaction,
)
from .projection import copy_validation_input
from .recipes import PytestExplicitRecipe, SandboxPolicy
from .redaction import redact_diagnostic


class SandboxServiceError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class PreparedSandbox:
    cgroup_relative_identity: str
    supervisor_pid: int
    supervisor_start_ticks: int


@dataclass(frozen=True, slots=True)
class BackendExecutionResult:
    result_code: SandboxResultCode
    exit_classification: str
    stdout: bytes = b""
    stderr: bytes = b""
    resources: ValidationResourceEvidence = ValidationResourceEvidence()


class SandboxBackend(Protocol):
    policy: SandboxPolicy

    def probe(self) -> SandboxCapabilityResult: ...
    def prepare(
        self, sandbox_root: Path, input_root: Path, selected_tests: tuple[str, ...]
    ) -> PreparedSandbox: ...
    def execute(self, prepared: PreparedSandbox) -> BackendExecutionResult: ...
    def cleanup(self, prepared: PreparedSandbox) -> bool: ...


@dataclass(frozen=True, slots=True)
class SandboxValidationResult:
    result_code: SandboxResultCode
    receipt: FinalizedValidationReceipt | None
    capability: SandboxCapabilityResult


class SandboxService:
    def __init__(
        self,
        workspaces: WorkspaceService,
        backend: SandboxBackend,
        *,
        uuid_factory: Callable[[], UUID] = uuid4,
        nonce_factory: Callable[[], str] | None = None,
    ) -> None:
        self.workspaces = workspaces
        self.backend = backend
        self.policy = backend.policy
        self.recipe = PytestExplicitRecipe()
        self._uuid_factory = uuid_factory
        self._nonce_factory = nonce_factory or (lambda: os.urandom(32).hex())

    def capability_status(self) -> SandboxCapabilityResult:
        return self.backend.probe()

    def recover(self, workspace_id: str, *, expected_revision: int):
        """Kill/verify one stale sandbox before workspace lease recovery."""

        record = self.workspaces.store.read(workspace_id)
        if record.revision != expected_revision or record.validation_transaction is None:
            raise SandboxServiceError("workspace has no matching validation recovery")
        transaction = record.validation_transaction
        root = self.workspaces.store.validation_directory(
            workspace_id, transaction.staging_name
        )
        prepared = None
        if (
            transaction.cgroup_relative_identity is not None
            and transaction.supervisor_pid is not None
            and transaction.supervisor_start_ticks is not None
        ):
            prepared = PreparedSandbox(
                transaction.cgroup_relative_identity,
                transaction.supervisor_pid,
                transaction.supervisor_start_ticks,
            )
            if not self.backend.cleanup(prepared):
                raise SandboxServiceError("sandbox process containment cleanup failed")
        if root.exists():
            self._verify_owner_digest(
                root, transaction.sandbox_id, transaction.ownership_nonce_sha256
            )
            self.workspaces.store._delete_owned_tree_path(root)
        def clear(current):
            active = current.validation_transaction
            if active is None or active.transaction_id != transaction.transaction_id:
                raise SandboxServiceError("validation recovery identity changed")
            return replace(
                current,
                revision=current.revision + 1,
                reserved_bytes=current.reserved_bytes - active.reservation_bytes,
                validation_transaction=None,
            )
        return self.workspaces.store.mutate(workspace_id, expected_revision, clear)

    def validate(
        self,
        capability: WorkspaceRootCapability,
        *,
        expected_applied_fingerprint: str,
        selected_test_paths: tuple[str, ...],
        charge_sandbox: Callable[[], None],
        charge_process: Callable[[], int],
        record_transaction: Callable[[str, str, str | None], None],
    ) -> SandboxValidationResult:
        status = self.backend.probe()
        if not status.available:
            return SandboxValidationResult(SandboxResultCode.SANDBOX_UNAVAILABLE, None, status)
        record, binding = self.workspaces._validate_capability(capability)
        application = record.application_transaction
        if application is None or application.phase is not ApplicationPhase.APPLICATION_VERIFIED:
            raise SandboxServiceError("behavioral validation requires a verified application")
        if record.validation_transaction is not None:
            raise SandboxServiceError("workspace already has a validation transaction")
        workspace_id, run_id, _, _, _, _, _, _, attempt_id, _ = binding
        transaction_id = str(self._uuid_factory())
        sandbox_id = str(self._uuid_factory())
        nonce = self._nonce_factory()
        if len(nonce) != 64:
            raise SandboxServiceError("sandbox ownership nonce is invalid")
        staging_name = f"validation-{sandbox_id}"
        transaction = ValidationTransaction(
            transaction_id=transaction_id,
            sandbox_id=sandbox_id,
            run_id=str(run_id),
            workspace_id=str(workspace_id),
            attempt_id=str(attempt_id),
            ownership_nonce_sha256=hashlib.sha256(bytes.fromhex(nonce)).hexdigest(),
            sandbox_policy_digest=self.policy.digest,
            recipe_id=self.recipe.recipe_id,
            recipe_version=self.recipe.version,
            phase=ValidationPhase.REQUESTED,
            reservation_bytes=MAX_SANDBOX_RESERVATION_BYTES,
            input_reservation_bytes=MAX_PROJECTED_BYTES,
            writable_reservation_bytes=MAX_WRITABLE_BYTES,
            staging_name=staging_name,
            selected_test_paths=selected_test_paths,
        )
        record = self._set_transaction(record, transaction, reserve=True)
        sandbox_root = self.workspaces.store.validation_directory(str(workspace_id), staging_name)
        input_root = sandbox_root / "input"
        prepared: PreparedSandbox | None = None
        try:
            record_transaction(transaction_id, self.policy.digest, None)
            charge_sandbox()
            sandbox_root.mkdir(mode=0o700)
            input_root.mkdir(mode=0o700)
            self._write_owner(sandbox_root, sandbox_id, nonce)
            manifest, input_digest = copy_validation_input(
                self.workspaces.store.tree_directory(str(workspace_id)),
                input_root,
                expected_tree_fingerprint=expected_applied_fingerprint,
                selected_test_paths=selected_test_paths,
                recipe_digest=self.recipe.digest,
                policy_digest=self.policy.digest,
            )
            transaction = replace(
                transaction,
                phase=ValidationPhase.INPUT_MATERIALIZED,
                input_reservation_bytes=manifest.projected_bytes,
                validation_input_digest=input_digest,
            )
            record = self._set_transaction(record, transaction)
            prepared = self.backend.prepare(sandbox_root, input_root, selected_test_paths)
            transaction = replace(
                transaction,
                phase=ValidationPhase.SANDBOX_CREATED,
                cgroup_relative_identity=prepared.cgroup_relative_identity,
                supervisor_pid=prepared.supervisor_pid,
                supervisor_start_ticks=prepared.supervisor_start_ticks,
            )
            record = self._set_transaction(record, transaction)
            charge_sequence = charge_process()
            transaction = replace(transaction, phase=ValidationPhase.PROCESS_CHARGED)
            record = self._set_transaction(record, transaction)
            transaction = replace(transaction, phase=ValidationPhase.PROCESS_STARTED)
            record = self._set_transaction(record, transaction)
            executed = self.backend.execute(prepared)
            transaction = replace(
                transaction,
                phase=ValidationPhase.PROCESS_FINISHED,
                result_code=executed.result_code,
            )
            record = self._set_transaction(record, transaction)
            transaction = replace(transaction, phase=ValidationPhase.EVIDENCE_CAPTURED)
            record = self._set_transaction(record, transaction)
            transaction = replace(transaction, phase=ValidationPhase.CLEANUP_STARTED)
            record = self._set_transaction(record, transaction)
            if not self.backend.cleanup(prepared):
                return self._mark_recovery(record, transaction, status)
            prepared = None
            self._verify_owner(sandbox_root, sandbox_id, nonce)
            self.workspaces.store._delete_owned_tree_path(sandbox_root)
            transaction = replace(transaction, phase=ValidationPhase.CLEANUP_COMPLETE)
            record = self._set_transaction(record, transaction)
            receipt = self._receipt(transaction, executed, charge_sequence)
            transaction = replace(
                transaction,
                phase=ValidationPhase.FINALIZED,
                receipt_id=receipt.receipt_id,
                receipt_digest=receipt.receipt_digest,
            )
            record = self._finalize(record, transaction, receipt)
            capability._advance_revision(record.revision)
            record_transaction(transaction_id, self.policy.digest, receipt.receipt_id)
            return SandboxValidationResult(executed.result_code, receipt, status)
        except Exception:
            if prepared is not None:
                try:
                    if not self.backend.cleanup(prepared):
                        return self._mark_recovery(record, transaction, status)
                except Exception:
                    return self._mark_recovery(record, transaction, status)
            return self._mark_recovery(record, transaction, status)

    def _set_transaction(self, record, transaction: ValidationTransaction, *, reserve: bool = False):
        expected = record.revision
        def update(current):
            if current.revision != expected or current.lifecycle is not WorkspaceLifecycle.LEASED:
                raise WorkspaceServiceError("workspace changed during validation")
            if reserve and current.validation_transaction is not None:
                raise WorkspaceServiceError("validation transaction already exists")
            return replace(
                current,
                revision=current.revision + 1,
                reserved_bytes=current.reserved_bytes + (transaction.reservation_bytes if reserve else 0),
                validation_transaction=transaction,
            )
        return self.workspaces.store.mutate(record.workspace_id, expected, update)

    def _finalize(self, record, transaction, receipt):
        expected = record.revision
        def update(current):
            if current.validation_transaction is None or current.validation_transaction.transaction_id != transaction.transaction_id:
                raise WorkspaceServiceError("validation transaction identity changed")
            recent = list(current.recent_validation_receipts)
            archive = current.validation_receipt_archive
            if len(recent) >= MAX_RECENT_RECEIPTS:
                oldest = recent.pop(0)
                archive = ValidationReceiptArchive(
                    archive.archived_count + 1,
                    hashlib.sha256(
                        RECEIPT_ARCHIVE_DOMAIN
                        + bytes.fromhex(archive.cumulative_sha256)
                        + canonical_json_bytes(oldest.to_dict())
                    ).hexdigest(),
                )
            recent.append(receipt)
            return replace(
                current,
                revision=current.revision + 1,
                reserved_bytes=current.reserved_bytes - transaction.reservation_bytes,
                validation_transaction=None,
                validation_receipt_archive=archive,
                recent_validation_receipts=tuple(recent),
            )
        return self.workspaces.store.mutate(record.workspace_id, expected, update)

    def _mark_recovery(self, record, transaction, status):
        try:
            recovery = replace(transaction, phase=ValidationPhase.RECOVERY_REQUIRED, result_code=SandboxResultCode.RECOVERY_REQUIRED)
            expected = record.revision
            def update(current):
                return replace(current, revision=current.revision + 1, lifecycle=WorkspaceLifecycle.RECOVERY_REQUIRED, lease=None, validation_transaction=recovery)
            self.workspaces.store.mutate(record.workspace_id, expected, update)
        except Exception:
            pass
        return SandboxValidationResult(SandboxResultCode.RECOVERY_REQUIRED, None, status)

    def _receipt(self, transaction, executed, charge_sequence):
        stdout_digest = hashlib.sha256(executed.stdout).hexdigest()
        stderr_digest = hashlib.sha256(executed.stderr).hexdigest()
        receipt_id = str(UUID(hex=hashlib.sha256(
            b"AEGIS-VALIDATION-RECEIPT-ID-V1\x00" + transaction.transaction_id.encode()
        ).hexdigest()[:32]))
        values = dict(
            receipt_id=receipt_id,
            transaction_id=transaction.transaction_id,
            recipe_id=transaction.recipe_id,
            recipe_version=transaction.recipe_version,
            sandbox_policy_digest=transaction.sandbox_policy_digest,
            validation_input_digest=transaction.validation_input_digest,
            selected_test_paths=transaction.selected_test_paths,
            process_charge_sequence=charge_sequence,
            result_code=executed.result_code,
            exit_classification=executed.exit_classification,
            stdout_sha256=stdout_digest,
            stderr_sha256=stderr_digest,
            diagnostic_excerpt=redact_diagnostic(executed.stdout + b"\n" + executed.stderr),
            resources=executed.resources,
            cleanup_verified=True,
        )
        payload = {
            "cleanup_verified": True,
            "diagnostic_excerpt": values["diagnostic_excerpt"],
            "exit_classification": executed.exit_classification,
            "process_charge_sequence": charge_sequence,
            "receipt_id": receipt_id,
            "recipe_id": transaction.recipe_id,
            "recipe_version": transaction.recipe_version,
            "resources": executed.resources.to_dict(),
            "result_code": executed.result_code.value,
            "sandbox_policy_digest": transaction.sandbox_policy_digest,
            "selected_test_paths": list(transaction.selected_test_paths),
            "stderr_sha256": stderr_digest,
            "stdout_sha256": stdout_digest,
            "transaction_id": transaction.transaction_id,
            "validation_input_digest": transaction.validation_input_digest,
        }
        receipt_digest = hashlib.sha256(
            b"AEGIS-VALIDATION-RECEIPT-V1\x00" + canonical_json_bytes(payload)
        ).hexdigest()
        return FinalizedValidationReceipt(receipt_digest=receipt_digest, **values)

    @staticmethod
    def _write_owner(root: Path, sandbox_id: str, nonce: str) -> None:
        payload = canonical_json_bytes({"nonce_sha256": hashlib.sha256(bytes.fromhex(nonce)).hexdigest(), "sandbox_id": sandbox_id}) + b"\n"
        descriptor = os.open(root / "OWNER", os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            os.write(descriptor, payload)
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    @staticmethod
    def _verify_owner(root: Path, sandbox_id: str, nonce: str) -> None:
        state = root.lstat()
        if not stat.S_ISDIR(state.st_mode) or root.is_symlink():
            raise SandboxServiceError("sandbox root ownership changed")
        expected = canonical_json_bytes({"nonce_sha256": hashlib.sha256(bytes.fromhex(nonce)).hexdigest(), "sandbox_id": sandbox_id}) + b"\n"
        descriptor = os.open(root / "OWNER", os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        try:
            if os.read(descriptor, 4096) != expected:
                raise SandboxServiceError("sandbox ownership marker mismatch")
        finally:
            os.close(descriptor)

    @staticmethod
    def _verify_owner_digest(root: Path, sandbox_id: str, nonce_digest: str) -> None:
        state = root.lstat()
        if not stat.S_ISDIR(state.st_mode) or root.is_symlink():
            raise SandboxServiceError("sandbox root ownership changed")
        expected = canonical_json_bytes(
            {"nonce_sha256": nonce_digest, "sandbox_id": sandbox_id}
        ) + b"\n"
        descriptor = os.open(root / "OWNER", os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        try:
            if os.read(descriptor, 4096) != expected:
                raise SandboxServiceError("sandbox ownership marker mismatch")
        finally:
            os.close(descriptor)
