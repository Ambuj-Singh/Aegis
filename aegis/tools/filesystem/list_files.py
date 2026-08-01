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
