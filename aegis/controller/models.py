"""Typed, bounded contracts for synchronous controller coordination."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
import os
from pathlib import Path
from typing import Any

from aegis.runs.models import (
    ApprovalAction,
    BlockReason,
    CriterionEvaluation,
    FailureCode,
    NextActionRequirements,
    RunValidationError,
)
from aegis.runs.store import canonical_json_bytes
from aegis.workspaces.snapshot import validate_relative_path


MAX_ITERATIONS_PER_INVOCATION = 8
MAX_ITERATION_RESULT_BYTES = 16 * 1024
MAX_SEMANTIC_OBSERVATIONS = 64
MAX_RECOVERY_ATTEMPTS_PER_INVOCATION = 2
MAX_RECONCILIATION_OPERATIONS_PER_INVOCATION = 8


class ControllerOutcomeCode(StrEnum):
    COMPLETED = "completed"
    LEASE_CONFLICT = "lease_conflict"
    STALE_REVISION = "stale_revision"
    INVALID_WORKSPACE_BINDING = "invalid_workspace_binding"
    WORKSPACE_RECOVERY_REQUIRED = "workspace_recovery_required"
    CHECKPOINT_CAPACITY_EXHAUSTED = "checkpoint_capacity_exhausted"
    CHECKPOINT_INTEGRITY_FAILURE = "checkpoint_integrity_failure"
    UNCOMMITTED_WORKSPACE_CHANGE = "uncommitted_workspace_change"
    WORKER_FAILURE = "worker_failure"
    WORKER_CONTRACT_VIOLATION = "worker_contract_violation"
    BUDGET_EXHAUSTED = "budget_exhausted"
    PAUSE_REQUESTED = "pause_requested"
    STOP_REQUESTED = "stop_requested"
    APPROVAL_REQUIRED = "approval_required"
    RUN_TERMINAL = "run_terminal"
    RECONCILIATION_FAILED = "reconciliation_failed"


@dataclass(frozen=True)
class IterationResult:
    criterion_evaluations: tuple[CriterionEvaluation, ...] = ()
    completed_required_criterion_ids: tuple[str, ...] | None = None
    remaining_required_criterion_ids: tuple[str, ...] | None = None
    monotonic_progress_counters: tuple[tuple[str, int], ...] | None = None
    model_calls: int = 0
    execution_actions: int = 0
    declared_written_bytes: int = 0
    unrecoverable_failure_code: FailureCode | None = None
    blocking_reason: BlockReason | None = None
    next_action_requirements: NextActionRequirements | None = None
    goal_complete: bool = False

    def __post_init__(self) -> None:
        for name in ("criterion_evaluations",):
            if type(getattr(self, name)) is not tuple:
                raise RunValidationError(f"iteration result {name} must be an immutable tuple")
        for name in (
            "completed_required_criterion_ids",
            "remaining_required_criterion_ids",
            "monotonic_progress_counters",
        ):
            value = getattr(self, name)
            if value is not None and type(value) is not tuple:
                raise RunValidationError(f"iteration result {name} must be an immutable tuple")
        for value, name, maximum in (
            (self.model_calls, "model calls", 5000),
            (self.execution_actions, "execution actions", 1000),
            (self.declared_written_bytes, "declared written bytes", 1_073_741_824),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= maximum:
                raise RunValidationError(f"iteration result {name} is out of bounds")
        observations = len(self.criterion_evaluations)
        observations += len(self.monotonic_progress_counters or ())
        observations += len(self.completed_required_criterion_ids or ())
        observations += len(self.remaining_required_criterion_ids or ())
        if observations > MAX_SEMANTIC_OBSERVATIONS:
            raise RunValidationError("iteration result has too many semantic observations")
        if self.unrecoverable_failure_code is not None and not isinstance(
            self.unrecoverable_failure_code, FailureCode
        ):
            raise RunValidationError("iteration failure code must be fixed")
        if self.blocking_reason is not None and not isinstance(self.blocking_reason, BlockReason):
            raise RunValidationError("iteration blocking reason must be fixed")
        if self.unrecoverable_failure_code is not None and self.blocking_reason is not None:
            raise RunValidationError("iteration cannot be failed and blocked")
        if self.next_action_requirements is not None and not isinstance(
            self.next_action_requirements, NextActionRequirements
        ):
            raise RunValidationError("iteration next-action requirements must be typed")
        if not isinstance(self.goal_complete, bool):
            raise RunValidationError("iteration goal-complete flag must be boolean")
        if len(canonical_json_bytes(self.to_dict())) > MAX_ITERATION_RESULT_BYTES:
            raise RunValidationError("serialized iteration result exceeds its fixed limit")

    def to_dict(self) -> dict[str, Any]:
        return {
            "blocking_reason": self.blocking_reason.value if self.blocking_reason else None,
            "completed_required_criterion_ids": (
                list(self.completed_required_criterion_ids)
                if self.completed_required_criterion_ids is not None
                else None
            ),
            "criterion_evaluations": [item.to_dict() for item in self.criterion_evaluations],
            "declared_written_bytes": self.declared_written_bytes,
            "execution_actions": self.execution_actions,
            "goal_complete": self.goal_complete,
            "model_calls": self.model_calls,
            "monotonic_progress_counters": (
                dict(self.monotonic_progress_counters)
                if self.monotonic_progress_counters is not None
                else None
            ),
            "next_action_requirements": (
                self.next_action_requirements.to_dict()
                if self.next_action_requirements is not None
                else None
            ),
            "remaining_required_criterion_ids": (
                list(self.remaining_required_criterion_ids)
                if self.remaining_required_criterion_ids is not None
                else None
            ),
            "unrecoverable_failure_code": (
                self.unrecoverable_failure_code.value
                if self.unrecoverable_failure_code
                else None
            ),
        }


class TestWorkspaceRootCapability:
    """A controller-created capability for contained test-worker file mutation."""

    __test__ = False

    __slots__ = ("__root",)

    def __init__(self, root: Path) -> None:
        self.__root = root

    def _target(self, relative_path: str) -> Path:
        validate_relative_path(relative_path)
        target = self.__root.joinpath(*Path(relative_path).parts)
        current = self.__root
        for part in Path(relative_path).parts[:-1]:
            current = current / part
            if current.is_symlink():
                raise RunValidationError("workspace capability rejects symlink ancestors")
        if target.is_symlink():
            raise RunValidationError("workspace capability rejects symlink targets")
        return target

    def read_bytes(self, relative_path: str) -> bytes:
        target = self._target(relative_path)
        descriptor = os.open(target, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        try:
            return os.read(descriptor, 16 * 1024 * 1024 + 1)
        finally:
            os.close(descriptor)

    def write_bytes(self, relative_path: str, content: bytes) -> None:
        if not isinstance(content, bytes) or len(content) > 16 * 1024 * 1024:
            raise RunValidationError("workspace capability content is invalid or oversized")
        target = self._target(relative_path)
        if not target.parent.is_dir():
            raise RunValidationError("workspace capability parent does not exist")
        descriptor = os.open(
            target,
            os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        try:
            view = memoryview(content)
            while view:
                written = os.write(descriptor, view)
                view = view[written:]
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    def write_text(self, relative_path: str, content: str) -> None:
        if not isinstance(content, str):
            raise RunValidationError("workspace capability text must be a string")
        self.write_bytes(relative_path, content.encode("utf-8"))


@dataclass(frozen=True)
class ControllerOutcome:
    code: ControllerOutcomeCode
    invocation_id: str
    iterations_started: int
    iterations_committed: int
    run_revision: int
    workspace_revision: int
    worker_outcome_code: str | None = None
    approval_action: ApprovalAction | None = None
