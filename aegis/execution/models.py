from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from aegis.agents.coder.models import ExpectedFileState, PatchChange, PatchProposal


@dataclass(frozen=True, slots=True)
class FilePreimage:
    data: bytes
    mode: int
    atime_ns: int
    mtime_ns: int
    state: ExpectedFileState


@dataclass(frozen=True, slots=True)
class PreparedChange:
    change: PatchChange
    target: Path
    preimage: FilePreimage | None
    output: bytes | None


@dataclass(frozen=True, slots=True)
class ExecutionPreview:
    proposal: PatchProposal
    project_root: Path
    changes: tuple[PreparedChange, ...]

    @property
    def created_files(self) -> tuple[str, ...]:
        return tuple(
            item.change.path
            for item in self.changes
            if item.change.operation == "create"
        )

    @property
    def modified_files(self) -> tuple[str, ...]:
        return tuple(
            item.change.path
            for item in self.changes
            if item.change.operation == "modify"
        )

    @property
    def deleted_files(self) -> tuple[str, ...]:
        return tuple(
            item.change.path
            for item in self.changes
            if item.change.operation == "delete"
        )


@dataclass(frozen=True, slots=True)
class RollbackOutcome:
    attempted: bool
    succeeded: bool
    errors: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ExecutionResult:
    status: str
    created_files: tuple[str, ...] = ()
    modified_files: tuple[str, ...] = ()
    deleted_files: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    rollback: RollbackOutcome = field(
        default_factory=lambda: RollbackOutcome(False, True)
    )
    error: str | None = None

