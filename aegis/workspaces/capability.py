"""WorkspaceService-issued capability for one production iteration."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from aegis.workspaces.service import WorkspaceService


_ISSUER = object()


@dataclass(frozen=True, slots=True)
class CapabilityFile:
    relative_path: str
    size: int


@dataclass(frozen=True, slots=True)
class CapabilityListing:
    files: tuple[CapabilityFile, ...]
    omitted_excluded: int
    omitted_hidden: int
    omitted_non_regular: int
    truncated: bool


@dataclass(frozen=True, slots=True)
class WorkspaceChange:
    path: str
    operation: str
    content: bytes | None
    expected_preimage_sha256: str | None


@dataclass(frozen=True, slots=True)
class ApplicationResult:
    transaction_id: str
    logical_written_bytes: int
    physical_written_bytes: int
    resulting_tree_fingerprint: str


class WorkspaceRootCapability:
    """Opaque binding; every operation rechecks durable lease state."""

    __slots__ = (
        "__service", "__workspace_id", "__run_id", "__revision", "__lease_id",
        "__owner_id", "__lease_expiry", "__baseline_fingerprint",
        "__policy_digest", "__attempt_id", "__baseline_checkpoint_id",
    )

    def __init__(
        self,
        issuer: object,
        service: "WorkspaceService",
        *,
        workspace_id: str,
        run_id: str,
        revision: int,
        lease_id: str,
        owner_id: str,
        lease_expiry: str,
        baseline_fingerprint: str,
        policy_digest: str,
        attempt_id: str,
        baseline_checkpoint_id: str,
    ) -> None:
        if issuer is not _ISSUER:
            raise TypeError("workspace capabilities are issued only by WorkspaceService")
        self.__service = service
        self.__workspace_id = workspace_id
        self.__run_id = run_id
        self.__revision = revision
        self.__lease_id = lease_id
        self.__owner_id = owner_id
        self.__lease_expiry = lease_expiry
        self.__baseline_fingerprint = baseline_fingerprint
        self.__policy_digest = policy_digest
        self.__attempt_id = attempt_id
        self.__baseline_checkpoint_id = baseline_checkpoint_id

    def list_files(self, *, maximum: int) -> CapabilityListing:
        return self.__service.capability_list_files(self, maximum=maximum)

    def read_text(self, relative_path: str, *, maximum_bytes: int) -> tuple[str, bool, str]:
        return self.__service.capability_read_text(
            self,
            relative_path,
            maximum_bytes=maximum_bytes,
        )

    def inspect_target(self, relative_path: str, operation: str) -> tuple[bool, str | None, int]:
        return self.__service.capability_inspect_target(self, relative_path, operation)

    def apply(
        self,
        changes: tuple[WorkspaceChange, ...],
        *,
        proposal_digest: str,
    ) -> ApplicationResult:
        result, revision = self.__service.capability_apply(
            self,
            changes,
            proposal_digest=proposal_digest,
        )
        self.__revision = revision
        return result

    def rollback(self) -> None:
        revision = self.__service.capability_rollback(self)
        self.__revision = revision

    def validate_python_syntax(
        self,
        files: tuple[tuple[str, bytes], ...],
        *,
        timeout_seconds: int,
    ) -> tuple[str, int, bool]:
        return self.__service.capability_validate_python_syntax(
            self,
            files,
            timeout_seconds=timeout_seconds,
        )

    # WorkspaceService alone uses this complete binding.
    def _binding(self) -> tuple[object, ...]:
        return (
            self.__workspace_id,
            self.__run_id,
            self.__revision,
            self.__lease_id,
            self.__owner_id,
            self.__lease_expiry,
            self.__baseline_fingerprint,
            self.__policy_digest,
            self.__attempt_id,
            self.__baseline_checkpoint_id,
        )

    def _advance_revision(self, revision: int) -> None:
        """Workspace-owned services use this after an authorized CAS sequence."""
        self.__revision = revision


def _issue(service: "WorkspaceService", **values: object) -> WorkspaceRootCapability:
    return WorkspaceRootCapability(_ISSUER, service, **values)  # type: ignore[arg-type]
