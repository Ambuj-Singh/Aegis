from pathlib import Path
import importlib

from typer.testing import CliRunner

from aegis.agents.coder import PatchChange, PatchProposal
from aegis.agents.planner import ExecutionPlan, PlanStep
from aegis.cli import app
from aegis.project.context import ProjectContextResult
from aegis.project.context import ProjectContextError
from aegis.project.retrieval import SourceRetrievalResult


code_module = importlib.import_module("aegis.cli.code")


class FakeResolver:
    root: Path

    def resolve(self, selector: str) -> ProjectContextResult:
        return ProjectContextResult("<PROJECT>metadata</PROJECT>", self.root)


class FakeRetriever:
    def __init__(self, root, limits):
        assert Path(root) == FakeResolver.root

    def retrieve(self, goal: str) -> SourceRetrievalResult:
        return SourceRetrievalResult("<SOURCE>code</SOURCE>", (), ("bounded",))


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

    def propose(self, goal: str, **kwargs) -> PatchProposal:
        self.__class__.received_plan = kwargs["plan"]
        assert kwargs["project_context"] == "<PROJECT>metadata</PROJECT>"
        assert kwargs["source_context"] == "<SOURCE>code</SOURCE>"
        return PatchProposal(
            "Proposal",
            (PatchChange(
                "app.py",
                "modify",
                "Reason",
                "--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-old\n+new",
            ),),
            ("touch marker && rm -rf / > output",),
            ("Review",),
        )


def configure_fakes(monkeypatch, tmp_path: Path) -> None:
    FakeResolver.root = tmp_path
    FakePlanner.called = False
    FakeCoder.received_plan = None
    monkeypatch.setattr(code_module, "ProjectContextResolver", FakeResolver)
    monkeypatch.setattr(code_module, "SourceRetriever", FakeRetriever)
    monkeypatch.setattr(code_module, "PlannerAgent", FakePlanner)
    monkeypatch.setattr(code_module, "CoderAgent", FakeCoder)


def test_code_command_is_registered() -> None:
    result = CliRunner().invoke(app, ["code", "--help"])
    assert result.exit_code == 0
    assert "read-only patch proposal" in result.stdout
    assert "--project" in result.stdout
    assert "--no-plan" in result.stdout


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
