#!/usr/bin/env bash

###############################################################################
# AEGIS MIGRATION 001
# Filesystem tools and resilient tool registry
###############################################################################

set -Eeuo pipefail

PROJECT_ROOT="/home/stopzodiac/Projects/Aegis"
VENV="$PROJECT_ROOT/.venv"
MIGRATIONS_DIR="$PROJECT_ROOT/migrations"
BACKUP_DIR="$PROJECT_ROOT/backups/migration_001"
FILESYSTEM_DIR="$PROJECT_ROOT/aegis/tools/filesystem"

fail() {
    echo "ERROR: $1" >&2
    exit 1
}

rollback() {
    echo
    echo "Migration failed. Restoring backups..."

    if [ -f "$BACKUP_DIR/filesystem_init.py.bak" ]; then
        cp \
            "$BACKUP_DIR/filesystem_init.py.bak" \
            "$FILESYSTEM_DIR/__init__.py"
    fi

    if [ -f "$BACKUP_DIR/registry.py.bak" ]; then
        cp \
            "$BACKUP_DIR/registry.py.bak" \
            "$PROJECT_ROOT/aegis/tools/registry.py"
    fi

    rm -f "$FILESYSTEM_DIR/list_files.py"
    rm -f "$FILESYSTEM_DIR/read_file.py"
    rm -f "$FILESYSTEM_DIR/search_files.py"

    echo "Rollback completed."
}

trap rollback ERR

echo "=============================================="
echo "AEGIS MIGRATION 001 — FILESYSTEM TOOLS"
echo "=============================================="

###############################################################################
# Validate environment
###############################################################################

echo "==> Validating project"

[ -d "$PROJECT_ROOT" ] || fail "Project not found: $PROJECT_ROOT"
[ -f "$VENV/bin/activate" ] || fail "Virtual environment not found: $VENV"
[ -f "$PROJECT_ROOT/aegis/tools/base.py" ] || \
    fail "Missing tool base: aegis/tools/base.py"

cd "$PROJECT_ROOT"

# shellcheck disable=SC1091
source "$VENV/bin/activate"

mkdir -p "$MIGRATIONS_DIR"
mkdir -p "$BACKUP_DIR"
mkdir -p "$FILESYSTEM_DIR"

###############################################################################
# Prevent accidental duplicate execution
###############################################################################

MARKER="$MIGRATIONS_DIR/.001_filesystem_tools_applied"

if [ -f "$MARKER" ]; then
    echo "Migration 001 has already been applied."
    echo
    echo "Validation:"
    python -c \
        "from aegis.tools.filesystem import ListFilesTool, ReadFileTool, SearchFilesTool; print('Filesystem imports OK')"
    exit 0
fi

###############################################################################
# Backups
###############################################################################

echo "==> Backing up affected files"

if [ -f "$FILESYSTEM_DIR/__init__.py" ]; then
    cp \
        "$FILESYSTEM_DIR/__init__.py" \
        "$BACKUP_DIR/filesystem_init.py.bak"
fi

if [ -f "$PROJECT_ROOT/aegis/tools/registry.py" ]; then
    cp \
        "$PROJECT_ROOT/aegis/tools/registry.py" \
        "$BACKUP_DIR/registry.py.bak"
fi

###############################################################################
# ListFilesTool
###############################################################################

echo "==> Creating ListFilesTool"

cat > "$FILESYSTEM_DIR/list_files.py" <<'PYTHON'
from pathlib import Path
from typing import Any

from aegis.config import PROJECT_ROOT
from aegis.tools.base import BaseTool, ToolResult


