import os
from pathlib import Path

import pytest

from aegis.workspaces import snapshot as snapshot_module
from aegis.workspaces.models import ProjectionLimits, WorkspaceError
from aegis.workspaces.snapshot import SnapshotBackend


def test_projection_is_deterministic_and_records_every_exclusion(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "z.py").write_text("z = 1\n")
    (source / "a.py").write_text("a = 1\n")
    (source / ".env").write_text("not-read")
    (source / "build").mkdir()
    (source / "build" / "artifact").write_text("not-read")
    (source / "nested").mkdir()
    (source / "nested" / "secret.txt").write_text("not-read")
    (source / "image.dat").write_bytes(b"\x89PNG\x00binary")

    first = SnapshotBackend().project(source)
    second = SnapshotBackend().project(source)

    assert first.manifest == second.manifest
    assert [item.relative_path for item in first.manifest.entries] == [
        "a.py",
        "nested",
        "z.py",
    ]
    assert [(item.relative_path, item.reason) for item in first.manifest.exclusions] == [
        (".env", "file_policy"),
        ("build", "directory_policy"),
        ("image.dat", "binary_policy"),
        ("nested/secret.txt", "file_policy"),
    ]


def test_fingerprint_uses_supported_metadata_but_not_atime(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    target = source / "value.py"
    target.write_text("value = 1\n")
    target.chmod(0o640)
    initial = SnapshotBackend().project(source).manifest
    before_entry = initial.entries[0]
    assert set(before_entry.to_dict()) == {
        "content_sha256", "entry_type", "mode", "mtime_ns", "relative_path", "size"
    }

    state = target.stat()
    os.utime(target, ns=(state.st_atime_ns + 10_000_000, state.st_mtime_ns))
    after_atime = SnapshotBackend().project(source).manifest
    assert after_atime.tree_fingerprint == initial.tree_fingerprint

    target.chmod(0o600)
    after_mode = SnapshotBackend().project(source).manifest
    assert after_mode.tree_fingerprint != initial.tree_fingerprint


def test_projection_limits_are_enforced_before_unbounded_copy(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "one").write_bytes(b"1234")
    (source / "two").write_bytes(b"5")
    with pytest.raises(WorkspaceError, match="file limit"):
        SnapshotBackend(ProjectionLimits(max_files=1)).project(source)
    with pytest.raises(WorkspaceError, match="byte limit"):
        SnapshotBackend(ProjectionLimits(max_file_bytes=3)).project(source)
    with pytest.raises(WorkspaceError, match="total byte limit"):
        SnapshotBackend(ProjectionLimits(max_projection_bytes=4)).project(source)


def test_symlinks_hardlinks_and_special_entries_are_rejected(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    outside = tmp_path / "outside"
    outside.write_text("outside")
    (source / "link").symlink_to(outside)
    with pytest.raises(WorkspaceError, match="symlink"):
        SnapshotBackend().project(source)
    (source / "link").unlink()

    first = source / "first"
    first.write_text("same")
    os.link(first, source / "second")
    with pytest.raises(WorkspaceError, match="hardlink"):
        SnapshotBackend().project(source)


def test_mount_crossing_is_rejected_from_descriptor_metadata(
    monkeypatch,
    tmp_path: Path,
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "mounted").mkdir()
    original = snapshot_module.os.stat

    def report_other_device(path, *args, **kwargs):
        value = original(path, *args, **kwargs)
        if path == "mounted" and kwargs.get("dir_fd") is not None:
            fields = list(value)
            fields[2] = value.st_dev + 1
            return os.stat_result(fields)
        return value

    monkeypatch.setattr(snapshot_module.os, "stat", report_other_device)
    with pytest.raises(WorkspaceError, match="mount crossing"):
        SnapshotBackend().project(source)


def test_sparse_file_rejected_where_detectable(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    sparse = source / "sparse.bin"
    with sparse.open("wb") as stream:
        stream.seek(1024 * 1024)
        stream.write(b"x")
    if sparse.stat().st_blocks * 512 >= sparse.stat().st_size:
        pytest.skip("filesystem does not expose sparse allocation")
    with pytest.raises(WorkspaceError, match="sparse"):
        SnapshotBackend().project(source)


def test_xattr_rejected_where_supported(tmp_path: Path) -> None:
    if not hasattr(os, "setxattr"):
        pytest.skip("extended attributes unavailable")
    source = tmp_path / "source"
    source.mkdir()
    target = source / "value"
    target.write_text("value")
    try:
        os.setxattr(target, "user.aegis-test", b"1")
    except OSError:
        pytest.skip("filesystem does not support user extended attributes")
    with pytest.raises(WorkspaceError, match="xattr"):
        SnapshotBackend().project(source)


def test_non_utf8_path_is_rejected(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    root_fd = os.open(source, os.O_RDONLY | os.O_DIRECTORY)
    try:
        descriptor = os.open(b"bad-\xff", os.O_WRONLY | os.O_CREAT, 0o600, dir_fd=root_fd)
        os.close(descriptor)
    finally:
        os.close(root_fd)
    with pytest.raises(WorkspaceError, match="non-UTF-8"):
        SnapshotBackend().project(source)


def test_file_replacement_during_descriptor_read_is_detected(monkeypatch, tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    target = source / "value"
    target.write_bytes(b"original")
    original = SnapshotBackend._read_regular_file
    changed = False

    def replace_after_read(self, directory_fd, name, relative, state):
        nonlocal changed
        result = original(self, directory_fd, name, relative, state)
        if not changed:
            changed = True
            replacement = source / "replacement"
            replacement.write_bytes(b"changed")
            os.replace(replacement, target)
        return result

    monkeypatch.setattr(SnapshotBackend, "_read_regular_file", replace_after_read)
    with pytest.raises(WorkspaceError, match="changed"):
        SnapshotBackend().project(source, _empty_directory(tmp_path / "destination"))


def test_directory_mutation_during_enumeration_is_detected(monkeypatch, tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "value").write_text("value")
    original = SnapshotBackend._read_regular_file
    changed = False

    def mutate_directory(self, directory_fd, name, relative, state):
        nonlocal changed
        result = original(self, directory_fd, name, relative, state)
        if not changed:
            changed = True
            (source / "new-entry").write_text("new")
        return result

    monkeypatch.setattr(SnapshotBackend, "_read_regular_file", mutate_directory)
    with pytest.raises(WorkspaceError, match="directory changed"):
        SnapshotBackend().project(source)


def test_git_directory_and_git_file_are_bounded_and_excluded(tmp_path: Path) -> None:
    normal = tmp_path / "normal"
    normal.mkdir()
    git = normal / ".git"
    git.mkdir()
    (git / "HEAD").write_text("ref: refs/heads/main\n")
    (git / "index").write_bytes(b"index")
    normal_result = SnapshotBackend().project(normal)
    assert normal_result.git_evidence.kind == "git_directory"
    assert normal_result.manifest.exclusions[0].relative_path == ".git"

    linked = tmp_path / "linked"
    linked.mkdir()
    (linked / ".git").write_text("gitdir: /external/location\n")
    linked_result = SnapshotBackend().project(linked)
    assert linked_result.git_evidence.kind == "git_file"
    assert linked_result.git_evidence.git_file_sha256 is not None


def _empty_directory(path: Path) -> Path:
    path.mkdir()
    return path
