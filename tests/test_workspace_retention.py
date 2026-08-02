from __future__ import annotations

import hashlib
from dataclasses import replace
from pathlib import Path
import threading

import pytest

from aegis.runs.store import canonical_json_bytes
from aegis.workspaces import store as store_module
from aegis.workspaces.models import (
    CATALOG_ARCHIVE_DOMAIN,
    MAX_RECENT_DISCARDED_WORKSPACES,
    MAX_CATALOG_RECORD_BYTES,
    MAX_CATALOG_ARCHIVE_SUMMARY_BYTES,
    MAX_METADATA_RECORD_BYTES,
    MAX_WORKSPACES,
    DiscardPhase,
    WorkspaceLifecycle,
)
from aegis.workspaces.service import WorkspaceServiceError
from aegis.workspaces.store import (
    WorkspaceConflictError,
    WorkspaceNotFoundError,
    WorkspaceStoreError,
)

from tests.test_workspace_service import RUN_ID, make_service, source_tree


class SimulatedDiscardCrash(BaseException):
    pass


def test_exact_active_capacity_releases_only_after_durable_discard(
    tmp_path: Path,
) -> None:
    assert MAX_WORKSPACES == 128
    source = source_tree(tmp_path)
    service = make_service(tmp_path / "state")
    records = [
        service.create_workspace(RUN_ID, source).record
        for _ in range(MAX_WORKSPACES)
    ]
    with pytest.raises(WorkspaceStoreError, match="128-workspace"):
        service.create_workspace(RUN_ID, source)

    first = records[0]
    reservation_before = service.store.aggregate_reserved_bytes()
    discarded = service.discard_workspace(
        first.workspace_id,
        expected_revision=first.revision,
    ).record
    assert discarded.lifecycle is WorkspaceLifecycle.DISCARDED
    assert discarded.reserved_bytes == 0
    assert service.store.aggregate_reserved_bytes() == (
        reservation_before - first.reserved_bytes
    )
    replacement = service.create_workspace(RUN_ID, source).record
    assert replacement.lifecycle is WorkspaceLifecycle.READY
    active, _ = service.list_workspaces(limit=200)
    assert len(active) == MAX_WORKSPACES
    assert all(item.lifecycle is not WorkspaceLifecycle.DISCARDED for item in active)


@pytest.mark.parametrize(
    "lifecycle",
    [WorkspaceLifecycle.ABANDONED, WorkspaceLifecycle.RECOVERY_REQUIRED],
)
def test_nonterminal_abandoned_and_recovery_records_keep_capacity_and_reservation(
    monkeypatch,
    tmp_path: Path,
    lifecycle: WorkspaceLifecycle,
) -> None:
    monkeypatch.setattr(store_module, "MAX_WORKSPACES", 1)
    source = source_tree(tmp_path)
    service = make_service(tmp_path / "state")
    record = service.create_workspace(RUN_ID, source).record
    retained = service.store.mutate(
        record.workspace_id,
        record.revision,
        lambda current: replace(
            current,
            revision=current.revision + 1,
            lifecycle=lifecycle,
        ),
    )
    assert retained.reserved_bytes == record.reserved_bytes
    with pytest.raises(WorkspaceStoreError, match="workspace limit"):
        service.create_workspace(RUN_ID, source)
    assert service.store.aggregate_reserved_bytes() == record.reserved_bytes