class ListFilesTool(BaseTool):
    """List files and directories inside the Aegis project."""

    name = "list_files"
    description = "List files and directories inside the Aegis project."

    def __init__(self) -> None:
        self.project_root = Path(PROJECT_ROOT).resolve()

    def _resolve_path(self, requested_path: str) -> Path:
        candidate = Path(requested_path)

        if not candidate.is_absolute():
            candidate = self.project_root / candidate

        candidate = candidate.resolve()

        try:
            candidate.relative_to(self.project_root)
        except ValueError as exc:
            raise PermissionError(
                f"Access denied outside project root: {candidate}"
            ) from exc

        return candidate

    def run(
        self,
        path: str = ".",
        max_entries: int = 200,
        **_: Any,
    ) -> ToolResult:
        try:
            target = self._resolve_path(path)

            if not target.exists():
                return ToolResult(
                    success=False,
                    output="",
                    error=f"Path does not exist: {target}",
                )

            if not target.is_dir():
                return ToolResult(
                    success=False,
                    output="",
                    error=f"Path is not a directory: {target}",
                )

            entries = sorted(
                target.iterdir(),
                key=lambda item: (
                    not item.is_dir(),
                    item.name.lower(),
                ),
            )

            output: list[str] = []

            for entry in entries[:max_entries]:
                entry_type = "DIR " if entry.is_dir() else "FILE"
                relative_path = entry.relative_to(self.project_root)

                output.append(
                    f"{entry_type}  {relative_path}"
                )

            remaining = len(entries) - max_entries

            if remaining > 0:
                output.append(
                    f"... {remaining} more entries"
                )

            return ToolResult(
                success=True,
                output="\n".join(output) or "(empty directory)",
            )

        except Exception as exc:
            return ToolResult(
                success=False,
                output="",
                error=str(exc),
            )
PYTHON

###############################################################################
# ReadFileTool
###############################################################################

echo "==> Creating ReadFileTool"

cat > "$FILESYSTEM_DIR/read_file.py" <<'PYTHON'
from pathlib import Path
from typing import Any

from aegis.config import PROJECT_ROOT
from aegis.tools.base import BaseTool, ToolResult


class ReadFileTool(BaseTool):
    """Read a text file located inside the Aegis project."""

    name = "read_file"
    description = "Read a UTF-8 text file inside the Aegis project."

    MAX_FILE_BYTES = 100_000

    def __init__(self) -> None:
        self.project_root = Path(PROJECT_ROOT).resolve()

    def _resolve_path(self, requested_path: str) -> Path:
        candidate = Path(requested_path)

        if not candidate.is_absolute():
            candidate = self.project_root / candidate

        candidate = candidate.resolve()

        try:
            candidate.relative_to(self.project_root)
        except ValueError as exc:
            raise PermissionError(
                f"Access denied outside project root: {candidate}"
            ) from exc

        return candidate

    def run(
        self,
        path: str,
        **_: Any,
    ) -> ToolResult:
        try:
            target = self._resolve_path(path)

            if not target.exists():
                return ToolResult(
                    success=False,
                    output="",
                    error=f"File does not exist: {target}",
                )

            if not target.is_file():
                return ToolResult(
                    success=False,
                    output="",
                    error=f"Path is not a file: {target}",
                )

            file_size = target.stat().st_size

            if file_size > self.MAX_FILE_BYTES:
                return ToolResult(
                    success=False,
                    output="",
                    error=(
                        f"File is too large: {file_size} bytes. "
                        f"Maximum allowed: {self.MAX_FILE_BYTES} bytes."
                    ),
                )

            content = target.read_text(
                encoding="utf-8",
                errors="replace",
            )

            return ToolResult(
                success=True,
                output=content,
            )

        except Exception as exc:
            return ToolResult(
                success=False,
                output="",
                error=str(exc),
            )
PYTHON

###############################################################################
# SearchFilesTool
###############################################################################

echo "==> Creating SearchFilesTool"

cat > "$FILESYSTEM_DIR/search_files.py" <<'PYTHON'
from pathlib import Path
from typing import Any, Iterable

from aegis.config import PROJECT_ROOT
from aegis.tools.base import BaseTool, ToolResult


