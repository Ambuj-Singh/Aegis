"""Honest control-only CLI for disposable workspaces and checkpoints."""

from __future__ import annotations

import sys

from rich.console import Console
from rich.table import Table
import typer

from aegis.workspaces.models import DEFAULT_LIST_LIMIT, MAX_LIST_LIMIT
from aegis.workspaces.service import WorkspaceService, WorkspaceServiceError
from aegis.workspaces.store import WorkspaceStoreError


workspace_app = typer.Typer(
    help="Inspect, verify, and discard Aegis disposable workspaces.",
    no_args_is_help=True,
)
checkpoint_app = typer.Typer(
    help="Inspect and verify checkpoints within one workspace.",
    no_args_is_help=True,
)


def _service() -> WorkspaceService:
    return WorkspaceService()


def _console() -> Console:
    return Console(file=sys.stdout, color_system=None, force_terminal=False, width=220)


def _fail(message: str) -> None:
    typer.secho(message, fg=typer.colors.RED, err=True)
    raise typer.Exit(code=1)


@workspace_app.command("list")
def list_workspaces(
    limit: int = typer.Option(DEFAULT_LIST_LIMIT, "--limit", min=1, max=MAX_LIST_LIMIT),
    after: str | None = typer.Option(None, "--after"),
    include_discarded: bool = typer.Option(
        False,
        "--include-discarded",
        help="Include bounded recent discarded workspace history.",
    ),
) -> None:
    """List bounded workspace metadata without creating storage."""

    try:
        service = _service()
        records, cursor = service.list_workspaces(
            limit=limit,
            after=after,
            include_discarded=include_discarded,
        )
        archive = service.catalog_archive_status() if include_discarded else None
    except (WorkspaceStoreError, WorkspaceServiceError, ValueError, OSError) as exc:
        _fail(f"Unable to list workspaces: {exc}")
    if not records:
        typer.echo(
            "No recent disposable workspaces."
            if include_discarded
            else "No active disposable workspaces."
        )
        if archive is not None:
            typer.echo(f"Archived discarded count : {archive.archived_discarded_count}")
            typer.echo(f"Archive cumulative SHA-256: {archive.cumulative_sha256}")
            typer.echo(
                "Archive compaction pending: "
                + ("yes" if archive.compaction_pending else "no")
            )
        return
    table = Table(
        title=(
            "Active and Recent Discarded Workspaces"
            if include_discarded
            else "Active Disposable Workspaces"
        )
    )
    for heading in (
        "Workspace ID",
        "Run ID",
        "Lifecycle",
        "Revision",
        "Source kind",
        "Created (UTC)",
    ):
        table.add_column(heading)
    for record in records:
        table.add_row(
            record.workspace_id,
            record.run_id,
            record.lifecycle.value,
            str(record.revision),
            record.source_identity.kind,
            record.created_at_utc,
        )
    _console().print(table)
    if cursor:
        typer.echo(f"Next cursor: {cursor}")
    if archive is not None:
        typer.echo(f"Archived discarded count : {archive.archived_discarded_count}")
        typer.echo(f"Archive cumulative SHA-256: {archive.cumulative_sha256}")
        typer.echo(
            "Archive compaction pending: "
            + ("yes" if archive.compaction_pending else "no")
        )


@workspace_app.command("status")
def workspace_status(workspace_id: str) -> None:
    """Show redacted workspace and source-integrity metadata."""

    try:
        status = _service().status(workspace_id)
    except (WorkspaceStoreError, WorkspaceServiceError, ValueError, OSError) as exc:
        _fail(f"Unable to read workspace: {exc}")
    record = status.record
    origin = record.checkpoints[0] if record.checkpoints else None
    typer.echo(f"Workspace ID          : {record.workspace_id}")
    typer.echo(f"Run ID                : {record.run_id}")
    typer.echo(f"Lifecycle             : {record.lifecycle.value}")
    typer.echo(f"Revision              : {record.revision}")
    typer.echo(f"Created (UTC)         : {record.created_at_utc}")
    typer.echo(f"Source identity SHA-256: {record.source_identity.identity_sha256}")
    typer.echo(f"Source kind           : {record.source_identity.kind}")
    typer.echo(f"Source fingerprint    : {record.source_fingerprint}")
    typer.echo(f"Source status         : {status.source_status}")
    typer.echo(f"Lease status          : {'stale' if status.effective_lease_stale else ('active' if record.lease else 'none')}")
    typer.echo(f"Checkpoints           : {len(record.checkpoints)}")
    typer.echo(f"Reserved bytes        : {record.reserved_bytes}")
    if origin is not None:
        typer.echo(f"Projected files       : {origin.file_count}")
        typer.echo(f"Projected directories : {origin.directory_count}")
        typer.echo(f"Projected bytes       : {origin.projected_bytes}")
    if record.restore_transaction is not None:
        typer.echo(f"Restore phase         : {record.restore_transaction.phase.value}")
    typer.echo("Source path           : redacted")


