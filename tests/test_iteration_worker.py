from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from aegis.controller import ControllerOutcomeCode, ControllerService
from aegis.providers.ollama import ProductionProviderResult
from aegis.runs import (
    AuthorizationGrant,
    BudgetLimits,
    Capability,
    ResourceScope,
    RunCreateRequest,
    RunService,
    RunStore,
)
from aegis.worker import ProductionWorker, WorkerPolicy
from aegis.worker.proposal import ProposalError, parse_proposal
from aegis.worker.context import collect_context
from aegis.workspaces import WorkspaceRootCapability, WorkspaceService, WorkspaceStore


class FakeProvider:
    kind = "local_ollama"

    def __init__(self, payload: dict) -> None:
        self.content = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        self.calls = 0

    def request(self, messages, *, deadline_monotonic, **kwargs):
        self.calls += 1
        return ProductionProviderResult(
            self.content,
            self.kind,
            hashlib.sha256(b"fixture-model").hexdigest(),
            "completed",
            1,
            100,
            len(self.content),
        )


def setup_production(tmp_path: Path, *, clock=None, application_hook=None):
    state = tmp_path / "state"
    runs = RunService(RunStore(state), **({"clock": clock} if clock is not None else {}))
    workspaces = WorkspaceService(
        WorkspaceStore(state),
        **({"clock": clock} if clock is not None else {}),
        **({"application_hook": application_hook} if application_hook is not None else {}),
    )
    grants = tuple(
        AuthorizationGrant("workspace", capability)
        for capability in (
            Capability.RESOURCE_READ,
            Capability.RESOURCE_WRITE,
            Capability.RESOURCE_DELETE,
            Capability.LOCAL_COMMAND_EXECUTE,
        )
    )
    run = runs.create_run(
        RunCreateRequest(
            "change the Python fixture",
            "test",
            scopes=(ResourceScope("workspace", "project", "opaque"),),
            authorization_manifest=grants,
            budget_limits=BudgetLimits(
                runtime_milliseconds=600_000,
                iterations=4,
                model_calls=4,
                execution_actions=8,
                changed_resources=20,
                written_bytes=1_000_000,
            ),
        )
    )
    source = tmp_path / "source"
    source.mkdir()
    (source / "app.py").write_text("value = 1\n", encoding="utf-8")
    (source / "old.py").write_text("old = True\n", encoding="utf-8")
    (source / ".git").mkdir()
    (source / ".git" / "HEAD").write_text("source git sentinel\n", encoding="utf-8")
    (source / "aegis.db").write_bytes(b"source database sentinel")
    (source / ".hidden-token").write_text("password=must-not-be-read\n", encoding="utf-8")
    workspace = workspaces.create_workspace(run.specification.run_id, source).record
    return runs, workspaces, run, workspace, source


def proposal() -> dict:
    return {
        "schema_version": 1,
        "summary": "update fixture",
        "changes": [
            {"path": "new.py", "operation": "create", "reason": "add", "content": "created = True\n"},
            {"path": "app.py", "operation": "modify", "reason": "change", "content": "value = 2\n"},
            {"path": "old.py", "operation": "delete", "reason": "remove", "content": None},
        ],
        "validation_requests": [
            {"recipe": "python_syntax", "paths": ["new.py", "app.py"]}
        ],
        "risks": [],
    }


def test_production_iteration_uses_real_parser_analyzer_and_application_without_source_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs, workspaces, run, workspace, source = setup_production(tmp_path)
    source_before = {
        "app": (source / "app.py").read_bytes(),
        "old": (source / "old.py").read_bytes(),
        "git": (source / ".git" / "HEAD").read_bytes(),
        "db": (source / "aegis.db").read_bytes(),
    }
    monkeypatch.setattr(
        workspaces,
        "capability_validate_python_syntax",
        lambda capability, files, timeout_seconds: ("passed", 13, False),
    )
    provider = FakeProvider(proposal())
    policy = WorkerPolicy(
        "local_ollama",
        "http://127.0.0.1:11434",
        "fixture-model",
        "workspace",
    )
    outcome = ControllerService(runs, workspaces).run_production_iteration(
        run.specification.run_id,
        workspace.workspace_id,
        expected_source_identity_sha256=workspace.source_identity.identity_sha256,
        worker=ProductionWorker(policy, provider),
    )
    assert outcome.code is ControllerOutcomeCode.COMPLETED
    assert outcome.worker_outcome_code == "success"
    assert provider.calls == 1
    persisted_run = runs.store.read(run.specification.run_id)
    assert persisted_run.state.budget_usage.model_calls == 1
    assert persisted_run.state.budget_usage.execution_actions == 2
    assert persisted_run.state.budget_usage.written_bytes == len(b"created = True\nvalue = 2\n")
    tree = workspaces.store.tree_directory(workspace.workspace_id)
    assert (tree / "new.py").read_text() == "created = True\n"
    assert (tree / "app.py").read_text() == "value = 2\n"
    assert not (tree / "old.py").exists()
    assert workspaces.store.read(workspace.workspace_id).application_transaction is None
    assert (source / "app.py").read_bytes() == source_before["app"]
    assert (source / "old.py").read_bytes() == source_before["old"]
    assert (source / ".git" / "HEAD").read_bytes() == source_before["git"]
    assert (source / "aegis.db").read_bytes() == source_before["db"]


