"""Atomic, bounded persistence for run-control records."""

from __future__ import annotations

from collections.abc import Callable
import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import re
import stat
from typing import Any
from uuid import UUID, uuid4

from aegis import config
from aegis.runs.locking import exclusive_lock, require_supported_platform
from aegis.runs.models import (
    APPROVAL_ARCHIVE_INITIAL_HEX,
    AUDIT_ARCHIVE_INITIAL_HEX,
    MAX_ARCHIVED_ENTRIES,
    MAX_CHANGED_FINGERPRINTS,
    MAX_CONTROLLER_COMMITS,
    MAX_COUNTERS,
    MAX_CRITERIA,
    MAX_GRANTS,
    MAX_SCOPES,
    PROGRESS_ARCHIVE_INITIAL_HEX,
    MAX_RECENT_AUDIT,
    MAX_RECENT_APPROVALS,
    MAX_RECENT_PROGRESS,
    MAX_PENDING_APPROVALS,
    MAX_APPROVAL_LIFETIME_SECONDS,
    MIN_APPROVAL_LIFETIME_SECONDS,
    MAX_STATE_BYTES,
    ApprovalStatus,
    BlockReason,
    ControlIntent,
    Lifecycle,
    RunRecord,
    RunValidationError,
    TERMINAL_LIFECYCLES,
    run_record_from_dict,
    validate_identifier,
    validate_sha256,
    validate_text,
    MAX_GOAL_BYTES,
)


FORMAT_VERSION = 1
DEFAULT_LIST_LIMIT = 50
MAX_LIST_LIMIT = 200
MAX_DIRECTORY_ENTRIES_SCANNED = 10_000
_RUN_FILENAME = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.json$"
)
_UTC_TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")


class RunStoreError(RuntimeError):
    """Persistent run state cannot be safely accessed."""


class RunNotFoundError(RunStoreError):
    """A run record does not exist."""


class RunConflictError(RunStoreError):
    """The expected revision does not match persistent state."""


class RunCorruptionError(RunStoreError):
    """A run record failed strict format or checksum validation."""


