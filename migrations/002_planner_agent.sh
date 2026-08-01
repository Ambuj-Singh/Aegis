#!/usr/bin/env bash

###############################################################################
# AEGIS MIGRATION 002
# Planner Agent
###############################################################################

set -Eeuo pipefail

PROJECT_ROOT="/home/stopzodiac/Projects/Aegis"
VENV="$PROJECT_ROOT/.venv"
MIGRATIONS_DIR="$PROJECT_ROOT/migrations"
BACKUP_DIR="$PROJECT_ROOT/backups/migration_002"
PLANNER_DIR="$PROJECT_ROOT/aegis/agents/planner"
CLI_FILE="$PROJECT_ROOT/aegis/cli/__init__.py"
MARKER="$MIGRATIONS_DIR/.002_planner_agent_applied"

fail() {
    echo "ERROR: $1" >&2
    exit 1
}

rollback() {
    echo
    echo "Migration failed. Restoring previous files..."

    if [ -f "$BACKUP_DIR/cli_init.py.bak" ]; then
        cp "$BACKUP_DIR/cli_init.py.bak" "$CLI_FILE"
    fi

    rm -f "$PLANNER_DIR/agent.py"
    rm -f "$PLANNER_DIR/models.py"

    if [ -f "$BACKUP_DIR/planner_init.py.bak" ]; then
        cp \
            "$BACKUP_DIR/planner_init.py.bak" \
            "$PLANNER_DIR/__init__.py"
    fi

    echo "Rollback completed."
}

trap rollback ERR

echo "=============================================="
echo "AEGIS MIGRATION 002 — PLANNER AGENT"
echo "=============================================="

###############################################################################
# Validate environment
###############################################################################

echo "==> Validating project"

[ -d "$PROJECT_ROOT" ] || fail "Project not found: $PROJECT_ROOT"
[ -f "$VENV/bin/activate" ] || fail "Virtual environment missing: $VENV"
[ -f "$CLI_FILE" ] || fail "CLI file missing: $CLI_FILE"
[ -f "$PROJECT_ROOT/aegis/core/llm.py" ] || fail "LLM core missing"
[ -f "$PROJECT_ROOT/aegis/providers/base.py" ] || fail "Provider types missing"

cd "$PROJECT_ROOT"

# shellcheck disable=SC1091
source "$VENV/bin/activate"

mkdir -p "$MIGRATIONS_DIR"
mkdir -p "$BACKUP_DIR"
mkdir -p "$PLANNER_DIR"

###############################################################################
# Handle repeat execution
###############################################################################

if [ -f "$MARKER" ]; then
    echo "Migration 002 has already been applied."
    echo

    python - <<'PYTHON'
from aegis.agents.planner import PlannerAgent

planner = PlannerAgent()
print("Planner import OK:", planner.name)
PYTHON

    exit 0
fi

###############################################################################
# Backups
###############################################################################

echo "==> Backing up affected files"

cp "$CLI_FILE" "$BACKUP_DIR/cli_init.py.bak"

if [ -f "$PLANNER_DIR/__init__.py" ]; then
    cp \
        "$PLANNER_DIR/__init__.py" \
        "$BACKUP_DIR/planner_init.py.bak"
fi

###############################################################################
# Planner data models
###############################################################################

echo "==> Creating planner models"

cat > "$PLANNER_DIR/models.py" <<'PYTHON'
from dataclasses import dataclass, field


@dataclass(frozen=True)
class PlanStep:
    number: int
    title: str
    description: str
    agent: str
    tools: list[str] = field(default_factory=list)
    validation: str = ""


@dataclass(frozen=True)
class ExecutionPlan:
    goal: str
    summary: str
    complexity: str
    steps: list[PlanStep]
    risks: list[str] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)
    raw_response: str = ""

    def as_text(self) -> str:
        lines: list[str] = [
            f"Goal: {self.goal}",
            f"Complexity: {self.complexity}",
            "",
            self.summary,
            "",
            "Steps:",
        ]

        for step in self.steps:
            lines.append("")
            lines.append(
                f"{step.number}. {step.title} [{step.agent}]"
            )
            lines.append(f"   {step.description}")

            if step.tools:
                lines.append(
                    f"   Tools: {', '.join(step.tools)}"
                )

            if step.validation:
                lines.append(
                    f"   Validation: {step.validation}"
                )

        if self.assumptions:
            lines.extend(["", "Assumptions:"])

            for assumption in self.assumptions:
                lines.append(f"- {assumption}")

        if self.risks:
            lines.extend(["", "Risks:"])

            for risk in self.risks:
                lines.append(f"- {risk}")

        return "\n".join(lines)
PYTHON

###############################################################################
# Planner implementation
###############################################################################

