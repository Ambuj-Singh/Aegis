"""Public CLI for bounded run-control records."""

from __future__ import annotations

import json
import sys

from rich.console import Console
from rich.table import Table
import typer

from aegis.runs.models import (
    AuthorizationGrant,
    BudgetLimits,
    Capability,
    ResourceScope,
    RunCreateRequest,
    RunValidationError,
    SuccessCriterionDefinition,
)
from aegis.runs.service import RunService, RunServiceError
from aegis.runs.store import MAX_LIST_LIMIT, RunStoreError


run_app = typer.Typer(
    help="Create and inspect bounded run-control records.",
    no_args_is_help=True,
)


def _service() -> RunService:
    return RunService()


def _fail(message: str) -> None:
    typer.secho(message, fg=typer.colors.RED, err=True)
    raise typer.Exit(code=1)


def _console() -> Console:
    return Console(file=sys.stdout, color_system=None, force_terminal=False, width=220)


def _json_object(value: str, name: str) -> dict[str, object]:
    try:
        decoded = json.loads(value)
    except json.JSONDecodeError as exc:
        raise RunValidationError(f"invalid {name} JSON: {exc.msg}") from exc
    if not isinstance(decoded, dict):
        raise RunValidationError(f"{name} must be a JSON object")
    return decoded


@run_app.command("create")
def create_run(
    goal: str = typer.Argument(..., help="Bounded run goal; do not include secrets."),
    domain: str = typer.Option(..., "--domain", help="Domain adapter identifier."),
    scope: list[str] | None = typer.Option(
        None,
        "--scope",
        help='Repeatable JSON: {"scope_id":"...","resource_type":"...","locator":"..."}.',
    ),
    grant: list[str] | None = typer.Option(
        None,
        "--grant",
        help="Repeatable SCOPE_ID:CAPABILITY grant.",
    ),
    criterion: list[str] | None = typer.Option(
        None,
        "--criterion",
        help='Repeatable JSON criterion definition.',
    ),
    runtime_seconds: int = typer.Option(3600, "--runtime-seconds"),
    max_iterations: int = typer.Option(25, "--max-iterations"),
    max_model_calls: int = typer.Option(50, "--max-model-calls"),
    max_execution_actions: int = typer.Option(25, "--max-execution-actions"),
    max_changed_resources: int = typer.Option(100, "--max-changed-resources"),
    max_written_bytes: int = typer.Option(10_485_760, "--max-written-bytes"),
    stagnation_limit: int = typer.Option(3, "--stagnation-limit"),
) -> None:
    """Create an inert run-control record; no worker is started."""

    try:
        scopes_list: list[ResourceScope] = []
        for value in scope or []:
            decoded_scope = _json_object(value, "scope")
            expected_scope_fields = {"scope_id", "resource_type", "locator"}
            if set(decoded_scope) != expected_scope_fields:
                raise RunValidationError(
                    "scope must contain exactly scope_id, resource_type, and locator"
                )
            scopes_list.append(ResourceScope(**decoded_scope))
        scopes = tuple(scopes_list)
        grants: list[AuthorizationGrant] = []
        for value in grant or []:
            scope_id, separator, capability = value.partition(":")
            if not separator:
                raise RunValidationError("grant must use SCOPE_ID:CAPABILITY")
            grants.append(AuthorizationGrant(scope_id, Capability(capability)))
        criteria: list[SuccessCriterionDefinition] = []
        for value in criterion or []:
            decoded = _json_object(value, "criterion")
            unknown = set(decoded) - {
                "criterion_id", "description", "required", "evaluator_id",
                "monotonic_counter_ids",
            }
            if unknown:
                raise RunValidationError(
                    f"criterion contains unknown fields: {', '.join(sorted(unknown))}"
                )
            if "monotonic_counter_ids" in decoded:
                counters = decoded["monotonic_counter_ids"]
                if not isinstance(counters, list) or not all(isinstance(item, str) for item in counters):
                    raise RunValidationError("criterion monotonic_counter_ids must be a string list")
                decoded["monotonic_counter_ids"] = tuple(counters)
            criteria.append(SuccessCriterionDefinition(**decoded))
        budgets = BudgetLimits(
            runtime_milliseconds=runtime_seconds * 1000,
            iterations=max_iterations,
            model_calls=max_model_calls,
            execution_actions=max_execution_actions,
            changed_resources=max_changed_resources,
            written_bytes=max_written_bytes,
            consecutive_no_progress=stagnation_limit,
        )
        record = _service().create_run(
            RunCreateRequest(
                goal=goal,
                domain_id=domain,
                scopes=scopes,
                authorization_manifest=tuple(grants),
                success_criteria=tuple(criteria),
                budget_limits=budgets,
            )
        )
    except (RunStoreError, RunServiceError, RunValidationError, ValueError, TypeError, OSError) as exc:
        _fail(f"Unable to create run: {exc}")

    typer.echo(f"Run ID: {record.specification.run_id}")
    typer.echo(
        "Run control record created. No worker was started and no authorized "
        "capability was exercised."
    )


