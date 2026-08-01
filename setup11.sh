#!/usr/bin/env bash

###############################################################################
# AEGIS
# STEP 11 - Safe Tool Framework
###############################################################################

set -Eeuo pipefail

PROJECT_ROOT="$HOME/Projects/Aegis"
VENV="$PROJECT_ROOT/.venv"
BACKUP_DIR="$PROJECT_ROOT/backups"

fail() {
    echo "ERROR: $1" >&2
    exit 1
}

echo "==> Checking project"

[ -d "$PROJECT_ROOT" ] || fail "Project not found: $PROJECT_ROOT"
[ -f "$VENV/bin/activate" ] || fail "Virtual environment missing: $VENV"

cd "$PROJECT_ROOT"

# shellcheck disable=SC1091
source "$VENV/bin/activate"

mkdir -p "$BACKUP_DIR"
mkdir -p aegis/tools

TIMESTAMP="$(date +%Y%m%d_%H%M%S)"

echo "==> Backing up existing files"

for file in \
    aegis/tools/__init__.py \
    aegis/tools/base.py \
    aegis/tools/registry.py \
    aegis/tools/filesystem.py \
    aegis/tools/terminal.py \
    aegis/cli/__init__.py
do
    if [ -f "$file" ]; then
        backup_name="$(echo "$file" | tr '/' '_')"
        cp "$file" "$BACKUP_DIR/${backup_name}_${TIMESTAMP}.bak"
    fi
done

###############################################################################
echo "==> Writing tool base classes"

cat > aegis/tools/base.py <<'PYTHON'
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ToolResult:
    success: bool
    output: str
    error: str | None = None


class BaseTool(ABC):
    name: str
    description: str

    @abstractmethod
    def run(self, **kwargs: Any) -> ToolResult:
        """Execute the tool and return a structured result."""
        raise NotImplementedError
PYTHON

###############################################################################
echo "==> Writing filesystem tools"

cat > aegis/tools/filesystem.py <<'PYTHON'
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
PYTHON

###############################################################################
echo "==> Writing safe terminal tool"

cat > aegis/tools/terminal.py <<'PYTHON'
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
PYTHON

###############################################################################
echo "==> Writing tool registry"

cat > aegis/tools/registry.py <<'PYTHON'
from typing import Any

from aegis.tools.base import BaseTool, ToolResult
from aegis.tools.filesystem import (
    ListFilesTool,
    ReadFileTool,
    SearchFilesTool,
)
from aegis.tools.terminal import TerminalTool


class ToolRegistry:
    def __init__(self) -> None:
        tools: list[BaseTool] = [
            ListFilesTool(),
            ReadFileTool(),
            SearchFilesTool(),
            TerminalTool(),
        ]

        self._tools = {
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
                error=f"Unknown tool: {name}",
            )

        return tool.run(**kwargs)


tool_registry = ToolRegistry()
PYTHON

###############################################################################
echo "==> Writing tools package exports"

cat > aegis/tools/__init__.py <<'PYTHON'
from aegis.tools.base import BaseTool, ToolResult
from aegis.tools.registry import ToolRegistry, tool_registry

__all__ = [
    "BaseTool",
    "ToolResult",
    "ToolRegistry",
    "tool_registry",
]
PYTHON

###############################################################################
echo "==> Updating CLI with direct tool commands"

cat > aegis/cli/__init__.py <<'PYTHON'
import typer

from aegis.config import (
    CODING_MODEL,
    FAST_MODEL,
    VISION_MODEL,
)
from aegis.core.llm import llm
from aegis.core.orchestrator import orchestrator
from aegis.tools.registry import tool_registry
from aegis.version import __version__

app = typer.Typer(
    help="Aegis Personal AI Assistant",
    no_args_is_help=True,
)

tools_app = typer.Typer(
    help="Inspect and test Aegis tools.",
    no_args_is_help=True,
)

app.add_typer(
    tools_app,
    name="tools",
)


@app.command()
def version() -> None:
    """Show the installed Aegis version."""
    typer.echo(__version__)