def test_hundreds_of_create_discard_cycles_compact_deterministically(
    tmp_path: Path,
) -> None:
    assert MAX_RECENT_DISCARDED_WORKSPACES == 128
    source = source_tree(tmp_path)
    service = make_service(tmp_path / "state")
    outcomes = []
    cycle_count = 260
    for _ in range(cycle_count):
        created = service.create_workspace(RUN_ID, source).record
        outcomes.append(
            service.discard_workspace(
                created.workspace_id,
                expected_revision=created.revision,
            ).record
        )
    assert service.list_workspaces(limit=200)[0] == []
    recent, cursor = service.list_workspaces(
        limit=200,
        include_discarded=True,
    )
    assert cursor is None
    assert len(recent) == MAX_RECENT_DISCARDED_WORKSPACES
    assert service.store.aggregate_reserved_bytes() == 0

    archived = cycle_count - MAX_RECENT_DISCARDED_WORKSPACES
    expected_digest = hashlib.sha256(CATALOG_ARCHIVE_DOMAIN).hexdigest()
    ordered = sorted(outcomes, key=service.store._discard_sort_key)
    for record in ordered[:archived]:
        expected_digest = hashlib.sha256(
            CATALOG_ARCHIVE_DOMAIN
            + bytes.fromhex(expected_digest)
            + canonical_json_bytes(service.store._discarded_summary(record))
        ).hexdigest()
    status = service.catalog_archive_status()
    assert status.archived_discarded_count == archived
    assert status.cumulative_sha256 == expected_digest
    assert status.compaction_pending is False
    retained_ids = {item.workspace_id for item in recent}
    assert retained_ids == {item.workspace_id for item in ordered[archived:]}
    assert len(service.store._record_names()) == MAX_RECENT_DISCARDED_WORKSPACES
    assert MAX_CATALOG_RECORD_BYTES == 4 * 1024
    assert MAX_CATALOG_ARCHIVE_SUMMARY_BYTES == 2 * 1024
    assert MAX_METADATA_RECORD_BYTES == 2 * 1024 * 1024
    assert service.store.catalog_serialized_size() < MAX_CATALOG_RECORD_BYTES
    assert all(
        service.store.serialized_size(record) < MAX_METADATA_RECORD_BYTES
        for record in recent
    )
    assert str(source).encode("utf-8") not in service.store.catalog_path.read_bytes()


@pytest.mark.parametrize(
    "point,expected_phase,data_exists",
    [
        ("payload_deletion_begun", DiscardPhase.DELETION_STARTED, True),
        ("payload_deletion_completed", DiscardPhase.DELETION_STARTED, True),
        ("control_cleanup_started", DiscardPhase.CONTROL_CLEANUP_STARTED, True),
        ("reservation_released", None, False),
    ],
)
def test_explicit_recovery_from_each_service_discard_boundary(
    tmp_path: Path,
    point: str,
    expected_phase: DiscardPhase | None,
    data_exists: bool,
) -> None:
    source = source_tree(tmp_path)
    state = tmp_path / "state"
    created = make_service(state).create_workspace(RUN_ID, source).record

    def crash(observed: str) -> None:
        if observed == point:
            raise SimulatedDiscardCrash(point)

    crashing = make_service(state, start=100, discard_hook=crash)
    with pytest.raises(SimulatedDiscardCrash):
        crashing.discard_workspace(
            created.workspace_id,
            expected_revision=created.revision,
        )
    interrupted = crashing.store.read(created.workspace_id)
    if expected_phase is None:
        assert interrupted.lifecycle is WorkspaceLifecycle.DISCARDED
        assert interrupted.reserved_bytes == 0
        assert interrupted.discard_transaction is None
    else:
        assert interrupted.lifecycle is WorkspaceLifecycle.DISCARDING
        assert interrupted.reserved_bytes == created.reserved_bytes
        assert interrupted.discard_transaction is not None
        assert interrupted.discard_transaction.phase is expected_phase
    assert crashing.store.workspace_directory(created.workspace_id).exists() is data_exists

    record_path = crashing.store.records_directory / f"{created.workspace_id}.json"
    catalog_before = crashing.store.catalog_path.read_bytes()
    record_before = record_path.read_bytes()
    crashing.list_workspaces(include_discarded=True)
    crashing.status(created.workspace_id)
    assert crashing.store.catalog_path.read_bytes() == catalog_before
    assert record_path.read_bytes() == record_before

    recovered = make_service(state, start=200).recover_discard(
        created.workspace_id,
        expected_revision=interrupted.revision,
    ).record
    assert recovered.lifecycle is WorkspaceLifecycle.DISCARDED
    assert recovered.reserved_bytes == 0
    assert recovered.discard_transaction is None
    assert not crashing.store.workspace_directory(created.workspace_id).exists()
    assert crashing.store.aggregate_reserved_bytes() == 0


