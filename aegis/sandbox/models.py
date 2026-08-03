"""Bounded contracts for behavioral validation sandboxes."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys
from typing import Any

from aegis.runs.store import canonical_json_bytes


SANDBOX_POLICY_VERSION = 1
RUNTIME_FORMAT_VERSION = 1
PYTEST_RECIPE_ID = "python_pytest_explicit_v1"
PYTEST_RECIPE_VERSION = 1
MAX_ACTIVE_SANDBOXES = 4
MAX_ACTIVE_SANDBOXES_PER_WORKSPACE = 1
MAX_SANDBOX_METADATA_BYTES = 16 * 1024
MAX_PROJECTED_FILES = 2_000
MAX_PROJECTED_DIRECTORIES = 1_000
MAX_PROJECTED_BYTES = 127 * 1024 * 1024
MAX_PROJECTED_FILE_BYTES = 16 * 1024 * 1024
MAX_WRITABLE_BYTES = 63 * 1024 * 1024
MAX_SANDBOX_RESERVATION_BYTES = 192 * 1024 * 1024
MAX_AGGREGATE_VALIDATION_RESERVATION_BYTES = 768 * 1024 * 1024
MAX_OUTPUT_BYTES = 64 * 1024
MAX_DIAGNOSTIC_BYTES = 8 * 1024
MAX_PROCESSES = 16
MAX_WALL_SECONDS = 60
MAX_COLLECTION_SECONDS = 15
MAX_CPU_SECONDS = 45
MAX_MEMORY_BYTES = 512 * 1024 * 1024
MAX_OPEN_FILES = 64
MAX_GENERATED_FILE_BYTES = 16 * 1024 * 1024
MAX_GENERATED_FILES = 256
MAX_SELECTED_TEST_FILES = 8
MAX_COLLECTED_TESTS = 256
MAX_COLLECTION_OUTPUT_BYTES = 16 * 1024
MAX_IMPORTED_PROJECT_FILES = 512
MAX_INPUT_PATHS = 2_000
MAX_FIXTURE_BYTES = 16 * 1024 * 1024
MAX_RECEIPT_PATHS = 8
MAX_RECENT_RECEIPTS = 64
MAX_PATH_BYTES = 512
MAX_PID = 2**31 - 1
RECEIPT_ARCHIVE_DOMAIN = b"AEGIS-VALIDATION-RECEIPT-ARCHIVE-V1\x00"
RECEIPT_ARCHIVE_INITIAL_HEX = hashlib.sha256(RECEIPT_ARCHIVE_DOMAIN).hexdigest()
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_ID = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")


class SandboxResultCode(StrEnum):
    PASSED = "passed"
    TEST_FAILED = "test_failed"
    DEPENDENCY_UNAVAILABLE = "dependency_unavailable"
    RECIPE_NOT_PERMITTED = "recipe_not_permitted"
    SANDBOX_UNAVAILABLE = "sandbox_unavailable"
    SANDBOX_SETUP_FAILED = "sandbox_setup_failed"
    EXECUTABLE_IDENTITY_MISMATCH = "executable_identity_mismatch"
    INPUT_INTEGRITY_FAILURE = "input_integrity_failure"
    TIMEOUT = "timeout"
    OUTPUT_LIMIT_EXCEEDED = "output_limit_exceeded"
    PROCESS_LIMIT_EXCEEDED = "process_limit_exceeded"
    MEMORY_LIMIT_EXCEEDED = "memory_limit_exceeded"
    FILESYSTEM_VIOLATION = "filesystem_violation"
    NETWORK_VIOLATION = "network_violation"
    CLEANUP_FAILED = "cleanup_failed"
    RECOVERY_REQUIRED = "recovery_required"


class ValidationPhase(StrEnum):
    REQUESTED = "requested"
    INPUT_MATERIALIZED = "input_materialized"
    SANDBOX_CREATED = "sandbox_created"
    PROCESS_CHARGED = "process_charged"
    PROCESS_STARTED = "process_started"
    PROCESS_FINISHED = "process_finished"
    EVIDENCE_CAPTURED = "evidence_captured"
    CLEANUP_STARTED = "cleanup_started"
    CLEANUP_COMPLETE = "cleanup_complete"
    FINALIZED = "finalized"
    RECOVERY_REQUIRED = "recovery_required"


@dataclass(frozen=True, slots=True)
class ValidationTransaction:
    transaction_id: str
    sandbox_id: str
    run_id: str
    workspace_id: str
    attempt_id: str
    ownership_nonce_sha256: str
    sandbox_policy_digest: str
    recipe_id: str
    recipe_version: int
    phase: ValidationPhase
    reservation_bytes: int
    input_reservation_bytes: int
    writable_reservation_bytes: int
    staging_name: str
    selected_test_paths: tuple[str, ...]
    validation_input_digest: str | None = None
    cgroup_relative_identity: str | None = None
    supervisor_pid: int | None = None
    supervisor_start_ticks: int | None = None
    result_code: SandboxResultCode | None = None
    receipt_id: str | None = None
    receipt_digest: str | None = None

    def __post_init__(self) -> None:
        for value in (self.transaction_id, self.sandbox_id, self.run_id, self.workspace_id, self.attempt_id):
            _uuid(value)
        for value in (self.ownership_nonce_sha256, self.sandbox_policy_digest):
            _digest(value)
        if self.recipe_id != PYTEST_RECIPE_ID or self.recipe_version != PYTEST_RECIPE_VERSION:
            raise ValueError("validation transaction recipe is unsupported")
        if not isinstance(self.phase, ValidationPhase):
            raise ValueError("validation transaction phase is invalid")
        if not 1 <= self.reservation_bytes <= MAX_SANDBOX_RESERVATION_BYTES:
            raise ValueError("validation reservation is out of bounds")
        if not 0 <= self.input_reservation_bytes <= MAX_PROJECTED_BYTES:
            raise ValueError("validation input reservation is out of bounds")
        if not 0 <= self.writable_reservation_bytes <= MAX_WRITABLE_BYTES:
            raise ValueError("validation writable reservation is out of bounds")
        if self.input_reservation_bytes + self.writable_reservation_bytes > self.reservation_bytes:
            raise ValueError("validation reservation categories are inconsistent")
        if not _ID.fullmatch(self.staging_name):
            raise ValueError("validation staging name is invalid")
        if not 1 <= len(self.selected_test_paths) <= MAX_SELECTED_TEST_FILES:
            raise ValueError("validation selected paths are out of bounds")
        for path in self.selected_test_paths:
            _relative(path, "validation selected path")
        if self.validation_input_digest is not None:
            _digest(self.validation_input_digest)
        if self.cgroup_relative_identity is not None:
            _relative(self.cgroup_relative_identity, "validation cgroup identity")
        if (self.supervisor_pid is None) != (self.supervisor_start_ticks is None):
            raise ValueError("validation supervisor identity must be complete")
        if self.supervisor_pid is not None and not 1 <= self.supervisor_pid <= MAX_PID:
            raise ValueError("validation supervisor PID is invalid")
        if self.supervisor_start_ticks is not None and self.supervisor_start_ticks < 1:
            raise ValueError("validation supervisor start identity is invalid")
        if self.receipt_id is not None:
            _uuid(self.receipt_id)
        if self.receipt_digest is not None:
            _digest(self.receipt_digest)
        if (self.receipt_id is None) != (self.receipt_digest is None):
            raise ValueError("validation receipt identity must be complete")
        if self.phase is ValidationPhase.FINALIZED and self.receipt_id is None:
            raise ValueError("finalized validation transaction requires a receipt")
        if len(canonical_json_bytes(self.to_dict())) > MAX_SANDBOX_METADATA_BYTES:
            raise ValueError("validation transaction exceeds its metadata limit")

    def to_dict(self) -> dict[str, Any]:
        return {
            "attempt_id": self.attempt_id,
            "cgroup_relative_identity": self.cgroup_relative_identity,
            "input_reservation_bytes": self.input_reservation_bytes,
            "ownership_nonce_sha256": self.ownership_nonce_sha256,
            "phase": self.phase.value,
            "receipt_digest": self.receipt_digest,
            "receipt_id": self.receipt_id,
            "recipe_id": self.recipe_id,
            "recipe_version": self.recipe_version,
            "reservation_bytes": self.reservation_bytes,
            "result_code": None if self.result_code is None else self.result_code.value,
            "run_id": self.run_id,
            "sandbox_id": self.sandbox_id,
            "sandbox_policy_digest": self.sandbox_policy_digest,
            "selected_test_paths": list(self.selected_test_paths),
            "staging_name": self.staging_name,
            "supervisor_pid": self.supervisor_pid,
            "supervisor_start_ticks": self.supervisor_start_ticks,
            "transaction_id": self.transaction_id,
            "validation_input_digest": self.validation_input_digest,
            "workspace_id": self.workspace_id,
            "writable_reservation_bytes": self.writable_reservation_bytes,
        }


@dataclass(frozen=True, slots=True)
class ValidationReceiptArchive:
    archived_count: int = 0
    cumulative_sha256: str = RECEIPT_ARCHIVE_INITIAL_HEX

    def __post_init__(self) -> None:
        if isinstance(self.archived_count, bool) or not isinstance(self.archived_count, int) or not 0 <= self.archived_count <= 2**63 - 1:
            raise ValueError("validation archive count is invalid")
        _digest(self.cumulative_sha256)

    def to_dict(self) -> dict[str, Any]:
        return {"archived_count": self.archived_count, "cumulative_sha256": self.cumulative_sha256}


@dataclass(frozen=True, slots=True)
class TrustedValidationRuntime:
    """Immutable identity for an administrator-provisioned validation runtime."""

    format_version: int
    runtime_root: str
    python_relative_path: str
    helper_relative_path: str
    pytest_relative_path: str
    expected_python_version: str
    python_sha256: str
    helper_sha256: str
    pytest_sha256: str
    runtime_policy_digest: str
    root_device: int
    root_inode: int
    root_uid: int

    def __post_init__(self) -> None:
        if self.format_version != RUNTIME_FORMAT_VERSION:
            raise ValueError("trusted runtime format is unsupported")
        root = Path(self.runtime_root)
        if not root.is_absolute() or os.path.abspath(root) != self.runtime_root:
            raise ValueError("trusted runtime root must be canonical and absolute")
        for value, name in (
            (self.python_relative_path, "python"),
            (self.helper_relative_path, "helper"),
            (self.pytest_relative_path, "pytest package"),
        ):
            _relative(value, f"trusted runtime {name}")
        if not re.fullmatch(r"3\.12(?:\.\d+)?", self.expected_python_version):
            raise ValueError("trusted runtime Python version is unsupported")
        for value in (self.python_sha256, self.helper_sha256, self.pytest_sha256, self.runtime_policy_digest):
            _digest(value)
        for value in (self.root_device, self.root_inode, self.root_uid):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError("trusted runtime identity is invalid")
        if self.runtime_policy_digest != self.compute_policy_digest():
            raise ValueError("trusted runtime policy digest is inconsistent")

    def compute_policy_digest(self) -> str:
        return hashlib.sha256(
            b"AEGIS-TRUSTED-VALIDATION-RUNTIME-V1\x00"
            + canonical_json_bytes(
                {
                    "expected_python_version": self.expected_python_version,
                    "format_version": self.format_version,
                    "helper_relative_path": self.helper_relative_path,
                    "helper_sha256": self.helper_sha256,
                    "pytest_relative_path": self.pytest_relative_path,
                    "pytest_sha256": self.pytest_sha256,
                    "python_relative_path": self.python_relative_path,
                    "python_sha256": self.python_sha256,
                    "root_device": self.root_device,
                    "root_inode": self.root_inode,
                    "root_uid": self.root_uid,
                    "runtime_root": self.runtime_root,
                }
            )
        ).hexdigest()

    def verify(self, *, forbidden_roots: tuple[Path, ...]) -> bool:
        """Revalidate without importing or executing anything from the runtime."""

        try:
            root = Path(self.runtime_root)
            if root.resolve(strict=True) != root:
                return False
            root_state = root.lstat()
            if not stat.S_ISDIR(root_state.st_mode) or root.is_symlink():
                return False
            if (root_state.st_dev, root_state.st_ino, root_state.st_uid) != (
                self.root_device, self.root_inode, self.root_uid
            ):
                return False
            if root_state.st_mode & 0o022:
                return False
            for forbidden in forbidden_roots:
                try:
                    root.relative_to(forbidden)
                    return False
                except ValueError:
                    pass
            for relative, expected, executable in (
                (self.python_relative_path, self.python_sha256, True),
                (self.helper_relative_path, self.helper_sha256, False),
                (self.pytest_relative_path, self.pytest_sha256, False),
            ):
                path = root / relative
                state = path.lstat()
                if not stat.S_ISREG(state.st_mode) or state.st_nlink != 1 or path.is_symlink():
                    return False
                if state.st_uid != root_state.st_uid or state.st_mode & 0o022:
                    return False
                if executable and not state.st_mode & stat.S_IXUSR:
                    return False
                if _file_sha256(path) != expected:
                    return False
            return True
        except (OSError, ValueError):
            return False


@dataclass(frozen=True, slots=True)
class SandboxCapabilityResult:
    available: bool
    policy_digest: str
    result_code: SandboxResultCode
    probe_digest: str
    supported_architecture: str
    missing_controls: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if type(self.available) is not bool:
            raise ValueError("sandbox availability must be boolean")
        _digest(self.policy_digest)
        _digest(self.probe_digest)
        if len(self.supported_architecture.encode()) > 32:
            raise ValueError("sandbox architecture is oversized")
        if len(self.missing_controls) > 16:
            raise ValueError("too many missing sandbox controls")
        for item in self.missing_controls:
            if not _ID.fullmatch(item):
                raise ValueError("invalid sandbox control identifier")


@dataclass(frozen=True, slots=True)
class ValidationResourceEvidence:
    duration_milliseconds: int = 0
    process_count: int = 0
    cpu_milliseconds: int = 0
    memory_peak_bytes: int = 0
    output_bytes: int = 0
    generated_files: int = 0
    generated_bytes: int = 0

    def __post_init__(self) -> None:
        bounds = (
            (self.duration_milliseconds, MAX_WALL_SECONDS * 1000),
            (self.process_count, MAX_PROCESSES),
            (self.cpu_milliseconds, MAX_CPU_SECONDS * 1000),
            (self.memory_peak_bytes, MAX_MEMORY_BYTES),
            (self.output_bytes, MAX_OUTPUT_BYTES),
            (self.generated_files, MAX_GENERATED_FILES + 1),
            (self.generated_bytes, MAX_WRITABLE_BYTES),
        )
        if any(isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= limit for value, limit in bounds):
            raise ValueError("sandbox resource evidence is out of bounds")

    def to_dict(self) -> dict[str, int]:
        return {name: getattr(self, name) for name in self.__dataclass_fields__}


@dataclass(frozen=True, slots=True)
class FinalizedValidationReceipt:
    receipt_id: str
    transaction_id: str
    recipe_id: str
    recipe_version: int
    sandbox_policy_digest: str
    validation_input_digest: str
    selected_test_paths: tuple[str, ...]
    process_charge_sequence: int
    result_code: SandboxResultCode
    exit_classification: str
    stdout_sha256: str
    stderr_sha256: str
    diagnostic_excerpt: str
    resources: ValidationResourceEvidence
    cleanup_verified: bool
    receipt_digest: str

    def __post_init__(self) -> None:
        for value in (self.receipt_id, self.transaction_id):
            _uuid(value)
        if self.recipe_id != PYTEST_RECIPE_ID or self.recipe_version != PYTEST_RECIPE_VERSION:
            raise ValueError("validation receipt recipe is unsupported")
        for value in (self.sandbox_policy_digest, self.validation_input_digest, self.stdout_sha256, self.stderr_sha256, self.receipt_digest):
            _digest(value)
        if not 0 <= self.process_charge_sequence <= 3:
            raise ValueError("validation process charge evidence is invalid")
        if len(self.selected_test_paths) > MAX_RECEIPT_PATHS:
            raise ValueError("validation receipt has too many paths")
        for path in self.selected_test_paths:
            _relative(path, "validation receipt path")
        if self.exit_classification not in {"zero", "nonzero", "signal", "not_started", "limit"}:
            raise ValueError("validation exit classification is invalid")
        if len(self.diagnostic_excerpt.encode("utf-8")) > MAX_DIAGNOSTIC_BYTES:
            raise ValueError("validation diagnostic excerpt is oversized")
        if type(self.cleanup_verified) is not bool:
            raise ValueError("cleanup verification must be boolean")
        if self.result_code is SandboxResultCode.PASSED and not self.cleanup_verified:
            raise ValueError("passed validation requires verified cleanup")
        if self.receipt_digest != self.compute_digest():
            raise ValueError("validation receipt digest is inconsistent")
        if len(canonical_json_bytes(self.to_dict())) > MAX_SANDBOX_METADATA_BYTES:
            raise ValueError("validation receipt exceeds its metadata limit")

    def payload(self) -> dict[str, Any]:
        return {
            "cleanup_verified": self.cleanup_verified,
            "diagnostic_excerpt": self.diagnostic_excerpt,
            "exit_classification": self.exit_classification,
            "process_charge_sequence": self.process_charge_sequence,
            "receipt_id": self.receipt_id,
            "recipe_id": self.recipe_id,
            "recipe_version": self.recipe_version,
            "resources": self.resources.to_dict(),
            "result_code": self.result_code.value,
            "sandbox_policy_digest": self.sandbox_policy_digest,
            "selected_test_paths": list(self.selected_test_paths),
            "stderr_sha256": self.stderr_sha256,
            "stdout_sha256": self.stdout_sha256,
            "transaction_id": self.transaction_id,
            "validation_input_digest": self.validation_input_digest,
        }

    def compute_digest(self) -> str:
        return hashlib.sha256(b"AEGIS-VALIDATION-RECEIPT-V1\x00" + canonical_json_bytes(self.payload())).hexdigest()

    def to_dict(self) -> dict[str, Any]:
        return {**self.payload(), "receipt_digest": self.receipt_digest}


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(64 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _digest(value: str) -> None:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise ValueError("expected a lowercase SHA-256 digest")


def _uuid(value: str) -> None:
    from uuid import UUID
    try:
        if str(UUID(value)) != value:
            raise ValueError
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError("expected a canonical UUID") from exc


def _relative(value: str, name: str) -> str:
    if not isinstance(value, str) or not value or len(value.encode("utf-8")) > MAX_PATH_BYTES:
        raise ValueError(f"{name} is invalid")
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or "." in path.parts or value != path.as_posix():
        raise ValueError(f"{name} is not canonical")
    if any(part.startswith(".") for part in path.parts):
        raise ValueError(f"{name} is hidden")
    return value


def validation_transaction_from_dict(raw: Any) -> ValidationTransaction:
    if not isinstance(raw, dict) or set(raw) != set(ValidationTransaction.__dataclass_fields__):
        raise ValueError("validation transaction fields are invalid")
    values = dict(raw)
    values["phase"] = ValidationPhase(values["phase"])
    values["result_code"] = (
        None if values["result_code"] is None else SandboxResultCode(values["result_code"])
    )
    values["selected_test_paths"] = tuple(values["selected_test_paths"])
    return ValidationTransaction(**values)


def finalized_receipt_from_dict(raw: Any) -> FinalizedValidationReceipt:
    if not isinstance(raw, dict) or set(raw) != set(FinalizedValidationReceipt.__dataclass_fields__):
        raise ValueError("validation receipt fields are invalid")
    values = dict(raw)
    values["selected_test_paths"] = tuple(values["selected_test_paths"])
    values["result_code"] = SandboxResultCode(values["result_code"])
    values["resources"] = ValidationResourceEvidence(**values["resources"])
    return FinalizedValidationReceipt(**values)