def test_production_capability_cannot_be_constructed_with_a_path(tmp_path: Path) -> None:
    with pytest.raises(TypeError):
        WorkspaceRootCapability(tmp_path)  # type: ignore[call-arg]


def test_strict_parser_rejects_duplicate_keys_at_nested_level(tmp_path: Path) -> None:
    runs, workspaces, run, workspace, _ = setup_production(tmp_path)
    leased = workspaces.acquire_lease(
        workspace.workspace_id,
        expected_revision=workspace.revision,
        owner_id="test-owner",
        duration_seconds=300,
    )
    origin = leased.checkpoints[0]
    capability = workspaces.issue_root_capability(
        workspace.workspace_id,
        expected_revision=leased.revision,
        lease_id=leased.lease.lease_id,
        owner_id="test-owner",
        expected_baseline_fingerprint=origin.expected_tree_fingerprint,
        operation_policy_digest="1" * 64,
        attempt_id=run.specification.run_id,
        baseline_checkpoint_id=origin.checkpoint_id,
    )
    raw = b'{"schema_version":1,"summary":"x","changes":[{"path":"a.py","path":"b.py","operation":"create","reason":"x","content":"x"}],"validation_requests":[],"risks":[]}'
    with pytest.raises(ProposalError, match="duplicate"):
        parse_proposal(raw, capability)


def test_context_is_deterministic_bounded_and_never_reads_hidden_entries(tmp_path: Path) -> None:
    runs, workspaces, run, workspace, _ = setup_production(tmp_path)
    leased = workspaces.acquire_lease(
        workspace.workspace_id,
        expected_revision=workspace.revision,
        owner_id="context-owner",
        duration_seconds=300,
    )
    origin = leased.checkpoints[0]
    capability = workspaces.issue_root_capability(
        workspace.workspace_id,
        expected_revision=leased.revision,
        lease_id=leased.lease.lease_id,
        owner_id="context-owner",
        expected_baseline_fingerprint=origin.expected_tree_fingerprint,
        operation_policy_digest="2" * 64,
        attempt_id=run.specification.run_id,
        baseline_checkpoint_id=origin.checkpoint_id,
    )
    first = collect_context("change Python fixture", capability)
    second = collect_context("change Python fixture", capability)
    assert first == second
    assert ".hidden-token" not in first.encoded
    assert "must-not-be-read" not in first.encoded
    assert len(first.encoded.encode()) <= 48 * 1024
    assert json.loads(first.encoded.splitlines()[1])["omissions"]["hidden"] == 1


def test_reviewer_rejection_rolls_back_before_return(tmp_path: Path, monkeypatch) -> None:
    runs, workspaces, run, workspace, source = setup_production(tmp_path)
    monkeypatch.setattr(
        workspaces,
        "capability_validate_python_syntax",
        lambda capability, files, timeout_seconds: ("passed", 4, False),
    )
    policy = WorkerPolicy(
        "local_ollama", "http://127.0.0.1:11434", "fixture-model", "workspace"
    )
    outcome = ControllerService(runs, workspaces).run_production_iteration(
        run.specification.run_id,
        workspace.workspace_id,
        expected_source_identity_sha256=workspace.source_identity.identity_sha256,
        worker=ProductionWorker(policy, FakeProvider(proposal()), reviewer=lambda evidence: False),
    )
    assert outcome.code is ControllerOutcomeCode.WORKER_FAILURE
    assert outcome.worker_outcome_code == "reviewer_rejected"
    tree = workspaces.store.tree_directory(workspace.workspace_id)
    assert (tree / "app.py").read_text() == "value = 1\n"
    assert (tree / "old.py").read_text() == "old = True\n"
    assert not (tree / "new.py").exists()
    persisted = runs.store.read(run.specification.run_id)
    assert persisted.state.budget_usage.model_calls == 1
    assert persisted.state.budget_usage.execution_actions == 2
    assert persisted.state.budget_usage.written_bytes == 0
    assert (source / "app.py").read_text() == "value = 1\n"


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://localhost:11434",
        "http://192.0.2.1:11434",
        "https://127.0.0.1:11434",
        "http://user:secret@127.0.0.1:11434",
        "unix:///tmp/ollama.sock",
    ],
)
def test_worker_policy_rejects_nonliteral_or_unsafe_provider_endpoints(endpoint: str) -> None:
    with pytest.raises(ValueError):
        WorkerPolicy("local_ollama", endpoint, "model", "workspace")


