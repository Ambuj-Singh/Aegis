from datetime import datetime, timedelta, timezone
import hashlib
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import threading
from uuid import UUID

import pytest

from aegis.workspaces.models import (
    RestorePhase,
    RestoreStatus,
    WorkspaceLifecycle,
)
from aegis.workspaces.service import (
    SimulatedWorkspaceCrash,
    WorkspaceService,
    WorkspaceServiceError,
)
from aegis.workspaces.snapshot import SnapshotBackend
from aegis.workspaces import store as workspace_store_module
from aegis.workspaces.store import (
    WorkspaceConflictError,
    WorkspaceStore,
    WorkspaceStoreError,
)


NOW = datetime(2026, 6, 7, 8, 9, 10, 123000, tzinfo=timezone.utc)
RUN_ID = "00000000-0000-0000-0000-000000000100"


def make_service(
    root: Path,
    *,
    phase_hook=None,
    discard_hook=None,
    catalog_phase_hook=None,
    start: int = 1,
) -> WorkspaceService:
    values = iter(UUID(int=value) for value in range(start, start + 1000))
    return WorkspaceService(
        WorkspaceStore(root, catalog_phase_hook=catalog_phase_hook),
        clock=lambda: NOW,
        uuid_factory=values.__next__,
        nonce_factory=lambda: f"{start:064x}",
        phase_hook=phase_hook,
        discard_hook=discard_hook,
    )


def source_tree(root: Path) -> Path:
    source = root / "source"
    source.mkdir()
    (source / "app.py").write_text("value = 1\n")
    (source / "empty").mkdir()
    return source


def tree_digest(root: Path) -> dict[str, tuple[str, int, int]]:
    result = {}
    for path in sorted(root.rglob("*")):
        if path.is_file() and not path.is_symlink():
            state = path.stat()
            result[path.relative_to(root).as_posix()] = (
                hashlib.sha256(path.read_bytes()).hexdigest(),
                state.st_mode & 0o777,
                state.st_mtime_ns,
            )
    return result


def test_stale_workspace_lease_recovery_is_explicit_cas_and_receipted(
    tmp_path: Path,
) -> None:
    clock = [NOW]
    values = iter(UUID(int=value) for value in range(1, 1000))
    service = WorkspaceService(
        WorkspaceStore(tmp_path / "state"),
        clock=lambda: clock[0],
        uuid_factory=values.__next__,
        nonce_factory=lambda: "1" * 64,
    )
    workspace = service.create_workspace(RUN_ID, source_tree(tmp_path)).record
    leased = service.acquire_lease(
        workspace.workspace_id,
        expected_revision=workspace.revision,
        owner_id="controller-owner",
        duration_seconds=1,
    )
    with pytest.raises(WorkspaceServiceError, match="not stale"):
        service.recover_stale_lease(
            workspace.workspace_id,
            expected_revision=leased.revision,
            expected_lease_id=leased.lease.lease_id,
            expected_owner_id=leased.lease.owner_id,
        )
    assert service.store.read(workspace.workspace_id).revision == leased.revision
    clock[0] += timedelta(seconds=1)
    with pytest.raises(WorkspaceServiceError, match="identity mismatch"):
        service.recover_stale_lease(
            workspace.workspace_id,
            expected_revision=leased.revision,
            expected_lease_id=leased.lease.lease_id,
            expected_owner_id="other-owner",
        )
    recovered = service.recover_stale_lease(
        workspace.workspace_id,
        expected_revision=leased.revision,
        expected_lease_id=leased.lease.lease_id,
        expected_owner_id=leased.lease.owner_id,
    )
    assert recovered.record.lifecycle is WorkspaceLifecycle.READY
    assert recovered.record.lease is None
    assert recovered.record.revision == leased.revision + 1
    assert recovered.receipts[0].kind.value == "lease_recovered"


