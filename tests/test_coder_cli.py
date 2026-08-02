from pathlib import Path
import importlib
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from aegis.agents.coder import PatchChange, PatchProposal
from aegis.agents.planner import ExecutionPlan, PlanStep
from aegis.agents.reviewer import ReviewFinding, ReviewResult
from aegis.cli import app
from aegis.execution.models import ExecutionResult, RollbackOutcome
from aegis.project.context import ProjectContextResult
from aegis.project.context import ProjectContextError
from aegis.project.retrieval import RetrievedSource, SourceRetrievalResult
from aegis.validation import (
    CommandClassification,
    ValidationCommandResult,
    ValidationRunResult,
)


code_module = importlib.import_module("aegis.cli.code")
EVENTS = []


class FakeResolver:
    root: Path

    def resolve(self, selector: str) -> ProjectContextResult:
        return ProjectContextResult("<PROJECT>metadata</PROJECT>", self.root)


class FakeRetriever:
    retrieve_calls = 0

    def __init__(self, root, limits):
        assert Path(root) == FakeResolver.root

    def retrieve(self, goal: str) -> SourceRetrievalResult:
        self.__class__.retrieve_calls += 1
        return SourceRetrievalResult(
            "<SOURCE>code</SOURCE>",
            (RetrievedSource(Path("app.py"), "Python", "old", False, 1),),
            ("bounded",),
        )


class FakePlanner:
    called = False

    def create_plan(self, goal: str, project_context: str) -> ExecutionPlan:
        self.__class__.called = True
        assert "<PROJECT>metadata</PROJECT>\n\n<SOURCE>code</SOURCE>" == project_context
        return ExecutionPlan(
            goal, "Plan", "low", [PlanStep(1, "Change", "Safely", "coder")]
        )


class FakeCoder:
    received_plan = None
    validation_commands = ("touch marker && rm -rf / > output",)

    def propose(self, goal: str, **kwargs) -> PatchProposal:
        self.__class__.received_plan = kwargs["plan"]
        assert kwargs["project_context"] == "<PROJECT>metadata</PROJECT>"
        assert kwargs["source_context"] == "<SOURCE>code</SOURCE>"
        assert kwargs["retrieved_sources"][0].relative_path == Path("app.py")
        return PatchProposal(
            "Proposal",
            (PatchChange(
                "app.py",
                "modify",
                "Reason",
                "--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-old\n+new",
            ),),
            self.__class__.validation_commands,
            ("Review",),
        )


class FakeExecutor:
    preview_called = False
    apply_called = False
    result = ExecutionResult(
        "applied",
        created_files=("new.py",),
        modified_files=("app.py",),
        deleted_files=("old.py",),
    )

    def __init__(self, root, retriever):
        assert Path(root) == FakeResolver.root

    def preview(self, proposal):
        self.__class__.preview_called = True
        return SimpleNamespace(
            created_files=("new.py",),
            modified_files=("app.py",),
            deleted_files=("old.py",),
        )

    def apply(self, proposal):
        self.__class__.apply_called = True
        EVENTS.append("apply")
        return self.__class__.result


class FakeValidationPolicy:
    init_called = False

    def __init__(self, root, limits):
        self.__class__.init_called = True

    def classify_all(self, commands):
        return tuple(
            CommandClassification(
                index,
                command,
                ("pytest",),
                "&&" not in command,
                (
                    "Allowed by test policy."
                    if "&&" not in command
                    else "Forbidden shell syntax."
                ),
            )
            for index, command in enumerate(commands, start=1)
        )


class FakeValidationRunner:
    run_called = False
    result = ValidationRunResult(
        "passed",
        (
            ValidationCommandResult(
                "pytest",
                "allowed",
                "passed",
                exit_code=0,
                stdout="ok\n",
            ),
        ),
    )

    def __init__(self, policy, limits):
        pass

    def run(self, classifications, continue_on_failure=False):
        self.__class__.run_called = True
        EVENTS.append("validation")
        return self.__class__.result


