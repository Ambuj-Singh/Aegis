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