def test_create_keeps_source_unchanged_and_payload_inodes_independent(tmp_path: Path) -> None:
    source = source_tree(tmp_path)
    before = tree_digest(source)
    service = make_service(tmp_path / "state")

    outcome = service.create_workspace(RUN_ID, source)

    assert tree_digest(source) == before
    record = outcome.record
    assert record.lifecycle is WorkspaceLifecycle.READY
    checkpoint = service.store.checkpoint_directory(
        record.workspace_id, record.checkpoints[0].checkpoint_id
    ) / "tree" / "app.py"
    workspace = service.store.tree_directory(record.workspace_id) / "app.py"
    assert checkpoint.read_bytes() == workspace.read_bytes()
    assert (checkpoint.stat().st_dev, checkpoint.stat().st_ino) != (
        workspace.stat().st_dev,
        workspace.stat().st_ino,
    )
    assert checkpoint.stat().st_mode & 0o222 == 0
    assert checkpoint.parent.stat().st_mode & 0o222 == 0


@pytest.mark.parametrize("relation", ["equal", "state_inside", "source_inside"])
def test_source_and_state_overlap_is_rejected_without_creating_storage(
    tmp_path: Path,
    relation: str,
) -> None:
    base = tmp_path / "base"
    base.mkdir()
    if relation == "equal":
        source = state = base
    elif relation == "state_inside":
        source = base
        state = base / "state"
    else:
        state = base
        source = base / "source"
        source.mkdir()
    service = make_service(state)
    with pytest.raises(WorkspaceServiceError, match="must not overlap"):
        service.create_workspace(RUN_ID, source)
    if state != source and state not in source.parents:
        assert not state.exists() or state == base


def test_root_symlink_is_rejected(tmp_path: Path) -> None:
    source = source_tree(tmp_path)
    link = tmp_path / "source-link"
    link.symlink_to(source, target_is_directory=True)
    state = tmp_path / "state"
    with pytest.raises(WorkspaceServiceError, match="symlink"):
        make_service(state).create_workspace(RUN_ID, link)
    assert not state.exists()


def test_git_source_evidence_is_bounded_and_git_state_unchanged(tmp_path: Path) -> None:
    source = source_tree(tmp_path)
    git = source / ".git"
    git.mkdir()
    (git / "HEAD").write_text("ref: refs/heads/main\n")
    (git / "index").write_bytes(b"index")
    before = tree_digest(git)
    outcome = make_service(tmp_path / "state").create_workspace(RUN_ID, source)
    assert tree_digest(git) == before
    assert outcome.record.source_identity.kind == "git"
    assert not (make_service(tmp_path / "state").store.tree_directory(outcome.record.workspace_id) / ".git").exists()
    metadata = dict(outcome.record.checkpoints[0].safe_metadata)
    assert metadata["source_kind"] == "git_directory"
    assert "git_head_sha256" in metadata


def test_linked_worktree_git_file_is_hashed_but_not_followed(tmp_path: Path) -> None:
    source = source_tree(tmp_path)
    git_file = source / ".git"
    git_file.write_text("gitdir: /outside/private/repository\n")
    before = git_file.read_bytes()
    outcome = make_service(tmp_path / "state").create_workspace(RUN_ID, source)
    assert git_file.read_bytes() == before
    assert outcome.record.source_identity.kind == "git"
    metadata = dict(outcome.record.checkpoints[0].safe_metadata)
    assert metadata["source_kind"] == "git_file"
    assert "git_file_sha256" in metadata
    assert "/outside/private/repository" not in repr(metadata)


def test_source_staleness_is_informational_and_read_only(tmp_path: Path) -> None:
    source = source_tree(tmp_path)
    service = make_service(tmp_path / "state")
    record = service.create_workspace(RUN_ID, source).record
    record_path = service.store.records_directory / f"{record.workspace_id}.json"
    before = record_path.read_bytes()
    (source / "app.py").write_text("value = 2\n")
    status = service.status(record.workspace_id)
    assert status.source_stale is True
    assert status.source_status == "stale"
    assert record_path.read_bytes() == before


def test_checkpoint_restore_and_fingerprint_conflict(tmp_path: Path) -> None:
    source = source_tree(tmp_path)
    service = make_service(tmp_path / "state")
    record = service.create_workspace(RUN_ID, source).record
    tree = service.store.tree_directory(record.workspace_id)
    original = (tree / "app.py").read_bytes()
    (tree / "app.py").write_text("changed\n")
    changed_result = service.verify_workspace(record.workspace_id)
    assert changed_result.valid is False
    assert "differs from its recorded fingerprint" in changed_result.warnings[0]
    changed = changed_result.observed_fingerprint
    before = tree_digest(tree)
    with pytest.raises(WorkspaceConflictError, match="fingerprint"):
        service.restore_workspace(
            record.workspace_id,
            record.checkpoints[0].checkpoint_id,
            expected_revision=record.revision,
            expected_current_fingerprint="0" * 64,
        )
    assert tree_digest(tree) == before

    restored = service.restore_workspace(
        record.workspace_id,
        record.checkpoints[0].checkpoint_id,
        expected_revision=record.revision,
        expected_current_fingerprint=changed,
    )
    assert restored.record.lifecycle is WorkspaceLifecycle.READY
    assert (tree / "app.py").read_bytes() == original
    assert restored.record.restore_transaction is None