class FakeReviewer:
    called = False
    error = None
    received = None
    result = ReviewResult(
        "approve",
        "Looks safe.",
        (
            ReviewFinding(
                "low",
                "testing",
                "app.py",
                "Add coverage",
                "A focused test is absent.",
                "Add a focused test.",
            ),
        ),
        ("Test the change.",),
        ("Integration behavior remains.",),
    )

    def review(self, goal, **kwargs):
        self.__class__.called = True
        self.__class__.received = kwargs
        EVENTS.append("review")
        if self.__class__.error is not None:
            raise self.__class__.error
        return self.__class__.result


def configure_fakes(monkeypatch, tmp_path: Path) -> None:
    EVENTS.clear()
    FakeResolver.root = tmp_path
    FakeRetriever.retrieve_calls = 0
    FakePlanner.called = False
    FakeCoder.received_plan = None
    FakeCoder.validation_commands = ("touch marker && rm -rf / > output",)
    FakeExecutor.preview_called = False
    FakeExecutor.apply_called = False
    FakeValidationPolicy.init_called = False
    FakeValidationRunner.run_called = False
    FakeValidationRunner.result = ValidationRunResult(
        "passed",
        (
            ValidationCommandResult(
                "pytest",
                "allowed",
                "passed",
                exit_code=0,
                stdout="ok\n",
            ),
        ),
    )
    FakeExecutor.result = ExecutionResult(
        "applied",
        created_files=("new.py",),
        modified_files=("app.py",),
        deleted_files=("old.py",),
    )
    FakeReviewer.called = False
    FakeReviewer.error = None
    FakeReviewer.received = None
    FakeReviewer.result = ReviewResult(
        "approve",
        "Looks safe.",
        (
            ReviewFinding(
                "low",
                "testing",
                "app.py",
                "Add coverage",
                "A focused test is absent.",
                "Add a focused test.",
            ),
        ),
        ("Test the change.",),
        ("Integration behavior remains.",),
    )
    monkeypatch.setattr(code_module, "ProjectContextResolver", FakeResolver)
    monkeypatch.setattr(code_module, "SourceRetriever", FakeRetriever)
    monkeypatch.setattr(code_module, "PlannerAgent", FakePlanner)
    monkeypatch.setattr(code_module, "CoderAgent", FakeCoder)
    monkeypatch.setattr(code_module, "PatchExecutor", FakeExecutor)
    monkeypatch.setattr(code_module, "ValidationPolicy", FakeValidationPolicy)
    monkeypatch.setattr(code_module, "ValidationRunner", FakeValidationRunner)
    monkeypatch.setattr(code_module, "ReviewerAgent", FakeReviewer)


def test_code_command_is_registered() -> None:
    result = CliRunner().invoke(app, ["code", "--help"])
    assert result.exit_code == 0
    assert "optionally apply, validate, and review" in result.stdout
    assert "--project" in result.stdout
    assert "--no-plan" in result.stdout
    assert "--apply" in result.stdout
    assert "--dry-run" in result.stdout
    assert "--validate" in result.stdout
    assert "--review" in result.stdout


def test_default_code_flow_plans_and_prints_read_only_result(
    monkeypatch, tmp_path: Path
) -> None:
    configure_fakes(monkeypatch, tmp_path)
    result = CliRunner().invoke(
        app, ["code", "Change app", "--project", str(tmp_path)]
    )
    assert result.exit_code == 0, result.output
    assert FakePlanner.called
    assert FakeCoder.received_plan is not None
    assert "Source retrieval warning: bounded" in result.output
    assert "touch marker && rm -rf / > output" in result.output
    assert "display-only; not executed" in result.output
    assert result.output.rstrip().endswith(
        "No files were modified. No commands were executed."
    )
    assert not (tmp_path / "marker").exists()
    assert not FakeExecutor.preview_called
    assert not FakeExecutor.apply_called
    assert not FakeValidationPolicy.init_called
    assert not FakeValidationRunner.run_called
    assert not FakeReviewer.called