@run_app.command("status")
def run_status(
    run_id: str = typer.Argument(..., help="Canonical run UUID."),
    show_goal: bool = typer.Option(False, "--show-goal", help="Display the goal text."),
) -> None:
    """Show one run without creating or changing storage."""

    try:
        status = _service().status(run_id)
    except (RunStoreError, RunServiceError, RunValidationError, ValueError, OSError) as exc:
        _fail(f"Unable to read run: {exc}")

    record = status.record
    state = record.state
    specification = record.specification
    typer.echo(f"Run ID               : {specification.run_id}")
    typer.echo(f"Domain               : {specification.domain_id}")
    typer.echo(f"Lifecycle            : {state.lifecycle.value}")
    typer.echo(f"Revision             : {state.revision}")
    typer.echo(f"Control intent       : {state.control_intent.value}")
    typer.echo(f"Created (UTC)        : {specification.created_at_utc}")
    if show_goal:
        typer.echo(f"Goal                 : {specification.goal}")
    else:
        typer.echo(f"Goal SHA-256          : {status.goal_sha256}")
        typer.echo(f"Goal UTF-8 bytes      : {status.goal_utf8_bytes}")
    typer.echo(f"Active runtime (ms)  : {status.active_runtime_milliseconds}")
    typer.echo(f"Runtime limit reached: {'yes' if status.runtime_deadline_reached else 'no'}")
    typer.echo(f"Lease status         : {'stale' if status.lease_stale else ('active' if state.lease else 'none')}")
    typer.echo(f"Pending approvals    : {len(status.pending_approval_ids)}")
    if status.pending_approval_ids:
        typer.echo(f"Pending request IDs  : {', '.join(status.pending_approval_ids)}")
    if status.expired_approval_ids:
        typer.echo(
            "Expired approval IDs : "
            + ", ".join(status.expired_approval_ids)
        )
    if state.block_reason is not None:
        typer.echo(f"Block reason         : {state.block_reason.value}")
    if specification.scopes:
        typer.echo("Scopes:")
        for item in specification.scopes:
            typer.echo(f"  - {item.scope_id} ({item.resource_type})")
    if state.criterion_evaluations:
        typer.echo("Criteria:")
        for item in state.criterion_evaluations:
            typer.echo(f"  - {item.criterion_id}: {item.status.value}")
    usage = state.budget_usage
    limits = specification.budget_limits
    typer.echo(
        "Budget usage         : "
        f"iterations {usage.iterations}/{limits.iterations}; "
        f"model calls {usage.model_calls}/{limits.model_calls}; "
        f"actions {usage.execution_actions}/{limits.execution_actions}; "
        f"resources {usage.changed_resources}/{limits.changed_resources}; "
        f"bytes {usage.written_bytes}/{limits.written_bytes}"
    )


@run_app.command("list")
def list_runs(
    limit: int = typer.Option(50, "--limit", min=1, max=MAX_LIST_LIMIT),
    after: str | None = typer.Option(None, "--after", help="Canonical UUID pagination cursor."),
) -> None:
    """List bounded safe summaries without changing storage."""

    try:
        records, next_cursor = _service().list_runs(limit=limit, after=after)
    except (RunStoreError, RunServiceError, RunValidationError, ValueError, OSError) as exc:
        _fail(f"Unable to list runs: {exc}")
    if not records:
        typer.echo("No run control records.")
        return

    table = Table(title="Run Control Records")
    for heading in (
        "Run ID", "Domain", "Lifecycle", "Revision", "Intent", "Created (UTC)", "Runtime (ms)"
    ):
        table.add_column(heading)
    for record in records:
        table.add_row(
            record.specification.run_id,
            record.specification.domain_id,
            record.state.lifecycle.value,
            str(record.state.revision),
            record.state.control_intent.value,
            record.specification.created_at_utc,
            (
                f"{record.state.budget_usage.runtime_milliseconds}/"
                f"{record.specification.budget_limits.runtime_milliseconds}"
            ),
        )
    _console().print(table)
    if next_cursor:
        typer.echo(f"Next cursor: {next_cursor}")


