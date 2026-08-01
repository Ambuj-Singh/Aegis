from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class FileInfo:
    path: Path
    relative_path: Path
    extension: str
    language: str | None
    size_bytes: int


@dataclass
class ProjectInfo:
    root: Path
    name: str

    languages: list[str] = field(default_factory=list)
    frameworks: list[str] = field(default_factory=list)
    files: list[FileInfo] = field(default_factory=list)

    total_files: int = 0
    total_dirs: int = 0
    size_bytes: int = 0
    ignored_entries: int = 0

    is_git_repository: bool = False

    @property
    def size_megabytes(self) -> float:
        return round(
            self.size_bytes / 1024 / 1024,
            2,
        )