def test_no_plan_skips_planner(monkeypatch, tmp_path: Path) -> None:
    configure_fakes(monkeypatch, tmp_path)
    result = CliRunner().invoke(
        app,
        ["code", "Change app", "--project", str(tmp_path), "--no-plan"],
    )
    assert result.exit_code == 0, result.output
    assert not FakePlanner.called
    assert FakeCoder.received_plan is None
    assert "No files were modified" in result.output


def test_project_is_required_and_errors_are_nonzero() -> None:
    result = CliRunner().invoke(app, ["code", "Change app"])
    assert result.exit_code != 0
    assert "--project" in result.output


def test_project_error_is_clear_and_nonzero(monkeypatch) -> None:
    class BrokenResolver:
        def resolve(self, selector: str):
            raise ProjectContextError("missing project")

    monkeypatch.setattr(code_module, "ProjectContextResolver", BrokenResolver)
    result = CliRunner().invoke(
        app, ["code", "Change app", "--project", "missing"]
    )
    assert result.exit_code == 1
    assert "Project context error: missing project" in result.output


def test_apply_confirmation_cancellation_is_successful_and_non_mutating(
    monkeypatch, tmp_path: Path
) -> None:
    configure_fakes(monkeypatch, tmp_path)
    result = CliRunner().invoke(
        app,
        ["code", "Change app", "--project", str(tmp_path), "--apply"],
        input="n\n",
    )
    assert result.exit_code == 0, result.output
    assert FakeExecutor.preview_called
    assert not FakeExecutor.apply_called
    assert "Application cancelled. No files were modified." in result.output
    assert not (tmp_path / "marker").exists()


def test_dry_run_yes_never_applies(monkeypatch, tmp_path: Path) -> None:
    configure_fakes(monkeypatch, tmp_path)
    before = set(tmp_path.iterdir())
    result = CliRunner().invoke(
        app,
        [
            "code",
            "Change app",
            "--project",
            str(tmp_path),
            "--apply",
            "--dry-run",
            "--yes",
        ],
    )
    assert result.exit_code == 0, result.output
    assert FakeExecutor.preview_called
    assert not FakeExecutor.apply_called
    assert "Dry run complete" in result.output
    assert set(tmp_path.iterdir()) == before


def test_yes_applies_and_keeps_commands_display_only(
    monkeypatch, tmp_path: Path
) -> None:
    configure_fakes(monkeypatch, tmp_path)
    result = CliRunner().invoke(
        app,
        [
            "code",
            "Change app",
            "--project",
            str(tmp_path),
            "--apply",
            "--yes",
        ],
    )
    assert result.exit_code == 0, result.output
    assert FakeExecutor.preview_called and FakeExecutor.apply_called
    assert "Created: new.py" in result.output
    assert "Modified: app.py" in result.output
    assert "Deleted: old.py" in result.output
    assert "Suggested validation commands were not executed." in result.output
    assert not (tmp_path / "marker").exists()
    assert not FakeValidationRunner.run_called


def test_failed_apply_reports_rollback_outcome(
    monkeypatch, tmp_path: Path
) -> None:
    configure_fakes(monkeypatch, tmp_path)
    FakeExecutor.result = ExecutionResult(
        "failed",
        rollback=RollbackOutcome(True, False, ("restore failed",)),
        error="injected failure",
    )
    result = CliRunner().invoke(
        app,
        [
            "code",
            "Change app",
            "--project",
            str(tmp_path),
            "--apply",
            "--yes",
        ],
    )
    assert result.exit_code == 1
    assert "Execution failed: injected failure" in result.output
    assert "Rollback failed." in result.output
    assert "Rollback error: restore failed" in result.output


def test_failed_apply_never_runs_requested_post_apply_review(
    monkeypatch, tmp_path: Path
) -> None:
    configure_fakes(monkeypatch, tmp_path)
    FakeExecutor.result = ExecutionResult(
        "failed",
        rollback=RollbackOutcome(True, True),
        error="injected failure",
    )
    result = CliRunner().invoke(
        app,
        [
            "code",
            "Change app",
            "--project",
            str(tmp_path),
            "--apply",
            "--review",
            "--yes",
        ],
    )
    assert result.exit_code == 1
    assert FakeExecutor.apply_called
    assert not FakeReviewer.called
    assert FakeRetriever.retrieve_calls == 1