def test_internal_checkpoint_is_reserved_finalized_and_inode_independent(
    tmp_path: Path,
) -> None:
    source = source_tree(tmp_path)
    service = make_service(tmp_path / "state")
    record = service.create_workspace(RUN_ID, source).record
    tree = service.store.tree_directory(record.workspace_id)
    (tree / "app.py").write_text("value = 2\n")
    fingerprint = service.verify_workspace(record.workspace_id).observed_fingerprint
    outcome = service.create_checkpoint(
        record.workspace_id,
        expected_revision=record.revision,
        expected_current_fingerprint=fingerprint,
    )
    checkpoint = outcome.record.checkpoints[-1]
    payload = service.store.checkpoint_directory(
        record.workspace_id,
        checkpoint.checkpoint_id,
    ) / "tree" / "app.py"
    assert checkpoint.lifecycle.value == "finalized"
    assert payload.read_bytes() == (tree / "app.py").read_bytes()
    assert payload.stat().st_ino != (tree / "app.py").stat().st_ino
    assert payload.stat().st_mode & 0o222 == 0
    assert outcome.record.reserved_bytes > record.reserved_bytes


@pytest.mark.parametrize(
    "phase",
    [
        RestorePhase.STAGING_CREATED,
        RestorePhase.CURRENT_TREE_MOVED,
        RestorePhase.REPLACEMENT_INSTALLED,
        RestorePhase.REPLACEMENT_VERIFIED,
    ],
)
def test_crash_after_each_restore_phase_requires_explicit_recovery(
    tmp_path: Path,
    phase: RestorePhase,
) -> None:
    source = source_tree(tmp_path)
    state = tmp_path / "state"
    setup = make_service(state)
    record = setup.create_workspace(RUN_ID, source).record
    tree = setup.store.tree_directory(record.workspace_id)
    (tree / "app.py").write_text("uncommitted workspace state\n")
    before = tree_digest(tree)
    fingerprint = setup.verify_workspace(record.workspace_id).observed_fingerprint

    def crash(observed: RestorePhase) -> None:
        if observed is phase:
            raise SimulatedWorkspaceCrash(phase.value)

    crashing = make_service(state, phase_hook=crash, start=100)
    with pytest.raises(SimulatedWorkspaceCrash):
        crashing.restore_workspace(
            record.workspace_id,
            record.checkpoints[0].checkpoint_id,
            expected_revision=record.revision,
            expected_current_fingerprint=fingerprint,
        )
    interrupted = crashing.store.read(record.workspace_id)
    assert interrupted.lifecycle is WorkspaceLifecycle.RECOVERY_REQUIRED
    assert interrupted.restore_transaction is not None
    record_path = crashing.store.records_directory / f"{record.workspace_id}.json"
    before_status = record_path.read_bytes()
    effective = crashing.status(record.workspace_id)
    assert effective.record.lifecycle is WorkspaceLifecycle.RECOVERY_REQUIRED
    assert record_path.read_bytes() == before_status

    recovered = make_service(state, start=200).recover_restore(
        record.workspace_id,
        expected_revision=interrupted.revision,
    )
    assert recovered.lifecycle is WorkspaceLifecycle.READY
    assert recovered.restore_transaction is None
    if phase is RestorePhase.REPLACEMENT_VERIFIED:
        assert (tree / "app.py").read_text() == "value = 1\n"
        assert (
            recovered.checkpoint_runtime[0].restore_status
            is RestoreStatus.COMPLETED
        )
    else:
        assert tree_digest(tree) == before
        assert recovered.checkpoint_runtime[0].restore_status is RestoreStatus.FAILED


