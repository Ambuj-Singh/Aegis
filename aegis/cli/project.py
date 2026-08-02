import sqlite3
import sys
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from aegis import config
from aegis.project import (
    IndexedProjectRecord,
    ProjectIndexer,
    ProjectIndexRepository,
    ProjectScanner,
    format_indexed_project,
    format_project_summary,
)


project_app = typer.Typer(
    help="Scan projects and manage the local project index.",
    no_args_is_help=True,
)


def _resolve_project_path(path: Path) -> Path:
    try:
        resolved = path.expanduser().resolve()
    except OSError as exc:
        _fail(f"Cannot resolve project path '{path}': {exc}")

    if not resolved.exists():
        _fail(f"Project path does not exist: {resolved}")

    if not resolved.is_dir():
        _fail(f"Project path is not a directory: {resolved}")

    return resolved


def _build_indexer() -> ProjectIndexer:
    repository = ProjectIndexRepository(
        config.PROJECT_INDEX_DATABASE_PATH
    )
    return ProjectIndexer(repository=repository)


def _fail(message: str) -> None:
    typer.secho(message, fg=typer.colors.RED, err=True)
    raise typer.Exit(code=1)


def _database_failure(action: str, exc: Exception) -> None:
    _fail(f"Unable to {action} project index: {exc}")


def _format_stored_project(record: IndexedProjectRecord) -> str:
    summary = format_indexed_project(record)
    return summary.replace("Indexed     :", "Indexed UTC :")


def _console() -> Console:
    return Console(
        file=sys.stdout,
        color_system=None,
        force_terminal=False,
        width=120,
    )


@project_app.command("scan")
def scan_project(
    path: Path = typer.Argument(..., help="Project directory to inspect."),
) -> None:
    """Inspect a project without writing to the project index."""
    resolved = _resolve_project_path(path)

    try:
        project = ProjectScanner().scan(resolved)
    except (OSError, ValueError) as exc:
        _fail(f"Unable to scan project '{resolved}': {exc}")

    typer.echo(format_project_summary(project))


@project_app.command("index")
def index_project(
    path: Path = typer.Argument(..., help="Project directory to index."),
) -> None:
    """Scan and persist a project, updating an existing root in place."""
    resolved = _resolve_project_path(path)

    try:
        record = _build_indexer().index(resolved)
    except (sqlite3.Error, OSError, ValueError, RuntimeError) as exc:
        _database_failure("index", exc)

    typer.echo("Indexed project successfully.")
    typer.echo()
    typer.echo(_format_stored_project(record))


@project_app.command("list")
def list_projects() -> None:
    """List projects stored in the local project index."""
    try:
        records = _build_indexer().list_projects()
    except (sqlite3.Error, OSError, ValueError, RuntimeError) as exc:
        _database_failure("read", exc)

    if not records:
        typer.echo("No indexed projects.")
        return

    table = Table(title="Indexed Projects")
    table.add_column("ID", justify="right")
    table.add_column("Project")
    table.add_column("Root")
    table.add_column("Files", justify="right")
    table.add_column("Languages")
    table.add_column("Frameworks")
    table.add_column("Updated (UTC)")

    for record in records:
        table.add_row(
            str(record.id),
            record.name,
            str(record.root),
            str(record.total_files),
            ", ".join(record.languages) or "Unknown",
            ", ".join(record.frameworks) or "Unknown",
            record.updated_at,
        )

    _console().print(table)


@project_app.command("show")
def show_project(
    project_id: str = typer.Argument(..., help="Indexed project ID."),
) -> None:
    """Show stored metadata and the latest available live summary."""
    try:
        record = _build_indexer().get_project(project_id)
    except (sqlite3.Error, OSError, ValueError, RuntimeError) as exc:
        _database_failure("read", exc)

    if record is None:
        _fail(f"Indexed project not found: {project_id}")

    typer.echo("Stored metadata:")
    typer.echo()
    typer.echo(_format_stored_project(record))
    typer.echo()
    typer.echo("Latest live summary:")
    typer.echo()

    try:
        project = ProjectScanner().scan(record.root)
    except (OSError, ValueError) as exc:
        typer.secho(
            f"Live summary unavailable: {exc}",
            fg=typer.colors.YELLOW,
            err=True,
        )
        return

    typer.echo(format_project_summary(project))


@project_app.command("remove")
def remove_project(
    project_id: str = typer.Argument(..., help="Indexed project ID."),
    yes: bool = typer.Option(
        False,
        "--yes",
        "-y",
        help="Remove without confirmation.",
    ),
) -> None:
    """Remove a project from the local index."""
    try:
        indexer = _build_indexer()
        record = indexer.get_project(project_id)
    except (sqlite3.Error, OSError, ValueError, RuntimeError) as exc:
        _database_failure("read", exc)

    if record is None:
        _fail(f"Indexed project not found: {project_id}")

    if not yes and not typer.confirm(
        f"Remove indexed project '{record.name}' (ID {record.id})?"
    ):
        typer.echo("Cancelled.")
        return

    try:
        removed = indexer.delete_project(str(record.id))
    except (sqlite3.Error, OSError, ValueError, RuntimeError) as exc:
        _database_failure("remove from", exc)

    if not removed:
        _fail(f"Indexed project not found: {project_id}")

    typer.echo(f"Removed indexed project '{record.name}' (ID {record.id}).")