class SearchFilesTool(BaseTool):
    """Search text files inside the Aegis project."""

    name = "search_files"
    description = "Search Aegis project text files for a string."

    MAX_FILE_BYTES = 100_000
    MAX_RESULTS = 100

    SKIPPED_DIRECTORIES = {
        ".git",
        ".venv",
        "__pycache__",
        "backups",
        "node_modules",
    }

    def __init__(self) -> None:
        self.project_root = Path(PROJECT_ROOT).resolve()

    def _resolve_path(self, requested_path: str) -> Path:
        candidate = Path(requested_path)

        if not candidate.is_absolute():
            candidate = self.project_root / candidate

        candidate = candidate.resolve()

        try:
            candidate.relative_to(self.project_root)
        except ValueError as exc:
            raise PermissionError(
                f"Access denied outside project root: {candidate}"
            ) from exc

        return candidate

    def _iter_files(self, target: Path) -> Iterable[Path]:
        if target.is_file():
            yield target
            return

        for candidate in target.rglob("*"):
            if not candidate.is_file():
                continue

            relative_parts = candidate.relative_to(
                self.project_root
            ).parts

            if any(
                part in self.SKIPPED_DIRECTORIES
                for part in relative_parts
            ):
                continue

            yield candidate

    def run(
        self,
        query: str,
        path: str = ".",
        **_: Any,
    ) -> ToolResult:
        if not query.strip():
            return ToolResult(
                success=False,
                output="",
                error="Search query cannot be empty.",
            )

        try:
            target = self._resolve_path(path)

            if not target.exists():
                return ToolResult(
                    success=False,
                    output="",
                    error=f"Path does not exist: {target}",
                )

            normalized_query = query.lower()
            matches: list[str] = []

            for file_path in self._iter_files(target):
                try:
                    if file_path.stat().st_size > self.MAX_FILE_BYTES:
                        continue

                    lines = file_path.read_text(
                        encoding="utf-8",
                        errors="ignore",
                    ).splitlines()

                except OSError:
                    continue

                for line_number, line in enumerate(
                    lines,
                    start=1,
                ):
                    if normalized_query not in line.lower():
                        continue

                    relative_path = file_path.relative_to(
                        self.project_root
                    )

                    matches.append(
                        f"{relative_path}:{line_number}: "
                        f"{line.strip()}"
                    )

                    if len(matches) >= self.MAX_RESULTS:
                        return ToolResult(
                            success=True,
                            output="\n".join(matches),
                        )

            return ToolResult(
                success=True,
                output="\n".join(matches) or "No matches found.",
            )

        except Exception as exc:
            return ToolResult(
                success=False,
                output="",
                error=str(exc),
            )
PYTHON

###############################################################################
# Filesystem package exports
###############################################################################

echo "==> Updating filesystem package exports"

cat > "$FILESYSTEM_DIR/__init__.py" <<'PYTHON'
from aegis.tools.filesystem.list_files import ListFilesTool
from aegis.tools.filesystem.read_file import ReadFileTool
from aegis.tools.filesystem.search_files import SearchFilesTool

__all__ = [
    "ListFilesTool",
    "ReadFileTool",
    "SearchFilesTool",
]
PYTHON

###############################################################################
# Resilient registry
###############################################################################

echo "==> Updating tool registry"

cat > "$PROJECT_ROOT/aegis/tools/registry.py" <<'PYTHON'
from typing import Any

from aegis.tools.base import BaseTool, ToolResult
from aegis.tools.filesystem import (
    ListFilesTool,
    ReadFileTool,
    SearchFilesTool,
)


def _load_optional_terminal_tool() -> BaseTool | None:
    try:
        from aegis.tools.terminal import TerminalTool
    except (ImportError, AttributeError):
        return None

    try:
        return TerminalTool()
    except Exception:
        return None


