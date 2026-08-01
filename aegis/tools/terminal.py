import shlex
import subprocess
from typing import Any

from aegis.config import PROJECT_ROOT
from aegis.tools.base import BaseTool, ToolResult


class TerminalTool(BaseTool):
    name = "terminal"
    description = "Run an approved read-only command in the Aegis project."

    ALLOWED_COMMANDS = {
        "cat",
        "find",
        "git",
        "grep",
        "head",
        "ls",
        "pwd",
        "python",
        "python3",
        "tail",
        "tree",
        "wc",
    }

    BLOCKED_GIT_SUBCOMMANDS = {
        "add",
        "am",
        "branch",
        "checkout",
        "cherry-pick",
        "clean",
        "commit",
        "merge",
        "mv",
        "pull",
        "push",
        "rebase",
        "reset",
        "restore",
        "rm",
        "switch",
        "tag",
    }

    def run(
        self,
        command: str,
        timeout_seconds: int = 30,
        **_: Any,
    ) -> ToolResult:
        try:
            arguments = shlex.split(command)
        except ValueError as exc:
            return ToolResult(
                success=False,
                output="",
                error=f"Invalid command syntax: {exc}",
            )

        if not arguments:
            return ToolResult(
                success=False,
                output="",
                error="Command cannot be empty.",
            )

        executable = arguments[0]

        if executable not in self.ALLOWED_COMMANDS:
            return ToolResult(
                success=False,
                output="",
                error=f"Command is not allowed: {executable}",
            )

        if executable == "git" and len(arguments) > 1:
            if arguments[1] in self.BLOCKED_GIT_SUBCOMMANDS:
                return ToolResult(
                    success=False,
                    output="",
                    error=(
                        "Mutating Git commands are disabled during "
                        "the prototype stage."
                    ),
                )

        try:
            completed = subprocess.run(
                arguments,
                cwd=PROJECT_ROOT,
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return ToolResult(
                success=False,
                output="",
                error=(
                    f"Command timed out after "
                    f"{timeout_seconds} seconds."
                ),
            )
        except OSError as exc:
            return ToolResult(
                success=False,
                output="",
                error=str(exc),
            )

        output_parts = []

        if completed.stdout:
            output_parts.append(completed.stdout.rstrip())

        if completed.stderr:
            output_parts.append(completed.stderr.rstrip())

        output = "\n".join(output_parts)

        return ToolResult(
            success=completed.returncode == 0,
            output=output,
            error=(
                None
                if completed.returncode == 0
                else f"Command exited with code {completed.returncode}"
            ),
        )
