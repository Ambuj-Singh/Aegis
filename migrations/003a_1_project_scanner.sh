#!/usr/bin/env bash

###############################################################################
# AEGIS MIGRATION 003A-1
# Project Intelligence Core — Project Scanner
###############################################################################

set -Eeuo pipefail

PROJECT_ROOT="/home/stopzodiac/Projects/Aegis"
VENV="$PROJECT_ROOT/.venv"
MIGRATION_DIR="$PROJECT_ROOT/migrations"
BACKUP_DIR="$PROJECT_ROOT/backups/migration_003a_1"
PACKAGE_DIR="$PROJECT_ROOT/aegis/project"
MARKER="$MIGRATION_DIR/.003a_1_project_scanner_applied"

fail() {
    echo "ERROR: $1" >&2
    exit 1
}

rollback() {
    echo
    echo "Migration failed. Restoring previous files..."

    for filename in \
        __init__.py \
        models.py \
        ignore.py \
        scanner.py \
        summary.py
    do
        backup="$BACKUP_DIR/${filename}.bak"
        target="$PACKAGE_DIR/$filename"

        if [ -f "$backup" ]; then
            cp "$backup" "$target"
        else
            rm -f "$target"
        fi
    done

    echo "Rollback complete."
}

trap rollback ERR

echo "=================================================="
echo "AEGIS MIGRATION 003A-1 — PROJECT SCANNER"
echo "=================================================="

###############################################################################
# Environment
###############################################################################

echo "==> Validating project"

[ -d "$PROJECT_ROOT" ] || fail "Project not found: $PROJECT_ROOT"
[ -f "$VENV/bin/activate" ] || fail "Virtual environment missing: $VENV"

cd "$PROJECT_ROOT"

# shellcheck disable=SC1091
source "$VENV/bin/activate"

echo "Active Python:"
which python

mkdir -p "$MIGRATION_DIR"
mkdir -p "$BACKUP_DIR"
mkdir -p "$PACKAGE_DIR"

###############################################################################
# Repeat execution
###############################################################################

if [ -f "$MARKER" ]; then
    echo "Migration 003A-1 has already been applied."
    echo "Running validation only..."

    python - <<'PYTHON'
from pathlib import Path

from aegis.project import ProjectScanner

info = ProjectScanner().scan(
    Path("/home/stopzodiac/Projects/Aegis")
)

print(f"Project: {info.name}")
print(f"Files: {info.total_files}")
print(f"Directories: {info.total_dirs}")
print(f"Languages: {', '.join(info.languages) or 'Unknown'}")
PYTHON

    exit 0
fi

###############################################################################
# Backup existing files
###############################################################################

echo "==> Backing up affected files"

for filename in \
    __init__.py \
    models.py \
    ignore.py \
    scanner.py \
    summary.py
do
    target="$PACKAGE_DIR/$filename"

    if [ -f "$target" ]; then
        cp "$target" "$BACKUP_DIR/${filename}.bak"
    fi
done

###############################################################################
# Data models
###############################################################################

echo "==> Writing models.py"

cat > "$PACKAGE_DIR/models.py" <<'PYTHON'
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
PYTHON

###############################################################################
# Ignore rules
###############################################################################

echo "==> Writing ignore.py"

cat > "$PACKAGE_DIR/ignore.py" <<'PYTHON'
DEFAULT_IGNORED_NAMES: frozenset[str] = frozenset(
    {
        ".git",
        ".gradle",
        ".idea",
        ".mypy_cache",
        ".next",
        ".pytest_cache",
        ".ruff_cache",
        ".venv",
        ".vscode",
        "__pycache__",
        "backups",
        "build",
        "cache",
        "dist",
        "node_modules",
        "target",
        "venv",
    }
)


DEFAULT_IGNORED_SUFFIXES: frozenset[str] = frozenset(
    {
        ".class",
        ".dex",
        ".jar",
        ".o",
        ".obj",
        ".pyc",
        ".so",
    }
)


def should_ignore_name(name: str) -> bool:
    return name in DEFAULT_IGNORED_NAMES


def should_ignore_suffix(suffix: str) -> bool:
    return suffix.lower() in DEFAULT_IGNORED_SUFFIXES
PYTHON