class ToolRegistry:
    """Store and execute registered Aegis tools."""

    def __init__(self) -> None:
        tools: list[BaseTool] = [
            ListFilesTool(),
            ReadFileTool(),
            SearchFilesTool(),
        ]

        terminal_tool = _load_optional_terminal_tool()

        if terminal_tool is not None:
            tools.append(terminal_tool)

        self._tools: dict[str, BaseTool] = {
            tool.name: tool
            for tool in tools
        }

    def names(self) -> list[str]:
        return sorted(self._tools)

    def descriptions(self) -> dict[str, str]:
        return {
            name: tool.description
            for name, tool in sorted(self._tools.items())
        }

    def execute(
        self,
        name: str,
        **kwargs: Any,
    ) -> ToolResult:
        tool = self._tools.get(name)

        if tool is None:
            return ToolResult(
                success=False,
                output="",
                error=f"Unknown or unavailable tool: {name}",
            )

        return tool.run(**kwargs)


tool_registry = ToolRegistry()
PYTHON

###############################################################################
# Validation
###############################################################################

echo "==> Compiling source"

python -m compileall -q aegis

echo "==> Validating imports"

python <<'PYTHON'
from aegis.tools.filesystem import (
    ListFilesTool,
    ReadFileTool,
    SearchFilesTool,
)
from aegis.tools.registry import tool_registry

assert ListFilesTool().name == "list_files"
assert ReadFileTool().name == "read_file"
assert SearchFilesTool().name == "search_files"

required = {
    "list_files",
    "read_file",
    "search_files",
}

missing = required.difference(tool_registry.names())

if missing:
    raise RuntimeError(
        f"Missing registered tools: {sorted(missing)}"
    )

print("Filesystem imports and registry are valid.")
print("Registered tools:", ", ".join(tool_registry.names()))
PYTHON

echo "==> Testing filesystem tools"

python <<'PYTHON'
from aegis.tools.registry import tool_registry

list_result = tool_registry.execute(
    "list_files",
    path="aegis",
)

assert list_result.success, list_result.error
assert "tools" in list_result.output

read_result = tool_registry.execute(
    "read_file",
    path="aegis/config.py",
)

assert read_result.success, read_result.error
assert "PROJECT_ROOT" in read_result.output

search_result = tool_registry.execute(
    "search_files",
    query="PROJECT_ROOT",
    path="aegis",
)

assert search_result.success, search_result.error
assert "config.py" in search_result.output

escape_result = tool_registry.execute(
    "read_file",
    path="/etc/passwd",
)

assert not escape_result.success
assert "outside project root" in (
    escape_result.error or ""
).lower()

print("Filesystem tool tests passed.")
PYTHON

###############################################################################
# Reinstall and CLI validation
###############################################################################

echo "==> Reinstalling Aegis"

python -m pip install -e . >/dev/null

echo "==> Validating CLI"

aegis version >/dev/null
aegis tools list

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
        aegis/tools/filesystem \
        aegis/tools/registry.py \
        migrations/001_filesystem_tools.sh

    if git diff --cached --quiet; then
        echo "No Git changes to commit."
    else
        if git config user.email >/dev/null 2>&1 && \
           git config user.name >/dev/null 2>&1; then

            git commit \
                -m "Add safe filesystem tools" \
                >/dev/null

            echo "Git checkpoint created."
        else
            echo "Git identity is not configured."
            echo "Changes were staged but not committed."
        fi
    fi
else
    echo "Git repository not detected; checkpoint skipped."
fi

echo
echo "=============================================="
echo "MIGRATION 001 COMPLETED SUCCESSFULLY"
echo "=============================================="
echo
echo "Test commands:"
echo
echo "  aegis tools list"
echo "  aegis tools files aegis"
echo "  aegis tools read aegis/config.py"
echo "  aegis tools search PROJECT_ROOT --path aegis"
echo
echo "Security test:"
echo
echo "  aegis tools read /etc/passwd"
echo
echo "The final command must be denied."
