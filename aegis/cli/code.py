import json

import typer

from aegis.analysis import PythonStaticAnalyzer, StaticAnalysisResult
from aegis.agents.coder import (
    DEFAULT_MAX_CHANGES,
    DEFAULT_MAX_PATCH_BYTES,
    CoderAgent,
    CoderLimits,
    PatchProposal,
)
from aegis.agents.planner import PlannerAgent
from aegis.agents.reviewer import ReviewResult, ReviewerAgent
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
from aegis.validation import (
    DEFAULT_MAX_VALIDATION_OUTPUT_BYTES,
    DEFAULT_VALIDATION_TIMEOUT_SECONDS,
    ValidationLimits,
    ValidationPolicy,
    ValidationPolicyError,
    ValidationRunner,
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
        help=(
            "Approve requested application and validation confirmations "
            "non-interactively; requires --apply."
        ),
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Validate and preview application without any filesystem writes.",
    ),
    validate: bool = typer.Option(
        False,
        "--validate",
        help="Run separately approved allowlisted validation after apply.",
    ),
    review: bool = typer.Option(
        False,
        "--review",
        help="Request a read-only review of the proposal or applied result.",
    ),
    validation_timeout: int = typer.Option(
        DEFAULT_VALIDATION_TIMEOUT_SECONDS,
        "--validation-timeout",
        min=1,
        max=3_600,
        help="Timeout in seconds for each validation command.",
    ),
    continue_on_validation_failure: bool = typer.Option(
        False,
        "--continue-on-validation-failure",
        help="Continue with later independently allowed validation commands.",
    ),
    max_validation_output_bytes: int = typer.Option(
        DEFAULT_MAX_VALIDATION_OUTPUT_BYTES,
        "--max-validation-output-bytes",
        min=1,
        max=1_000_000,
        help="Maximum retained bytes for each validation output stream.",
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
    """Propose and optionally apply, validate, and review a project change."""
    if dry_run and not apply:
        _fail("--dry-run requires --apply.")
    if yes and not apply:
        _fail("--yes requires --apply.")
    if validate and not apply:
        _fail("--validate requires --apply.")
    if continue_on_validation_failure and not validate:
        _fail("--continue-on-validation-failure requires --validate.")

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
            retrieved_sources=source_result.files,
            plan=execution_plan,
            limits=CoderLimits(
                max_changes=max_changes,
                max_patch_bytes=max_patch_bytes,
            ),
        )
    except (RuntimeError, ValueError) as exc:
        _fail(f"Coder error: {exc}")

    _render_proposal(proposal, proposal_only=not apply)
    executor = PatchExecutor(context_result.project_root, retriever=retriever)
    try:
        preview = executor.preview(proposal)
    except ExecutionError as exc:
        _fail(f"Execution preview error: {exc}")
    try:
        static_analysis = PythonStaticAnalyzer().analyze(preview)
    except RuntimeError as exc:
        _fail(f"Static analysis error: {exc}")
    _render_static_diagnostics(static_analysis)

    if static_analysis.has_blocking:
        if review:
            _render_validation_state(
                "not_requested",
                "blocked_before_validation",
            )
            _run_review(
                goal,
                execution_plan,
                proposal,
                source_result.context,
                retriever,
                validation_state="not_requested",
                validation_reason="blocked_before_validation",
                static_analysis=static_analysis,
            )
        typer.secho(
            "Application blocked by static diagnostics. No files were modified "
            "and no commands were executed.",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(code=1)

    if not apply:
        if review:
            _render_validation_state("not_requested", None)
            if not _run_review(
                goal,
                execution_plan,
                proposal,
                source_result.context,
                retriever,
                validation_state="not_requested",
                static_analysis=static_analysis,
            ):
                raise typer.Exit(code=1)
        return

    typer.echo()
    typer.secho(
        "WARNING: Applying this proposal will modify project files.",
        fg=typer.colors.YELLOW,
        err=True,
    )
    _render_execution_preview(preview)
    if dry_run:
        typer.echo()
        typer.echo(
            "Dry run complete. No files or directories were modified, and no "
            "commands were executed."
        )
        dry_run_state = "skipped_dry_run" if validate else "not_requested"
        dry_run_reason = "dry_run_did_not_apply_patch" if validate else None
        if validate:
            typer.echo(
                "Validation skipped because dry-run mode did not apply the patch."
            )
        if review or validate:
            _render_validation_state(dry_run_state, dry_run_reason)
        if review and not _run_review(
            goal,
            execution_plan,
            proposal,
            source_result.context,
            retriever,
            validation_requested=validate,
            validation_skipped_reason=(
                "Dry-run mode did not apply the patch."
                if validate
                else None
            ),
            validation_state=dry_run_state,
            validation_reason=dry_run_reason,
            static_analysis=static_analysis,
        ):
            raise typer.Exit(code=1)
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

    _render_execution_result(result, validation_pending=validate)
    if not validate:
        if review:
            _render_validation_state("not_requested", None)
            refreshed_source = _refresh_review_source(retriever, goal)
            if not _run_review(
                goal,
                execution_plan,
                proposal,
                refreshed_source,
                retriever,
                execution_result=result,
                validation_state="not_requested",
                static_analysis=static_analysis,
            ):
                typer.secho(
                    "Patch remains applied. Review was unavailable; no rollback "
                    "was performed.",
                    fg=typer.colors.RED,
                    err=True,
                )
                raise typer.Exit(code=1)
        return

    classifications = ()
    validation_result = None
    validation_skipped_reason = None
    validation_state = "not_requested"
    validation_reason = None
    validation_commands_executed = False
    validation_failed = False
    try:
        validation_limits = ValidationLimits(
            timeout_seconds=validation_timeout,
            max_output_bytes=max_validation_output_bytes,
        )
        validation_policy = ValidationPolicy(
            context_result.project_root,
            limits=validation_limits,
        )
    except (ValidationPolicyError, ValueError) as exc:
        typer.secho(
            f"Patch applied, but validation policy failed: {exc}",
            fg=typer.colors.RED,
            err=True,
        )
        validation_skipped_reason = "Validation policy initialization failed."
        validation_state = "rejected"
        validation_reason = "validation_policy_initialization_failed"
        validation_failed = True
        if not review:
            _render_validation_state(validation_state, validation_reason)
            raise typer.Exit(code=1)

    if not validation_failed:
        classifications = validation_policy.classify_all(
            proposal.validation_commands
        )
        _render_validation_classifications(classifications)
        if not classifications:
            validation_skipped_reason = "No suggested commands were provided."
            validation_state = "not_requested"
            validation_reason = "no_validation_commands"
            typer.echo("Validation skipped: no suggested commands were provided.")
            if not review:
                _render_validation_state(validation_state, validation_reason)
                return
        elif not yes and not typer.confirm(
            "Run the allowed validation commands?",
            default=False,
        ):
            validation_skipped_reason = "Validation was skipped by the user."
            validation_state = "skipped_by_user"
            validation_reason = "validation_declined_by_user"
            typer.echo(
                "Patch applied. Validation skipped by user; no validation commands "
                "were executed."
            )
            if not review:
                _render_validation_state(validation_state, validation_reason)
                return
        else:
            validation_result = ValidationRunner(
                validation_policy,
                limits=validation_limits,
            ).run(
                classifications,
                continue_on_failure=continue_on_validation_failure,
            )
            _render_validation_result(validation_result)
            validation_state = _validation_state_from_result(validation_result)
            validation_reason = "validation_commands_completed"
            validation_commands_executed = _commands_were_executed(
                validation_result
            )
            validation_failed = validation_result.status == "failed"

    _render_validation_state(validation_state, validation_reason)

    if review:
        refreshed_source = _refresh_review_source(retriever, goal)
        review_succeeded = _run_review(
            goal,
            execution_plan,
            proposal,
            refreshed_source,
            retriever,
            execution_result=result,
            validation_requested=True,
            validation_classifications=classifications,
            validation_result=validation_result,
            validation_skipped_reason=validation_skipped_reason,
            validation_state=validation_state,
            validation_reason=validation_reason,
            validation_commands_executed=validation_commands_executed,
            static_analysis=static_analysis,
        )
        if not review_succeeded:
            typer.secho(
                "Patch remains applied. Review was unavailable; no rollback was "
                "performed.",
                fg=typer.colors.RED,
                err=True,
            )
            raise typer.Exit(code=1)

    if validation_failed:
        typer.secho(
            "Patch remains applied. Validation failed; inspect the reported "
            "output and roll back manually if needed.",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(code=1)


def _refresh_review_source(retriever: SourceRetriever, goal: str) -> str:
    try:
        result = retriever.retrieve(goal)
    except SourceRetrievalError as exc:
        typer.secho(
            f"Patch applied, but review source refresh failed: {exc}",
            fg=typer.colors.RED,
            err=True,
        )
        typer.secho(
            "Patch remains applied. Review was unavailable; no rollback was "
            "performed.",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(code=1) from exc
    for warning in result.warnings:
        _warn(f"Review source refresh warning: {warning}")
    return result.context


def _run_review(
    goal,
    plan,
    proposal,
    source_context,
    retriever,
    *,
    execution_result=None,
    validation_requested=False,
    validation_classifications=(),
    validation_result=None,
    validation_skipped_reason=None,
    validation_state="not_requested",
    validation_reason=None,
    validation_commands_executed=False,
    static_analysis=None,
) -> bool:
    try:
        result = ReviewerAgent().review(
            goal,
            plan=plan,
            proposal=proposal,
            source_context=source_context,
            retriever=retriever,
            execution_result=execution_result,
            validation_requested=validation_requested,
            validation_classifications=validation_classifications,
            validation_result=validation_result,
            validation_skipped_reason=validation_skipped_reason,
            validation_state=validation_state,
            validation_reason=validation_reason,
            validation_commands_executed=validation_commands_executed,
            static_analysis=static_analysis,
        )
    except (RuntimeError, ValueError) as exc:
        typer.secho(
            f"Review unavailable: {exc}",
            fg=typer.colors.RED,
            err=True,
        )
        return False
    _render_review(result)
    return True


def _render_review(result: ReviewResult) -> None:
    typer.echo()
    typer.echo("Read-only review:")
    typer.echo(f"Verdict: {result.verdict}")
    typer.echo(f"Validation assessment: {result.validation_assessment}")
    typer.echo(f"Summary: {result.summary}")

    typer.echo("Findings:")
    if not result.findings:
        typer.echo("- None")
    severity_order = ("critical", "high", "medium", "low", "info")
    for severity in severity_order:
        grouped = tuple(
            finding for finding in result.findings
            if finding.severity == severity
        )
        if not grouped:
            continue
        typer.echo(f"{severity.upper()}:")
        for finding in grouped:
            location = f" ({finding.path})" if finding.path else ""
            typer.echo(f"- [{finding.category}] {finding.title}{location}")
            typer.echo(f"  Details: {finding.details}")
            typer.echo(f"  Recommendation: {finding.recommendation}")

    typer.echo("Missing tests:")
    if result.missing_tests:
        for item in result.missing_tests:
            typer.echo(f"- {item}")
    else:
        typer.echo("- None")

    typer.echo("Residual risks:")
    if result.residual_risks:
        for item in result.residual_risks:
            typer.echo(f"- {item}")
    else:
        typer.echo("- None")
    typer.echo("Reviewer made no changes and executed no commands.")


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


def _render_static_diagnostics(result: StaticAnalysisResult) -> None:
    typer.echo()
    typer.echo("Static diagnostics (read-only):")
    if not result.diagnostics:
        typer.echo("- None")
        return
    for diagnostic in result.diagnostics:
        level = "BLOCKING" if diagnostic.blocking else "INFORMATIONAL"
        location = diagnostic.path
        if diagnostic.line:
            location += f":{diagnostic.line}"
            if diagnostic.column:
                location += f":{diagnostic.column}"
        typer.echo(
            f"- [{level}] {location} [{diagnostic.code}] "
            f"{diagnostic.message}"
        )


def _render_validation_state(state: str, reason: str | None) -> None:
    typer.echo(f"Authoritative validation state: {state}")
    if reason:
        typer.echo(f"Validation state reason: {reason}")


def _validation_state_from_result(result) -> str:
    if any(item.timed_out for item in result.results):
        return "timed_out"
    if any(item.status == "rejected" for item in result.results):
        return "rejected"
    if result.status == "passed" and all(
        item.status == "passed" for item in result.results
    ):
        return "passed"
    return "failed"


def _commands_were_executed(result) -> bool:
    return any(
        item.started_at_utc is not None
        and item.status not in {"rejected", "launch_failed"}
        for item in result.results
    )


def _render_execution_result(result, *, validation_pending: bool = False) -> None:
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
    if validation_pending:
        typer.echo("Patch applied. Suggested validation commands are pending approval.")
    else:
        typer.echo("Suggested validation commands were not executed.")


def _render_validation_classifications(classifications) -> None:
    typer.echo()
    typer.echo("Validation command classifications:")
    if not classifications:
        typer.echo("- No suggested commands")
        return
    for classification in classifications:
        label = "ALLOWED" if classification.allowed else "REJECTED"
        typer.echo(f"- [{label}] {classification.command}")
        typer.echo(f"  Suggested command: {classification.command}")
        typer.echo(
            "  Classified argv: "
            + json.dumps(list(classification.argv), ensure_ascii=False)
        )
        typer.echo(
            "  Resolved executable: "
            + (
                str(classification.executable.path)
                if classification.executable is not None
                else "None"
            )
        )
        typer.echo(f"  {classification.reason}")
        for warning in classification.warnings:
            typer.secho(f"  Warning: {warning}", fg=typer.colors.YELLOW)


def _render_validation_result(result) -> None:
    typer.echo()
    typer.echo(f"Validation {result.status}.")
    for command_result in result.results:
        typer.echo()
        typer.echo(f"Command: {command_result.command}")
        typer.echo(f"Suggested command: {command_result.command}")
        typer.echo(
            f"Resolved executable: {command_result.resolved_executable}"
        )
        typer.echo(
            "Actual argv: "
            + json.dumps(list(command_result.actual_argv), ensure_ascii=False)
        )
        typer.echo(f"Status: {command_result.status}")
        if command_result.started_at_utc:
            typer.echo(f"Started UTC: {command_result.started_at_utc}")
        typer.echo(f"Duration: {command_result.duration_seconds:.3f}s")
        typer.echo(f"Exit code: {command_result.exit_code}")
        typer.echo(f"Timed out: {command_result.timed_out}")
        typer.echo(
            "Stdout"
            f"{' (truncated)' if command_result.stdout_truncated else ''}:"
        )
        typer.echo(command_result.stdout)
        typer.echo(
            "Stderr"
            f"{' (truncated)' if command_result.stderr_truncated else ''}:"
        )
        typer.echo(command_result.stderr)
        if command_result.message:
            typer.echo(f"Message: {command_result.message}")
    for command in result.not_executed:
        typer.echo(f"Not executed: {command}")


def _warn(message: str) -> None:
    typer.secho(message, fg=typer.colors.YELLOW, err=True)


def _fail(message: str) -> None:
    typer.secho(message, fg=typer.colors.RED, err=True)
    raise typer.Exit(code=1)
