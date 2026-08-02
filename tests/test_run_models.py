from dataclasses import replace

import pytest

from aegis.runs.models import (
    AuthorizationGrant,
    BudgetLimits,
    Capability,
    CriterionEvaluation,
    CriterionStatus,
    ResourceScope,
    RunCreateRequest,
    RunValidationError,
    SuccessCriterionDefinition,
)
from aegis.runs.service import RunService
from aegis.runs.store import RunStore


def test_scope_locator_is_opaque_but_bounded() -> None:
    scope = ResourceScope("primary", "future.domain", "opaque://not-canonicalized")
    assert scope.locator == "opaque://not-canonicalized"
    with pytest.raises(RunValidationError, match="control characters"):
        ResourceScope("primary", "future.domain", "secret\nvalue")


def test_fixed_capability_and_no_wildcards() -> None:
    with pytest.raises((ValueError, RunValidationError)):
        AuthorizationGrant("scope", Capability("*"))
    with pytest.raises(RunValidationError, match="unsupported characters"):
        ResourceScope("*", "resource", "opaque")


def test_budget_bounds_and_exact_limits() -> None:
    limits = BudgetLimits(
        runtime_milliseconds=604_800_000,
        iterations=1000,
        model_calls=5000,
        execution_actions=1000,
        changed_resources=1024,
        written_bytes=1_073_741_824,
        consecutive_no_progress=100,
    )
    assert limits.changed_resources == 1024
    with pytest.raises(RunValidationError, match="between"):
        replace(limits, changed_resources=1025)


def test_criterion_evidence_is_bounded() -> None:
    CriterionEvaluation("done", CriterionStatus.PASSED, "é" * 256)
    with pytest.raises(RunValidationError, match="512 UTF-8 bytes"):
        CriterionEvaluation("done", CriterionStatus.PASSED, "é" * 257)


def test_duplicate_scopes_grants_criteria_and_counters_are_rejected(tmp_path) -> None:
    service = RunService(RunStore(tmp_path / "state"))
    request = RunCreateRequest(
        goal="goal",
        domain_id="test",
        scopes=(
            ResourceScope("same", "file", "one"),
            ResourceScope("same", "file", "two"),
        ),
    )
    with pytest.raises(RunValidationError, match="duplicate scope"):
        service.create_run(request)

    with pytest.raises(RunValidationError, match="unknown scope"):
        service.create_run(
            RunCreateRequest(
                "goal",
                "test",
                authorization_manifest=(
                    AuthorizationGrant("missing", Capability.RESOURCE_READ),
                ),
            )
        )

    criterion = SuccessCriterionDefinition(
        "same", "criterion", monotonic_counter_ids=("count",)
    )
    with pytest.raises(RunValidationError, match="duplicate criterion"):
        service.create_run(
            RunCreateRequest("goal", "test", success_criteria=(criterion, criterion))
        )

    with pytest.raises(RunValidationError, match="duplicate progress counter"):
        service.create_run(
            RunCreateRequest(
                "goal",
                "test",
                success_criteria=(
                    criterion,
                    SuccessCriterionDefinition(
                        "other", "other", monotonic_counter_ids=("count",)
                    ),
                ),
            )
        )
