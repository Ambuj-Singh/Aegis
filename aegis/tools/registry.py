from typing import Any

from aegis.tools.base import BaseTool, ToolResult
from aegis.tools.filesystem import (
    ListFilesTool,
    ReadFileTool,
    SearchFilesTool,
)


class ToolRegistry:
    """Store and execute registered Aegis tools."""

    def __init__(self) -> None:
        tools: list[BaseTool] = [
            ListFilesTool(),
            ReadFileTool(),
            SearchFilesTool(),
        ]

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
