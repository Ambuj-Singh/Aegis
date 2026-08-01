import typer

from aegis.agents.coder import (
    DEFAULT_MAX_CHANGES,
    DEFAULT_MAX_PATCH_BYTES,
    CoderAgent,
    CoderLimits,
    PatchProposal,
)
from aegis.agents.planner import PlannerAgent
from aegis.config import CODING_MODEL
from aegis.execution import ExecutionError, PatchExecutor
from aegis.project import (
    DEFAULT_MAX_CONTEXT_BYTES,
    DEFAULT_MAX_FILES,
    DEFAULT_MAX_FILE_BYTES,
    ProjectContextError,
    ProjectContextResolver,
    RetrievalLimits,
    SourceRetrievalError,
    SourceRetriever,
)


def code(
    goal: str = typer.Argument(
        ...,
        help="The software change to propose without applying it.",
    ),
    project: str = typer.Option(
        ...,
        "--project",
        help="Indexed project ID, name, root, or direct directory path.",
    ),
    no_plan: bool = typer.Option(
        False,
        "--no-plan",
        help="Skip planner generation and propose directly from project context.",
    ),
    apply: bool = typer.Option(
        False,
        "--apply",
        help="Apply the validated proposal after explicit approval.",
    ),
    yes: bool = typer.Option(
        False,
        "--yes",
        help="Approve application non-interactively; requires --apply.",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Validate and preview application without any filesystem writes.",
    ),
    max_files: int = typer.Option(
        DEFAULT_MAX_FILES,
        "--max-files",
        min=1,
        help="Maximum source files to include.",
    ),
    max_file_bytes: int = typer.Option(
        DEFAULT_MAX_FILE_BYTES,
        "--max-file-bytes",
        min=1,
        help="Maximum allowed size of a source candidate.",
    ),
    max_context_bytes: int = typer.Option(
        DEFAULT_MAX_CONTEXT_BYTES,
        "--max-context-bytes",
        min=1,
        help="Maximum encoded size of the complete source wrapper.",
    ),
    max_changes: int = typer.Option(
        DEFAULT_MAX_CHANGES,
        "--max-changes",
        min=1,
        help="Maximum number of proposed file changes.",
    ),
    max_patch_bytes: int = typer.Option(
        DEFAULT_MAX_PATCH_BYTES,
        "--max-patch-bytes",
        min=1,
        help="Maximum encoded patch size for each change.",
    ),
) -> None:
    """Generate a validated, read-only patch proposal for human review."""
    if dry_run and not apply:
        _fail("--dry-run requires --apply.")
    if yes and not apply:
        _fail("--yes requires --apply.")

    typer.echo()
    typer.echo("Aegis Coder — read-only proposal")
    typer.echo(f"Model: {CODING_MODEL}")
    typer.echo()

    try:
        context_result = ProjectContextResolver().resolve(project)
    except ProjectContextError as exc:
        _fail(f"Project context error: {exc}")

    for warning in context_result.warnings:
        _warn(f"Project context warning: {warning}")

    try:
        retrieval_limits = RetrievalLimits(
            max_files=max_files,
            max_file_bytes=max_file_bytes,
            max_context_bytes=max_context_bytes,
        )
        retriever = SourceRetriever(
            context_result.project_root,
            limits=retrieval_limits,
        )
        source_result = retriever.retrieve(goal)
    except (SourceRetrievalError, ValueError) as exc:
        _fail(f"Source retrieval error: {exc}")

    for warning in source_result.warnings:
        _warn(f"Source retrieval warning: {warning}")

    execution_plan = None
    if not no_plan:
        planner_context = (
            f"{context_result.context}\n\n{source_result.context}"
        )
        try:
            execution_plan = PlannerAgent().create_plan(
                goal,
                project_context=planner_context,
            )
        except (RuntimeError, ValueError) as exc:
            _fail(f"Planner error: {exc}")

    try:
        proposal = CoderAgent().propose(
            goal,
            project_context=context_result.context,
            source_context=source_result.context,
            retriever=retriever,
            plan=execution_plan,
            limits=CoderLimits(
                max_changes=max_changes,
                max_patch_bytes=max_patch_bytes,
            ),
        )
    except (RuntimeError, ValueError) as exc:
        _fail(f"Coder error: {exc}")

    _render_proposal(proposal, proposal_only=not apply)
    if not apply:
        return

    typer.echo()
    typer.secho(
        "WARNING: Applying this proposal will modify project files.",
        fg=typer.colors.YELLOW,
        err=True,
    )
    executor = PatchExecutor(context_result.project_root, retriever=retriever)
    try:
        preview = executor.preview(proposal)
    except ExecutionError as exc:
        _fail(f"Execution preview error: {exc}")

    _render_execution_preview(preview)
    if dry_run:
        typer.echo()
        typer.echo(
            "Dry run complete. No files or directories were modified, and no "
            "commands were executed."
        )
        return

    if not yes and not typer.confirm("Apply this proposal?", default=False):
        typer.echo("Application cancelled. No files were modified.")
        return

    try:
        result = executor.apply(proposal)
    except ExecutionError as exc:
        _fail(f"Execution error: {exc}")

    if result.status != "applied":
        typer.secho(
            f"Execution failed: {result.error or 'unknown failure'}",
            fg=typer.colors.RED,
            err=True,
        )
        rollback_status = "succeeded" if result.rollback.succeeded else "failed"
        typer.secho(
            f"Rollback {rollback_status}.",
            fg=(
                typer.colors.GREEN
                if result.rollback.succeeded
                else typer.colors.RED
            ),
            err=True,
        )
        for error in result.rollback.errors:
            typer.secho(f"Rollback error: {error}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1)

    _render_execution_result(result)


def _render_proposal(
    proposal: PatchProposal,
    *,
    proposal_only: bool = True,
) -> None:
    typer.echo(proposal.summary)
    typer.echo()
    typer.echo("Proposed changes:")
    for number, change in enumerate(proposal.changes, start=1):
        typer.echo()
        typer.echo(f"{number}. [{change.operation.upper()}] {change.path}")
        typer.echo(f"Reason: {change.reason}")
        typer.echo("Patch (untrusted proposal data):")
        typer.echo(change.patch)

    typer.echo()
    typer.echo("Suggested validation commands (display-only; not executed):")
    if proposal.validation_commands:
        for command in proposal.validation_commands:
            typer.echo(f"- {command}")
    else:
        typer.echo("- None provided")

    typer.echo()
    typer.echo("Risks:")
    if proposal.risks:
        for risk in proposal.risks:
            typer.echo(f"- {risk}")
    else:
        typer.echo("- None provided")

    if proposal_only:
        typer.echo()
        typer.echo("No files were modified. No commands were executed.")


def _render_execution_preview(preview) -> None:
    typer.echo()
    typer.echo("Validated execution preview:")
    for operation, paths in (
        ("Create", preview.created_files),
        ("Modify", preview.modified_files),
        ("Delete", preview.deleted_files),
    ):
        for path in paths:
            typer.echo(f"- {operation}: {path}")


def _render_execution_result(result) -> None:
    typer.echo()
    typer.echo("Proposal applied successfully.")
    for label, paths in (
        ("Created", result.created_files),
        ("Modified", result.modified_files),
        ("Deleted", result.deleted_files),
    ):
        for path in paths:
            typer.echo(f"- {label}: {path}")
    for warning in result.warnings:
        typer.secho(f"Execution warning: {warning}", fg=typer.colors.YELLOW)
    typer.echo("Suggested validation commands were not executed.")


def _warn(message: str) -> None:
    typer.secho(message, fg=typer.colors.YELLOW, err=True)


def _fail(message: str) -> None:
    typer.secho(message, fg=typer.colors.RED, err=True)
    raise typer.Exit(code=1)