###############################################################################
# Scanner
###############################################################################

echo "==> Writing scanner.py"

cat > "$PACKAGE_DIR/scanner.py" <<'PYTHON'
from pathlib import Path

from aegis.project.ignore import (
    should_ignore_name,
    should_ignore_suffix,
)
from aegis.project.models import FileInfo, ProjectInfo


LANGUAGE_BY_EXTENSION: dict[str, str] = {
    ".bash": "Shell",
    ".c": "C",
    ".cc": "C++",
    ".cpp": "C++",
    ".cs": "C#",
    ".css": "CSS",
    ".dart": "Dart",
    ".go": "Go",
    ".h": "C/C++ Header",
    ".hpp": "C++ Header",
    ".html": "HTML",
    ".java": "Java",
    ".js": "JavaScript",
    ".json": "JSON",
    ".jsx": "React JSX",
    ".kt": "Kotlin",
    ".kts": "Kotlin Script",
    ".md": "Markdown",
    ".php": "PHP",
    ".py": "Python",
    ".rb": "Ruby",
    ".rs": "Rust",
    ".sh": "Shell",
    ".sql": "SQL",
    ".swift": "Swift",
    ".toml": "TOML",
    ".ts": "TypeScript",
    ".tsx": "React TSX",
    ".xml": "XML",
    ".yaml": "YAML",
    ".yml": "YAML",
}


FRAMEWORK_MARKERS: dict[str, tuple[str, ...]] = {
    "Android": (
        "AndroidManifest.xml",
    ),
    "Docker": (
        "Dockerfile",
        "docker-compose.yml",
        "docker-compose.yaml",
    ),
    "FastAPI/Python": (
        "requirements.txt",
        "pyproject.toml",
    ),
    "Flutter": (
        "pubspec.yaml",
    ),
    "Gradle": (
        "build.gradle",
        "build.gradle.kts",
        "settings.gradle",
        "settings.gradle.kts",
    ),
    "Maven": (
        "pom.xml",
    ),
    "Node.js": (
        "package.json",
    ),
    "React/Vite": (
        "vite.config.js",
        "vite.config.ts",
    ),
    "Rust": (
        "Cargo.toml",
    ),
}


class ProjectScanner:
    def scan(
        self,
        root: str | Path,
    ) -> ProjectInfo:
        project_root = Path(root).expanduser().resolve()

        if not project_root.exists():
            raise FileNotFoundError(
                f"Project path does not exist: {project_root}"
            )

        if not project_root.is_dir():
            raise NotADirectoryError(
                f"Project path is not a directory: {project_root}"
            )

        project = ProjectInfo(
            root=project_root,
            name=project_root.name,
            is_git_repository=(
                project_root / ".git"
            ).is_dir(),
        )

        detected_languages: set[str] = set()
        detected_frameworks: set[str] = set()

        self._scan_directory(
            directory=project_root,
            project=project,
            detected_languages=detected_languages,
            detected_frameworks=detected_frameworks,
        )

        project.languages = sorted(detected_languages)
        project.frameworks = sorted(detected_frameworks)

        return project

    def _scan_directory(
        self,
        directory: Path,
        project: ProjectInfo,
        detected_languages: set[str],
        detected_frameworks: set[str],
    ) -> None:
        try:
            entries = sorted(
                directory.iterdir(),
                key=lambda path: path.name.lower(),
            )
        except PermissionError:
            project.ignored_entries += 1
            return
        except OSError:
            project.ignored_entries += 1
            return

        for entry in entries:
            if should_ignore_name(entry.name):
                project.ignored_entries += 1
                continue

            if entry.is_symlink():
                project.ignored_entries += 1
                continue

            if entry.is_dir():
                project.total_dirs += 1

                self._scan_directory(
                    directory=entry,
                    project=project,
                    detected_languages=detected_languages,
                    detected_frameworks=detected_frameworks,
                )

                continue

            if not entry.is_file():
                project.ignored_entries += 1
                continue

            suffix = entry.suffix.lower()

            if should_ignore_suffix(suffix):
                project.ignored_entries += 1
                continue

            try:
                size_bytes = entry.stat().st_size
            except OSError:
                project.ignored_entries += 1
                continue

            language = LANGUAGE_BY_EXTENSION.get(suffix)

            if language:
                detected_languages.add(language)

            self._detect_frameworks(
                filename=entry.name,
                detected_frameworks=detected_frameworks,
            )

            project.files.append(
                FileInfo(
                    path=entry,
                    relative_path=entry.relative_to(
                        project.root
                    ),
                    extension=suffix,
                    language=language,
                    size_bytes=size_bytes,
                )
            )

            project.total_files += 1
            project.size_bytes += size_bytes

    @staticmethod
    def _detect_frameworks(
        filename: str,
        detected_frameworks: set[str],
    ) -> None:
        for framework, markers in FRAMEWORK_MARKERS.items():
            if filename in markers:
                detected_frameworks.add(framework)