def test_previous_tree_remains_available_until_replacement_verification(
    monkeypatch,
    tmp_path: Path,
) -> None:
    source = source_tree(tmp_path)
    service = make_service(tmp_path / "state")
    record = service.create_workspace(RUN_ID, source).record
    tree = service.store.tree_directory(record.workspace_id)
    (tree / "app.py").write_text("workspace-only state\n")
    before = tree_digest(tree)
    fingerprint = service.verify_workspace(record.workspace_id).observed_fingerprint
    backend_verify = SnapshotBackend.verify
    saw_rollback = False

    def fail_installed_verification(backend, root, manifest=None):
        nonlocal saw_rollback
        root = Path(root)
        if root == tree and manifest is not None:
            rollback = list(tree.parent.glob("rollback-*"))
            saw_rollback = bool(rollback and rollback[0].is_dir())
            raise WorkspaceServiceError("injected replacement verification failure")
        return backend_verify(backend, root, manifest)

    monkeypatch.setattr(
        "aegis.workspaces.snapshot.SnapshotBackend.verify",
        fail_installed_verification,
    )
    with pytest.raises(WorkspaceServiceError, match="injected"):
        service.restore_workspace(
            record.workspace_id,
            record.checkpoints[0].checkpoint_id,
            expected_revision=record.revision,
            expected_current_fingerprint=fingerprint,
        )
    assert saw_rollback
    assert tree_digest(tree) == before
    recovered = service.store.read(record.workspace_id)
    assert recovered.lifecycle is WorkspaceLifecycle.READY
    assert recovered.restore_transaction is None
    assert all(item.restore_status is RestoreStatus.FAILED for item in recovered.checkpoint_runtime)


def test_active_lease_blocks_verify_restore_and_discard(tmp_path: Path) -> None:
    source = source_tree(tmp_path)
    service = make_service(tmp_path / "state")
    record = service.create_workspace(RUN_ID, source).record
    leased = service.acquire_lease(
        record.workspace_id,
        expected_revision=record.revision,
        owner_id="worker-one",
    )
    assert service.verify_workspace(record.workspace_id).valid is False
    with pytest.raises(WorkspaceServiceError, match="leased"):
        service.discard_workspace(record.workspace_id, expected_revision=leased.revision)


