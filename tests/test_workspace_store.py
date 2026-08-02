from dataclasses import replace
from pathlib import Path
import threading

import pytest

from aegis.workspaces import store as store_module
from aegis.workspaces.models import (
    MAX_METADATA_RECORD_BYTES,
    WorkspaceLifecycle,
)
from aegis.workspaces.service import WorkspaceService
from aegis.workspaces.snapshot import SnapshotBackend
from aegis.workspaces.store import WorkspaceStore, WorkspaceStoreError

from tests.test_workspace_service import RUN_ID, make_service, source_tree


def test_read_only_list_and_missing_read_do_not_create_layout(tmp_path: Path) -> None:
    store = WorkspaceStore(tmp_path / "absent")
    assert store.list() == ([], None)
    with pytest.raises(WorkspaceStoreError):
        store.read("00000000-0000-0000-0000-000000000001")
    assert not store.root.exists()


def test_metadata_record_has_an_exact_encoded_ceiling(tmp_path: Path) -> None:
    source = source_tree(tmp_path)
    service = make_service(tmp_path / "state")
    record = service.create_workspace(RUN_ID, source).record
    assert service.store.serialized_size(record) < MAX_METADATA_RECORD_BYTES
    assert MAX_METADATA_RECORD_BYTES == 2 * 1024 * 1024
    with pytest.raises((ValueError, WorkspaceStoreError)):
        replace(
            record,
            source_path="/" + "x" * 1024,
            revision=record.revision + 1,
        )


def test_concurrent_creators_cannot_overcommit_aggregate_reservation(
    monkeypatch,
    tmp_path: Path,
) -> None:
    source = source_tree(tmp_path)
    state = tmp_path / "state"
    probe = SnapshotBackend().project(source)
    reservation = MAX_METADATA_RECORD_BYTES + 4 * (
        probe.manifest.projected_bytes + len(probe.manifest.encoded())
    )
    monkeypatch.setattr(
        store_module,
        "MAX_AGGREGATE_RESERVED_BYTES",
        reservation + 1,
    )
    barrier = threading.Barrier(2)
    successes: list[object] = []
    failures: list[BaseException] = []

    def create(start: int) -> None:
        try:
            barrier.wait()
            successes.append(make_service(state, start=start).create_workspace(RUN_ID, source))
        except BaseException as exc:
            failures.append(exc)

    threads = [threading.Thread(target=create, args=(value,)) for value in (1, 100)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert all(not thread.is_alive() for thread in threads)
    assert len(successes) == 1
    assert len(failures) == 1
    assert isinstance(failures[0], WorkspaceStoreError)
    records, _ = WorkspaceStore(state).list()
    assert len(records) == 1


def test_crashed_preparation_remains_reserved_until_explicit_discard(
    monkeypatch,
    tmp_path: Path,
) -> None:
    class Crash(BaseException):
        pass

    source = source_tree(tmp_path)
    service = make_service(tmp_path / "state")
    original = SnapshotBackend.project
    calls = 0

    def crash_second_projection(self, root, destination=None):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise Crash("simulated process loss")
        return original(self, root, destination)

    monkeypatch.setattr(SnapshotBackend, "project", crash_second_projection)
    with pytest.raises(Crash):
        service.create_workspace(RUN_ID, source)
    records, _ = service.list_workspaces()
    assert len(records) == 1
    preparing = records[0]
    assert preparing.lifecycle is WorkspaceLifecycle.PREPARING
    assert preparing.reserved_bytes > 0

    abandoned = service.mark_abandoned(
        preparing.workspace_id,
        expected_revision=preparing.revision,
    )
    assert abandoned.lifecycle is WorkspaceLifecycle.ABANDONED
    assert abandoned.reserved_bytes == preparing.reserved_bytes
    discarded = service.discard_workspace(
        abandoned.workspace_id,
        expected_revision=abandoned.revision,
    ).record
    assert discarded.lifecycle is WorkspaceLifecycle.DISCARDED
    assert discarded.reserved_bytes == 0


def test_shared_verify_blocks_exclusive_discard_without_deadlock(
    monkeypatch,
    tmp_path: Path,
) -> None:
    source = source_tree(tmp_path)
    service = make_service(tmp_path / "state")
    record = service.create_workspace(RUN_ID, source).record
    entered = threading.Event()
    release = threading.Event()
    original = SnapshotBackend.project

    def hold_verification(self, root, destination=None):
        if Path(root) == service.store.tree_directory(record.workspace_id) and destination is None:
            entered.set()
            assert release.wait(5)
        return original(self, root, destination)

    monkeypatch.setattr(SnapshotBackend, "project", hold_verification)
    verification: list[object] = []
    discard: list[object] = []
    verify_thread = threading.Thread(
        target=lambda: verification.append(service.verify_workspace(record.workspace_id))
    )
    discard_thread = threading.Thread(
        target=lambda: discard.append(
            service.discard_workspace(
                record.workspace_id,
                expected_revision=record.revision,
            )
        )
    )
    verify_thread.start()
    assert entered.wait(5)
    discard_thread.start()
    discard_thread.join(timeout=0.1)
    assert discard_thread.is_alive()
    release.set()
    verify_thread.join(timeout=5)
    discard_thread.join(timeout=5)
    assert not verify_thread.is_alive() and not discard_thread.is_alive()
    assert verification[0].valid
    assert discard[0].record.lifecycle is WorkspaceLifecycle.DISCARDED
