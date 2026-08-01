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