@workspace_app.command("verify")
def verify_workspace(workspace_id: str) -> None:
    """Verify a stable workspace tree under its existing shared lock."""

    try:
        result = _service().verify_workspace(workspace_id)
    except (WorkspaceStoreError, WorkspaceServiceError, ValueError, OSError) as exc:
        _fail(f"Unable to verify workspace: {exc}")
    typer.echo(f"Workspace ID          : {result.workspace_id}")
    typer.echo(f"Verification          : {'valid' if result.valid else 'invalid'}")
    if result.observed_fingerprint:
        typer.echo(f"Observed fingerprint  : {result.observed_fingerprint}")
    for warning in result.warnings:
        typer.echo(f"Warning               : {warning}")
    if not result.valid:
        raise typer.Exit(code=1)


@workspace_app.command("discard")
def discard_workspace(
    workspace_id: str,
    if_revision: int = typer.Option(..., "--if-revision", min=1),
    yes: bool = typer.Option(False, "--yes"),
) -> None:
    """Discard one owned workspace; never delete its source project."""

    if not yes and not typer.confirm(
        f"Discard workspace {workspace_id}? Its source project will not be changed."
    ):
        typer.echo("Workspace discard cancelled; no files were removed.")
        return
    try:
        outcome = _service().discard_workspace(
            workspace_id,
            expected_revision=if_revision,
        )
    except (WorkspaceStoreError, WorkspaceServiceError, ValueError, OSError) as exc:
        _fail(f"Unable to discard workspace: {exc}")
    typer.echo(f"Workspace discarded: {outcome.record.workspace_id}")
    typer.echo("The source project was not modified.")


@checkpoint_app.command("list")
def list_checkpoints(
    workspace_id: str = typer.Argument(..., help="Owning workspace UUID."),
    limit: int = typer.Option(DEFAULT_LIST_LIMIT, "--limit", min=1, max=MAX_LIST_LIMIT),
    after: str | None = typer.Option(None, "--after"),
) -> None:
    """List checkpoints within one explicitly addressed workspace."""

    try:
        checkpoints, cursor = _service().list_checkpoints(
            workspace_id,
            limit=limit,
            after=after,
        )
    except (WorkspaceStoreError, WorkspaceServiceError, ValueError, OSError) as exc:
        _fail(f"Unable to list checkpoints: {exc}")
    if not checkpoints:
        typer.echo("No checkpoints in this workspace.")
        return
    table = Table(title=f"Checkpoints for {workspace_id}")
    for heading in (
        "Checkpoint ID",
        "Kind",
        "Lifecycle",
        "Files",
        "Directories",
        "Bytes",
        "Created (UTC)",
    ):
        table.add_column(heading)
    for item in checkpoints:
        table.add_row(
            item.checkpoint_id,
            item.kind.value,
            item.lifecycle.value,
            str(item.file_count),
            str(item.directory_count),
            str(item.projected_bytes),
            item.created_at_utc,
        )
    _console().print(table)
    if cursor:
        typer.echo(f"Next cursor: {cursor}")


@checkpoint_app.command("status")
def checkpoint_status(workspace_id: str, checkpoint_id: str) -> None:
    """Show one checkpoint by workspace and checkpoint UUID."""

    try:
        descriptor, runtime = _service().checkpoint_status(workspace_id, checkpoint_id)
    except (WorkspaceStoreError, WorkspaceServiceError, ValueError, OSError) as exc:
        _fail(f"Unable to read checkpoint: {exc}")
    typer.echo(f"Workspace ID          : {workspace_id}")
    typer.echo(f"Checkpoint ID         : {descriptor.checkpoint_id}")
    typer.echo(f"Kind                  : {descriptor.kind.value}")
    typer.echo(f"Lifecycle             : {descriptor.lifecycle.value}")
    typer.echo(f"Integrity             : {runtime.integrity_status.value}")
    typer.echo(f"Restore status        : {runtime.restore_status.value}")
    typer.echo(f"Tree fingerprint      : {descriptor.expected_tree_fingerprint}")
    typer.echo(f"Manifest SHA-256      : {descriptor.manifest_sha256}")
    typer.echo(f"Files/directories     : {descriptor.file_count}/{descriptor.directory_count}")
    typer.echo(f"Projected bytes       : {descriptor.projected_bytes}")
    typer.echo(f"Created (UTC)         : {descriptor.created_at_utc}")


@checkpoint_app.command("verify")
def verify_checkpoint(workspace_id: str, checkpoint_id: str) -> None:
    """Verify one immutable checkpoint without mutating metadata."""

    try:
        result = _service().verify_checkpoint(workspace_id, checkpoint_id)
    except (WorkspaceStoreError, WorkspaceServiceError, ValueError, OSError) as exc:
        _fail(f"Unable to verify checkpoint: {exc}")
    typer.echo(f"Workspace ID          : {workspace_id}")
    typer.echo(f"Checkpoint ID         : {checkpoint_id}")
    typer.echo(f"Verification          : {'valid' if result.valid else 'invalid'}")
    if result.observed_fingerprint:
        typer.echo(f"Observed fingerprint  : {result.observed_fingerprint}")
    for warning in result.warnings:
        typer.echo(f"Warning               : {warning}")
    if not result.valid:
        raise typer.Exit(code=1)
