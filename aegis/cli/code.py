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

    _render_proposal(proposal)


def _render_proposal(proposal: PatchProposal) -> None:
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

    typer.echo()
    typer.echo("No files were modified. No commands were executed.")


def _warn(message: str) -> None:
    typer.secho(message, fg=typer.colors.YELLOW, err=True)


def _fail(message: str) -> None:
    typer.secho(message, fg=typer.colors.RED, err=True)
    raise typer.Exit(code=1)