@pytest.mark.parametrize(
    "point",
    [
        "archive_updated",
        "compacted_metadata_deleted",
        "compaction_pending_cleared",
        "metadata_discarded",
    ],
)
def test_catalog_compaction_crashes_are_explicit_and_recoverable(
    monkeypatch,
    tmp_path: Path,
    point: str,
) -> None:
    monkeypatch.setattr(store_module, "MAX_RECENT_DISCARDED_WORKSPACES", 1)
    source = source_tree(tmp_path)
    state = tmp_path / "state"
    setup = make_service(state)
    first = setup.create_workspace(RUN_ID, source).record
    first = setup.discard_workspace(
        first.workspace_id,
        expected_revision=first.revision,
    ).record
    second = setup.create_workspace(RUN_ID, source).record

    def crash(observed: str) -> None:
        if observed == point:
            raise SimulatedDiscardCrash(point)

    crashing = make_service(state, start=500, catalog_phase_hook=crash)
    with pytest.raises(SimulatedDiscardCrash):
        crashing.discard_workspace(
            second.workspace_id,
            expected_revision=second.revision,
        )
    interrupted = crashing.store.read(second.workspace_id)
    archive = crashing.catalog_archive_status()
    if point == "metadata_discarded":
        assert interrupted.lifecycle is WorkspaceLifecycle.DISCARDED
        assert interrupted.reserved_bytes == 0
    else:
        assert interrupted.lifecycle is WorkspaceLifecycle.DISCARDING
        assert interrupted.reserved_bytes == second.reserved_bytes
        assert archive.archived_discarded_count == 1

    root_before = sorted(path.name for path in crashing.store.root.iterdir())
    catalog_before = crashing.store.catalog_path.read_bytes()
    crashing.list_workspaces(include_discarded=True)
    crashing.status(second.workspace_id)
    assert sorted(path.name for path in crashing.store.root.iterdir()) == root_before
    assert crashing.store.catalog_path.read_bytes() == catalog_before

    recovered = make_service(state, start=700).recover_discard(
        second.workspace_id,
        expected_revision=interrupted.revision,
    ).record
    assert recovered.lifecycle is WorkspaceLifecycle.DISCARDED
    assert recovered.reserved_bytes == 0
    final_archive = crashing.catalog_archive_status()
    assert final_archive.archived_discarded_count == 1
    assert final_archive.compaction_pending is False
    with pytest.raises(WorkspaceNotFoundError):
        crashing.store.read(first.workspace_id)
    recent, _ = crashing.list_workspaces(include_discarded=True)
    assert [item.workspace_id for item in recent] == [second.workspace_id]


def test_recovery_handles_crash_after_owner_marker_removal(
    monkeypatch,
    tmp_path: Path,
) -> None:
    source = source_tree(tmp_path)
    state = tmp_path / "state"
    service = make_service(state)
    record = service.create_workspace(RUN_ID, source).record
    original = service.store._delete_owned_tree_path
    crashed = False

    def remove_owner_then_crash(path: Path) -> None:
        nonlocal crashed
        if path == service.store.workspace_directory(record.workspace_id) and not crashed:
            crashed = True
            (path / "OWNER").unlink()
            raise SimulatedDiscardCrash("owner_removed")
        original(path)

    monkeypatch.setattr(service.store, "_delete_owned_tree_path", remove_owner_then_crash)
    with pytest.raises(SimulatedDiscardCrash):
        service.discard_workspace(
            record.workspace_id,
            expected_revision=record.revision,
        )
    interrupted = service.store.read(record.workspace_id)
    assert interrupted.discard_transaction is not None
    assert (
        interrupted.discard_transaction.phase
        is DiscardPhase.CONTROL_CLEANUP_STARTED
    )
    assert list(service.store.workspace_directory(record.workspace_id).iterdir()) == []

    recovered = make_service(state, start=500).recover_discard(
        record.workspace_id,
        expected_revision=interrupted.revision,
    ).record
    assert recovered.lifecycle is WorkspaceLifecycle.DISCARDED
    assert recovered.reserved_bytes == 0


