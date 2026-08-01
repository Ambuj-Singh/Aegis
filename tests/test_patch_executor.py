import hashlib
import os
from pathlib import Path

import pytest

from aegis.agents.coder import ExpectedFileState, PatchChange, PatchProposal
from aegis.execution import ExecutionError, PatchExecutor


def snapshot(path: Path, exists: bool = True) -> ExpectedFileState:
    if not exists:
        return ExpectedFileState(path.resolve(strict=False), False, "absent")
    data = path.read_bytes()
    state = path.stat()
    return ExpectedFileState(
        path.resolve(),
        True,
        "regular",
        state.st_size,
        state.st_mtime_ns,
        hashlib.sha256(data).hexdigest(),
        state.st_dev,
        state.st_ino,
    )


def change(
    root: Path,
    path: str,
    operation: str,
    patch: str,
) -> PatchChange:
    target = root / path
    return PatchChange(
        path,
        operation,
        "Reason",
        patch,
        snapshot(target, exists=operation != "create"),
    )


def proposal(*changes: PatchChange) -> PatchProposal:
    return PatchProposal(
        "Proposal",
        tuple(changes),
        ("touch marker && rm -rf / > output",),
        ("Review",),
        validation_version=1,
    )


def temp_artifacts(root: Path) -> list[Path]:
    return list(root.rglob(".aegis-executor-*.tmp"))


def test_dry_run_preview_never_writes_or_creates_directories(tmp_path: Path) -> None:
    target = tmp_path / "missing" / "new.py"
    item = change(
        tmp_path,
        "missing/new.py",
        "create",
        "--- /dev/null\n+++ b/missing/new.py\n@@ -0,0 +1 @@\n+new",
    )
    preview = PatchExecutor(tmp_path).preview(proposal(item))
    assert preview.created_files == ("missing/new.py",)
    assert not target.exists()
    assert not target.parent.exists()
    assert temp_artifacts(tmp_path) == []


def test_valid_create_modify_delete_and_multiple_files(tmp_path: Path) -> None:
    modify = tmp_path / "modify.py"
    delete = tmp_path / "delete.py"
    modify.write_text("old\n")
    delete.write_text("gone\n")
    items = proposal(
        change(
            tmp_path,
            "nested/new.py",
            "create",
            "--- /dev/null\n+++ b/nested/new.py\n@@ -0,0 +1 @@\n+new",
        ),
        change(
            tmp_path,
            "modify.py",
            "modify",
            "--- a/modify.py\n+++ b/modify.py\n@@ -1 +1 @@\n-old\n+changed",
        ),
        change(
            tmp_path,
            "delete.py",
            "delete",
            "--- a/delete.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-gone",
        ),
    )
    result = PatchExecutor(tmp_path).apply(items)
    assert result.status == "applied"
    assert (tmp_path / "nested" / "new.py").read_bytes() == b"new\n"
    assert modify.read_bytes() == b"changed\n"
    assert not delete.exists()
    assert result.created_files == ("nested/new.py",)
    assert result.modified_files == ("modify.py",)
    assert result.deleted_files == ("delete.py",)
    assert temp_artifacts(tmp_path) == []
    assert not (tmp_path / "marker").exists()


@pytest.mark.parametrize("operation", ["modify", "delete"])
def test_stale_existing_target_is_rejected(
    tmp_path: Path, operation: str
) -> None:
    target = tmp_path / "app.py"
    target.write_text("old\n")
    patch = (
        "--- a/app.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-old"
        if operation == "delete"
        else "--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-old\n+new"
    )
    item = proposal(change(tmp_path, "app.py", operation, patch))
    executor = PatchExecutor(tmp_path)
    executor.preview(item)
    target.write_text("changed elsewhere\n")
    with pytest.raises(ExecutionError, match="stale"):
        executor.apply(item)
    assert target.read_text() == "changed elsewhere\n"


def test_create_race_after_preview_is_rejected(tmp_path: Path) -> None:
    target = tmp_path / "new.py"
    item = proposal(change(
        tmp_path,
        "new.py",
        "create",
        "--- /dev/null\n+++ b/new.py\n@@ -0,0 +1 @@\n+new",
    ))
    executor = PatchExecutor(tmp_path)
    executor.preview(item)
    target.write_text("racer\n")
    with pytest.raises(ExecutionError, match="already exists"):
        executor.apply(item)
    assert target.read_text() == "racer\n"


def test_create_race_at_install_is_not_overwritten(
    monkeypatch, tmp_path: Path
) -> None:
    target = tmp_path / "new.py"
    items = proposal(change(
        tmp_path,
        "new.py",
        "create",
        "--- /dev/null\n+++ b/new.py\n@@ -0,0 +1 @@\n+new",
    ))
    executor = PatchExecutor(tmp_path)
    original_install = executor._install_created

    def race(staged: Path, destination: Path) -> None:
        destination.write_text("racer\n")
        original_install(staged, destination)

    monkeypatch.setattr(executor, "_install_created", race)
    result = executor.apply(items)
    assert result.status == "failed"
    assert result.rollback.succeeded
    assert target.read_text() == "racer\n"
    assert temp_artifacts(tmp_path) == []