echo "==> Creating PlannerAgent"

cat > "$PLANNER_DIR/agent.py" <<'PYTHON'
import json
import re
from collections.abc import Iterable
from typing import Any

from aegis.config import CODING_MODEL
from aegis.core.llm import llm
from aegis.providers.base import ChatMessage

from .models import ExecutionPlan, PlanStep


PLANNER_SYSTEM_PROMPT = """
You are the Planner Agent for Aegis, a local-first software engineering
assistant.

Your job is to transform a user goal into a clear, safe, executable plan.

Rules:
- Do not execute tools.
- Do not claim that files were inspected unless context was provided.
- Prefer small, testable steps.
- Identify which specialist should perform each step.
- Valid agents are: planner, researcher, coder, reviewer, security, memory.
- Only mention tools that may genuinely be useful.
- Valid tools currently include:
  list_files, read_file, search_files and terminal.
- Destructive operations must require later user approval.
- Return valid JSON only.

Required JSON shape:

{
  "goal": "string",
  "summary": "string",
  "complexity": "low | medium | high",
  "assumptions": ["string"],
  "risks": ["string"],
  "steps": [
    {
      "number": 1,
      "title": "string",
      "description": "string",
      "agent": "planner | researcher | coder | reviewer | security | memory",
      "tools": ["string"],
      "validation": "string"
    }
  ]
}
""".strip()


class PlannerAgent:
    name = "planner"

    def create_plan(
        self,
        goal: str,
        project_context: str | None = None,
    ) -> ExecutionPlan:
        normalized_goal = goal.strip()

        if not normalized_goal:
            raise ValueError("Planning goal cannot be empty.")

        user_content = f"Create an execution plan for this goal:\n\n{normalized_goal}"

        if project_context:
            user_content += (
                "\n\nAvailable project context:\n"
                f"{project_context.strip()}"
            )

        messages: list[ChatMessage] = [
            {
                "role": "system",
                "content": PLANNER_SYSTEM_PROMPT,
            },
            {
                "role": "user",
                "content": user_content,
            },
        ]

        chunks: Iterable[str] = llm.chat_stream(
            messages=messages,
            model=CODING_MODEL,
        )

        raw_response = "".join(chunks).strip()

        if not raw_response:
            raise RuntimeError(
                "Planner model returned an empty response."
            )

        payload = self._parse_json(raw_response)

        return self._build_plan(
            payload=payload,
            original_goal=normalized_goal,
            raw_response=raw_response,
        )

    @staticmethod
    def _parse_json(raw_response: str) -> dict[str, Any]:
        cleaned = raw_response.strip()

        fenced_match = re.search(
            r"```(?:json)?\s*(\{.*\})\s*```",
            cleaned,
            flags=re.DOTALL | re.IGNORECASE,
        )

        if fenced_match:
            cleaned = fenced_match.group(1)

        try:
            parsed = json.loads(cleaned)
        except json.JSONDecodeError:
            first_brace = cleaned.find("{")
            last_brace = cleaned.rfind("}")

            if first_brace == -1 or last_brace <= first_brace:
                raise RuntimeError(
                    "Planner did not return a JSON object.\n\n"
                    f"Raw response:\n{raw_response}"
                )

            candidate = cleaned[first_brace:last_brace + 1]

            try:
                parsed = json.loads(candidate)
            except json.JSONDecodeError as exc:
                raise RuntimeError(
                    "Planner returned invalid JSON.\n\n"
                    f"Raw response:\n{raw_response}"
                ) from exc

        if not isinstance(parsed, dict):
            raise RuntimeError(
                "Planner response must be a JSON object."
            )

        return parsed

    @staticmethod
    def _build_plan(
        payload: dict[str, Any],
        original_goal: str,
        raw_response: str,
    ) -> ExecutionPlan:
        raw_steps = payload.get("steps")

        if not isinstance(raw_steps, list) or not raw_steps:
            raise RuntimeError(
                "Planner response contains no executable steps."
            )

        steps: list[PlanStep] = []

        for index, raw_step in enumerate(raw_steps, start=1):
            if not isinstance(raw_step, dict):
                continue

            raw_tools = raw_step.get("tools", [])

            tools = [
                str(tool)
                for tool in raw_tools
            ] if isinstance(raw_tools, list) else []

            steps.append(
                PlanStep(
                    number=int(
                        raw_step.get("number", index)
                    ),
                    title=str(
                        raw_step.get(
                            "title",
                            f"Step {index}",
                        )
                    ).strip(),
                    description=str(
                        raw_step.get(
                            "description",
                            "",
                        )
                    ).strip(),
                    agent=str(
                        raw_step.get(
                            "agent",
                            "coder",
                        )
                    ).strip(),
                    tools=tools,
                    validation=str(
                        raw_step.get(
                            "validation",
                            "",
                        )
                    ).strip(),
                )
            )

        if not steps:
            raise RuntimeError(
                "Planner response contained no valid steps."
            )

        assumptions = payload.get("assumptions", [])
        risks = payload.get("risks", [])

        return ExecutionPlan(
            goal=str(
                payload.get("goal", original_goal)
            ).strip(),
            summary=str(
                payload.get(
                    "summary",
                    "Execution plan generated by Aegis.",
                )
            ).strip(),
            complexity=str(
                payload.get("complexity", "medium")
            ).strip(),
            steps=steps,
            assumptions=[
                str(item)
                for item in assumptions
            ] if isinstance(assumptions, list) else [],
            risks=[
                str(item)
                for item in risks
            ] if isinstance(risks, list) else [],
            raw_response=raw_response,
        )