class SimulatedProductionCrash(BaseException):
    pass


@pytest.mark.parametrize(
    ("worker_phase", "application_phase", "reviewer_approves"),
    [
        ("model_call_charged", None, True),
        ("provider_request_started", None, True),
        ("provider_response_received", None, True),
        ("application_action_charged", None, True),
        (None, "preimages_captured", True),
        (None, "staging_complete", True),
        (None, "write_installed", True),
        (None, "deletes_applied", True),
        (None, "application_verified", True),
        ("validation_process_charged", None, True),
        ("validation_process_spawn", None, True),
        ("reviewer_approved", None, True),
        ("reviewer_rejected", None, False),
        (None, "rollback_data_restored", False),
        ("worker_result_ready", None, True),
    ],
)
def test_production_crash_boundaries_restore_or_preserve_exact_state_without_replay(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    worker_phase: str | None,
    application_phase: str | None,
    reviewer_approves: bool,
) -> None:
    now = [datetime(2026, 8, 2, 12, 0, tzinfo=timezone.utc)]

    def application_hook(phase: str) -> None:
        if phase == application_phase:
            raise SimulatedProductionCrash(phase)

    runs, workspaces, run, workspace, source = setup_production(
        tmp_path,
        clock=lambda: now[0],
        application_hook=application_hook,
    )
    monkeypatch.setattr(
        workspaces,
        "capability_validate_python_syntax",
        lambda capability, files, timeout_seconds: ("passed", 4, False),
    )

    def phase_hook(phase: str) -> None:
        if phase == worker_phase:
            raise SimulatedProductionCrash(phase)

    policy = WorkerPolicy(
        "local_ollama", "http://127.0.0.1:11434", "fixture-model", "workspace"
    )
    crashing_worker = ProductionWorker(
        policy,
        FakeProvider(proposal()),
        reviewer=lambda evidence: reviewer_approves,
        phase_hook=phase_hook,
    )
    with pytest.raises(SimulatedProductionCrash):
        ControllerService(runs, workspaces).run_production_iteration(
            run.specification.run_id,
            workspace.workspace_id,
            expected_source_identity_sha256=workspace.source_identity.identity_sha256,
            worker=crashing_worker,
        )
    charged = runs.store.read(run.specification.run_id).state.budget_usage
    assert charged.iterations == 1
    source_sentinels = (
        (source / "app.py").read_bytes(),
        (source / ".git" / "HEAD").read_bytes(),
        (source / "aegis.db").read_bytes(),
    )
    now[0] += timedelta(seconds=301)
    called = False

    class MustNotReplay:
        def __init__(self, worker_policy):
            self.policy = worker_policy

        def run(self, request):
            nonlocal called
            called = True
            raise AssertionError("charged production attempt replayed")

    recovered = ControllerService(runs, workspaces).run_production_iteration(
        run.specification.run_id,
        workspace.workspace_id,
        expected_source_identity_sha256=workspace.source_identity.identity_sha256,
        worker=MustNotReplay(policy),
    )
    assert recovered.code in {
        ControllerOutcomeCode.RECONCILIATION_FAILED,
        ControllerOutcomeCode.UNCOMMITTED_WORKSPACE_CHANGE,
    }
    assert not called
    final_usage = runs.store.read(run.specification.run_id).state.budget_usage
    assert final_usage.model_calls == charged.model_calls
    assert final_usage.execution_actions == charged.execution_actions
    verification = workspaces.verify_workspace(workspace.workspace_id)
    assert verification.valid
    assert verification.observed_fingerprint == workspace.current_tree_fingerprint
    assert (
        (source / "app.py").read_bytes(),
        (source / ".git" / "HEAD").read_bytes(),
        (source / "aegis.db").read_bytes(),
    ) == source_sentinels