@run_app.command("approvals")
def list_approvals(
    run_id: str = typer.Argument(..., help="Canonical run UUID."),
) -> None:
    """List bounded approval summaries without changing storage."""

    try:
        approvals = _service().list_approvals(run_id)
    except (RunStoreError, RunServiceError, RunValidationError, ValueError, OSError) as exc:
        _fail(f"Unable to list approvals: {exc}")
    if not approvals:
        typer.echo("No retained approval requests.")
        return
    table = Table(title="Approval Requests")
    for heading in (
        "Request ID", "Capability", "Scope", "Action", "Safe summary", "Risk",
        "Status", "Created (UTC)", "Expires (UTC)",
    ):
        table.add_column(heading)
    for view in approvals:
        item = view.request
        if view.expired_pending:
            status = "expired (unprocessed)"
        elif view.expired_unusable:
            status = f"{item.status.value} (expired/unusable)"
        else:
            status = item.status.value
        table.add_row(
            item.request_id,
            item.capability.value,
            item.scope_id,
            item.action_type,
            item.safe_summary,
            item.risk_level.value,
            status,
            item.created_at_utc,
            item.expires_at_utc,
        )
    _console().print(table)


def _resolve_approval_cli(
    *,
    run_id: str,
    request_id: str,
    expected_revision: int,
    yes: bool,
    approved: bool,
) -> None:
    verb = "approve" if approved else "reject"
    if not yes and not typer.confirm(
        f"{verb.capitalize()} request {request_id} for run {run_id}?"
    ):
        typer.echo("Cancelled; approval state was not changed.")
        return
    try:
        service = _service()
        record = (
            service.approve_request(
                run_id, request_id, expected_revision=expected_revision
            )
            if approved
            else service.reject_request(
                run_id, request_id, expected_revision=expected_revision
            )
        )
    except (RunStoreError, RunServiceError, RunValidationError, ValueError, OSError) as exc:
        _fail(f"Unable to {verb} approval: {exc}")
    outcome = "approved" if approved else "rejected"
    typer.echo(
        f"Approval request {outcome}. Run remains {record.state.lifecycle.value}; "
        "no worker was started."
    )


@run_app.command("approve")
def approve_request(
    run_id: str = typer.Argument(..., help="Canonical run UUID."),
    request_id: str = typer.Argument(..., help="Canonical approval request UUID."),
    expected_revision: int = typer.Option(..., "--if-revision", min=1),
    yes: bool = typer.Option(False, "--yes", "-y"),
) -> None:
    """Approve one exact pending action without resuming the run."""

    _resolve_approval_cli(
        run_id=run_id,
        request_id=request_id,
        expected_revision=expected_revision,
        yes=yes,
        approved=True,
    )


@run_app.command("reject")
def reject_request(
    run_id: str = typer.Argument(..., help="Canonical run UUID."),
    request_id: str = typer.Argument(..., help="Canonical approval request UUID."),
    expected_revision: int = typer.Option(..., "--if-revision", min=1),
    yes: bool = typer.Option(False, "--yes", "-y"),
) -> None:
    """Reject one exact pending action without resuming the run."""

    _resolve_approval_cli(
        run_id=run_id,
        request_id=request_id,
        expected_revision=expected_revision,
        yes=yes,
        approved=False,
    )


@run_app.command("cancel")
def cancel_run(
    run_id: str = typer.Argument(..., help="Canonical run UUID."),
    expected_revision: int | None = typer.Option(None, "--if-revision", min=1),
    yes: bool = typer.Option(False, "--yes", "-y", help="Cancel without confirmation."),
) -> None:
    """Cancel an inactive run or request a running controller to stop."""

    try:
        service = _service()
        current = service.status(run_id).record
        revision = current.state.revision if expected_revision is None else expected_revision
        if not yes and not typer.confirm(f"Cancel run {run_id}?"):
            typer.echo("Cancelled; run state was not changed.")
            return
        record = service.cancel_run(run_id, expected_revision=revision)
    except (RunStoreError, RunServiceError, RunValidationError, ValueError, OSError) as exc:
        _fail(f"Unable to cancel run: {exc}")

    if record.state.lifecycle.value == "running":
        typer.echo("Stop intent recorded; the active controller must acknowledge it.")
    else:
        typer.echo("Run cancelled.")