def canonical_json_bytes(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def canonical_run_id(value: str) -> str:
    try:
        parsed = UUID(value)
    except (ValueError, TypeError, AttributeError) as exc:
        raise RunStoreError("run ID must be a canonical UUID") from exc
    canonical = str(parsed)
    if value != canonical:
        raise RunStoreError("run ID must be a canonical lowercase UUID")
    return canonical


class RunStore:
    """One canonical JSON record per service-generated run UUID."""

    def __init__(self, root: Path | None = None) -> None:
        configured = config.get_run_state_root() if root is None else root
        configured = Path(configured).expanduser()
        if not configured.is_absolute():
            raise RunStoreError("run state root must be absolute")
        self.root = Path(os.path.abspath(configured))
        self.runs_directory = self.root / "runs"
        self.locks_directory = self.root / "locks"

    def create(self, record: RunRecord) -> None:
        run_id = canonical_run_id(record.specification.run_id)
        self._ensure_layout()
        with exclusive_lock(self.locks_directory, f"{run_id}.lock"):
            if self._record_exists(run_id):
                raise RunConflictError(f"run already exists: {run_id}")
            self._write_record(record)

    def read(self, run_id: str) -> RunRecord:
        """Read without creating directories, locks, or metadata."""

        require_supported_platform()
        run_id = canonical_run_id(run_id)
        if not self._read_layout_exists():
            raise RunNotFoundError(f"run not found: {run_id}")
        return self._read_record(run_id)

    def mutate(
        self,
        run_id: str,
        expected_revision: int,
        update: Callable[[RunRecord], RunRecord],
    ) -> RunRecord:
        return self._mutate(
            run_id,
            expected_revision,
            update,
            allow_noop=False,
        )

    def mutate_optional(
        self,
        run_id: str,
        expected_revision: int,
        update: Callable[[RunRecord], RunRecord],
    ) -> RunRecord:
        """Apply one locked mutation, permitting an exact no-op result."""

        return self._mutate(
            run_id,
            expected_revision,
            update,
            allow_noop=True,
        )

    def _mutate(
        self,
        run_id: str,
        expected_revision: int,
        update: Callable[[RunRecord], RunRecord],
        *,
        allow_noop: bool,
    ) -> RunRecord:
        run_id = canonical_run_id(run_id)
        self._ensure_layout()
        with exclusive_lock(self.locks_directory, f"{run_id}.lock"):
            current = self._read_record(run_id)
            if current.state.revision != expected_revision:
                raise RunConflictError(
                    f"revision conflict: expected {expected_revision}, "
                    f"found {current.state.revision}"
                )
            replacement = update(current)
            if allow_noop and replacement == current:
                return current
            if replacement.specification != current.specification:
                raise RunStoreError("run specification is immutable")
            if replacement.state.revision != current.state.revision + 1:
                raise RunStoreError("accepted mutation must advance revision exactly once")
            self._write_record(replacement)
            return replacement

    def list(
        self,
        *,
        limit: int = DEFAULT_LIST_LIMIT,
        after: str | None = None,
    ) -> tuple[list[RunRecord], str | None]:
        require_supported_platform()
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_LIST_LIMIT:
            raise RunStoreError(f"list limit must be between 1 and {MAX_LIST_LIMIT}")
        cursor = canonical_run_id(after) if after is not None else None
        if not self._read_layout_exists():
            return [], None

        names: list[str] = []
        scanned = 0
        with os.scandir(self.runs_directory) as entries:
            for entry in entries:
                scanned += 1
                if scanned > MAX_DIRECTORY_ENTRIES_SCANNED:
                    raise RunStoreError(
                        f"run directory exceeds the {MAX_DIRECTORY_ENTRIES_SCANNED}-entry scan limit"
                    )
                if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                    continue
                if not _RUN_FILENAME.fullmatch(entry.name):
                    continue
                candidate = entry.name[:-5]
                if cursor is None or candidate > cursor:
                    names.append(entry.name)

        names.sort()
        selected = names[: limit + 1]
        records = [self._read_record(name[:-5]) for name in selected[:limit]]
        next_cursor = selected[limit - 1][:-5] if len(selected) > limit else None
        return records, next_cursor

    def serialized_size(self, record: RunRecord) -> int:
        return len(self._serialize(record))

    def _serialize(self, record: RunRecord) -> bytes:
        self._validate_record(record)
        payload = record.to_dict()
        payload_bytes = canonical_json_bytes(payload)
        envelope = {
            "format_version": FORMAT_VERSION,
            "payload": payload,
            "payload_sha256": hashlib.sha256(payload_bytes).hexdigest(),
        }
        encoded = canonical_json_bytes(envelope) + b"\n"
        if len(encoded) > MAX_STATE_BYTES:
            raise RunStoreError(
                f"run record exceeds the {MAX_STATE_BYTES}-byte state-file limit"
            )
        return encoded

    def _read_record(self, run_id: str) -> RunRecord:
        filename = f"{run_id}.json"
        directory_fd = self._open_verified_directory(self.runs_directory)
        file_fd = -1
        try:
            try:
                file_fd = os.open(
                    filename,
                    os.O_RDONLY | os.O_NOFOLLOW,
                    dir_fd=directory_fd,
                )
            except FileNotFoundError as exc:
                raise RunNotFoundError(f"run not found: {run_id}") from exc
            information = os.fstat(file_fd)
            if not stat.S_ISREG(information.st_mode):
                raise RunCorruptionError("run state is not a regular file")
            with os.fdopen(file_fd, "rb", closefd=True) as stream:
                file_fd = -1
                encoded = stream.read(MAX_STATE_BYTES + 1)
        finally:
            if file_fd >= 0:
                os.close(file_fd)
            os.close(directory_fd)

        if len(encoded) > MAX_STATE_BYTES:
            raise RunCorruptionError("run state exceeds the size limit")
        try:
            envelope = json.loads(encoded, object_pairs_hook=_reject_duplicate_keys)
        except (json.JSONDecodeError, UnicodeDecodeError, RunCorruptionError) as exc:
            if isinstance(exc, RunCorruptionError):
                raise
            raise RunCorruptionError(f"invalid run JSON: {exc}") from exc
        if not isinstance(envelope, dict) or set(envelope) != {
            "format_version", "payload", "payload_sha256"
        }:
            raise RunCorruptionError("invalid run-state envelope")
        if envelope["format_version"] != FORMAT_VERSION:
            raise RunCorruptionError("unsupported run-state format version")
        if canonical_json_bytes(envelope) + b"\n" != encoded:
            raise RunCorruptionError("run-state JSON is not canonical")
        payload = envelope["payload"]
        expected_checksum = hashlib.sha256(canonical_json_bytes(payload)).hexdigest()
        if envelope["payload_sha256"] != expected_checksum:
            raise RunCorruptionError(
                "run-state checksum mismatch (corruption detected; checksum is not authentication)"
            )
        try:
            record = run_record_from_dict(payload)
            self._validate_record(record)
        except (RunValidationError, ValueError, TypeError) as exc:
            raise RunCorruptionError(f"invalid run-state payload: {exc}") from exc
        if record.specification.run_id != run_id:
            raise RunCorruptionError("run ID does not match its canonical filename")
        return record

    def _write_record(self, record: RunRecord) -> None:
        encoded = self._serialize(record)
        run_id = record.specification.run_id
        directory_fd = self._open_verified_directory(self.runs_directory)
        temporary = f".{run_id}.{uuid4()}.tmp"
        file_fd = -1
        try:
            file_fd = os.open(
                temporary,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
                dir_fd=directory_fd,
            )
            with os.fdopen(file_fd, "wb", closefd=True) as stream:
                file_fd = -1
                stream.write(encoded)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(
                temporary,
                f"{run_id}.json",
                src_dir_fd=directory_fd,
                dst_dir_fd=directory_fd,
            )
            os.fsync(directory_fd)
        except BaseException:
            try:
                os.unlink(temporary, dir_fd=directory_fd)
            except FileNotFoundError:
                pass
            raise
        finally:
            if file_fd >= 0:
                os.close(file_fd)
            os.close(directory_fd)

    def _ensure_layout(self) -> None:
        require_supported_platform()
        try:
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        except OSError as exc:
            raise RunStoreError(f"unable to create run state root: {exc}") from exc
        self._verify_directory(self.root, restrictive=True)
        root_fd = self._open_verified_directory(self.root)
        try:
            for name in ("runs", "locks"):
                try:
                    os.mkdir(name, mode=0o700, dir_fd=root_fd)
                except FileExistsError:
                    pass
        finally:
            os.close(root_fd)
        self._verify_directory(self.runs_directory, restrictive=True)
        self._verify_directory(self.locks_directory, restrictive=True)

    def _read_layout_exists(self) -> bool:
        try:
            self.root.lstat()
        except FileNotFoundError:
            return False
        self._verify_directory(self.root, restrictive=False)
        try:
            self.runs_directory.lstat()
        except FileNotFoundError:
            return False
        self._verify_directory(self.runs_directory, restrictive=False)
        return True

    def _record_exists(self, run_id: str) -> bool:
        path = self.runs_directory / f"{run_id}.json"
        try:
            information = path.lstat()
        except FileNotFoundError:
            return False
        if stat.S_ISLNK(information.st_mode) or not stat.S_ISREG(information.st_mode):
            raise RunStoreError("existing run target is not a safe regular file")
        return True

    @staticmethod
    def _verify_directory(path: Path, *, restrictive: bool) -> None:
        try:
            information = path.lstat()
        except OSError as exc:
            raise RunStoreError(f"unable to inspect run storage directory: {exc}") from exc
        if stat.S_ISLNK(information.st_mode) or not stat.S_ISDIR(information.st_mode):
            raise RunStoreError(f"run storage path is not a no-follow directory: {path}")
        if restrictive and information.st_mode & 0o077:
            raise RunStoreError(f"run storage permissions are not restrictive: {path}")

    @staticmethod
    def _open_verified_directory(path: Path) -> int:
        try:
            descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError as exc:
            raise RunStoreError(f"unable to open run storage directory: {exc}") from exc
        information = os.fstat(descriptor)
        if not stat.S_ISDIR(information.st_mode):
            os.close(descriptor)
            raise RunStoreError("run storage descriptor is not a directory")
        return descriptor

    @staticmethod
    def _validate_record(record: RunRecord) -> None:
        specification = record.specification
        state = record.state
        canonical_run_id(specification.run_id)
        validate_text(specification.goal, "goal", MAX_GOAL_BYTES)
        validate_identifier(specification.domain_id, "domain ID")
        _validate_timestamp(specification.created_at_utc, "creation timestamp")
        if len(specification.scopes) > MAX_SCOPES:
            raise RunValidationError("too many resource scopes")
        scope_ids = [item.scope_id for item in specification.scopes]
        if len(scope_ids) != len(set(scope_ids)):
            raise RunValidationError("duplicate resource scope IDs")
        if len(specification.authorization_manifest) > MAX_GRANTS:
            raise RunValidationError("too many authorization grants")
        grant_keys = [
            (item.scope_id, item.capability.value)
            for item in specification.authorization_manifest
        ]
        if len(grant_keys) != len(set(grant_keys)):
            raise RunValidationError("duplicate authorization grants")
        if any(item.scope_id not in set(scope_ids) for item in specification.authorization_manifest):
            raise RunValidationError("authorization grant references an unknown scope")
        if len(specification.success_criteria) > MAX_CRITERIA:
            raise RunValidationError("too many success criteria")
        criterion_ids = [item.criterion_id for item in specification.success_criteria]
        if len(criterion_ids) != len(set(criterion_ids)):
            raise RunValidationError("duplicate criterion definitions")
        allowed_counters = [
            counter
            for item in specification.success_criteria
            for counter in item.monotonic_counter_ids
        ]
        if len(allowed_counters) > MAX_COUNTERS or len(allowed_counters) != len(set(allowed_counters)):
            raise RunValidationError("invalid declared progress counters")

        if state.revision < 1 or state.revision > 2**63 - 1:
            raise RunValidationError("revision must be a bounded positive integer")
        _validate_timestamp(state.last_accepted_clock_utc, "last accepted clock")
        if state.last_accepted_clock_utc < specification.created_at_utc:
            raise RunValidationError("last accepted clock precedes creation")
        limits = specification.budget_limits
        usage = state.budget_usage
        for name in (
            "runtime_milliseconds", "iterations", "model_calls", "execution_actions",
            "changed_resources", "written_bytes",
        ):
            if getattr(usage, name) > getattr(limits, name):
                raise RunValidationError(f"{name} usage exceeds its configured limit")

        evaluations = state.criterion_evaluations
        evaluation_ids = [item.criterion_id for item in evaluations]
        if len(evaluations) != len(criterion_ids) or set(evaluation_ids) != set(criterion_ids):
            raise RunValidationError("criterion evaluations do not match definitions")
        if len(evaluation_ids) != len(set(evaluation_ids)):
            raise RunValidationError("duplicate criterion evaluations")
        counters = dict(state.monotonic_progress_counters)
        if len(counters) != len(state.monotonic_progress_counters):
            raise RunValidationError("duplicate current progress counters")
        if set(counters) != set(allowed_counters):
            raise RunValidationError("current progress counters do not match declarations")
        if any(
            isinstance(value, bool) or not isinstance(value, int) or value < 0 or value > 2**63 - 1
            for value in counters.values()
        ):
            raise RunValidationError("invalid current monotonic progress counter")
        expected_fingerprint = hashlib.sha256(
            canonical_json_bytes(
                {
                    "criteria": {
                        item.criterion_id: item.status.value
                        for item in sorted(evaluations, key=lambda item: item.criterion_id)
                    },
                    "monotonic_progress_counters": dict(sorted(counters.items())),
                }
            )
        ).hexdigest()
        if state.latest_progress_fingerprint != expected_fingerprint:
            raise RunValidationError("latest progress fingerprint is inconsistent")
        if not 0 <= state.consecutive_no_progress <= limits.consecutive_no_progress:
            raise RunValidationError("consecutive no-progress counter is invalid")

        fingerprints = state.changed_resource_fingerprints
        if len(fingerprints) > MAX_CHANGED_FINGERPRINTS or len(fingerprints) != len(set(fingerprints)):
            raise RunValidationError("invalid changed-resource fingerprint collection")
        for fingerprint in fingerprints:
            validate_sha256(fingerprint, "changed-resource fingerprint")
        if usage.changed_resources != len(fingerprints):
            raise RunValidationError("changed-resource usage does not match fingerprints")

        if state.lifecycle is Lifecycle.RUNNING:
            if state.lease is None or state.running_interval_started_at_utc is None:
                raise RunValidationError("running state requires a lease and runtime interval")
        else:
            if state.lease is not None or state.running_interval_started_at_utc is not None:
                raise RunValidationError("non-running state must not retain a lease or runtime interval")
        if state.lifecycle is Lifecycle.BLOCKED and state.block_reason is None:
            raise RunValidationError("blocked state requires a fixed block reason")
        if state.lifecycle is not Lifecycle.BLOCKED and state.block_reason is not None:
            raise RunValidationError("block reason is valid only in blocked state")
        if state.lifecycle in TERMINAL_LIFECYCLES and state.control_intent is not ControlIntent.NONE:
            raise RunValidationError("terminal state must not retain control intent")
        if state.lifecycle in TERMINAL_LIFECYCLES and any(
            item.status in {ApprovalStatus.PENDING, ApprovalStatus.APPROVED}
            for item in state.recent_approvals
        ):
            raise RunValidationError("terminal state must not retain active approvals")
        if state.running_interval_started_at_utc is not None:
            _validate_timestamp(state.running_interval_started_at_utc, "runtime interval start")
            if state.running_interval_started_at_utc > state.last_accepted_clock_utc:
                raise RunValidationError("runtime interval starts after the accepted clock")
        if state.lease is not None:
            canonical_run_id(state.lease.lease_id)
            validate_identifier(state.lease.owner_id, "lease owner ID")
            if state.lease.diagnostic_pid is not None and (
                isinstance(state.lease.diagnostic_pid, bool)
                or not isinstance(state.lease.diagnostic_pid, int)
                or state.lease.diagnostic_pid <= 0
            ):
                raise RunValidationError("invalid diagnostic PID")
            for field_name in ("acquired_at_utc", "heartbeat_at_utc", "expires_at_utc"):
                _validate_timestamp(getattr(state.lease, field_name), f"lease {field_name}")
            if not (
                state.lease.acquired_at_utc
                <= state.lease.heartbeat_at_utc
                <= state.lease.expires_at_utc
            ):
                raise RunValidationError("lease timestamps are out of order")

        if len(state.recent_audit) > MAX_RECENT_AUDIT:
            raise RunValidationError("too many recent audit events")
        if len(state.recent_progress) > MAX_RECENT_PROGRESS:
            raise RunValidationError("too many recent progress observations")
        if len(state.recent_approvals) > MAX_RECENT_APPROVALS:
            raise RunValidationError("too many retained approval requests")
        _validate_archive(state.audit_archive, AUDIT_ARCHIVE_INITIAL_HEX, "audit")
        _validate_archive(state.progress_archive, PROGRESS_ARCHIVE_INITIAL_HEX, "progress")
        _validate_archive(
            state.approval_archive,
            APPROVAL_ARCHIVE_INITIAL_HEX,
            "approval",
        )
        if state.next_audit_sequence != state.audit_archive.archived_count + len(state.recent_audit) + 1:
            raise RunValidationError("audit sequence metadata is inconsistent")
        for offset, event in enumerate(state.recent_audit, state.audit_archive.archived_count + 1):
            if event.sequence != offset or event.revision > state.revision:
                raise RunValidationError("audit event sequence or revision is inconsistent")
            _validate_timestamp(event.timestamp_utc, "audit timestamp")
            if event.timestamp_utc > state.last_accepted_clock_utc:
                raise RunValidationError("audit timestamp exceeds accepted clock")
        if state.next_progress_iteration != state.progress_archive.archived_count + len(state.recent_progress) + 1:
            raise RunValidationError("progress iteration metadata is inconsistent")
        for offset, observation in enumerate(
            state.recent_progress, state.progress_archive.archived_count + 1
        ):
            if observation.iteration != offset:
                raise RunValidationError("progress iteration is inconsistent")
            _validate_timestamp(observation.timestamp_utc, "progress timestamp")
            validate_sha256(observation.fingerprint, "progress fingerprint")
            if len(observation.increased_counters) > MAX_COUNTERS:
                raise RunValidationError("progress observation has too many counters")
        if (
            state.next_approval_sequence
            != state.approval_archive.archived_count + len(state.recent_approvals) + 1
        ):
            raise RunValidationError("approval sequence metadata is inconsistent")
        pending_count = 0
        previous_sequence = 0
        request_ids: set[str] = set()
        for request in state.recent_approvals:
            canonical_run_id(request.request_id)
            canonical_run_id(request.run_id)
            if request.run_id != specification.run_id:
                raise RunValidationError("approval belongs to a different run")
            if request.request_id in request_ids:
                raise RunValidationError("duplicate approval request ID")
            request_ids.add(request.request_id)
            if request.sequence <= previous_sequence or request.sequence >= state.next_approval_sequence:
                raise RunValidationError("approval sequence ordering is inconsistent")
            previous_sequence = request.sequence
            if request.revision_created > state.revision:
                raise RunValidationError("approval creation revision exceeds run revision")
            _validate_timestamp(request.created_at_utc, "approval creation timestamp")
            _validate_timestamp(request.expires_at_utc, "approval expiry timestamp")
            if request.created_at_utc >= request.expires_at_utc:
                raise RunValidationError("approval expiry must follow creation")
            lifetime = int(
                (
                    _timestamp_datetime(request.expires_at_utc)
                    - _timestamp_datetime(request.created_at_utc)
                ).total_seconds()
            )
            if not MIN_APPROVAL_LIFETIME_SECONDS <= lifetime <= MAX_APPROVAL_LIFETIME_SECONDS:
                raise RunValidationError("approval lifetime is outside configured bounds")
            if request.created_at_utc > state.last_accepted_clock_utc:
                raise RunValidationError("approval creation exceeds accepted clock")
            if request.resolved_at_utc is not None:
                _validate_timestamp(request.resolved_at_utc, "approval resolution timestamp")
                if not request.created_at_utc <= request.resolved_at_utc <= state.last_accepted_clock_utc:
                    raise RunValidationError("approval resolution timestamp is out of order")
            if request.scope_id not in set(scope_ids):
                raise RunValidationError("approval references an unknown scope")
            if (request.scope_id, request.capability.value) in set(grant_keys):
                raise RunValidationError("approval duplicates permanent authorization")
            if request.status is ApprovalStatus.PENDING:
                pending_count += 1
        if pending_count > MAX_PENDING_APPROVALS:
            raise RunValidationError("too many pending approval requests")
        if pending_count and (
            state.lifecycle is not Lifecycle.BLOCKED
            or state.block_reason
            not in {BlockReason.APPROVAL_PENDING, BlockReason.APPROVAL_REJECTED}
        ):
            raise RunValidationError("pending approvals require approval-pending blocked state")

        if len(state.controller_commits) > MAX_CONTROLLER_COMMITS:
            raise RunValidationError("too many controller commit records")
        commit_attempt_ids: set[str] = set()
        previous_iteration = 0
        for commit in state.controller_commits:
            canonical_run_id(commit.attempt_id)
            canonical_run_id(commit.workspace_id)
            canonical_run_id(commit.checkpoint_id)
            if commit.attempt_id in commit_attempt_ids:
                raise RunValidationError("duplicate controller commit attempt ID")
            commit_attempt_ids.add(commit.attempt_id)
            if commit.iteration_sequence <= previous_iteration:
                raise RunValidationError("controller commit iterations are not increasing")
            previous_iteration = commit.iteration_sequence
            if commit.iteration_sequence > usage.iterations:
                raise RunValidationError("controller commit exceeds iteration usage")
            if commit.committed_run_revision > state.revision:
                raise RunValidationError("controller commit revision exceeds run revision")
        attempt = state.controller_attempt
        if attempt is not None:
            canonical_run_id(attempt.attempt_id)
            canonical_run_id(attempt.invocation_id)
            canonical_run_id(attempt.workspace_id)
            canonical_run_id(attempt.baseline_checkpoint_id)
            _validate_timestamp(attempt.started_at_utc, "controller attempt timestamp")
            if attempt.started_at_utc > state.last_accepted_clock_utc:
                raise RunValidationError("controller attempt timestamp exceeds accepted clock")
            if attempt.started_run_revision > state.revision:
                raise RunValidationError("controller attempt revision exceeds run revision")
            if attempt.sequence != usage.iterations:
                raise RunValidationError("pending controller attempt is not the charged iteration")
            if attempt.attempt_id in commit_attempt_ids:
                raise RunValidationError("committed controller attempt remains pending")
            if state.lifecycle is Lifecycle.RUNNING and state.lease is None:
                raise RunValidationError("running controller attempt requires a lease")
            if state.lifecycle in TERMINAL_LIFECYCLES:
                raise RunValidationError("terminal run cannot retain a controller attempt")
            if attempt.charged_model_calls > usage.model_calls:
                raise RunValidationError("controller model charge exceeds run usage")
            if attempt.charged_execution_actions > usage.execution_actions:
                raise RunValidationError("controller execution charge exceeds run usage")
            if (
                attempt.application_transaction_id is not None
                and attempt.charged_execution_actions < 1
            ):
                raise RunValidationError("application evidence lacks an execution charge")
            if attempt.final_evidence_digest is not None and attempt.worker_outcome_code is None:
                raise RunValidationError("final worker evidence lacks an outcome")
        resolved = state.last_resolved_controller_attempt
        if resolved is not None:
            canonical_run_id(resolved.attempt_id)
            canonical_run_id(resolved.invocation_id)
            canonical_run_id(resolved.workspace_id)
            canonical_run_id(resolved.baseline_checkpoint_id)
            _validate_timestamp(resolved.started_at_utc, "resolved controller attempt timestamp")
            if resolved.sequence > usage.iterations:
                raise RunValidationError("resolved controller attempt exceeds iteration usage")
            if resolved.attempt_id in commit_attempt_ids:
                raise RunValidationError("committed attempt retained as resolved uncommitted")
            if attempt is not None and attempt.attempt_id == resolved.attempt_id:
                raise RunValidationError("controller attempt is both pending and resolved")
            if resolved.charged_model_calls > usage.model_calls:
                raise RunValidationError("resolved model charge exceeds run usage")
            if resolved.charged_execution_actions > usage.execution_actions:
                raise RunValidationError("resolved execution charge exceeds run usage")


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise RunCorruptionError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _validate_timestamp(value: str, name: str) -> None:
    if not isinstance(value, str) or not _UTC_TIMESTAMP.fullmatch(value):
        raise RunValidationError(f"{name} is not canonical UTC milliseconds")


def _timestamp_datetime(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ").replace(
        tzinfo=timezone.utc
    )


def _validate_archive(archive: object, initial: str, name: str) -> None:
    count = archive.archived_count  # type: ignore[attr-defined]
    digest = archive.cumulative_sha256  # type: ignore[attr-defined]
    if isinstance(count, bool) or not isinstance(count, int) or not 0 <= count <= MAX_ARCHIVED_ENTRIES:
        raise RunValidationError(f"{name} archive count is invalid")
    validate_sha256(digest, f"{name} archive digest")
    if count == 0 and digest != initial:
        raise RunValidationError(f"{name} archive initial digest is invalid")
