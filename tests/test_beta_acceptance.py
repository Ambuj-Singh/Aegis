from __future__ import annotations

import json
import importlib
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from aegis import config
from aegis.cli import app
from aegis.core.llm import llm
from aegis.project.indexer import ProjectIndexRepository


pytestmark = pytest.mark.beta
RUNNER = CliRunner()
GOAL = "Add subtraction and a status module, update tests, then remove legacy."

PLAN_RESPONSE = {
    "goal": GOAL,
    "summary": "Make the requested bounded demo changes.",
    "complexity": "low",
    "assumptions": [],
    "risks": ["Review the generated patch."],
    "steps": [
        {
            "number": 1,
            "title": "Update demo",
            "description": "Apply the requested create, modify, and delete changes.",
            "agent": "coder",
            "tools": ["read_file"],
            "validation": "Run the focused demo tests.",
        }
    ],
}

CALCULATOR_AFTER = (
    "def add(left: int, right: int) -> int:\n"
    "    return left + right\n"
    "\n"
    "\n"
    "def subtract(left: int, right: int) -> int:\n"
    "    return left - right\n"
).encode()
TEST_AFTER = (
    "from calculator import add, subtract\n"
    "from status import STATUS\n"
    "\n"
    "\n"
    "def test_add() -> None:\n"
    "    assert add(2, 3) == 5\n"
    "\n"
    "\n"
    "def test_subtract() -> None:\n"
    "    assert subtract(5, 3) == 2\n"
    "\n"
    "\n"
    "def test_status() -> None:\n"
    '    assert STATUS == "ready"\n'
).encode()
STATUS_AFTER = b'STATUS = "ready"\n'


def proposal_response(validation_command: str = "") -> dict:
    commands = [validation_command] if validation_command else []
    return {
        "summary": "Update the demo project.",
        "changes": [
            {
                "path": "status.py",
                "operation": "create",
                "reason": "Expose the requested status.",
                "patch": (
                    "--- /dev/null\n+++ b/status.py\n@@ -0,0 +1 @@\n"
                    '+STATUS = "ready"'
                ),
            },
            {
                "path": "calculator.py",
                "operation": "modify",
                "reason": "Add subtraction.",
                "patch": (
                    "--- a/calculator.py\n+++ b/calculator.py\n"
                    "@@ -1,2 +1,6 @@\n"
                    " def add(left: int, right: int) -> int:\n"
                    "     return left + right\n"
                    "+\n+\n"
                    "+def subtract(left: int, right: int) -> int:\n"
                    "+    return left - right"
                ),
            },
            {
                "path": "test_calculator.py",
                "operation": "modify",
                "reason": "Cover subtraction and status.",
                "patch": (
                    "--- a/test_calculator.py\n+++ b/test_calculator.py\n"
                    "@@ -1,5 +1,14 @@\n"
                    "-from calculator import add\n"
                    "+from calculator import add, subtract\n"
                    "+from status import STATUS\n"
                    " \n \n"
                    " def test_add() -> None:\n"
                    "     assert add(2, 3) == 5\n"
                    "+\n+\n"
                    "+def test_subtract() -> None:\n"
                    "+    assert subtract(5, 3) == 2\n"
                    "+\n+\n"
                    "+def test_status() -> None:\n"
                    '+    assert STATUS == "ready"'
                ),
            },
            {
                "path": "legacy.py",
                "operation": "delete",
                "reason": "Remove the obsolete module.",
                "patch": (
                    "--- a/legacy.py\n+++ /dev/null\n@@ -1 +0,0 @@\n"
                    "-LEGACY_MODE = True"
                ),
            },
        ],
        "validation_commands": commands,
        "risks": ["Validation is limited to the demo tests."],
    }


def review_response(verdict: str = "approve") -> dict:
    return {
        "verdict": verdict,
        "summary": "The applied demo change matches the requested scope.",
        "findings": [],
        "missing_tests": [],
        "residual_risks": ["Only focused demo behavior was validated."],
    }


class DeterministicTransport:
    def __init__(
        self,
        proposal: dict,
        *,
        review: dict | None = None,
        malformed_review: bool = False,
    ) -> None:
        self.proposal = proposal
        self.review = review or review_response()
        self.malformed_review = malformed_review
        self.calls: list[str] = []
        self.review_evidence: list[str] = []

    def __call__(self, *, messages, model):
        system = messages[0]["content"]
        if "Planner Agent" in system:
            self.calls.append("planner")
            yield json.dumps(PLAN_RESPONSE)
            return
        if "Coder Agent" in system:
            self.calls.append("coder")
            yield json.dumps(self.proposal)
            return
        if "Reviewer Agent" in system:
            self.calls.append("reviewer")
            self.review_evidence.append(messages[1]["content"])
            yield "malformed reviewer output" if self.malformed_review else json.dumps(
                self.review
            )
            return
        raise AssertionError("Unexpected model transport call")