PYTHON

###############################################################################
# Summary formatter
###############################################################################

echo "==> Writing summary.py"

cat > "$PACKAGE_DIR/summary.py" <<'PYTHON'
from collections import Counter

from aegis.project.models import ProjectInfo


def format_project_summary(
    project: ProjectInfo,
) -> str:
    language_counts = Counter(
        file.language
        for file in project.files
        if file.language
    )

    lines: list[str] = [
        f"Project     : {project.name}",
        f"Root        : {project.root}",
        (
            "Git         : "
            f"{'Yes' if project.is_git_repository else 'No'}"
        ),
        f"Files       : {project.total_files}",
        f"Directories : {project.total_dirs}",
        f"Ignored     : {project.ignored_entries}",
        f"Size        : {project.size_megabytes} MB",
        "",
        "Languages:",
    ]

    if language_counts:
        for language, count in language_counts.most_common():
            lines.append(
                f"  {language:<18} {count}"
            )
    else:
        lines.append("  Unknown")

    lines.extend(
        [
            "",
            "Frameworks:",
        ]
    )

    if project.frameworks:
        for framework in project.frameworks:
            lines.append(f"  {framework}")
    else:
        lines.append("  Unknown")

    return "\n".join(lines)
PYTHON

###############################################################################
# Package exports
###############################################################################

echo "==> Writing package exports"

cat > "$PACKAGE_DIR/__init__.py" <<'PYTHON'
from aegis.project.models import FileInfo, ProjectInfo
from aegis.project.scanner import ProjectScanner
from aegis.project.summary import format_project_summary

__all__ = [
    "FileInfo",
    "ProjectInfo",
    "ProjectScanner",
    "format_project_summary",
]
PYTHON

###############################################################################
# Validation
###############################################################################

echo "==> Compiling project package"

python -m compileall -q aegis/project

echo "==> Testing project scanner"

python - <<'PYTHON'
from pathlib import Path

from aegis.project import (
    ProjectScanner,
    format_project_summary,
)

root = Path("/home/stopzodiac/Projects/Aegis")

scanner = ProjectScanner()
project = scanner.scan(root)

assert project.name == "Aegis"
assert project.total_files > 0
assert project.total_dirs > 0
assert any(
    file.relative_path.as_posix() == "pyproject.toml"
    for file in project.files
)

summary = format_project_summary(project)

assert "Project" in summary
assert "Languages" in summary
assert "Frameworks" in summary

print(summary)
print()
print("Project scanner validation passed.")
PYTHON

###############################################################################
# Mark migration applied
###############################################################################

date --iso-8601=seconds > "$MARKER"

trap - ERR

###############################################################################
# Git checkpoint
###############################################################################

echo "==> Creating Git checkpoint"

if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    git add \
        aegis/project \
        migrations/003a_1_project_scanner.sh

    if git diff --cached --quiet; then
        echo "No Git changes to commit."
    elif git config user.email >/dev/null 2>&1 && \
         git config user.name >/dev/null 2>&1; then

        git commit \
            -m "Add project scanner core" \
            >/dev/null

        echo "Git checkpoint created."
    else
        echo "Git identity not configured."
        echo "Changes staged but not committed."
    fi
fi

echo
echo "=================================================="
echo "MIGRATION 003A-1 COMPLETED SUCCESSFULLY"
echo "=================================================="
echo
echo "Project scanner package:"
echo "  aegis/project/"
echo
echo "Next:"
echo "  Migration 003A-2 will persist scan results in SQLite."
