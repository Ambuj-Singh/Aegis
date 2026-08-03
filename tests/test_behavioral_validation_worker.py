from __future__ import annotations

import os
from pathlib import Path

from aegis.controller.models import ControllerOutcomeCode
from aegis.controller.service import ControllerService
from aegis.sandbox.models import (
    SandboxCapabilityResult,
    SandboxResultCode,
    ValidationResourceEvidence,
)
from aegis.sandbox.recipes import SandboxPolicy
from aegis.sandbox.service import (
    BackendExecutionResult,
    PreparedSandbox,
    SandboxService,
)
from aegis.worker.models import WorkerPolicy
from aegis.worker.service import ProductionWorker

from tests.test_iteration_worker import FakeProvider, proposal, setup_production


class UnavailableBackend:
    policy = SandboxPolicy()

    def probe(self):
        return SandboxCapabilityResult(
            False,
            self.policy.digest,
            SandboxResultCode.SANDBOX_UNAVAILABLE,
            "1" * 64,
            "x86_64",
            ("cgroup_v2_delegation",),
        )


class PassingBackend(UnavailableBackend):
    def probe(self):
        return SandboxCapabilityResult(
            True, self.policy.digest, SandboxResultCode.PASSED, "2" * 64, "x86_64"
        )

    def prepare(self, sandbox_root, input_root, selected_tests):
        assert (input_root / "tests" / "test_app.py").is_file()
        return PreparedSandbox("aegis/test-sandbox", os.getpid(), 1)

    def execute(self, prepared):
        return BackendExecutionResult(
            SandboxResultCode.PASSED,
            "zero",
            b"1 passed\n",
            b"",
            ValidationResourceEvidence(
                duration_milliseconds=10,
                process_count=2,
                cpu_milliseconds=5,
                memory_peak_bytes=1024,
                output_bytes=9,
            ),
        )

    def cleanup(self, prepared):
        return True


def behavioral_proposal() -> dict:
    value = proposal()
    value["validation_requests"] = [{"recipe": "python_pytest_explicit_v1"}]
    return value


def test_unavailable_sandbox_executes_no_project_code_and_rolls_back(tmp_path: Path) -> None:
    runs, workspaces, run, workspace, source = setup_production(tmp_path)
    baseline = (source / "app.py").read_bytes()
    sandbox = SandboxService(workspaces, UnavailableBackend())
    policy = WorkerPolicy(
        "local_ollama",
        "http://127.0.0.1:11434",
        "fixture-model",
        "workspace",
        allowed_validation_recipes=("python_pytest_explicit_v1",),
    )
    outcome = ControllerService(runs, workspaces).run_production_iteration(
        run.specification.run_id,
        workspace.workspace_id,
        expected_source_identity_sha256=workspace.source_identity.identity_sha256,
        worker=ProductionWorker(
            policy,
            FakeProvider(behavioral_proposal()),
            sandbox_service=sandbox,
        ),
    )
    assert outcome.code is ControllerOutcomeCode.WORKER_FAILURE
    assert outcome.worker_outcome_code == "sandbox_unavailable"
    persisted = runs.store.read(run.specification.run_id)
    assert persisted.state.budget_usage.execution_actions == 1
    assert (source / "app.py").read_bytes() == baseline
    assert workspaces.store.read(workspace.workspace_id).validation_transaction is None


def test_fake_backend_exercises_real_projection_transaction_and_receipt(tmp_path: Path) -> None:
    runs, workspaces, run, _old_workspace, source = setup_production(tmp_path)
    (source / "tests").mkdir()
    (source / "tests" / "test_app.py").write_text(
        "def test_value():\n    from app import value\n    assert value == 2\n",
        encoding="utf-8",
    )
    workspace = workspaces.create_workspace(run.specification.run_id, source).record
    sandbox = SandboxService(workspaces, PassingBackend())
    policy = WorkerPolicy(
        "local_ollama",
        "http://127.0.0.1:11434",
        "fixture-model",
        "workspace",
        allowed_validation_recipes=("python_pytest_explicit_v1",),
    )
    outcome = ControllerService(runs, workspaces).run_production_iteration(
        run.specification.run_id,
        workspace.workspace_id,
        expected_source_identity_sha256=workspace.source_identity.identity_sha256,
        worker=ProductionWorker(
            policy,
            FakeProvider(behavioral_proposal()),
            sandbox_service=sandbox,
        ),
    )
    assert outcome.code is ControllerOutcomeCode.COMPLETED
    persisted = workspaces.store.read(workspace.workspace_id)
    assert persisted.validation_transaction is None
    assert len(persisted.recent_validation_receipts) == 1
    assert persisted.recent_validation_receipts[0].result_code is SandboxResultCode.PASSED
    assert runs.store.read(run.specification.run_id).state.budget_usage.execution_actions == 3
