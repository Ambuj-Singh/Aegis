from pathlib import Path
from typing import Any

from aegis.config import PROJECT_ROOT
from aegis.tools.base import BaseTool, ToolResult


class ProjectPathGuard:
    def __init__(self, root: Path = PROJECT_ROOT) -> None:
        self.root = root.resolve()

    def resolve(self, requested_path: str) -> Path:
        candidate = Path(requested_path)

        if not candidate.is_absolute():
            candidate = self.root / candidate

        candidate = candidate.resolve()

        try:
            candidate.relative_to(self.root)
        except ValueError as exc:
            raise PermissionError(
                f"Path is outside the Aegis project: {candidate}"
            ) from exc

        return candidate


class ListFilesTool(BaseTool):
    name = "list_files"
    description = "List files and directories inside the Aegis project."

    def __init__(self) -> None:
        self.guard = ProjectPathGuard()

    def run(
        self,
        path: str = ".",
        max_entries: int = 200,
        **_: Any,
    ) -> ToolResult:
        try:
            target = self.guard.resolve(path)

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

            lines: list[str] = []

            for entry in entries[:max_entries]:
                kind = "DIR " if entry.is_dir() else "FILE"
                relative = entry.relative_to(PROJECT_ROOT)
                lines.append(f"{kind}  {relative}")

            if len(entries) > max_entries:
                lines.append(
                    f"... {len(entries) - max_entries} more entries"
                )

            return ToolResult(
                success=True,
                output="\n".join(lines) or "(empty directory)",
            )

        except Exception as exc:
            return ToolResult(
                success=False,
                output="",
                error=str(exc),
            )


class ReadFileTool(BaseTool):
    name = "read_file"
    description = "Read a UTF-8 text file inside the Aegis project."

    MAX_BYTES = 100_000

    def __init__(self) -> None:
        self.guard = ProjectPathGuard()

    def run(
        self,
        path: str,
        **_: Any,
    ) -> ToolResult:
        try:
            target = self.guard.resolve(path)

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

            size = target.stat().st_size

            if size > self.MAX_BYTES:
                return ToolResult(
                    success=False,
                    output="",
                    error=(
                        f"File is too large: {size} bytes. "
                        f"Maximum is {self.MAX_BYTES} bytes."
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


class SearchFilesTool(BaseTool):
    name = "search_files"
    description = "Search project text files for a string."

    MAX_RESULTS = 100
    SKIPPED_DIRECTORIES = {
        ".git",
        ".venv",
        "__pycache__",
        "backups",
        "node_modules",
    }

    def __init__(self) -> None:
        self.guard = ProjectPathGuard()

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
            target = self.guard.resolve(path)

            if not target.exists():
                return ToolResult(
                    success=False,
                    output="",
                    error=f"Path does not exist: {target}",
                )

            matches: list[str] = []

            files = (
                [target]
                if target.is_file()
                else target.rglob("*")
            )

            for file_path in files:
                if not file_path.is_file():
                    continue

                if any(
                    part in self.SKIPPED_DIRECTORIES
                    for part in file_path.parts
                ):
                    continue

                if file_path.stat().st_size > 100_000:
                    continue

                try:
                    lines = file_path.read_text(
                        encoding="utf-8",
                        errors="ignore",
                    ).splitlines()
                except OSError:
                    continue

                for line_number, line in enumerate(lines, start=1):
                    if query.lower() in line.lower():
                        relative = file_path.relative_to(PROJECT_ROOT)
                        matches.append(
                            f"{relative}:{line_number}: {line.strip()}"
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
