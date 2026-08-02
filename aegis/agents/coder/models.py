from dataclasses import dataclass, field
from pathlib import Path


DEFAULT_MAX_CHANGES = 10
DEFAULT_MAX_CONTENT_BYTES = 50_000
DEFAULT_MAX_TOTAL_CONTENT_BYTES = 200_000
DEFAULT_MAX_PATCH_BYTES = 50_000
DEFAULT_MAX_TOTAL_PATCH_BYTES = 500_000
DEFAULT_MAX_RESPONSE_BYTES = 200_000
DEFAULT_MAX_VALIDATION_COMMANDS = 10
DEFAULT_MAX_RISKS = 20


@dataclass(frozen=True, slots=True)
class CoderLimits:
    max_changes: int = DEFAULT_MAX_CHANGES
    max_content_bytes: int = DEFAULT_MAX_CONTENT_BYTES
    max_total_content_bytes: int = DEFAULT_MAX_TOTAL_CONTENT_BYTES
    max_patch_bytes: int = DEFAULT_MAX_PATCH_BYTES
    max_total_patch_bytes: int = DEFAULT_MAX_TOTAL_PATCH_BYTES
    max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES
    max_validation_commands: int = DEFAULT_MAX_VALIDATION_COMMANDS
    max_risks: int = DEFAULT_MAX_RISKS

    def __post_init__(self) -> None:
        for name in (
            "max_changes",
            "max_content_bytes",
            "max_total_content_bytes",
            "max_patch_bytes",
            "max_total_patch_bytes",
            "max_response_bytes",
            "max_validation_commands",
            "max_risks",
        ):
            if getattr(self, name) < 1:
                raise ValueError(f"{name} must be a positive integer.")


@dataclass(frozen=True, slots=True)
class ExpectedFileState:
    resolved_path: Path
    exists: bool
    file_type: str
    size: int | None = None
    mtime_ns: int | None = None
    sha256: str | None = None
    device: int | None = None
    inode: int | None = None


@dataclass(frozen=True, slots=True)
class PatchChange:
    path: str
    operation: str
    reason: str
    patch: str
    expected_state: ExpectedFileState | None = None
    hunk_counts_canonicalized: bool = False


@dataclass(frozen=True, slots=True)
class PatchProposal:
    summary: str
    changes: tuple[PatchChange, ...]
    validation_commands: tuple[str, ...] = field(default_factory=tuple)
    risks: tuple[str, ...] = field(default_factory=tuple)
    validation_version: int = 0