def test_two_concurrent_discards_release_one_slot_and_reservation_once(
    tmp_path: Path,
) -> None:
    source = source_tree(tmp_path)
    service = make_service(tmp_path / "state")
    record = service.create_workspace(RUN_ID, source).record
    barrier = threading.Barrier(2)
    successes = []
    failures = []

    def discard() -> None:
        try:
            barrier.wait()
            successes.append(
                service.discard_workspace(
                    record.workspace_id,
                    expected_revision=record.revision,
                )
            )
        except BaseException as exc:
            failures.append(exc)

    threads = [threading.Thread(target=discard) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert all(not thread.is_alive() for thread in threads)
    assert len(successes) == 1
    assert len(failures) == 1
    assert isinstance(failures[0], (WorkspaceConflictError, WorkspaceServiceError))
    final = service.store.read(record.workspace_id)
    assert final.lifecycle is WorkspaceLifecycle.DISCARDED
    assert final.reserved_bytes == 0
    assert service.store.aggregate_reserved_bytes() == 0


def test_create_during_discard_sees_slot_as_active_until_finalization(
    monkeypatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(store_module, "MAX_WORKSPACES", 1)
    source = source_tree(tmp_path)
    state = tmp_path / "state"
    entered = threading.Event()
    release = threading.Event()

    def hold(observed: str) -> None:
        if observed == "payload_deletion_begun":
            entered.set()
            assert release.wait(10)

    service = make_service(state, discard_hook=hold)
    record = service.create_workspace(RUN_ID, source).record
    results = []
    thread = threading.Thread(
        target=lambda: results.append(
            service.discard_workspace(
                record.workspace_id,
                expected_revision=record.revision,
            )
        )
    )
    thread.start()
    assert entered.wait(5)
    observed = service.status(record.workspace_id)
    assert observed.record.lifecycle is WorkspaceLifecycle.DISCARDING
    active, _ = service.list_workspaces()
    assert [item.workspace_id for item in active] == [record.workspace_id]
    with pytest.raises(WorkspaceStoreError, match="workspace limit"):
        make_service(state, start=500).create_workspace(RUN_ID, source)
    release.set()
    thread.join(timeout=10)
    assert not thread.is_alive()
    assert results[0].record.lifecycle is WorkspaceLifecycle.DISCARDED
    replacement = make_service(state, start=700).create_workspace(RUN_ID, source).record
    assert replacement.lifecycle is WorkspaceLifecycle.READY


def test_stale_discard_revision_is_atomic(tmp_path: Path) -> None:
    source = source_tree(tmp_path)
    service = make_service(tmp_path / "state")
    record = service.create_workspace(RUN_ID, source).record
    before_record = (
        service.store.records_directory / f"{record.workspace_id}.json"
    ).read_bytes()
    before_reservation = service.store.aggregate_reserved_bytes()
    with pytest.raises(WorkspaceConflictError):
        service.discard_workspace(
            record.workspace_id,
            expected_revision=record.revision + 1,
        )
    assert (
        service.store.records_directory / f"{record.workspace_id}.json"
    ).read_bytes() == before_record
    assert service.store.aggregate_reserved_bytes() == before_reservation
    assert service.store.workspace_directory(record.workspace_id).exists()


def test_missing_catalog_is_read_only_corruption_not_recreated(tmp_path: Path) -> None:
    source = source_tree(tmp_path)
    service = make_service(tmp_path / "state")
    service.create_workspace(RUN_ID, source)
    service.store.catalog_path.unlink()
    with pytest.raises(WorkspaceStoreError, match="catalog is missing"):
        service.list_workspaces()
    assert not service.store.catalog_path.exists()


def test_checkpoint_commands_reject_recent_discarded_workspace(tmp_path: Path) -> None:
    source = source_tree(tmp_path)
    service = make_service(tmp_path / "state")
    record = service.create_workspace(RUN_ID, source).record
    checkpoint_id = record.checkpoints[0].checkpoint_id
    discarded = service.discard_workspace(
        record.workspace_id,
        expected_revision=record.revision,
    ).record
    with pytest.raises(WorkspaceServiceError, match="unavailable"):
        service.list_checkpoints(discarded.workspace_id)
    with pytest.raises(WorkspaceServiceError, match="unavailable"):
        service.checkpoint_status(discarded.workspace_id, checkpoint_id)
    result = service.verify_checkpoint(discarded.workspace_id, checkpoint_id)
    assert result.valid is False
    assert "unavailable" in result.warnings[0]