def test_parent_becoming_symlink_is_rejected(tmp_path: Path) -> None:
    parent = tmp_path / "parent"
    parent.mkdir()
    item = proposal(change(
        tmp_path,
        "parent/new.py",
        "create",
        "--- /dev/null\n+++ b/parent/new.py\n@@ -0,0 +1 @@\n+new",
    ))
    executor = PatchExecutor(tmp_path)
    executor.preview(item)
    parent.rmdir()
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    outside.mkdir()
    parent.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ExecutionError, match="Symlink traversal"):
        executor.apply(item)
    assert not (outside / "new.py").exists()


@pytest.mark.parametrize("path", ["../outside.py", ".env", "build/new.py"])
def test_unsafe_targets_are_rejected(tmp_path: Path, path: str) -> None:
    expected = ExpectedFileState(
        (tmp_path / path).resolve(strict=False), False, "absent"
    )
    item = PatchChange(
        path,
        "create",
        "Reason",
        f"--- /dev/null\n+++ b/{path}\n@@ -0,0 +1 @@\n+new",
        expected,
    )
    with pytest.raises(ExecutionError, match="Unsafe proposal target"):
        PatchExecutor(tmp_path).preview(proposal(item))


def test_symlink_and_non_utf8_targets_are_rejected(tmp_path: Path) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-outside.py"
    outside.write_text("old\n")
    link = tmp_path / "link.py"
    link.symlink_to(outside)
    link_item = PatchChange(
        "link.py",
        "modify",
        "Reason",
        "--- a/link.py\n+++ b/link.py\n@@ -1 +1 @@\n-old\n+new",
        snapshot(outside),
    )
    with pytest.raises(ExecutionError, match="Symlink traversal"):
        PatchExecutor(tmp_path).preview(proposal(link_item))

    binary = tmp_path / "binary.py"
    binary.write_bytes(b"\xff\xfe")
    binary_item = change(
        tmp_path,
        "binary.py",
        "modify",
        "--- a/binary.py\n+++ b/binary.py\n@@ -1 +1 @@\n-old\n+new",
    )
    with pytest.raises(ExecutionError, match="Non-UTF-8"):
        PatchExecutor(tmp_path).preview(proposal(binary_item))


def test_missing_or_malformed_snapshot_is_rejected(tmp_path: Path) -> None:
    target = tmp_path / "app.py"
    target.write_text("old\n")
    base = PatchChange(
        "app.py",
        "modify",
        "Reason",
        "--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-old\n+new",
    )
    with pytest.raises(ExecutionError, match="snapshot is missing"):
        PatchExecutor(tmp_path).preview(proposal(base))
    malformed = PatchChange(
        base.path,
        base.operation,
        base.reason,
        base.patch,
        ExpectedFileState(target.resolve(), True, "regular", -1, 0, "bad", 0, 0),
    )
    with pytest.raises(ExecutionError, match="malformed"):
        PatchExecutor(tmp_path).preview(proposal(malformed))


def test_failure_after_replace_rolls_back_exactly(
    monkeypatch, tmp_path: Path
) -> None:
    one = tmp_path / "one.py"
    two = tmp_path / "two.py"
    one.write_bytes(b"one\n")
    two.write_bytes(b"two\n")
    os.chmod(one, 0o640)
    before_one = one.read_bytes()
    before_two = two.read_bytes()
    before_mode = one.stat().st_mode & 0o777
    before_mtime = one.stat().st_mtime_ns
    items = proposal(
        change(
            tmp_path, "one.py", "modify",
            "--- a/one.py\n+++ b/one.py\n@@ -1 +1 @@\n-one\n+ONE",
        ),
        change(
            tmp_path, "two.py", "modify",
            "--- a/two.py\n+++ b/two.py\n@@ -1 +1 @@\n-two\n+TWO",
        ),
    )
    executor = PatchExecutor(tmp_path)
    original_replace = executor._replace_target
    calls = 0

    def fail_second(staged: Path, target: Path) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("injected replace failure")
        original_replace(staged, target)

    monkeypatch.setattr(executor, "_replace_target", fail_second)
    result = executor.apply(items)
    assert result.status == "failed"
    assert result.rollback.attempted and result.rollback.succeeded
    assert one.read_bytes() == before_one
    assert two.read_bytes() == before_two
    assert one.stat().st_mode & 0o777 == before_mode
    assert one.stat().st_mtime_ns == before_mtime
    assert temp_artifacts(tmp_path) == []


