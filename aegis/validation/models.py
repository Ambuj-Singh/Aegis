from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


DEFAULT_MAX_VALIDATION_COMMANDS = 10
DEFAULT_VALIDATION_TIMEOUT_SECONDS = 120
DEFAULT_MAX_VALIDATION_OUTPUT_BYTES = 100_000


@dataclass(frozen=True, slots=True)
class ValidationLimits:
    max_commands: int = DEFAULT_MAX_VALIDATION_COMMANDS
    timeout_seconds: int = DEFAULT_VALIDATION_TIMEOUT_SECONDS
    max_output_bytes: int = DEFAULT_MAX_VALIDATION_OUTPUT_BYTES

    def __post_init__(self) -> None:
        if self.max_commands < 1:
            raise ValueError("max_commands must be a positive integer.")
        if self.timeout_seconds < 1:
            raise ValueError("timeout_seconds must be a positive integer.")
        if self.max_output_bytes < 1:
            raise ValueError("max_output_bytes must be a positive integer.")


@dataclass(frozen=True, slots=True)
class ExecutableIdentity:
    path: Path
    device: int
    inode: int
    size: int
    mtime_ns: int
    sha256: str


@dataclass(frozen=True, slots=True)
class CommandClassification:
    index: int
    command: str
    argv: tuple[str, ...]
    allowed: bool
    reason: str
    executable: ExecutableIdentity | None = None
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ValidationCommandResult:
    command: str
    classification: str
    status: str
    started_at_utc: str | None = None
    duration_seconds: float = 0.0
    exit_code: int | None = None
    timed_out: bool = False
    stdout: str = ""
    stderr: str = ""
    stdout_truncated: bool = False
    stderr_truncated: bool = False
    message: str = ""
    resolved_executable: str | None = None
    actual_argv: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ValidationRunResult:
    status: str
    results: tuple[ValidationCommandResult, ...]
    not_executed: tuple[str, ...] = ()