PYTHON

###############################################################################
# Planner package exports
###############################################################################

echo "==> Updating planner package exports"

cat > "$PLANNER_DIR/__init__.py" <<'PYTHON'
from aegis.agents.planner.agent import PlannerAgent
from aegis.agents.planner.models import ExecutionPlan, PlanStep

__all__ = [
    "PlannerAgent",
    "ExecutionPlan",
    "PlanStep",
]
PYTHON

###############################################################################
# Patch CLI safely
###############################################################################

echo "==> Adding the aegis plan command"

python - <<'PYTHON'
from pathlib import Path

cli_path = Path(
    "/home/stopzodiac/Projects/Aegis/aegis/cli/__init__.py"
)

text = cli_path.read_text(encoding="utf-8")

import_line = (
    "from aegis.agents.planner import PlannerAgent\n"
)

if import_line not in text:
    insertion_marker = "import typer\n"

    if insertion_marker not in text:
        raise RuntimeError(
            "Could not locate Typer import in CLI."
        )

    text = text.replace(
        insertion_marker,
        insertion_marker + "\n" + import_line,
        1,
    )

command_marker = "# AEGIS_PLANNER_COMMAND_V1"

if command_marker not in text:
    command_block = r'''

# AEGIS_PLANNER_COMMAND_V1
@app.command()
def plan(
    goal: str = typer.Argument(
        ...,
        help="The software-development goal to plan.",
    ),
) -> None:
    """Create a structured execution plan without executing it."""

    planner = PlannerAgent()

    typer.echo()
    typer.echo("Aegis Planner")
    typer.echo(f"Model: {CODING_MODEL}")
    typer.echo()
    typer.echo("Planning...")

    try:
        execution_plan = planner.create_plan(goal)
    except Exception as exc:
        typer.secho(
            f"Planner error: {exc}",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(code=1)

    typer.echo()
    typer.echo(execution_plan.as_text())
    typer.echo()
'''

    text = text.rstrip() + command_block + "\n"

cli_path.write_text(text, encoding="utf-8")
PYTHON

###############################################################################
# Validate source
###############################################################################

echo "==> Compiling source"

python -m compileall -q aegis

echo "==> Validating planner imports"

python - <<'PYTHON'
from aegis.agents.planner import (
    ExecutionPlan,
    PlannerAgent,
    PlanStep,
)

planner = PlannerAgent()

assert planner.name == "planner"
assert ExecutionPlan is not None
assert PlanStep is not None

print("Planner imports are valid.")
PYTHON

echo "==> Reinstalling Aegis"

python -m pip install -e . >/dev/null

echo "==> Validating CLI command"

aegis plan --help >/dev/null

###############################################################################
# Mark migration complete
###############################################################################

date --iso-8601=seconds > "$MARKER"

trap - ERR

###############################################################################
# Git checkpoint
###############################################################################

echo "==> Creating Git checkpoint"

if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    git add \
        aegis/agents/planner \
        aegis/cli/__init__.py \
        migrations/002_planner_agent.sh

    if git diff --cached --quiet; then
        echo "No Git changes to commit."
    elif git config user.email >/dev/null 2>&1 && \
         git config user.name >/dev/null 2>&1; then

        git commit \
            -m "Add planner agent" \
            >/dev/null

        echo "Git checkpoint created."
    else
        echo "Git identity is not configured."
        echo "Changes were staged but not committed."
    fi
fi

echo
echo "=============================================="
echo "MIGRATION 002 COMPLETED SUCCESSFULLY"
echo "=============================================="
echo
echo "Test it with:"
echo
echo '  aegis plan "Add JWT authentication to a Spring Boot API"'
echo
echo '  aegis plan "Build an Android login screen using Compose"'
echo
echo "Important:"
echo "  The planner creates plans only."
echo "  It does not execute tools or modify files."
