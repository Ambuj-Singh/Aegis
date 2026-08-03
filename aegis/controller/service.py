"""Synchronous, finite controller coordination over existing durable stores."""

from __future__ import annotations

from collections.abc import Callable
import hashlib
import time
from uuid import UUID, uuid4

from aegis.controller.models import (
    MAX_ITERATIONS_PER_INVOCATION,
    MAX_RECONCILIATION_OPERATIONS_PER_INVOCATION,
    MAX_RECOVERY_ATTEMPTS_PER_INVOCATION,
    ControllerOutcome,
    ControllerOutcomeCode,
    IterationResult,
    TestWorkspaceRootCapability,
)
from aegis.runs.models import (
    ApprovalStatus,
    BudgetDeltas,
    ControlIntent,
    ControllerCommitEvidence,
    Lifecycle,
    SafePointRequest,
    TERMINAL_LIFECYCLES,
    Capability,
)
from aegis.runs.service import RunService, RunServiceError
from aegis.runs.store import RunConflictError, canonical_json_bytes, canonical_run_id
from aegis.sandbox.service import SandboxService, SandboxServiceError
from aegis.workspaces.models import (
    MAX_CHECKPOINTS_PER_WORKSPACE,
    CheckpointKind,
    CheckpointLifecycle,
    IntegrityStatus,
    WorkspaceLifecycle,
    WorkspaceRecord,
    ControllerCheckpointRetirementReason,
)
from aegis.workspaces.service import WorkspaceService, WorkspaceServiceError
from aegis.workspaces.store import WorkspaceConflictError
from aegis.worker.models import (
    MAX_WORKER_SECONDS,
    PRODUCTION_LEASE_SECONDS,
    LEASE_SAFETY_MARGIN_SECONDS,
    ProductionIterationWorker,
    ProductionWorkerRequest,
    WorkerIterationResult,
    WorkerOutcome,
    WorkerPhase,
)
from aegis.worker.service import WorkspaceRecoveryRequired


CHECKPOINT_INTENT_DOMAIN = b"AEGIS-CONTROLLER-CHECKPOINT-INTENT-V1\x00"
IterationWorker = Callable[[TestWorkspaceRootCapability], IterationResult]


class _ProductionStop(Exception):
    def __init__(self, result: WorkerIterationResult) -> None:
        super().__init__(result.outcome.value)
        self.result = result


class _ControllerActionMeter:
    def __init__(self, controller: "ControllerService", run_id: str, owner_id: str) -> None:
        self.controller = controller
        self.run_id = run_id
        self.owner_id = owner_id

    def charge(self, action: str) -> None:
        run = self.controller.runs.store.read(self.run_id)
        attempt = run.state.controller_attempt
        lease = run.state.lease
        if attempt is None or lease is None:
            raise RunServiceError("production action has no active attempt")
        self.controller.runs.charge_controller_attempt_action(
            self.run_id,
            expected_revision=run.state.revision,
            lease_id=lease.lease_id,
            owner_id=self.owner_id,
            attempt_id=attempt.attempt_id,
            action=action,
        )

    def record_phase(
        self,
        phase: WorkerPhase,
        *,
        outcome: WorkerOutcome | None = None,
        transaction_id: str | None = None,
        proposal_digest: str | None = None,
        evidence_digest: str | None = None,
        validation_transaction_id: str | None = None,
        sandbox_policy_digest: str | None = None,
        validation_receipt_id: str | None = None,
    ) -> None:
        run = self.controller.runs.store.read(self.run_id)
        attempt = run.state.controller_attempt
        lease = run.state.lease
        if attempt is None or lease is None:
            raise RunServiceError("production evidence has no active attempt")
        self.controller.runs.record_controller_attempt_evidence(
            self.run_id,
            expected_revision=run.state.revision,
            lease_id=lease.lease_id,
            owner_id=self.owner_id,
            attempt_id=attempt.attempt_id,
            worker_phase=phase.value,
            worker_outcome_code=None if outcome is None else outcome.value,
            application_transaction_id=transaction_id,
            proposal_digest=proposal_digest,
            final_evidence_digest=evidence_digest,
            validation_transaction_id=validation_transaction_id,
            sandbox_policy_digest=sandbox_policy_digest,
            validation_receipt_id=validation_receipt_id,
        )