@pytest.mark.parametrize("option", ["--dry-run", "--yes"])
def test_apply_only_options_require_apply(option: str) -> None:
    result = CliRunner().invoke(
        app, ["code", "Change app", "--project", ".", option]
    )
    assert result.exit_code == 1
    assert f"{option} requires --apply" in result.output


def test_validate_requires_apply() -> None:
    result = CliRunner().invoke(
        app, ["code", "Change app", "--project", ".", "--validate"]
    )
    assert result.exit_code == 1
    assert "--validate requires --apply" in result.output


def test_validation_cancellation_occurs_after_apply_and_runs_nothing(
    monkeypatch, tmp_path: Path
) -> None:
    configure_fakes(monkeypatch, tmp_path)
    FakeCoder.validation_commands = ("pytest",)
    result = CliRunner().invoke(
        app,
        ["code", "Change app", "--project", str(tmp_path), "--apply", "--validate"],
        input="y\nn\n",
    )
    assert result.exit_code == 0, result.output
    assert FakeExecutor.apply_called
    assert FakeValidationPolicy.init_called
    assert not FakeValidationRunner.run_called
    assert "Validation skipped by user" in result.output


def test_dry_run_validate_yes_creates_no_runner_or_process(
    monkeypatch, tmp_path: Path
) -> None:
    configure_fakes(monkeypatch, tmp_path)
    before = set(tmp_path.iterdir())
    result = CliRunner().invoke(
        app,
        [
            "code",
            "Change app",
            "--project",
            str(tmp_path),
            "--apply",
            "--dry-run",
            "--validate",
            "--yes",
        ],
    )
    assert result.exit_code == 0, result.output
    assert not FakeExecutor.apply_called
    assert not FakeValidationPolicy.init_called
    assert not FakeValidationRunner.run_called
    assert set(tmp_path.iterdir()) == before
    assert "Validation skipped because dry-run" in result.output


def test_yes_runs_allowed_validation_after_successful_apply(
    monkeypatch, tmp_path: Path
) -> None:
    configure_fakes(monkeypatch, tmp_path)
    FakeCoder.validation_commands = ("pytest",)
    result = CliRunner().invoke(
        app,
        [
            "code",
            "Change app",
            "--project",
            str(tmp_path),
            "--apply",
            "--validate",
            "--yes",
        ],
    )
    assert result.exit_code == 0, result.output
    assert FakeExecutor.apply_called and FakeValidationRunner.run_called
    assert "[ALLOWED] pytest" in result.output
    assert "Validation passed." in result.output
    assert "Exit code: 0" in result.output


def test_validation_failure_leaves_patch_applied_and_exits_nonzero(
    monkeypatch, tmp_path: Path
) -> None:
    configure_fakes(monkeypatch, tmp_path)
    FakeCoder.validation_commands = ("pytest",)
    FakeValidationRunner.result = ValidationRunResult(
        "failed",
        (
            ValidationCommandResult(
                "pytest",
                "allowed",
                "failed",
                exit_code=1,
                stderr="failed\n",
            ),
        ),
    )
    result = CliRunner().invoke(
        app,
        [
            "code",
            "Change app",
            "--project",
            str(tmp_path),
            "--apply",
            "--validate",
            "--yes",
        ],
    )
    assert result.exit_code == 1
    assert FakeExecutor.apply_called
    assert "Patch remains applied. Validation failed" in result.output


def test_rejected_validation_is_classified_and_never_run_by_cli_fake(
    monkeypatch, tmp_path: Path
) -> None:
    configure_fakes(monkeypatch, tmp_path)
    FakeValidationRunner.result = ValidationRunResult(
        "failed",
        (
            ValidationCommandResult(
                "touch marker && rm -rf / > output",
                "rejected",
                "rejected",
                message="Forbidden shell syntax.",
            ),
        ),
    )
    result = CliRunner().invoke(
        app,
        [
            "code",
            "Change app",
            "--project",
            str(tmp_path),
            "--apply",
            "--validate",
            "--yes",
        ],
    )
    assert result.exit_code == 1
    assert "[REJECTED] touch marker && rm -rf / > output" in result.output
    assert not (tmp_path / "marker").exists()