def test_all_outputs_are_staged_before_first_target_mutation(
    monkeypatch, tmp_path: Path
) -> None:
    for name in ("one.py", "two.py"):
        (tmp_path / name).write_text(name.removesuffix(".py") + "\n")
    items = proposal(
        change(
            tmp_path, "one.py", "modify",
            "--- a/one.py\n+++ b/one.py\n@@ -1 +1 @@\n-one\n+ONE",
        ),
        change(
            tmp_path, "two.py", "modify",
            "--- a/two.py\n+++ b/two.py\n@@ -1 +1 @@\n-two\n+TWO",
        ),
    )
    executor = PatchExecutor(tmp_path)
    original_stage = executor._stage_output
    original_replace = executor._replace_target
    staged_count = 0

    def record_stage(prepared):
        nonlocal staged_count
        result = original_stage(prepared)
        staged_count += 1
        return result

    def assert_fully_staged(staged: Path, target: Path) -> None:
        assert staged_count == 2
        original_replace(staged, target)

    monkeypatch.setattr(executor, "_stage_output", record_stage)
    monkeypatch.setattr(executor, "_replace_target", assert_fully_staged)
    assert executor.apply(items).status == "applied"


def test_rollback_removes_created_file_directories_and_artifacts(
    monkeypatch, tmp_path: Path
) -> None:
    existing = tmp_path / "existing.py"
    existing.write_text("old\n")
    items = proposal(
        change(
            tmp_path,
            "new/nested/file.py",
            "create",
            "--- /dev/null\n+++ b/new/nested/file.py\n@@ -0,0 +1 @@\n+new",
        ),
        change(
            tmp_path,
            "existing.py",
            "modify",
            "--- a/existing.py\n+++ b/existing.py\n@@ -1 +1 @@\n-old\n+changed",
        ),
    )
    executor = PatchExecutor(tmp_path)
    monkeypatch.setattr(
        executor,
        "_replace_target",
        lambda staged, target: (_ for _ in ()).throw(OSError("injected")),
    )
    result = executor.apply(items)
    assert result.status == "failed"
    assert result.rollback.succeeded
    assert not (tmp_path / "new").exists()
    assert existing.read_bytes() == b"old\n"
    assert temp_artifacts(tmp_path) == []


def test_delete_failure_restores_deleted_and_modified_files(
    monkeypatch, tmp_path: Path
) -> None:
    modify = tmp_path / "modify.py"
    first_delete = tmp_path / "first.py"
    second_delete = tmp_path / "second.py"
    modify.write_bytes(b"old\n")
    first_delete.write_bytes(b"first\n")
    second_delete.write_bytes(b"second\n")
    originals = {path: path.read_bytes() for path in (modify, first_delete, second_delete)}
    items = proposal(
        change(
            tmp_path, "modify.py", "modify",
            "--- a/modify.py\n+++ b/modify.py\n@@ -1 +1 @@\n-old\n+new",
        ),
        change(
            tmp_path, "first.py", "delete",
            "--- a/first.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-first",
        ),
        change(
            tmp_path, "second.py", "delete",
            "--- a/second.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-second",
        ),
    )
    executor = PatchExecutor(tmp_path)
    original_unlink = executor._unlink_target
    calls = 0

    def fail_second(target: Path) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("injected delete failure")
        original_unlink(target)

    monkeypatch.setattr(executor, "_unlink_target", fail_second)
    result = executor.apply(items)
    assert result.status == "failed"
    assert result.rollback.succeeded
    for path, data in originals.items():
        assert path.read_bytes() == data
    assert temp_artifacts(tmp_path) == []


def test_rollback_failure_is_reported_explicitly(
    monkeypatch, tmp_path: Path
) -> None:
    one = tmp_path / "one.py"
    two = tmp_path / "two.py"
    one.write_text("one\n")
    two.write_text("two\n")
    items = proposal(
        change(
            tmp_path, "one.py", "modify",
            "--- a/one.py\n+++ b/one.py\n@@ -1 +1 @@\n-one\n+ONE",
        ),
        change(
            tmp_path, "two.py", "modify",
            "--- a/two.py\n+++ b/two.py\n@@ -1 +1 @@\n-two\n+TWO",
        ),
    )
    executor = PatchExecutor(tmp_path)
    original_replace = executor._replace_target
    calls = 0

    def fail_second(staged: Path, target: Path) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("apply failure")
        original_replace(staged, target)

    monkeypatch.setattr(executor, "_replace_target", fail_second)
    monkeypatch.setattr(
        executor,
        "_restore_preimage",
        lambda target, preimage: (_ for _ in ()).throw(OSError("rollback failure")),
    )
    result = executor.apply(items)
    assert result.status == "failed"
    assert result.rollback.attempted
    assert not result.rollback.succeeded
    assert "rollback failure" in result.rollback.errors[0]
    assert temp_artifacts(tmp_path) == []