class ControllerService:
    def __init__(
        self,
        run_service: RunService,
        workspace_service: WorkspaceService,
        *,
        uuid_factory: Callable[[], UUID] = uuid4,
    ) -> None:
        self.runs = run_service
        self.workspaces = workspace_service
        self._uuid_factory = uuid_factory

    def run_production_iteration(
        self,
        run_id: str,
        workspace_id: str,
        *,
        expected_source_identity_sha256: str,
        worker: ProductionIterationWorker,
    ) -> ControllerOutcome:
        """Run one typed production iteration; no test capability crosses this API."""

        if (
            MAX_WORKER_SECONDS + LEASE_SAFETY_MARGIN_SECONDS
            >= PRODUCTION_LEASE_SECONDS
            or PRODUCTION_LEASE_SECONDS > 300
        ):
            raise ValueError("production deadlines do not fit the maximum lease")
        if not hasattr(worker, "policy") or not callable(getattr(worker, "run", None)):
            raise TypeError("production execution requires a typed production worker")
        policy = worker.policy
        initial_run = self.runs.store.read(canonical_run_id(run_id))
        if policy.workspace_scope_id not in {
            item.scope_id for item in initial_run.specification.scopes
        }:
            raise ValueError("production worker policy names an unknown workspace scope")
        holder: dict[str, WorkerIterationResult] = {}

        def production_callback() -> IterationResult:
            run = self.runs.store.read(run_id)
            workspace = self.workspaces.store.read(workspace_id)
            attempt = run.state.controller_attempt
            run_lease = run.state.lease
            workspace_lease = workspace.lease
            if attempt is None or run_lease is None or workspace_lease is None:
                raise RunServiceError("production callback lacks an active leased attempt")
            capability = self.workspaces.issue_root_capability(
                workspace_id,
                expected_revision=workspace.revision,
                lease_id=workspace_lease.lease_id,
                owner_id=workspace_lease.owner_id,
                expected_baseline_fingerprint=attempt.baseline_tree_fingerprint,
                operation_policy_digest=policy.digest,
                attempt_id=attempt.attempt_id,
                baseline_checkpoint_id=attempt.baseline_checkpoint_id,
            )
            grants = tuple(
                item.capability
                for item in run.specification.authorization_manifest
                if item.scope_id == policy.workspace_scope_id
            )
            meter = _ControllerActionMeter(self, run_id, run_lease.owner_id)
            remaining_lease_seconds = (
                self.workspaces._parse_timestamp(workspace_lease.expires_at_utc)
                - self.workspaces._now_datetime(workspace.created_at_utc)
            ).total_seconds()
            if remaining_lease_seconds <= LEASE_SAFETY_MARGIN_SECONDS:
                raise WorkspaceServiceError("production lease lacks its safety margin")
            try:
                result = worker.run(
                    ProductionWorkerRequest(
                        goal=run.specification.goal,
                        capability=capability,
                        meter=meter,
                        policy=policy,
                        deadline_monotonic=time.monotonic()
                        + min(
                            MAX_WORKER_SECONDS,
                            remaining_lease_seconds - LEASE_SAFETY_MARGIN_SECONDS,
                        ),
                        authorized_capabilities=grants,
                    )
                )
            except WorkspaceRecoveryRequired:
                current = self.runs.store.read(run_id)
                current_attempt = current.state.controller_attempt
                result = WorkerIterationResult(
                    WorkerOutcome.APPLICATION_FAILED,
                    proposal_digest=(
                        current_attempt.proposal_digest if current_attempt is not None else None
                    ),
                    observed_model_calls=(
                        current_attempt.charged_model_calls if current_attempt is not None else 0
                    ),
                    observed_execution_actions=(
                        current_attempt.charged_execution_actions if current_attempt is not None else 0
                    ),
                )
            if type(result) is not WorkerIterationResult:
                raise TypeError("production worker returned an invalid result type")
            current = self.runs.store.read(run_id)
            current_attempt = current.state.controller_attempt
            if current_attempt is None:
                raise RunServiceError("production result lost its pending attempt")
            if (
                result.observed_model_calls != current_attempt.charged_model_calls
                or result.observed_execution_actions
                != current_attempt.charged_execution_actions
            ):
                result = WorkerIterationResult(
                    WorkerOutcome.WORKER_CONTRACT_VIOLATION,
                    proposal_digest=current_attempt.proposal_digest,
                    observed_model_calls=current_attempt.charged_model_calls,
                    observed_execution_actions=current_attempt.charged_execution_actions,
                )
            holder["result"] = result
            if result.outcome is not WorkerOutcome.SUCCESS:
                raise _ProductionStop(result)
            return IterationResult(
                criterion_evaluations=result.criterion_evaluations,
                model_calls=0,
                execution_actions=0,
                declared_written_bytes=result.observed_logical_written_bytes,
            )

        outcome = self.run_bounded(
            run_id,
            workspace_id,
            expected_source_identity_sha256=expected_source_identity_sha256,
            worker=lambda _capability: IterationResult(),
            max_iterations=1,
            _production_callback=production_callback,
            _worker_policy_digest=policy.digest,
            _lease_duration=PRODUCTION_LEASE_SECONDS,
            _sandbox_service=getattr(worker, "sandbox_service", None),
        )
        result = holder.get("result")
        return ControllerOutcome(
            code=outcome.code,
            invocation_id=outcome.invocation_id,
            iterations_started=outcome.iterations_started,
            iterations_committed=outcome.iterations_committed,
            run_revision=outcome.run_revision,
            workspace_revision=outcome.workspace_revision,
            worker_outcome_code=None if result is None else result.outcome.value,
            approval_action=None if result is None else result.approval_action,
        )

    def run_bounded(
        self,
        run_id: str,
        workspace_id: str,
        *,
        expected_source_identity_sha256: str,
        worker: IterationWorker,
        max_iterations: int = 1,
        _production_callback: Callable[[], IterationResult] | None = None,
        _worker_policy_digest: str | None = None,
        _lease_duration: int = 60,
        _sandbox_service: SandboxService | None = None,
    ) -> ControllerOutcome:
        run_id = canonical_run_id(run_id)
        workspace_id = canonical_run_id(workspace_id)
        if (
            isinstance(max_iterations, bool)
            or not isinstance(max_iterations, int)
            or not 1 <= max_iterations <= MAX_ITERATIONS_PER_INVOCATION
        ):
            raise ValueError(
                f"max_iterations must be between 1 and {MAX_ITERATIONS_PER_INVOCATION}"
            )
        invocation_id = str(self._uuid_factory())
        canonical_run_id(invocation_id)
        started = 0
        committed = 0
        reconciliations = 0
        recoveries = 0

        run = self.runs.store.read(run_id)
        workspace = self.workspaces.store.read(workspace_id)
        binding_error = self._binding_error(
            run_id,
            workspace,
            expected_source_identity_sha256,
        )
        if binding_error is not None:
            return self._outcome(binding_error, invocation_id, started, committed, run, workspace)
        gate = self._run_gate(run, allow_running=True)
        if gate is not None and not (
            (
                run.state.controller_attempt is not None
                or run.state.last_resolved_controller_attempt is not None
            )
            and run.state.lifecycle in {Lifecycle.RUNNING, Lifecycle.BLOCKED}
        ):
            return self._outcome(gate, invocation_id, started, committed, run, workspace)

        if run.state.lifecycle is Lifecycle.RUNNING:
            status = self.runs.status(run_id)
            if not status.lease_stale:
                return self._outcome(
                    ControllerOutcomeCode.LEASE_CONFLICT,
                    invocation_id,
                    started,
                    committed,
                    run,
                    workspace,
                )
            if recoveries >= MAX_RECOVERY_ATTEMPTS_PER_INVOCATION:
                return self._outcome(
                    ControllerOutcomeCode.RECONCILIATION_FAILED,
                    invocation_id,
                    started,
                    committed,
                    run,
                    workspace,
                )
            try:
                run = self.runs.recover_stale_lease(run_id, expected_revision=run.state.revision)
                recoveries += 1
                reconciliations += 1
            except (RunConflictError, RunServiceError):
                return self._outcome(
                    ControllerOutcomeCode.STALE_REVISION,
                    invocation_id,
                    started,
                    committed,
                    self.runs.store.read(run_id),
                    workspace,
                )

        try:
            run = self.runs.acquire_lease(
                run_id,
                expected_revision=run.state.revision,
                owner_id=invocation_id,
                duration_seconds=_lease_duration,
            )
        except RunConflictError:
            return self._outcome(
                ControllerOutcomeCode.STALE_REVISION,
                invocation_id,
                started,
                committed,
                self.runs.store.read(run_id),
                workspace,
            )
        except RunServiceError:
            return self._outcome(
                ControllerOutcomeCode.LEASE_CONFLICT,
                invocation_id,
                started,
                committed,
                self.runs.store.read(run_id),
                workspace,
            )
        run_lease = run.state.lease
        assert run_lease is not None

        workspace = self.workspaces.store.read(workspace_id)
        if workspace.lifecycle is WorkspaceLifecycle.LEASED:
            now_status = self.workspaces.status(workspace_id)
            if not now_status.effective_lease_stale:
                return self._finish_with_run_lease(
                    ControllerOutcomeCode.LEASE_CONFLICT,
                    invocation_id,
                    started,
                    committed,
                    run,
                    workspace,
                )
            if recoveries >= MAX_RECOVERY_ATTEMPTS_PER_INVOCATION:
                return self._finish_with_run_lease(
                    ControllerOutcomeCode.RECONCILIATION_FAILED,
                    invocation_id,
                    started,
                    committed,
                    run,
                    workspace,
                )
            if workspace.validation_transaction is not None:
                if _sandbox_service is None:
                    return self._finish_with_run_lease(
                        ControllerOutcomeCode.WORKSPACE_RECOVERY_REQUIRED,
                        invocation_id,
                        started,
                        committed,
                        run,
                        workspace,
                    )
                try:
                    workspace = _sandbox_service.recover(
                        workspace_id, expected_revision=workspace.revision
                    )
                    reconciliations += 1
                except (SandboxServiceError, WorkspaceConflictError, WorkspaceServiceError):
                    return self._finish_with_run_lease(
                        ControllerOutcomeCode.WORKSPACE_RECOVERY_REQUIRED,
                        invocation_id,
                        started,
                        committed,
                        run,
                        self.workspaces.store.read(workspace_id),
                    )
            try:
                recovered = self.workspaces.recover_stale_lease(
                    workspace_id,
                    expected_revision=workspace.revision,
                    expected_lease_id=workspace.lease.lease_id if workspace.lease else None,
                    expected_owner_id=workspace.lease.owner_id if workspace.lease else None,
                )
                workspace = recovered.record
                recoveries += 1
                reconciliations += 1
                run = self._record_receipts(run, recovered.receipts)
            except (WorkspaceConflictError, WorkspaceServiceError, RunConflictError):
                return self._outcome(
                    ControllerOutcomeCode.WORKSPACE_RECOVERY_REQUIRED,
                    invocation_id,
                    started,
                    committed,
                    self.runs.store.read(run_id),
                    self.workspaces.store.read(workspace_id),
                )

        if workspace.lifecycle is WorkspaceLifecycle.RECOVERY_REQUIRED and workspace.validation_transaction is not None:
            if _sandbox_service is None:
                return self._finish_with_run_lease(
                    ControllerOutcomeCode.WORKSPACE_RECOVERY_REQUIRED,
                    invocation_id, started, committed, run, workspace,
                )
            try:
                workspace = _sandbox_service.recover(
                    workspace_id, expected_revision=workspace.revision
                )
                reconciliations += 1
            except (SandboxServiceError, WorkspaceConflictError, WorkspaceServiceError):
                return self._finish_with_run_lease(
                    ControllerOutcomeCode.WORKSPACE_RECOVERY_REQUIRED,
                    invocation_id, started, committed, run,
                    self.workspaces.store.read(workspace_id),
                )
        if (
            workspace.lifecycle is WorkspaceLifecycle.RECOVERY_REQUIRED
            and workspace.application_transaction is not None
        ):
            try:
                workspace = self.workspaces.recover_application_transaction(
                    workspace_id,
                    expected_revision=workspace.revision,
                )
            except (WorkspaceConflictError, WorkspaceServiceError):
                return self._finish_with_run_lease(
                    ControllerOutcomeCode.WORKSPACE_RECOVERY_REQUIRED,
                    invocation_id,
                    started,
                    committed,
                    run,
                    self.workspaces.store.read(workspace_id),
                )

        try:
            self._validate_controller_checkpoint_classification(run, workspace)
        except WorkspaceServiceError:
            return self._finish_with_run_lease(
                ControllerOutcomeCode.RECONCILIATION_FAILED,
                invocation_id,
                started,
                committed,
                run,
                workspace,
            )
        if run.state.last_resolved_controller_attempt is not None:
            try:
                run, workspace = self._retire_resolved_checkpoint(run, workspace)
                reconciliations += 1
            except (RunServiceError, RunConflictError, WorkspaceServiceError, WorkspaceConflictError):
                return self._finish_with_run_lease(
                    ControllerOutcomeCode.RECONCILIATION_FAILED,
                    invocation_id,
                    started,
                    committed,
                    self.runs.store.read(run_id),
                    self.workspaces.store.read(workspace_id),
                )
        try:
            run, workspace, classified = self._reconcile_committed_classification(
                run, workspace, invocation_id
            )
            reconciliations += classified
            run, workspace = self._reconcile_application_transaction(
                run, workspace, invocation_id
            )
        except (RunServiceError, RunConflictError, WorkspaceServiceError, WorkspaceConflictError):
            return self._finish_with_run_lease(
                ControllerOutcomeCode.RECONCILIATION_FAILED,
                invocation_id,
                started,
                committed,
                self.runs.store.read(run_id),
                self.workspaces.store.read(workspace_id),
            )
        if run.state.controller_attempt is not None:
            return self._reconcile_pending_attempt(
                invocation_id,
                run,
                workspace,
                started,
                committed,
                reconciliations,
            )

        for _ in range(max_iterations):
            run = self.runs.store.read(run_id)
            workspace = self.workspaces.store.read(workspace_id)
            gate = self._run_gate(run, allow_running=True)
            if gate is not None:
                return self._finish_with_run_lease(
                    gate, invocation_id, started, committed, run, workspace
                )
            if run.state.budget_usage.iterations >= run.specification.budget_limits.iterations:
                return self._finish_with_run_lease(
                    ControllerOutcomeCode.BUDGET_EXHAUSTED,
                    invocation_id,
                    started,
                    committed,
                    run,
                    workspace,
                )
            if len(workspace.checkpoints) >= MAX_CHECKPOINTS_PER_WORKSPACE:
                return self._finish_with_run_lease(
                    ControllerOutcomeCode.CHECKPOINT_CAPACITY_EXHAUSTED,
                    invocation_id,
                    started,
                    committed,
                    run,
                    workspace,
                )
            baseline = self._committed_baseline(run, workspace)
            if baseline is None:
                return self._finish_with_run_lease(
                    ControllerOutcomeCode.CHECKPOINT_INTEGRITY_FAILURE,
                    invocation_id,
                    started,
                    committed,
                    run,
                    workspace,
                )
            verification = self.workspaces.verify_workspace(workspace_id)
            if (
                not verification.valid
                or verification.observed_fingerprint != baseline.expected_tree_fingerprint
            ):
                return self._restore_uncommitted(
                    invocation_id, run, workspace, baseline.checkpoint_id, started, committed
                )
            try:
                workspace = self.workspaces.acquire_lease(
                    workspace_id,
                    expected_revision=workspace.revision,
                    owner_id=invocation_id,
                    duration_seconds=_lease_duration,
                )
            except (WorkspaceConflictError, WorkspaceServiceError):
                return self._finish_with_run_lease(
                    ControllerOutcomeCode.LEASE_CONFLICT,
                    invocation_id,
                    started,
                    committed,
                    run,
                    self.workspaces.store.read(workspace_id),
                )
            workspace_lease = workspace.lease
            assert workspace_lease is not None
            protected_baseline = self.workspaces.capture_leased_tree(
                workspace_id,
                lease_id=workspace_lease.lease_id,
                owner_id=invocation_id,
                baseline_checkpoint_id=baseline.checkpoint_id,
            )
            if protected_baseline.tree_fingerprint != baseline.expected_tree_fingerprint:
                workspace = self.workspaces.release_lease(
                    workspace_id,
                    expected_revision=workspace.revision,
                    lease_id=workspace_lease.lease_id,
                    owner_id=invocation_id,
                )
                return self._restore_uncommitted(
                    invocation_id, run, workspace, baseline.checkpoint_id, started, committed
                )
            try:
                run = self.runs.begin_controller_attempt(
                    run_id,
                    expected_revision=run.state.revision,
                    lease_id=run_lease.lease_id,
                    owner_id=invocation_id,
                    invocation_id=invocation_id,
                    workspace_id=workspace_id,
                    source_identity_sha256=workspace.source_identity.identity_sha256,
                    baseline_checkpoint_id=baseline.checkpoint_id,
                    baseline_tree_fingerprint=baseline.expected_tree_fingerprint,
                    worker_policy_digest=_worker_policy_digest,
                )
                started += 1
            except (RunConflictError, RunServiceError):
                return self._outcome(
                    ControllerOutcomeCode.STALE_REVISION,
                    invocation_id,
                    started,
                    committed,
                    self.runs.store.read(run_id),
                    workspace,
                )
            attempt = run.state.controller_attempt
            assert attempt is not None
            root = self.workspaces.store.tree_directory(workspace_id)
            try:
                if root.resolve(strict=True) != self.workspaces.store.tree_directory(
                    workspace_id
                ).resolve(strict=True):
                    raise WorkspaceServiceError("workspace root identity mismatch")
                result = (
                    _production_callback()
                    if _production_callback is not None
                    else worker(TestWorkspaceRootCapability(root))
                )
            except _ProductionStop as stopped:
                return self._resolve_production_stop(
                    stopped.result,
                    invocation_id,
                    run_id,
                    workspace_id,
                    started,
                    committed,
                )
            except Exception:
                return self._failed_worker_attempt(
                    ControllerOutcomeCode.WORKER_FAILURE,
                    invocation_id,
                    run,
                    workspace,
                    baseline.checkpoint_id,
                    started,
                    committed,
                )
            try:
                if _production_callback is not None:
                    run = self.runs.store.read(run_id)
                    workspace = self.workspaces.store.read(workspace_id)
                    run_lease = run.state.lease
                    workspace_lease = workspace.lease
                    if run_lease is None or workspace_lease is None:
                        raise WorkspaceServiceError("production worker released a success lease")
                if type(result) is not IterationResult:
                    raise TypeError("worker returned an untyped iteration result")
                capture = self.workspaces.capture_leased_tree(
                    workspace_id,
                    lease_id=workspace_lease.lease_id,
                    owner_id=invocation_id,
                    baseline_checkpoint_id=baseline.checkpoint_id,
                )
                if result.declared_written_bytes != capture.measured_written_bytes:
                    raise ValueError("worker written-byte claim does not match measured change")
            except Exception:
                return self._failed_worker_attempt(
                    ControllerOutcomeCode.WORKER_CONTRACT_VIOLATION,
                    invocation_id,
                    run,
                    workspace,
                    baseline.checkpoint_id,
                    started,
                    committed,
                )
            intent = hashlib.sha256(
                CHECKPOINT_INTENT_DOMAIN
                + canonical_json_bytes(
                    {
                        "attempt_id": attempt.attempt_id,
                        "checkpoint_kind": CheckpointKind.INTERNAL.value,
                        "iteration_sequence": attempt.sequence,
                        "resulting_tree_fingerprint": capture.tree_fingerprint,
                        "run_id": run_id,
                        "workspace_id": workspace_id,
                    }
                )
            ).hexdigest()
            try:
                run = self.runs.stage_controller_attempt(
                    run_id,
                    expected_revision=run.state.revision,
                    lease_id=run_lease.lease_id,
                    owner_id=invocation_id,
                    attempt_id=attempt.attempt_id,
                    resulting_tree_fingerprint=capture.tree_fingerprint,
                    checkpoint_intent_fingerprint=intent,
                    measured_written_bytes=capture.measured_written_bytes,
                    changed_resource_fingerprints=capture.changed_resource_fingerprints,
                )
                checkpoint = self.workspaces.create_controller_checkpoint(
                    workspace_id,
                    expected_revision=workspace.revision,
                    lease_id=workspace_lease.lease_id,
                    owner_id=invocation_id,
                    expected_current_fingerprint=capture.tree_fingerprint,
                    intent_fingerprint=intent,
                    attempt_id=attempt.attempt_id,
                    iteration_sequence=attempt.sequence,
                )
                workspace = checkpoint.record
                run = self._record_receipts(run, checkpoint.receipts)
                descriptor = next(
                    item
                    for item in workspace.checkpoints
                    if dict(item.safe_metadata).get("controller_intent_sha256") == intent
                )
                commit_evidence = ControllerCommitEvidence(
                    attempt_id=attempt.attempt_id,
                    iteration_sequence=attempt.sequence,
                    workspace_id=workspace_id,
                    workspace_revision=workspace.revision,
                    checkpoint_id=descriptor.checkpoint_id,
                    checkpoint_intent_fingerprint=intent,
                    resulting_tree_fingerprint=capture.tree_fingerprint,
                    committed_run_revision=run.state.revision + 1,
                )
                safe = self.runs.controller_safe_point(
                    run_id,
                    SafePointRequest(
                        expected_revision=run.state.revision,
                        lease_id=run_lease.lease_id,
                        owner_id=invocation_id,
                        budget_deltas=BudgetDeltas(
                            model_calls=result.model_calls,
                            execution_actions=result.execution_actions,
                            written_bytes=capture.measured_written_bytes,
                        ),
                        changed_resource_fingerprints=capture.changed_resource_fingerprints,
                        criterion_evaluations=result.criterion_evaluations,
                        completed_required_criterion_ids=result.completed_required_criterion_ids,
                        remaining_required_criterion_ids=result.remaining_required_criterion_ids,
                        monotonic_progress_counters=result.monotonic_progress_counters,
                        unrecoverable_failure_code=result.unrecoverable_failure_code,
                        blocking_reason=result.blocking_reason,
                        next_action_requirements=result.next_action_requirements,
                        lease_renewal_seconds=60,
                        goal_complete=result.goal_complete,
                        controller_attempt_id=attempt.attempt_id,
                        controller_commit_evidence=commit_evidence,
                    ),
                )
                run = safe.record
                committed += 1
                workspace = self.workspaces.mark_controller_checkpoint_committed(
                    workspace_id,
                    descriptor.checkpoint_id,
                    expected_revision=workspace.revision,
                    lease_id=workspace_lease.lease_id,
                    owner_id=invocation_id,
                    intent_fingerprint=intent,
                    attempt_id=attempt.attempt_id,
                    iteration_sequence=attempt.sequence,
                    resulting_tree_fingerprint=capture.tree_fingerprint,
                )
                if _production_callback is not None:
                    transaction = workspace.application_transaction
                    if transaction is None:
                        raise WorkspaceServiceError(
                            "production commit lacks its application transaction"
                        )
                    workspace = self.workspaces.finalize_application_transaction(
                        workspace_id,
                        transaction.transaction_id,
                        expected_revision=workspace.revision,
                        lease_id=workspace_lease.lease_id,
                        owner_id=invocation_id,
                    )
            except (RunConflictError, WorkspaceConflictError):
                return self._outcome(
                    ControllerOutcomeCode.STALE_REVISION,
                    invocation_id,
                    started,
                    committed,
                    self.runs.store.read(run_id),
                    self.workspaces.store.read(workspace_id),
                )
            except (RunServiceError, WorkspaceServiceError, ValueError):
                return self._outcome(
                    ControllerOutcomeCode.RECONCILIATION_FAILED,
                    invocation_id,
                    started,
                    committed,
                    self.runs.store.read(run_id),
                    self.workspaces.store.read(workspace_id),
                )
            try:
                workspace = self.workspaces.release_lease(
                    workspace_id,
                    expected_revision=workspace.revision,
                    lease_id=workspace_lease.lease_id,
                    owner_id=invocation_id,
                )
            except (WorkspaceConflictError, WorkspaceServiceError):
                return self._outcome(
                    ControllerOutcomeCode.WORKSPACE_RECOVERY_REQUIRED,
                    invocation_id,
                    started,
                    committed,
                    run,
                    self.workspaces.store.read(workspace_id),
                )
            if run.state.lifecycle is not Lifecycle.RUNNING:
                code = (
                    ControllerOutcomeCode.BUDGET_EXHAUSTED
                    if run.state.lifecycle is Lifecycle.BUDGET_EXHAUSTED
                    else ControllerOutcomeCode.RUN_TERMINAL
                    if run.state.lifecycle in TERMINAL_LIFECYCLES
                    else ControllerOutcomeCode.COMPLETED
                )
                return self._outcome(code, invocation_id, started, committed, run, workspace)

        return self._finish_with_run_lease(
            ControllerOutcomeCode.COMPLETED,
            invocation_id,
            started,
            committed,
            self.runs.store.read(run_id),
            self.workspaces.store.read(workspace_id),
        )

    def _resolve_production_stop(
        self,
        result: WorkerIterationResult,
        invocation_id: str,
        run_id: str,
        workspace_id: str,
        started: int,
        committed: int,
    ) -> ControllerOutcome:
        run = self.runs.store.read(run_id)
        workspace = self.workspaces.store.read(workspace_id)
        attempt = run.state.controller_attempt
        if attempt is None or run.state.lease is None:
            return self._outcome(
                ControllerOutcomeCode.RECONCILIATION_FAILED,
                invocation_id,
                started,
                committed,
                run,
                workspace,
            )
        try:
            if workspace.lifecycle is WorkspaceLifecycle.RECOVERY_REQUIRED:
                workspace = self.workspaces.recover_application_transaction(
                    workspace_id,
                    expected_revision=workspace.revision,
                )
            elif workspace.lifecycle is WorkspaceLifecycle.LEASED:
                if workspace.lease is None or workspace.lease.owner_id != invocation_id:
                    raise WorkspaceServiceError("production stop workspace lease changed")
                capture = self.workspaces.capture_leased_tree(
                    workspace_id,
                    lease_id=workspace.lease.lease_id,
                    owner_id=invocation_id,
                    baseline_checkpoint_id=attempt.baseline_checkpoint_id,
                )
                if capture.tree_fingerprint != attempt.baseline_tree_fingerprint:
                    raise WorkspaceServiceError("production failure left an unverified changed tree")
                workspace = self.workspaces.release_lease(
                    workspace_id,
                    expected_revision=workspace.revision,
                    lease_id=workspace.lease.lease_id,
                    owner_id=invocation_id,
                )
            verification = self.workspaces.verify_workspace(workspace_id)
            if (
                not verification.valid
                or verification.observed_fingerprint != attempt.baseline_tree_fingerprint
            ):
                raise WorkspaceServiceError("production stop baseline is not verified")
            safe = self.runs.controller_safe_point(
                run_id,
                SafePointRequest(
                    expected_revision=run.state.revision,
                    lease_id=run.state.lease.lease_id,
                    owner_id=invocation_id,
                    controller_attempt_id=attempt.attempt_id,
                ),
            )
            run, workspace = self._retire_resolved_checkpoint(safe.record, workspace)
            code = (
                ControllerOutcomeCode.APPROVAL_REQUIRED
                if result.outcome is WorkerOutcome.APPROVAL_REQUIRED
                else ControllerOutcomeCode.WORKER_CONTRACT_VIOLATION
                if result.outcome is WorkerOutcome.WORKER_CONTRACT_VIOLATION
                else ControllerOutcomeCode.WORKER_FAILURE
            )
            return self._finish_with_run_lease(
                code,
                invocation_id,
                started,
                committed,
                run,
                workspace,
            )
        except (RunServiceError, RunConflictError, WorkspaceServiceError, WorkspaceConflictError):
            return self._outcome(
                ControllerOutcomeCode.RECONCILIATION_FAILED,
                invocation_id,
                started,
                committed,
                self.runs.store.read(run_id),
                self.workspaces.store.read(workspace_id),
            )

    def _binding_error(
        self,
        run_id: str,
        workspace: WorkspaceRecord,
        expected_source_identity_sha256: str,
    ) -> ControllerOutcomeCode | None:
        invalid_lifecycle = workspace.lifecycle in {
            WorkspaceLifecycle.DISCARDING,
            WorkspaceLifecycle.DISCARDED,
            WorkspaceLifecycle.ABANDONED,
            WorkspaceLifecycle.FAILED,
            WorkspaceLifecycle.RESTORING,
            WorkspaceLifecycle.PREPARING,
        }
        if workspace.lifecycle is WorkspaceLifecycle.RECOVERY_REQUIRED and workspace.application_transaction is None:
            invalid_lifecycle = True
        if workspace.run_id != run_id or invalid_lifecycle:
            return ControllerOutcomeCode.INVALID_WORKSPACE_BINDING
        if workspace.source_identity.identity_sha256 != expected_source_identity_sha256:
            return ControllerOutcomeCode.INVALID_WORKSPACE_BINDING
        if workspace.restore_transaction is not None or workspace.discard_transaction is not None:
            return ControllerOutcomeCode.INVALID_WORKSPACE_BINDING
        origins = [item for item in workspace.checkpoints if item.kind is CheckpointKind.ORIGIN]
        if len(origins) != 1 or origins[0].lifecycle is not CheckpointLifecycle.FINALIZED:
            return ControllerOutcomeCode.INVALID_WORKSPACE_BINDING
        runtime = next(
            (item for item in workspace.checkpoint_runtime if item.checkpoint_id == origins[0].checkpoint_id),
            None,
        )
        if runtime is None or runtime.integrity_status is not IntegrityStatus.VERIFIED:
            return ControllerOutcomeCode.CHECKPOINT_INTEGRITY_FAILURE
        root = self.workspaces.store.tree_directory(workspace.workspace_id)
        try:
            if root.resolve(strict=True) != self.workspaces.store.tree_directory(
                workspace.workspace_id
            ).resolve(strict=True):
                return ControllerOutcomeCode.INVALID_WORKSPACE_BINDING
        except OSError:
            return ControllerOutcomeCode.INVALID_WORKSPACE_BINDING
        return None

    @staticmethod
    def _run_gate(run, *, allow_running: bool = False) -> ControllerOutcomeCode | None:
        state = run.state
        if state.lifecycle in TERMINAL_LIFECYCLES:
            return ControllerOutcomeCode.RUN_TERMINAL
        if state.control_intent is ControlIntent.STOP:
            return ControllerOutcomeCode.STOP_REQUESTED
        if state.control_intent is ControlIntent.PAUSE:
            return ControllerOutcomeCode.PAUSE_REQUESTED
        if any(
            item.status in {ApprovalStatus.PENDING, ApprovalStatus.APPROVED}
            for item in state.recent_approvals
        ):
            return ControllerOutcomeCode.APPROVAL_REQUIRED
        if state.lifecycle is Lifecycle.BLOCKED:
            return ControllerOutcomeCode.RUN_TERMINAL
        if state.lifecycle is Lifecycle.RUNNING and not allow_running:
            return ControllerOutcomeCode.LEASE_CONFLICT
        return None

    def _committed_baseline(self, run, workspace):
        if run.state.controller_commits:
            evidence = run.state.controller_commits[-1]
            if evidence.workspace_id != workspace.workspace_id:
                return None
            descriptor = next(
                (item for item in workspace.checkpoints if item.checkpoint_id == evidence.checkpoint_id),
                None,
            )
            runtime = next(
                (item for item in workspace.checkpoint_runtime if item.checkpoint_id == evidence.checkpoint_id),
                None,
            )
            if (
                descriptor is None
                or runtime is None
                or descriptor.lifecycle is not CheckpointLifecycle.COMMITTED
                or runtime.integrity_status is not IntegrityStatus.VERIFIED
                or descriptor.expected_tree_fingerprint != evidence.resulting_tree_fingerprint
                or dict(descriptor.safe_metadata).get("controller_intent_sha256")
                != evidence.checkpoint_intent_fingerprint
                or dict(descriptor.safe_metadata).get("controller_attempt_id")
                != evidence.attempt_id
                or dict(descriptor.safe_metadata).get("controller_iteration_sequence")
                != str(evidence.iteration_sequence)
            ):
                return None
            return descriptor
        origins = [item for item in workspace.checkpoints if item.kind is CheckpointKind.ORIGIN]
        return origins[0] if len(origins) == 1 else None

    def _reconcile_pending_attempt(
        self, invocation_id, run, workspace, started, committed, reconciliations
    ) -> ControllerOutcome:
        if reconciliations >= MAX_RECONCILIATION_OPERATIONS_PER_INVOCATION:
            return self._finish_with_run_lease(
                ControllerOutcomeCode.RECONCILIATION_FAILED,
                invocation_id,
                started,
                committed,
                run,
                workspace,
            )
        attempt = run.state.controller_attempt
        assert attempt is not None
        descriptor = next(
            (item for item in workspace.checkpoints if item.checkpoint_id == attempt.baseline_checkpoint_id),
            None,
        )
        if (
            descriptor is None
            or descriptor.lifecycle
            not in {CheckpointLifecycle.FINALIZED, CheckpointLifecycle.COMMITTED}
            or descriptor.expected_tree_fingerprint != attempt.baseline_tree_fingerprint
        ):
            return self._finish_with_run_lease(
                ControllerOutcomeCode.RECONCILIATION_FAILED,
                invocation_id,
                started,
                committed,
                run,
                workspace,
            )
        verification = self.workspaces.verify_workspace(workspace.workspace_id)
        if (
            not verification.valid
            or verification.observed_fingerprint != attempt.baseline_tree_fingerprint
        ):
            return self._restore_uncommitted(
                invocation_id,
                run,
                workspace,
                attempt.baseline_checkpoint_id,
                started,
                committed,
                attempt_id=attempt.attempt_id,
            )
        safe = self.runs.controller_safe_point(
            run.specification.run_id,
            SafePointRequest(
                expected_revision=run.state.revision,
                lease_id=run.state.lease.lease_id,
                owner_id=invocation_id,
                controller_attempt_id=attempt.attempt_id,
            ),
        )
        resolved_run, resolved_workspace = self._retire_resolved_checkpoint(
            safe.record, workspace
        )
        if (
            resolved_run.state.lifecycle is Lifecycle.RUNNING
            and resolved_run.state.lease is not None
        ):
            resolved_run = self.runs.release_lease(
                resolved_run.specification.run_id,
                expected_revision=resolved_run.state.revision,
                lease_id=resolved_run.state.lease.lease_id,
                owner_id=invocation_id,
            )
        return self._outcome(
            ControllerOutcomeCode.RECONCILIATION_FAILED,
            invocation_id,
            started,
            committed,
            resolved_run,
            resolved_workspace,
        )

    def _restore_uncommitted(
        self,
        invocation_id,
        run,
        workspace,
        checkpoint_id,
        started,
        committed,
        *,
        attempt_id: str | None = None,
    ) -> ControllerOutcome:
        try:
            observed = self.workspaces.verify_workspace(workspace.workspace_id)
            if observed.observed_fingerprint is None:
                raise WorkspaceServiceError("workspace cannot be fingerprinted for restore")
            outcome = self.workspaces.restore_workspace(
                workspace.workspace_id,
                checkpoint_id,
                expected_revision=workspace.revision,
                expected_current_fingerprint=observed.observed_fingerprint,
            )
            workspace = outcome.record
            run = self._record_receipts(run, outcome.receipts)
            verification = self.workspaces.verify_workspace(workspace.workspace_id)
            descriptor = next(item for item in workspace.checkpoints if item.checkpoint_id == checkpoint_id)
            if not verification.valid or verification.observed_fingerprint != descriptor.expected_tree_fingerprint:
                raise WorkspaceServiceError("restored workspace fingerprint mismatch")
            if attempt_id is not None:
                safe = self.runs.controller_safe_point(
                    run.specification.run_id,
                    SafePointRequest(
                        expected_revision=run.state.revision,
                        lease_id=run.state.lease.lease_id,
                        owner_id=invocation_id,
                        controller_attempt_id=attempt_id,
                    ),
                )
                run = safe.record
                run, workspace = self._retire_resolved_checkpoint(run, workspace)
                if run.state.lifecycle is Lifecycle.RUNNING and run.state.lease is not None:
                    run = self.runs.release_lease(
                        run.specification.run_id,
                        expected_revision=run.state.revision,
                        lease_id=run.state.lease.lease_id,
                        owner_id=invocation_id,
                    )
            else:
                run = self.runs.release_lease(
                    run.specification.run_id,
                    expected_revision=run.state.revision,
                    lease_id=run.state.lease.lease_id,
                    owner_id=invocation_id,
                )
            return self._outcome(
                ControllerOutcomeCode.UNCOMMITTED_WORKSPACE_CHANGE,
                invocation_id,
                started,
                committed,
                run,
                workspace,
            )
        except (WorkspaceServiceError, WorkspaceConflictError, RunServiceError, RunConflictError):
            return self._outcome(
                ControllerOutcomeCode.RECONCILIATION_FAILED,
                invocation_id,
                started,
                committed,
                self.runs.store.read(run.specification.run_id),
                self.workspaces.store.read(workspace.workspace_id),
            )

    def _failed_worker_attempt(
        self, code, invocation_id, run, workspace, baseline_id, started, committed
    ) -> ControllerOutcome:
        lease = workspace.lease
        if lease is not None:
            try:
                workspace = self.workspaces.release_lease(
                    workspace.workspace_id,
                    expected_revision=workspace.revision,
                    lease_id=lease.lease_id,
                    owner_id=invocation_id,
                )
            except (WorkspaceServiceError, WorkspaceConflictError):
                return self._outcome(code, invocation_id, started, committed, run, workspace)
        recovered = self._restore_uncommitted(
            invocation_id,
            run,
            workspace,
            baseline_id,
            started,
            committed,
            attempt_id=run.state.controller_attempt.attempt_id,
        )
        if recovered.code is ControllerOutcomeCode.UNCOMMITTED_WORKSPACE_CHANGE:
            return ControllerOutcome(
                code=code,
                invocation_id=recovered.invocation_id,
                iterations_started=recovered.iterations_started,
                iterations_committed=recovered.iterations_committed,
                run_revision=recovered.run_revision,
                workspace_revision=recovered.workspace_revision,
            )
        return recovered

    def _retire_resolved_checkpoint(self, run, workspace):
        resolved = run.state.last_resolved_controller_attempt
        if resolved is None:
            return run, workspace
        if any(item.attempt_id == resolved.attempt_id for item in run.state.controller_commits):
            raise RunServiceError("resolved attempt has durable commit evidence")
        if resolved.checkpoint_intent_fingerprint is None:
            run = self.runs.clear_resolved_controller_attempt(
                run.specification.run_id,
                expected_revision=run.state.revision,
                attempt_id=resolved.attempt_id,
            )
            return run, workspace
        descriptor = next(
            (
                item
                for item in workspace.checkpoints
                if dict(item.safe_metadata).get("controller_intent_sha256")
                == resolved.checkpoint_intent_fingerprint
            ),
            None,
        )
        if descriptor is None:
            retired = any(
                item.attempt_id == resolved.attempt_id
                and item.intent_fingerprint == resolved.checkpoint_intent_fingerprint
                for item in workspace.recent_retired_controller_checkpoints
            )
            if not retired:
                raise WorkspaceServiceError("resolved checkpoint evidence is missing")
        else:
            reason = (
                ControllerCheckpointRetirementReason.INCOMPLETE_PREPARATION
                if descriptor.lifecycle is CheckpointLifecycle.PREPARING
                else ControllerCheckpointRetirementReason.ATTEMPT_RESOLVED_UNCOMMITTED
            )
            workspace = self.workspaces.retire_controller_checkpoint(
                workspace.workspace_id,
                descriptor.checkpoint_id,
                expected_revision=workspace.revision,
                intent_fingerprint=resolved.checkpoint_intent_fingerprint,
                attempt_id=resolved.attempt_id,
                iteration_sequence=resolved.sequence,
                resulting_tree_fingerprint=resolved.resulting_tree_fingerprint,
                reason=reason,
            )
        run = self.runs.clear_resolved_controller_attempt(
            run.specification.run_id,
            expected_revision=run.state.revision,
            attempt_id=resolved.attempt_id,
        )
        return run, workspace

    def _reconcile_committed_classification(self, run, workspace, owner_id):
        pending = [
            item
            for item in workspace.checkpoints
            if item.lifecycle is CheckpointLifecycle.FINALIZED_UNCOMMITTED
        ]
        if not pending:
            return run, workspace, 0
        if len(pending) > MAX_RECONCILIATION_OPERATIONS_PER_INVOCATION:
            raise WorkspaceServiceError("checkpoint classification exceeds reconciliation bound")
        leased_here = False
        if workspace.lifecycle is WorkspaceLifecycle.READY:
            workspace = self.workspaces.acquire_lease(
                workspace.workspace_id,
                expected_revision=workspace.revision,
                owner_id=owner_id,
            )
            leased_here = True
        if workspace.lifecycle is not WorkspaceLifecycle.LEASED or workspace.lease is None:
            raise WorkspaceServiceError("checkpoint classification requires workspace lease")
        for descriptor in pending:
            metadata = dict(descriptor.safe_metadata)
            evidence = next(
                (
                    item
                    for item in run.state.controller_commits
                    if item.checkpoint_id == descriptor.checkpoint_id
                    and item.attempt_id == metadata.get("controller_attempt_id")
                    and item.checkpoint_intent_fingerprint
                    == metadata.get("controller_intent_sha256")
                    and str(item.iteration_sequence)
                    == metadata.get("controller_iteration_sequence")
                    and item.resulting_tree_fingerprint
                    == descriptor.expected_tree_fingerprint
                ),
                None,
            )
            if evidence is None:
                attempt = run.state.controller_attempt
                if (
                    attempt is not None
                    and attempt.attempt_id == metadata.get("controller_attempt_id")
                    and attempt.checkpoint_intent_fingerprint
                    == metadata.get("controller_intent_sha256")
                ):
                    continue
                resolved = run.state.last_resolved_controller_attempt
                if resolved is not None and resolved.attempt_id == metadata.get(
                    "controller_attempt_id"
                ):
                    continue
                raise WorkspaceServiceError("unclassified controller checkpoint")
            workspace = self.workspaces.mark_controller_checkpoint_committed(
                workspace.workspace_id,
                descriptor.checkpoint_id,
                expected_revision=workspace.revision,
                lease_id=workspace.lease.lease_id,
                owner_id=owner_id,
                intent_fingerprint=evidence.checkpoint_intent_fingerprint,
                attempt_id=evidence.attempt_id,
                iteration_sequence=evidence.iteration_sequence,
                resulting_tree_fingerprint=evidence.resulting_tree_fingerprint,
            )
        if leased_here:
            workspace = self.workspaces.release_lease(
                workspace.workspace_id,
                expected_revision=workspace.revision,
                lease_id=workspace.lease.lease_id,
                owner_id=owner_id,
            )
        return run, workspace, len(pending)

    def _reconcile_application_transaction(self, run, workspace, owner_id):
        transaction = workspace.application_transaction
        if transaction is None:
            return run, workspace
        commit = next(
            (
                item
                for item in run.state.controller_commits
                if item.attempt_id == transaction.attempt_id
            ),
            None,
        )
        if commit is not None:
            leased_here = False
            if workspace.lifecycle is WorkspaceLifecycle.READY:
                workspace = self.workspaces.acquire_lease(
                    workspace.workspace_id,
                    expected_revision=workspace.revision,
                    owner_id=owner_id,
                )
                leased_here = True
            if workspace.lifecycle is not WorkspaceLifecycle.LEASED or workspace.lease is None:
                raise WorkspaceServiceError("committed application cannot be finalized")
            workspace = self.workspaces.finalize_application_transaction(
                workspace.workspace_id,
                transaction.transaction_id,
                expected_revision=workspace.revision,
                lease_id=workspace.lease.lease_id,
                owner_id=owner_id,
            )
            if leased_here:
                workspace = self.workspaces.release_lease(
                    workspace.workspace_id,
                    expected_revision=workspace.revision,
                    lease_id=workspace.lease.lease_id,
                    owner_id=owner_id,
                )
            return run, workspace
        if workspace.lifecycle is WorkspaceLifecycle.READY:
            workspace = self.workspaces.require_application_recovery(
                workspace.workspace_id,
                expected_revision=workspace.revision,
            )
        if workspace.lifecycle is WorkspaceLifecycle.RECOVERY_REQUIRED:
            workspace = self.workspaces.recover_application_transaction(
                workspace.workspace_id,
                expected_revision=workspace.revision,
            )
            return run, workspace
        raise WorkspaceServiceError("uncommitted application is not recoverable")

    @staticmethod
    def _validate_controller_checkpoint_classification(run, workspace) -> None:
        commits = {item.checkpoint_id: item for item in run.state.controller_commits}
        pending = run.state.controller_attempt
        resolved = run.state.last_resolved_controller_attempt
        for descriptor in workspace.checkpoints:
            metadata = dict(descriptor.safe_metadata)
            if "controller_intent_sha256" not in metadata:
                continue
            required = {
                "controller_attempt_id",
                "controller_iteration_sequence",
                "controller_persistent_reserved_bytes",
                "controller_transient_reserved_bytes",
            }
            if not required.issubset(metadata):
                raise WorkspaceServiceError("controller checkpoint metadata is incomplete")
            try:
                iteration_sequence = int(metadata["controller_iteration_sequence"])
            except (TypeError, ValueError) as exc:
                raise WorkspaceServiceError(
                    "controller checkpoint iteration metadata is invalid"
                ) from exc
            commit = commits.get(descriptor.checkpoint_id)
            exact_commit = bool(
                commit
                and commit.attempt_id == metadata["controller_attempt_id"]
                and commit.checkpoint_intent_fingerprint
                == metadata["controller_intent_sha256"]
                and str(commit.iteration_sequence)
                == metadata["controller_iteration_sequence"]
                and commit.resulting_tree_fingerprint
                == descriptor.expected_tree_fingerprint
            )
            exact_pending = bool(
                pending
                and pending.attempt_id == metadata["controller_attempt_id"]
                and pending.checkpoint_intent_fingerprint
                == metadata["controller_intent_sha256"]
                and pending.sequence == iteration_sequence
                and pending.resulting_tree_fingerprint
                == descriptor.expected_tree_fingerprint
            )
            exact_resolved = bool(
                resolved
                and resolved.attempt_id == metadata["controller_attempt_id"]
                and resolved.checkpoint_intent_fingerprint
                == metadata["controller_intent_sha256"]
                and resolved.sequence == iteration_sequence
                and resolved.resulting_tree_fingerprint
                == descriptor.expected_tree_fingerprint
            )
            if descriptor.lifecycle is CheckpointLifecycle.COMMITTED and not exact_commit:
                raise WorkspaceServiceError("committed checkpoint lacks exact run evidence")
            if descriptor.lifecycle in {
                CheckpointLifecycle.PREPARING,
                CheckpointLifecycle.FINALIZED_UNCOMMITTED,
            } and not (exact_pending or exact_resolved or exact_commit):
                raise WorkspaceServiceError("uncommitted checkpoint lacks exact attempt evidence")
            if (
                descriptor.lifecycle is CheckpointLifecycle.RETIRED_UNCOMMITTED
                and not exact_resolved
            ):
                raise WorkspaceServiceError("retiring checkpoint lacks resolved attempt evidence")

    def _record_receipts(self, run, receipts):
        for receipt in receipts:
            run = self.runs.record_workspace_event(
                run.specification.run_id,
                expected_revision=run.state.revision,
                receipt=receipt,
            )
        return run

    def _finish_with_run_lease(
        self, code, invocation_id, started, committed, run, workspace
    ) -> ControllerOutcome:
        if run.state.lifecycle is Lifecycle.RUNNING and run.state.lease is not None:
            try:
                run = self.runs.release_lease(
                    run.specification.run_id,
                    expected_revision=run.state.revision,
                    lease_id=run.state.lease.lease_id,
                    owner_id=invocation_id,
                )
            except (RunServiceError, RunConflictError):
                code = ControllerOutcomeCode.RECONCILIATION_FAILED
                run = self.runs.store.read(run.specification.run_id)
        return self._outcome(code, invocation_id, started, committed, run, workspace)

    @staticmethod
    def _outcome(code, invocation_id, started, committed, run, workspace):
        return ControllerOutcome(
            code=code,
            invocation_id=invocation_id,
            iterations_started=started,
            iterations_committed=committed,
            run_revision=run.state.revision,
            workspace_revision=workspace.revision,
        )