@pytest.fixture
def demo_project(tmp_path: Path, monkeypatch) -> Path:
    source = Path(__file__).resolve().parents[1] / "examples" / "demo-python-project"
    root = tmp_path / "demo"
    shutil.copytree(source, root)
    (root / ".git-state").write_text("unchanged\n")
    database = tmp_path / "runtime" / "data" / "project_index.db"
    monkeypatch.setattr(config, "PROJECT_INDEX_DATABASE_PATH", database)
    return root


def install_transport(monkeypatch, proposal: dict, **kwargs) -> DeterministicTransport:
    transport = DeterministicTransport(proposal, **kwargs)
    monkeypatch.setattr(llm, "chat_stream", transport)
    return transport


def snapshot(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def assert_no_runtime_state(root: Path) -> None:
    assert not (root / "aegis.db").exists()
    assert not (root / "data" / "project_index.db").exists()
    assert not list(root.rglob(".aegis-executor-*.tmp"))
    assert not list(root.rglob(".aegis-executor-rollback-*.tmp"))
    assert (root / ".git-state").read_bytes() == b"unchanged\n"


def assert_applied(root: Path) -> None:
    assert (root / "calculator.py").read_bytes() == CALCULATOR_AFTER
    assert (root / "test_calculator.py").read_bytes() == TEST_AFTER
    assert (root / "status.py").read_bytes() == STATUS_AFTER
    assert not (root / "legacy.py").exists()
    assert_no_runtime_state(root)


def test_proposal_only_is_read_only(monkeypatch, demo_project: Path) -> None:
    transport = install_transport(monkeypatch, proposal_response())
    before = snapshot(demo_project)
    result = RUNNER.invoke(
        app, ["code", GOAL, "--project", str(demo_project)]
    )
    assert result.exit_code == 0, result.output
    assert snapshot(demo_project) == before
    assert transport.calls == ["planner", "coder"]
    assert "No files were modified. No commands were executed." in result.output
    assert_no_runtime_state(demo_project)


def test_pre_apply_review_is_read_only(monkeypatch, demo_project: Path) -> None:
    transport = install_transport(monkeypatch, proposal_response())
    before = snapshot(demo_project)
    result = RUNNER.invoke(
        app, ["code", GOAL, "--project", str(demo_project), "--review"]
    )
    assert result.exit_code == 0, result.output
    assert snapshot(demo_project) == before
    assert transport.calls == ["planner", "coder", "reviewer"]
    assert "Verdict: approve" in result.output
    assert_no_runtime_state(demo_project)


def test_apply_confirmation_changes_exact_bytes(
    monkeypatch, demo_project: Path
) -> None:
    install_transport(monkeypatch, proposal_response())
    result = RUNNER.invoke(
        app,
        ["code", GOAL, "--project", str(demo_project), "--apply"],
        input="y\n",
    )
    assert result.exit_code == 0, result.output
    assert_applied(demo_project)
    assert "Created: status.py" in result.output
    assert "Modified: calculator.py" in result.output
    assert "Deleted: legacy.py" in result.output


def test_apply_cancellation_changes_nothing(
    monkeypatch, demo_project: Path
) -> None:
    install_transport(monkeypatch, proposal_response())
    before = snapshot(demo_project)
    result = RUNNER.invoke(
        app,
        ["code", GOAL, "--project", str(demo_project), "--apply"],
        input="n\n",
    )
    assert result.exit_code == 0, result.output
    assert snapshot(demo_project) == before
    assert "Application cancelled" in result.output
    assert_no_runtime_state(demo_project)


def test_dry_run_with_validation_and_review_never_writes_or_runs_validation(
    monkeypatch, demo_project: Path
) -> None:
    code_module = importlib.import_module("aegis.cli.code")

    class ForbiddenRunner:
        def __init__(self, *args, **kwargs):
            raise AssertionError("Dry-run must not construct a validation runner")

    monkeypatch.setattr(code_module, "ValidationRunner", ForbiddenRunner)
    transport = install_transport(
        monkeypatch,
        proposal_response("pytest -q test_calculator.py"),
    )
    before = snapshot(demo_project)
    result = RUNNER.invoke(
        app,
        [
            "code",
            GOAL,
            "--project",
            str(demo_project),
            "--apply",
            "--dry-run",
            "--validate",
            "--review",
            "--yes",
        ],
    )
    assert result.exit_code == 0, result.output
    assert snapshot(demo_project) == before
    assert transport.calls == ["planner", "coder", "reviewer"]
    assert "Dry run complete" in result.output
    assert_no_runtime_state(demo_project)


def test_apply_and_validation_success(monkeypatch, demo_project: Path) -> None:
    install_transport(
        monkeypatch,
        proposal_response("pytest -q test_calculator.py"),
    )
    result = RUNNER.invoke(
        app,
        [
            "code",
            GOAL,
            "--project",
            str(demo_project),
            "--apply",
            "--validate",
            "--yes",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "Validation passed." in result.output
    assert_applied(demo_project)


def test_validation_failure_does_not_roll_back(
    monkeypatch, demo_project: Path
) -> None:
    (demo_project / "test_failure.py").write_text(
        "def test_failure():\n    assert False, 'intentional failure'\n"
    )
    install_transport(
        monkeypatch,
        proposal_response("pytest -q test_failure.py"),
    )
    result = RUNNER.invoke(
        app,
        [
            "code",
            GOAL,
            "--project",
            str(demo_project),
            "--apply",
            "--validate",
            "--yes",
        ],
    )
    assert result.exit_code == 1
    assert "Validation failed." in result.output
    assert "Patch remains applied" in result.output
    assert_applied(demo_project)


def test_apply_validate_and_review_orders_complete_evidence(
    monkeypatch, demo_project: Path
) -> None:
    transport = install_transport(
        monkeypatch,
        proposal_response("pytest -q test_calculator.py"),
    )
    result = RUNNER.invoke(
        app,
        [
            "code",
            GOAL,
            "--project",
            str(demo_project),
            "--apply",
            "--validate",
            "--review",
            "--yes",
        ],
    )
    assert result.exit_code == 0, result.output
    assert transport.calls == ["planner", "coder", "reviewer"]
    assert '"status":"passed"' in transport.review_evidence[0]
    assert result.output.index("Validation passed.") < result.output.index(
        "Read-only review:"
    )
    assert_applied(demo_project)


def test_malformed_review_after_apply_does_not_roll_back(
    monkeypatch, demo_project: Path
) -> None:
    install_transport(
        monkeypatch,
        proposal_response(),
        malformed_review=True,
    )
    result = RUNNER.invoke(
        app,
        [
            "code",
            GOAL,
            "--project",
            str(demo_project),
            "--apply",
            "--review",
            "--yes",
        ],
    )
    assert result.exit_code == 1
    assert "Proposal applied successfully." in result.output
    assert "Review unavailable" in result.output
    assert "no rollback was performed" in result.output
    assert_applied(demo_project)


def test_rejected_validation_never_executes_hostile_command(
    monkeypatch, demo_project: Path
) -> None:
    marker = demo_project / "hostile-marker"
    install_transport(
        monkeypatch,
        proposal_response("touch hostile-marker && rm -rf unsafe > output"),
    )
    result = RUNNER.invoke(
        app,
        [
            "code",
            GOAL,
            "--project",
            str(demo_project),
            "--apply",
            "--validate",
            "--yes",
        ],
    )
    assert result.exit_code == 1
    assert "[REJECTED]" in result.output
    assert not marker.exists()
    assert_applied(demo_project)


@pytest.mark.parametrize("with_source", [False, True])
def test_planner_direct_path_workflows_are_non_persistent(
    monkeypatch, demo_project: Path, with_source: bool
) -> None:
    transport = install_transport(monkeypatch, proposal_response())
    before = snapshot(demo_project)
    arguments = ["plan", GOAL, "--project", str(demo_project)]
    if with_source:
        arguments.append("--with-source")
    result = RUNNER.invoke(app, arguments)
    assert result.exit_code == 0, result.output
    assert transport.calls == ["planner"]
    assert snapshot(demo_project) == before
    assert_no_runtime_state(demo_project)


def test_planner_without_project_preserves_metadata_free_flow(
    monkeypatch, tmp_path: Path
) -> None:
    transport = install_transport(monkeypatch, proposal_response())
    result = RUNNER.invoke(app, ["plan", GOAL])
    assert result.exit_code == 0, result.output
    assert transport.calls == ["planner"]
    assert not (tmp_path / "aegis.db").exists()


def test_project_scan_and_index_lifecycle(
    monkeypatch, demo_project: Path, tmp_path: Path
) -> None:
    database = tmp_path / "runtime" / "data" / "project_index.db"
    monkeypatch.setattr(config, "PROJECT_INDEX_DATABASE_PATH", database)

    scan = RUNNER.invoke(app, ["project", "scan", str(demo_project)])
    assert scan.exit_code == 0, scan.output
    assert not database.exists()

    first = RUNNER.invoke(app, ["project", "index", str(demo_project)])
    second = RUNNER.invoke(app, ["project", "index", str(demo_project / ".")])
    assert first.exit_code == second.exit_code == 0
    records = ProjectIndexRepository(database).list_all()
    assert len(records) == 1
    project_id = records[0].id

    listed = RUNNER.invoke(app, ["project", "list"])
    shown = RUNNER.invoke(app, ["project", "show", str(project_id)])
    cancelled = RUNNER.invoke(
        app, ["project", "remove", str(project_id)], input="n\n"
    )
    removed = RUNNER.invoke(
        app, ["project", "remove", str(project_id), "--yes"]
    )
    missing = RUNNER.invoke(app, ["project", "show", str(project_id)])

    assert listed.exit_code == shown.exit_code == cancelled.exit_code == 0
    assert removed.exit_code == 0
    assert missing.exit_code == 1
    assert "Updated (UTC)" in listed.output
    assert "Indexed UTC" in shown.output
    assert ProjectIndexRepository(database).list_all() == []