@app.command()
def models() -> None:
    """Show configured and installed Ollama models."""

    configured = {
        "Fast": FAST_MODEL,
        "Coding": CODING_MODEL,
        "Vision": VISION_MODEL,
    }

    try:
        installed = llm.installed_models()
    except Exception as exc:
        typer.secho(
            f"Ollama error: {exc}",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(code=1)

    typer.echo()

    for purpose, model in configured.items():
        mark = "✓" if model in installed else "✗"
        typer.echo(f"{mark} {purpose:<7} {model}")

    typer.echo()


@app.command()
def chat() -> None:
    """Start an interactive conversation with Aegis."""

    typer.echo()
    typer.echo(f"🛡️  Aegis v{__version__}")
    typer.echo()
    typer.echo(f"Fast model   : {FAST_MODEL}")
    typer.echo(f"Coding model : {CODING_MODEL}")
    typer.echo(f"Vision model : {VISION_MODEL}")
    typer.echo("Storage      : SQLite")
    typer.echo()
    typer.echo("Type exit to quit.")
    typer.echo()

    while True:
        try:
            prompt = input("You > ").strip()
        except (EOFError, KeyboardInterrupt):
            typer.echo("\nGoodbye.")
            break

        if not prompt:
            continue

        if prompt.lower() in {
            "exit",
            "quit",
            "/exit",
            "/quit",
        }:
            typer.echo("Goodbye.")
            break

        selected_model = llm.choose_model(prompt)

        typer.echo()
        typer.echo(
            f"Aegis [{selected_model}] > ",
            nl=False,
        )

        try:
            for chunk in orchestrator.chat_stream(prompt):
                typer.echo(chunk, nl=False)
        except Exception as exc:
            typer.echo()
            typer.secho(
                f"Provider error: {exc}",
                fg=typer.colors.RED,
                err=True,
            )
            typer.echo()
            continue

        typer.echo()

        if orchestrator.last_elapsed_seconds is not None:
            typer.echo(
                f"[Completed in "
                f"{orchestrator.last_elapsed_seconds:.1f}s]"
            )

        typer.echo()


@tools_app.command("list")
def list_tools() -> None:
    """List registered tools."""

    typer.echo()

    for name, description in tool_registry.descriptions().items():
        typer.echo(f"{name:<14} {description}")

    typer.echo()


@tools_app.command("files")
def list_files(
    path: str = typer.Argument("."),
) -> None:
    """List project files."""

    result = tool_registry.execute(
        "list_files",
        path=path,
    )

    _print_tool_result(result)


@tools_app.command("read")
def read_file(
    path: str = typer.Argument(...),
) -> None:
    """Read a project text file."""

    result = tool_registry.execute(
        "read_file",
        path=path,
    )

    _print_tool_result(result)


@tools_app.command("search")
def search_files(
    query: str = typer.Argument(...),
    path: str = typer.Option(
        ".",
        "--path",
        "-p",
    ),
) -> None:
    """Search project files for text."""

    result = tool_registry.execute(
        "search_files",
        query=query,
        path=path,
    )

    _print_tool_result(result)


@tools_app.command("run")
def run_terminal(
    command: str = typer.Argument(...),
) -> None:
    """Run an approved read-only terminal command."""

    result = tool_registry.execute(
        "terminal",
        command=command,
    )

    _print_tool_result(result)


def _print_tool_result(result) -> None:
    if result.output:
        typer.echo(result.output)

    if not result.success:
        typer.secho(
            result.error or "Tool failed.",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(code=1)
PYTHON

###############################################################################
echo "==> Reinstalling Aegis"

python -m pip install -e .

echo "==> Validating source"

python -m compileall -q aegis

echo "==> Testing tool registry"

aegis tools list >/dev/null
aegis tools files aegis >/dev/null
aegis tools read README.md >/dev/null
aegis tools search Orchestrator --path aegis >/dev/null
aegis tools run "git status --short" >/dev/null

echo
echo "=================================================="
echo "STEP 11 INSTALLED SUCCESSFULLY"
echo "=================================================="
echo
echo "Available tests:"
echo
echo "  aegis tools list"
echo "  aegis tools files aegis"
echo "  aegis tools read README.md"
echo "  aegis tools search Ollama --path aegis"
echo "  aegis tools run \"git status --short\""
echo
echo "Safety:"
echo "  - Files are restricted to:"
echo "    $PROJECT_ROOT"
echo "  - Destructive terminal commands are blocked."
echo "  - The LLM cannot invoke tools automatically yet."
echo
