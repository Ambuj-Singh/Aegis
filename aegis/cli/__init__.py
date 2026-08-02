import typer

from aegis.agents.planner import PlannerAgent
from aegis.cli.code import code
from aegis.cli.project import project_app
from aegis.cli.run import run_app
from aegis.cli.workspace import checkpoint_app, workspace_app

from aegis.config import (
    CODING_MODEL,
    FAST_MODEL,
    VISION_MODEL,
)
from aegis.core.llm import llm
from aegis.core.orchestrator import orchestrator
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
from aegis.tools.registry import tool_registry
from aegis.version import __version__

app = typer.Typer(
    help="Aegis local-first software engineering assistant.",
    no_args_is_help=True,
)

tools_app = typer.Typer(
    help="Inspect and test Aegis tools.",
    no_args_is_help=True,
)

app.add_typer(
    tools_app,
    name="tools",
)
app.command("code")(code)
app.add_typer(
    project_app,
    name="project",
)
app.add_typer(
    run_app,
    name="run",
)
app.add_typer(
    workspace_app,
    name="workspace",
)
app.add_typer(
    checkpoint_app,
    name="checkpoint",
)


@app.command()
def version() -> None:
    """Show the installed Aegis version."""
    typer.echo(__version__)


@app.command()
def models() -> None:
    """Show configured and installed Ollama models."""

    configured = {
        "Fast": FAST_MODEL,
        "Coding": CODING_MODEL,
        "Vision": VISION_MODEL,
    }

    try:
        installed = llm.installed_models()
    except RuntimeError as exc:
        typer.secho(
            f"Ollama error: {exc}",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(code=1)

    typer.echo()

    for purpose, model in configured.items():
        mark = "✓" if model in installed else "✗"
        typer.echo(f"{mark} {purpose:<7} {model}")

    typer.echo()


@app.command()
def chat() -> None:
    """Start an interactive conversation with Aegis."""

    typer.echo()
    typer.echo(f"🛡️  Aegis v{__version__}")
    typer.echo()
    typer.echo(f"Fast model   : {FAST_MODEL}")
    typer.echo(f"Coding model : {CODING_MODEL}")
    typer.echo(f"Vision model : {VISION_MODEL}")
    typer.echo("Storage      : SQLite")
    typer.echo()
    typer.echo("Type exit to quit.")
    typer.echo()

    try:
        _chat_loop()
    finally:
        orchestrator.close()


def _chat_loop() -> None:
    while True:
        try:
            prompt = input("You > ").strip()
        except (EOFError, KeyboardInterrupt):
            typer.echo("\nGoodbye.")
            break

        if not prompt:
            continue

        if prompt.lower() in {
            "exit",
            "quit",
            "/exit",
            "/quit",
        }:
            typer.echo("Goodbye.")
            break

        selected_model = llm.choose_model(prompt)

        typer.echo()
        typer.echo(
            f"Aegis [{selected_model}] > ",
            nl=False,
        )

        try:
            for chunk in orchestrator.chat_stream(prompt):
                typer.echo(chunk, nl=False)
        except Exception as exc:
            typer.echo()
            typer.secho(
                f"Provider error: {exc}",
                fg=typer.colors.RED,
                err=True,
            )
            typer.echo()
            continue

        typer.echo()

        if orchestrator.last_elapsed_seconds is not None:
            typer.echo(
                f"[Completed in "
                f"{orchestrator.last_elapsed_seconds:.1f}s]"
            )

        typer.echo()


@tools_app.command("list")
def list_tools() -> None:
    """List registered tools."""

    typer.echo()

    for name, description in tool_registry.descriptions().items():
        typer.echo(f"{name:<14} {description}")

    typer.echo()


@tools_app.command("files")
def list_files(
    path: str = typer.Argument("."),
) -> None:
    """List project files."""

    result = tool_registry.execute(
        "list_files",
        path=path,
    )

    _print_tool_result(result)


@tools_app.command("read")
def read_file(
    path: str = typer.Argument(...),
) -> None:
    """Read a project text file."""

    result = tool_registry.execute(
        "read_file",
        path=path,
    )

    _print_tool_result(result)


@tools_app.command("search")
def search_files(
    query: str = typer.Argument(...),
    path: str = typer.Option(
        ".",
        "--path",
        "-p",
    ),
) -> None:
    """Search project files for text."""

    result = tool_registry.execute(
        "search_files",
        query=query,
        path=path,
    )

    _print_tool_result(result)


def _print_tool_result(result) -> None:
    if result.output:
        typer.echo(result.output)

    if not result.success:
        typer.secho(
            result.error or "Tool failed.",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(code=1)

# AEGIS_PLANNER_COMMAND_V1
@app.command()
def plan(
    goal: str = typer.Argument(
        ...,
        help="The software-development goal to plan.",
    ),
    project: str | None = typer.Option(
        None,
        "--project",
        help="Indexed project ID, name, root, or direct directory path.",
    ),
    with_source: bool = typer.Option(
        False,
        "--with-source",
        help="Include bounded, read-only relevant source context.",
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
) -> None:
    """Create a structured execution plan without executing it."""

    if with_source and project is None:
        typer.secho(
            "Planner source retrieval requires --project.",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(code=1)

    planner = PlannerAgent()

    typer.echo()
    typer.echo("Aegis Planner")
    typer.echo(f"Model: {CODING_MODEL}")
    typer.echo()
    typer.echo("Planning...")

    project_context: str | None = None
    context_result = None
    if project is not None:
        try:
            context_result = ProjectContextResolver().resolve(project)
        except ProjectContextError as exc:
            typer.secho(
                f"Project context error: {exc}",
                fg=typer.colors.RED,
                err=True,
            )
            raise typer.Exit(code=1)

        project_context = context_result.context
        for warning in context_result.warnings:
            typer.secho(
                f"Project context warning: {warning}",
                fg=typer.colors.YELLOW,
                err=True,
            )

    if with_source:
        try:
            limits = RetrievalLimits(
                max_files=max_files,
                max_file_bytes=max_file_bytes,
                max_context_bytes=max_context_bytes,
            )
            retrieval_root = (
                project
                if context_result.indexed_project_id is None
                else context_result.project_root
            )
            source_result = SourceRetriever(
                retrieval_root,
                limits=limits,
            ).retrieve(goal)
        except (SourceRetrievalError, ValueError) as exc:
            typer.secho(
                f"Source retrieval error: {exc}",
                fg=typer.colors.RED,
                err=True,
            )
            raise typer.Exit(code=1)

        project_context = (
            f"{project_context}\n\n{source_result.context}"
        )
        for warning in source_result.warnings:
            typer.secho(
                f"Source retrieval warning: {warning}",
                fg=typer.colors.YELLOW,
                err=True,
            )

    try:
        if project_context is None:
            execution_plan = planner.create_plan(goal)
        else:
            execution_plan = planner.create_plan(
                goal,
                project_context=project_context,
            )
    except (RuntimeError, ValueError) as exc:
        typer.secho(
            f"Planner error: {exc}",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(code=1)

    typer.echo()
    typer.echo(execution_plan.as_text())
    typer.echo()