def test_pre_apply_review_is_read_only_and_receives_proposal_state(
    monkeypatch, tmp_path: Path
) -> None:
    configure_fakes(monkeypatch, tmp_path)
    before = set(tmp_path.iterdir())
    result = CliRunner().invoke(
        app,
        ["code", "Change app", "--project", str(tmp_path), "--review"],
    )
    assert result.exit_code == 0, result.output
    assert FakeReviewer.called
    assert FakeReviewer.received["execution_result"] is None
    assert FakeReviewer.received["validation_result"] is None
    assert not FakeExecutor.preview_called
    assert not FakeExecutor.apply_called
    assert not FakeValidationRunner.run_called
    assert set(tmp_path.iterdir()) == before
    assert "Verdict: approve" in result.output
    assert result.output.rstrip().endswith(
        "Reviewer made no changes and executed no commands."
    )


def test_apply_dry_run_review_uses_proposal_state_and_runs_nothing(
    monkeypatch, tmp_path: Path
) -> None:
    configure_fakes(monkeypatch, tmp_path)
    before = set(tmp_path.iterdir())
    result = CliRunner().invoke(
        app,
        [
            "code",
            "Change app",
            "--project",
            str(tmp_path),
            "--apply",
            "--dry-run",
            "--validate",
            "--review",
            "--yes",
        ],
    )
    assert result.exit_code == 0, result.output
    assert FakeExecutor.preview_called
    assert not FakeExecutor.apply_called
    assert not FakeValidationPolicy.init_called
    assert not FakeValidationRunner.run_called
    assert FakeReviewer.called
    assert FakeReviewer.received["execution_result"] is None
    assert FakeReviewer.received["validation_requested"] is True
    assert "Dry-run mode" in FakeReviewer.received["validation_skipped_reason"]
    assert set(tmp_path.iterdir()) == before


def test_post_apply_review_runs_after_apply_and_refreshes_source(
    monkeypatch, tmp_path: Path
) -> None:
    configure_fakes(monkeypatch, tmp_path)
    result = CliRunner().invoke(
        app,
        [
            "code",
            "Change app",
            "--project",
            str(tmp_path),
            "--apply",
            "--review",
            "--yes",
        ],
    )
    assert result.exit_code == 0, result.output
    assert EVENTS == ["apply", "review"]
    assert FakeRetriever.retrieve_calls == 2
    assert FakeReviewer.received["execution_result"].status == "applied"


def test_post_apply_review_runs_after_validation_success(
    monkeypatch, tmp_path: Path
) -> None:
    configure_fakes(monkeypatch, tmp_path)
    FakeCoder.validation_commands = ("pytest",)
    result = CliRunner().invoke(
        app,
        [
            "code",
            "Change app",
            "--project",
            str(tmp_path),
            "--apply",
            "--validate",
            "--review",
            "--yes",
        ],
    )
    assert result.exit_code == 0, result.output
    assert EVENTS == ["apply", "validation", "review"]
    assert FakeReviewer.received["validation_result"].status == "passed"
    assert "Validation passed." in result.output
    assert "Verdict: approve" in result.output


def test_post_apply_review_runs_after_validation_is_cancelled(
    monkeypatch, tmp_path: Path
) -> None:
    configure_fakes(monkeypatch, tmp_path)
    FakeCoder.validation_commands = ("pytest",)
    result = CliRunner().invoke(
        app,
        [
            "code",
            "Change app",
            "--project",
            str(tmp_path),
            "--apply",
            "--validate",
            "--review",
        ],
        input="y\nn\n",
    )
    assert result.exit_code == 0, result.output
    assert EVENTS == ["apply", "review"]
    assert not FakeValidationRunner.run_called
    assert FakeReviewer.received["validation_result"] is None
    assert "skipped by the user" in (
        FakeReviewer.received["validation_skipped_reason"]
    )