def test_future_worker_symlink_is_reported_and_discard_unlinks_leaf(tmp_path: Path) -> None:
    source = source_tree(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "sentinel"
    sentinel.write_text("unchanged")
    service = make_service(tmp_path / "state")
    record = service.create_workspace(RUN_ID, source).record
    tree = service.store.tree_directory(record.workspace_id)
    (tree / "escape").symlink_to(outside, target_is_directory=True)
    assert service.verify_workspace(record.workspace_id).valid is False
    discarded = service.discard_workspace(
        record.workspace_id,
        expected_revision=record.revision,
    )
    assert discarded.record.lifecycle is WorkspaceLifecycle.DISCARDED
    assert sentinel.read_text() == "unchanged"
    assert not service.store.workspace_directory(record.workspace_id).exists()


def test_discard_preserves_terminal_checkpoint_descriptors(tmp_path: Path) -> None:
    source = source_tree(tmp_path)
    service = make_service(tmp_path / "state")
    record = service.create_workspace(RUN_ID, source).record
    descriptors = record.checkpoints
    discarded = service.discard_workspace(
        record.workspace_id,
        expected_revision=record.revision,
    ).record
    assert discarded.checkpoints == descriptors
    assert all(
        runtime.restore_status is RestoreStatus.PAYLOAD_DISCARDED
        for runtime in discarded.checkpoint_runtime
    )


def test_missing_existing_lock_is_corruption_and_verify_does_not_recreate_it(
    tmp_path: Path,
) -> None:
    source = source_tree(tmp_path)
    service = make_service(tmp_path / "state")
    record = service.create_workspace(RUN_ID, source).record
    lock = service.store.locks_directory / f"{record.workspace_id}.lock"
    lock.unlink()
    result = service.verify_workspace(record.workspace_id)
    assert result.valid is False
    assert not lock.exists()


def test_discard_rejects_directory_identity_replacement(
    monkeypatch,
    tmp_path: Path,
) -> None:
    source = source_tree(tmp_path)
    service = make_service(tmp_path / "state")
    record = service.create_workspace(RUN_ID, source).record
    nested = service.store.tree_directory(record.workspace_id) / "nested-worker-output"
    nested.mkdir()
    (nested / "value").write_text("value")
    original = workspace_store_module.os.stat
    observations = 0

    def replace_identity(path, *args, **kwargs):
        nonlocal observations
        value = original(path, *args, **kwargs)
        if path == "nested-worker-output" and kwargs.get("dir_fd") is not None:
            observations += 1
            if observations == 2:
                fields = list(value)
                fields[1] = value.st_ino + 1
                return os.stat_result(fields)
        return value

    monkeypatch.setattr(workspace_store_module.os, "stat", replace_identity)
    with pytest.raises(WorkspaceStoreError, match="replaced during deletion"):
        service.discard_workspace(
            record.workspace_id,
            expected_revision=record.revision,
        )
    assert (source / "app.py").read_text() == "value = 1\n"


def test_concurrent_revision_mutations_have_one_winner(tmp_path: Path) -> None:
    source = source_tree(tmp_path)
    service = make_service(tmp_path / "state")
    record = service.create_workspace(RUN_ID, source).record
    successes = []
    failures = []
    barrier = threading.Barrier(2)

    def acquire(owner: str) -> None:
        try:
            barrier.wait()
            successes.append(
                service.acquire_lease(
                    record.workspace_id,
                    expected_revision=record.revision,
                    owner_id=owner,
                )
            )
        except BaseException as exc:
            failures.append(exc)

    threads = [threading.Thread(target=acquire, args=(name,)) for name in ("one", "two")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(successes) == 1
    assert len(failures) == 1
    assert isinstance(failures[0], WorkspaceConflictError)


def test_concurrent_checkpoint_and_restore_do_not_deadlock_or_overwrite_revision(
    tmp_path: Path,
) -> None:
    source = source_tree(tmp_path)
    service = make_service(tmp_path / "state")
    record = service.create_workspace(RUN_ID, source).record
    tree = service.store.tree_directory(record.workspace_id)
    (tree / "app.py").write_text("changed workspace\n")
    fingerprint = service.verify_workspace(record.workspace_id).observed_fingerprint
    barrier = threading.Barrier(2)
    successes: list[object] = []
    failures: list[BaseException] = []

    def checkpoint() -> None:
        try:
            barrier.wait()
            successes.append(
                service.create_checkpoint(
                    record.workspace_id,
                    expected_revision=record.revision,
                    expected_current_fingerprint=fingerprint,
                )
            )
        except BaseException as exc:
            failures.append(exc)

    def restore() -> None:
        try:
            barrier.wait()
            successes.append(
                service.restore_workspace(
                    record.workspace_id,
                    record.checkpoints[0].checkpoint_id,
                    expected_revision=record.revision,
                    expected_current_fingerprint=fingerprint,
                )
            )
        except BaseException as exc:
            failures.append(exc)

    threads = [threading.Thread(target=checkpoint), threading.Thread(target=restore)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert all(not thread.is_alive() for thread in threads)
    assert len(successes) == 1
    assert len(failures) == 1
    assert isinstance(failures[0], (WorkspaceConflictError, WorkspaceServiceError))
    current = service.store.read(record.workspace_id)
    assert current.revision > record.revision
    assert current.lifecycle in {WorkspaceLifecycle.READY, WorkspaceLifecycle.FAILED}


def test_workspace_operations_do_not_cross_mutation_boundary(monkeypatch, tmp_path: Path) -> None:
    source = source_tree(tmp_path)
    git = source / ".git"
    git.mkdir()
    (git / "HEAD").write_text("unchanged")
    database = tmp_path / "database.sqlite3"
    database.write_bytes(b"database")
    command = tmp_path / "command.marker"
    command.write_bytes(b"not-run")
    before = {path: path.read_bytes() for path in (source / "app.py", git / "HEAD", database, command)}

    def forbidden(*args, **kwargs):
        raise AssertionError("workspace crossed its filesystem-only boundary")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(sqlite3, "connect", forbidden)
    service = make_service(tmp_path / "state")
    record = service.create_workspace(RUN_ID, source).record
    assert service.verify_workspace(record.workspace_id).valid
    discarded = service.discard_workspace(
        record.workspace_id,
        expected_revision=record.revision,
    ).record
    assert discarded.lifecycle is WorkspaceLifecycle.DISCARDED
    assert {path: path.read_bytes() for path in before} == before