def test_post_apply_review_runs_after_validation_failure_and_exit_stays_failed(
    monkeypatch, tmp_path: Path
) -> None:
    configure_fakes(monkeypatch, tmp_path)
    FakeCoder.validation_commands = ("pytest",)
    FakeValidationRunner.result = ValidationRunResult(
        "failed",
        (
            ValidationCommandResult(
                "pytest",
                "allowed",
                "failed",
                exit_code=1,
                stderr="failed\n",
            ),
        ),
    )
    result = CliRunner().invoke(
        app,
        [
            "code",
            "Change app",
            "--project",
            str(tmp_path),
            "--apply",
            "--validate",
            "--review",
            "--yes",
        ],
    )
    assert result.exit_code == 1
    assert EVENTS == ["apply", "validation", "review"]
    assert FakeReviewer.received["validation_result"].status == "failed"
    assert "Validation failed." in result.output
    assert "Verdict: approve" in result.output
    assert "Patch remains applied" in result.output


def test_reviewer_failure_after_apply_does_not_rollback_or_hide_results(
    monkeypatch, tmp_path: Path
) -> None:
    configure_fakes(monkeypatch, tmp_path)
    FakeReviewer.error = RuntimeError("invalid reviewer JSON")
    result = CliRunner().invoke(
        app,
        [
            "code",
            "Change app",
            "--project",
            str(tmp_path),
            "--apply",
            "--review",
            "--yes",
        ],
    )
    assert result.exit_code == 1
    assert FakeExecutor.apply_called
    assert "Proposal applied successfully." in result.output
    assert "Review unavailable: invalid reviewer JSON" in result.output
    assert "no rollback was performed" in result.output


def test_reviewer_failure_preserves_rendered_validation_failure(
    monkeypatch, tmp_path: Path
) -> None:
    configure_fakes(monkeypatch, tmp_path)
    FakeCoder.validation_commands = ("pytest",)
    FakeValidationRunner.result = ValidationRunResult(
        "failed",
        (
            ValidationCommandResult(
                "pytest",
                "allowed",
                "failed",
                exit_code=2,
                stderr="validation evidence\n",
            ),
        ),
    )
    FakeReviewer.error = RuntimeError("malformed review")
    result = CliRunner().invoke(
        app,
        [
            "code",
            "Change app",
            "--project",
            str(tmp_path),
            "--apply",
            "--validate",
            "--review",
            "--yes",
        ],
    )
    assert result.exit_code == 1
    assert EVENTS == ["apply", "validation", "review"]
    assert "Validation failed." in result.output
    assert "validation evidence" in result.output
    assert "Proposal applied successfully." in result.output
    assert "Review unavailable: malformed review" in result.output
    assert "no rollback was performed" in result.output


@pytest.mark.parametrize("verdict", ["request_changes", "unable_to_review"])
def test_valid_adverse_verdict_does_not_change_success_exit(
    monkeypatch, tmp_path: Path, verdict: str
) -> None:
    configure_fakes(monkeypatch, tmp_path)
    FakeReviewer.result = ReviewResult(verdict, "Review complete.", ())
    result = CliRunner().invoke(
        app,
        ["code", "Change app", "--project", str(tmp_path), "--review"],
    )
    assert result.exit_code == 0, result.output
    assert f"Verdict: {verdict}" in result.output


def test_review_is_opt_in_for_apply_and_validation_paths(
    monkeypatch, tmp_path: Path
) -> None:
    configure_fakes(monkeypatch, tmp_path)
    FakeCoder.validation_commands = ("pytest",)
    result = CliRunner().invoke(
        app,
        [
            "code",
            "Change app",
            "--project",
            str(tmp_path),
            "--apply",
            "--validate",
            "--yes",
        ],
    )
    assert result.exit_code == 0, result.output
    assert EVENTS == ["apply", "validation"]
    assert not FakeReviewer.called
