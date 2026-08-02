"""Descriptor-relative workspace projection, copying, and verification."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import stat
from typing import Any

from aegis.runs.store import canonical_json_bytes
from aegis.workspaces.models import (
    MAX_EXCLUDED_ENTRIES,
    MAX_EXCLUDED_PATH_BYTES,
    MAX_MANIFEST_BYTES,
    MAX_PATH_BYTES,
    TREE_FINGERPRINT_DOMAIN,
    WORKSPACE_POLICY_VERSION,
    ProjectionLimits,
    WorkspaceError,
    WorkspaceValidationError,
    validate_sha256,
)


WORKSPACE_EXCLUDED_DIRECTORIES = frozenset(
    {
        ".git",
        ".gradle",
        ".idea",
        ".mypy_cache",
        ".next",
        ".nox",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
        ".venv",
        ".vscode",
        "__pycache__",
        "backups",
        "build",
        "cache",
        "coverage",
        "dist",
        "htmlcov",
        "node_modules",
        "out",
        "target",
        "vendor",
        "venv",
    }
)
WORKSPACE_EXCLUDED_FILENAMES = frozenset(
    {
        ".env",
        ".git-credentials",
        ".netrc",
        ".npmrc",
        ".pypirc",
        "id_dsa",
        "id_ecdsa",
        "id_ed25519",
        "id_rsa",
    }
)
WORKSPACE_SECRET_STEMS = frozenset(
    {"credential", "credentials", "passwd", "password", "secret", "secrets"}
)
WORKSPACE_EXCLUDED_SUFFIXES = frozenset(
    {
        ".class",
        ".db",
        ".dex",
        ".jar",
        ".jks",
        ".key",
        ".keystore",
        ".o",
        ".obj",
        ".p12",
        ".pem",
        ".pfx",
        ".pyc",
        ".so",
        ".sqlite",
        ".sqlite3",
    }
)


@dataclass(frozen=True, slots=True)
class ManifestEntry:
    relative_path: str
    entry_type: str
    mode: int
    size: int
    content_sha256: str | None
    mtime_ns: int

    def __post_init__(self) -> None:
        validate_relative_path(self.relative_path)
        if self.entry_type not in {"directory", "file"}:
            raise WorkspaceValidationError("manifest entry type is unsupported")
        if isinstance(self.mode, bool) or not isinstance(self.mode, int) or not 0 <= self.mode <= 0o777:
            raise WorkspaceValidationError("manifest permission mode is invalid")
        if isinstance(self.size, bool) or not isinstance(self.size, int) or self.size < 0:
            raise WorkspaceValidationError("manifest size is invalid")
        if self.entry_type == "file":
            if self.content_sha256 is None:
                raise WorkspaceValidationError("file manifest entry lacks a digest")
            validate_sha256(self.content_sha256, "manifest content digest")
        elif self.content_sha256 is not None or self.size != 0:
            raise WorkspaceValidationError("directory manifest entry is malformed")
        if isinstance(self.mtime_ns, bool) or not isinstance(self.mtime_ns, int) or self.mtime_ns < 0:
            raise WorkspaceValidationError("manifest modification time is invalid")

    def to_dict(self) -> dict[str, Any]:
        return {
            "content_sha256": self.content_sha256,
            "entry_type": self.entry_type,
            "mode": self.mode,
            "mtime_ns": self.mtime_ns,
            "relative_path": self.relative_path,
            "size": self.size,
        }


@dataclass(frozen=True, slots=True)
class ExcludedEntry:
    relative_path: str
    reason: str

    def __post_init__(self) -> None:
        validate_relative_path(self.relative_path, maximum=MAX_EXCLUDED_PATH_BYTES)
        if self.reason not in {
            "binary_policy",
            "directory_policy",
            "file_policy",
            "git_metadata",
        }:
            raise WorkspaceValidationError("manifest exclusion reason is unsupported")

    def to_dict(self) -> dict[str, str]:
        return {"reason": self.reason, "relative_path": self.relative_path}


@dataclass(frozen=True, slots=True)
class SnapshotManifest:
    entries: tuple[ManifestEntry, ...]
    exclusions: tuple[ExcludedEntry, ...]
    tree_fingerprint: str
    projected_bytes: int
    file_count: int
    directory_count: int

    def __post_init__(self) -> None:
        paths = [item.relative_path for item in self.entries]
        if paths != sorted(paths) or len(paths) != len(set(paths)):
            raise WorkspaceValidationError("manifest entries are not uniquely sorted")
        excluded_paths = [item.relative_path for item in self.exclusions]
        if excluded_paths != sorted(excluded_paths) or len(excluded_paths) != len(set(excluded_paths)):
            raise WorkspaceValidationError("manifest exclusions are not uniquely sorted")
        if set(paths) & set(excluded_paths):
            raise WorkspaceValidationError("manifest includes and excludes the same path")
        validate_sha256(self.tree_fingerprint, "manifest tree fingerprint")
        if self.file_count != sum(item.entry_type == "file" for item in self.entries):
            raise WorkspaceValidationError("manifest file count is inconsistent")
        if self.directory_count != sum(item.entry_type == "directory" for item in self.entries):
            raise WorkspaceValidationError("manifest directory count is inconsistent")
        if self.projected_bytes != sum(item.size for item in self.entries):
            raise WorkspaceValidationError("manifest byte count is inconsistent")

    def to_dict(self) -> dict[str, Any]:
        return {
            "directory_count": self.directory_count,
            "entries": [item.to_dict() for item in self.entries],
            "exclusions": [item.to_dict() for item in self.exclusions],
            "file_count": self.file_count,
            "policy_version": WORKSPACE_POLICY_VERSION,
            "projected_bytes": self.projected_bytes,
            "tree_fingerprint": self.tree_fingerprint,
        }

    def encoded(self) -> bytes:
        encoded = canonical_json_bytes(self.to_dict()) + b"\n"
        if len(encoded) > MAX_MANIFEST_BYTES:
            raise WorkspaceError(
                f"workspace manifest exceeds {MAX_MANIFEST_BYTES} bytes"
            )
        return encoded

    @property
    def manifest_sha256(self) -> str:
        return hashlib.sha256(self.encoded()).hexdigest()


@dataclass(frozen=True, slots=True)
class GitEvidence:
    kind: str
    git_file_sha256: str | None = None
    head_sha256: str | None = None
    index_sha256: str | None = None


@dataclass(frozen=True, slots=True)
class ProjectionResult:
    manifest: SnapshotManifest
    root_device: int
    root_inode: int
    git_evidence: GitEvidence | None


class SnapshotBackend:
    """Copy and fingerprint a declared safe projection using file descriptors."""

    def __init__(self, limits: ProjectionLimits | None = None) -> None:
        self.limits = limits or ProjectionLimits()

    def project(self, source: Path, destination: Path | None = None) -> ProjectionResult:
        source_fd = self._open_root(source, writable=False)
        destination_fd = -1
        try:
            root_state = os.fstat(source_fd)
            if destination is not None:
                destination_fd = self._open_root(destination, writable=True)
                if os.listdir(destination_fd):
                    raise WorkspaceError("snapshot destination must be empty")
            entries: list[ManifestEntry] = []
            exclusions: list[ExcludedEntry] = []
            git_evidence = self._walk(
                source_fd,
                destination_fd if destination_fd >= 0 else None,
                PurePosixPath(),
                root_state.st_dev,
                entries,
                exclusions,
            )
            entries.sort(key=lambda item: item.relative_path)
            exclusions.sort(key=lambda item: item.relative_path)
            fingerprint = tree_fingerprint(tuple(entries))
            manifest = SnapshotManifest(
                entries=tuple(entries),
                exclusions=tuple(exclusions),
                tree_fingerprint=fingerprint,
                projected_bytes=sum(item.size for item in entries),
                file_count=sum(item.entry_type == "file" for item in entries),
                directory_count=sum(item.entry_type == "directory" for item in entries),
            )
            if len(manifest.encoded()) > self.limits.max_manifest_bytes:
                raise WorkspaceError(
                    f"workspace manifest exceeds configured {self.limits.max_manifest_bytes} bytes"
                )
            if destination_fd >= 0:
                self._apply_directory_metadata(destination_fd, manifest.entries)
                os.fsync(destination_fd)
            return ProjectionResult(
                manifest=manifest,
                root_device=root_state.st_dev,
                root_inode=root_state.st_ino,
                git_evidence=git_evidence,
            )
        finally:
            if destination_fd >= 0:
                os.close(destination_fd)
            os.close(source_fd)

    def materialize(
        self,
        checkpoint_tree: Path,
        manifest: SnapshotManifest,
        destination: Path,
    ) -> None:
        source_fd = self._open_root(checkpoint_tree, writable=False)
        destination_fd = self._open_root(destination, writable=True)
        try:
            if os.listdir(destination_fd):
                raise WorkspaceError("workspace materialization destination must be empty")
            directory_entries = [item for item in manifest.entries if item.entry_type == "directory"]
            file_entries = [item for item in manifest.entries if item.entry_type == "file"]
            for entry in directory_entries:
                self._make_directory_path(destination_fd, entry.relative_path)
            for entry in file_entries:
                self._copy_manifest_file(source_fd, destination_fd, entry)
            self._apply_directory_metadata(destination_fd, manifest.entries)
            os.fsync(destination_fd)
        finally:
            os.close(destination_fd)
            os.close(source_fd)

    def verify(self, root: Path, manifest: SnapshotManifest | None = None) -> ProjectionResult:
        observed = self.project(root)
        if manifest is not None and not _same_projected_tree(observed.manifest, manifest):
            raise WorkspaceError("tree does not match its checkpoint manifest")
        return observed

    def verify_checkpoint_payload(
        self,
        checkpoint_tree: Path,
        manifest: SnapshotManifest,
    ) -> None:
        root_fd = self._open_root(checkpoint_tree, writable=False)
        try:
            root_device = os.fstat(root_fd).st_dev
            expected_paths = {item.relative_path for item in manifest.entries}
            observed_paths = self._payload_paths(root_fd, root_device=root_device)
            if observed_paths != expected_paths:
                raise WorkspaceError("checkpoint payload topology does not match its manifest")
            for entry in manifest.entries:
                parent, name = self._open_parent(root_fd, entry.relative_path)
                descriptor = -1
                try:
                    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                    if entry.entry_type == "directory":
                        flags |= os.O_DIRECTORY
                    descriptor = os.open(name, flags, dir_fd=parent)
                    state = os.fstat(descriptor)
                    if state.st_dev != root_device:
                        raise WorkspaceError("checkpoint payload crossed a mount boundary")
                    self._reject_xattrs(descriptor, entry.relative_path)
                    if entry.entry_type == "directory":
                        if not stat.S_ISDIR(state.st_mode):
                            raise WorkspaceError("checkpoint directory payload is malformed")
                    else:
                        if not stat.S_ISREG(state.st_mode):
                            raise WorkspaceError("checkpoint file payload is malformed")
                        data = _read_bounded(descriptor, self.limits.max_file_bytes)
                        if len(data) != entry.size or hashlib.sha256(data).hexdigest() != entry.content_sha256:
                            raise WorkspaceError("checkpoint file payload failed integrity verification")
                finally:
                    if descriptor >= 0:
                        os.close(descriptor)
                    os.close(parent)
        finally:
            os.close(root_fd)

    def write_manifest(self, path: Path, manifest: SnapshotManifest) -> None:
        encoded = manifest.encoded()
        descriptor = os.open(
            path,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o400,
        )
        try:
            _write_all(descriptor, encoded)
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    def read_manifest(self, path: Path) -> SnapshotManifest:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        try:
            state = os.fstat(descriptor)
            if not stat.S_ISREG(state.st_mode):
                raise WorkspaceError("checkpoint manifest is not a regular file")
            encoded = _read_bounded(descriptor, MAX_MANIFEST_BYTES)
        finally:
            os.close(descriptor)
        try:
            raw = json.loads(encoded)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise WorkspaceError(f"checkpoint manifest is invalid: {exc}") from exc
        if canonical_json_bytes(raw) + b"\n" != encoded:
            raise WorkspaceError("checkpoint manifest is not canonical")
        return manifest_from_dict(raw)

    def finalize_checkpoint(self, tree: Path) -> None:
        root_fd = self._open_root(tree, writable=False)
        try:
            self._chmod_tree_read_only(root_fd)
            os.fchmod(root_fd, 0o500)
            os.fsync(root_fd)
        finally:
            os.close(root_fd)

    def _walk(
        self,
        source_fd: int,
        destination_fd: int | None,
        relative_parent: PurePosixPath,
        root_device: int,
        entries: list[ManifestEntry],
        exclusions: list[ExcludedEntry],
    ) -> GitEvidence | None:
        before = os.fstat(source_fd)
        if before.st_dev != root_device:
            raise WorkspaceError("workspace projection crossed a mount boundary")
        names = os.listdir(source_fd)
        self._validate_unique_names(names)
        git_evidence: GitEvidence | None = None
        for name in sorted(names):
            relative = relative_parent / name
            relative_text = validate_relative_path(relative.as_posix())
            state = os.stat(name, dir_fd=source_fd, follow_symlinks=False)
            if stat.S_ISLNK(state.st_mode):
                raise WorkspaceError(f"workspace projection rejects symlink: {relative_text}")
            if state.st_dev != root_device:
                raise WorkspaceError(f"workspace projection rejects mount crossing: {relative_text}")
            is_directory = stat.S_ISDIR(state.st_mode)
            is_regular = stat.S_ISREG(state.st_mode)
            if not is_directory and not is_regular:
                raise WorkspaceError(f"workspace projection rejects special entry: {relative_text}")

            exclusion = workspace_exclusion(name, is_directory, relative_parent)
            if exclusion is not None:
                self._append_exclusion(exclusions, ExcludedEntry(relative_text, exclusion))
                if relative_parent == PurePosixPath() and name == ".git":
                    git_evidence = self._git_evidence(source_fd, name, state)
                continue

            if is_directory:
                if len([item for item in entries if item.entry_type == "directory"]) >= self.limits.max_directories:
                    raise WorkspaceError("workspace projection exceeds its directory limit")
                child_fd = os.open(
                    name,
                    os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0),
                    dir_fd=source_fd,
                )
                destination_child = -1
                try:
                    opened = os.fstat(child_fd)
                    if _identity(opened) != _identity(state) or not stat.S_ISDIR(opened.st_mode):
                        raise WorkspaceError(f"source directory changed during traversal: {relative_text}")
                    self._reject_xattrs(child_fd, relative_text)
                    entries.append(
                        ManifestEntry(
                            relative_text,
                            "directory",
                            stat.S_IMODE(opened.st_mode),
                            0,
                            None,
                            opened.st_mtime_ns,
                        )
                    )
                    if destination_fd is not None:
                        os.mkdir(name, mode=0o700, dir_fd=destination_fd)
                        destination_child = os.open(
                            name,
                            os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0),
                            dir_fd=destination_fd,
                        )
                    nested_git = self._walk(
                        child_fd,
                        destination_child if destination_child >= 0 else None,
                        relative,
                        root_device,
                        entries,
                        exclusions,
                    )
                    if nested_git is not None:
                        git_evidence = nested_git
                    after_opened = os.fstat(child_fd)
                    lexical_after = os.stat(name, dir_fd=source_fd, follow_symlinks=False)
                    if _directory_race_identity(opened) != _directory_race_identity(after_opened) or _identity(after_opened) != _identity(lexical_after):
                        raise WorkspaceError(f"source directory changed during enumeration: {relative_text}")
                finally:
                    if destination_child >= 0:
                        os.fsync(destination_child)
                        os.close(destination_child)
                    os.close(child_fd)
                continue

            entry = self._read_regular_file(source_fd, name, relative_text, state)
            if isinstance(entry, ExcludedEntry):
                self._append_exclusion(exclusions, entry)
                continue
            if len([item for item in entries if item.entry_type == "file"]) >= self.limits.max_files:
                raise WorkspaceError("workspace projection exceeds its file limit")
            projected = sum(item.size for item in entries) + entry.size
            if projected > self.limits.max_projection_bytes:
                raise WorkspaceError("workspace projection exceeds its total byte limit")
            entries.append(entry)
            if destination_fd is not None:
                self._copy_source_file(source_fd, destination_fd, name, entry, state)

        after = os.fstat(source_fd)
        after_names = os.listdir(source_fd)
        self._validate_unique_names(after_names)
        if (
            _directory_race_identity(before) != _directory_race_identity(after)
            or sorted(after_names) != sorted(names)
        ):
            raise WorkspaceError(
                "source directory changed during enumeration: "
                + (relative_parent.as_posix() or ".")
            )
        return git_evidence

    def _read_regular_file(
        self,
        directory_fd: int,
        name: str,
        relative: str,
        lexical_state: os.stat_result,
    ) -> ManifestEntry | ExcludedEntry:
        if lexical_state.st_nlink != 1:
            raise WorkspaceError(f"workspace projection rejects hardlink: {relative}")
        if _is_sparse(lexical_state):
            raise WorkspaceError(f"workspace projection rejects sparse file: {relative}")
        descriptor = os.open(
            name,
            os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
            dir_fd=directory_fd,
        )
        try:
            before = os.fstat(descriptor)
            self._validate_open_file(before, lexical_state, relative)
            self._reject_xattrs(descriptor, relative)
            data = _read_bounded(descriptor, self.limits.max_file_bytes)
            after = os.fstat(descriptor)
            lexical_after = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
            if _file_race_identity(before) != _file_race_identity(after) or _identity(after) != _identity(lexical_after):
                raise WorkspaceError(f"source file changed during snapshot read: {relative}")
        finally:
            os.close(descriptor)
        if _looks_binary(data):
            return ExcludedEntry(relative, "binary_policy")
        return ManifestEntry(
            relative,
            "file",
            stat.S_IMODE(before.st_mode),
            len(data),
            hashlib.sha256(data).hexdigest(),
            before.st_mtime_ns,
        )

    def _copy_source_file(
        self,
        source_directory_fd: int,
        destination_directory_fd: int,
        name: str,
        entry: ManifestEntry,
        lexical_state: os.stat_result,
    ) -> None:
        source = os.open(
            name,
            os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
            dir_fd=source_directory_fd,
        )
        destination = -1
        try:
            before = os.fstat(source)
            self._validate_open_file(before, lexical_state, entry.relative_path)
            self._reject_xattrs(source, entry.relative_path)
            destination = os.open(
                name,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                0o600,
                dir_fd=destination_directory_fd,
            )
            digest = hashlib.sha256()
            copied = 0
            while True:
                chunk = os.read(source, min(1024 * 1024, entry.size - copied + 1))
                if not chunk:
                    break
                copied += len(chunk)
                if copied > self.limits.max_file_bytes:
                    raise WorkspaceError(f"workspace file exceeded its byte limit: {entry.relative_path}")
                digest.update(chunk)
                _write_all(destination, chunk)
            after = os.fstat(source)
            lexical_after = os.stat(name, dir_fd=source_directory_fd, follow_symlinks=False)
            if (
                copied != entry.size
                or digest.hexdigest() != entry.content_sha256
                or _file_race_identity(before) != _file_race_identity(after)
                or _identity(after) != _identity(lexical_after)
            ):
                raise WorkspaceError(f"source file changed during snapshot copy: {entry.relative_path}")
            os.fchmod(destination, entry.mode)
            os.utime(destination, ns=(entry.mtime_ns, entry.mtime_ns))
            os.fsync(destination)
        finally:
            if destination >= 0:
                os.close(destination)
            os.close(source)

    def _copy_manifest_file(
        self,
        source_root_fd: int,
        destination_root_fd: int,
        entry: ManifestEntry,
    ) -> None:
        source_parent, source_name = self._open_parent(source_root_fd, entry.relative_path)
        destination_parent, destination_name = self._open_parent(destination_root_fd, entry.relative_path)
        source = destination = -1
        try:
            source = os.open(source_name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=source_parent)
            source_state = os.fstat(source)
            if not stat.S_ISREG(source_state.st_mode):
                raise WorkspaceError("checkpoint payload contains a non-regular file")
            data = _read_bounded(source, self.limits.max_file_bytes)
            if len(data) != entry.size or hashlib.sha256(data).hexdigest() != entry.content_sha256:
                raise WorkspaceError("checkpoint payload failed content verification")
            destination = os.open(
                destination_name,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                0o600,
                dir_fd=destination_parent,
            )
            _write_all(destination, data)
            os.fchmod(destination, entry.mode)
            os.utime(destination, ns=(entry.mtime_ns, entry.mtime_ns))
            os.fsync(destination)
            destination_state = os.fstat(destination)
            if (source_state.st_dev, source_state.st_ino) == (destination_state.st_dev, destination_state.st_ino):
                raise WorkspaceError("checkpoint and workspace payloads share an inode")
        finally:
            for descriptor in (source, destination, source_parent, destination_parent):
                if descriptor >= 0:
                    os.close(descriptor)

    @staticmethod
    def _open_root(path: Path, *, writable: bool) -> int:
        del writable  # Directory descriptors authorize relative writes without O_RDWR.
        flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(path, flags)
        except OSError as exc:
            raise WorkspaceError(f"unable to open workspace projection root: {exc}") from exc
        state = os.fstat(descriptor)
        if not stat.S_ISDIR(state.st_mode):
            os.close(descriptor)
            raise WorkspaceError("workspace projection root is not a directory")
        return descriptor

    @staticmethod
    def _validate_unique_names(names: list[str]) -> None:
        normalized: set[str] = set()
        for name in names:
            validate_path_component(name)
            canonical = name
            if canonical in normalized:
                raise WorkspaceError("workspace projection contains duplicate canonical paths")
            normalized.add(canonical)

    @staticmethod
    def _validate_open_file(
        opened: os.stat_result,
        lexical: os.stat_result,
        relative: str,
    ) -> None:
        if not stat.S_ISREG(opened.st_mode) or _identity(opened) != _identity(lexical):
            raise WorkspaceError(f"source file changed before snapshot read: {relative}")
        if opened.st_nlink != 1:
            raise WorkspaceError(f"workspace projection rejects hardlink: {relative}")
        if _is_sparse(opened):
            raise WorkspaceError(f"workspace projection rejects sparse file: {relative}")

    @staticmethod
    def _reject_xattrs(descriptor: int, relative: str) -> None:
        if not hasattr(os, "listxattr"):
            return
        try:
            attributes = os.listxattr(descriptor)
        except OSError as exc:
            raise WorkspaceError(f"unable to inspect extended attributes: {relative}: {exc}") from exc
        if attributes:
            raise WorkspaceError(f"workspace projection rejects ACL/xattr file: {relative}")

    @staticmethod
    def _append_exclusion(exclusions: list[ExcludedEntry], item: ExcludedEntry) -> None:
        if len(exclusions) >= MAX_EXCLUDED_ENTRIES:
            raise WorkspaceError("workspace projection exceeds its exclusion metadata limit")
        exclusions.append(item)

    def _git_evidence(
        self,
        root_fd: int,
        name: str,
        state: os.stat_result,
    ) -> GitEvidence:
        if stat.S_ISREG(state.st_mode):
            descriptor = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=root_fd)
            try:
                before = os.fstat(descriptor)
                data = _read_bounded(descriptor, min(self.limits.max_file_bytes, 64 * 1024))
                after = os.fstat(descriptor)
                lexical = os.stat(name, dir_fd=root_fd, follow_symlinks=False)
                if _file_race_identity(before) != _file_race_identity(after) or _identity(after) != _identity(lexical):
                    raise WorkspaceError("Git metadata file changed during bounded inspection")
            finally:
                os.close(descriptor)
            return GitEvidence("git_file", git_file_sha256=hashlib.sha256(data).hexdigest())
        directory = os.open(name, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0), dir_fd=root_fd)
        try:
            return GitEvidence(
                "git_directory",
                head_sha256=self._bounded_optional_hash(directory, "HEAD"),
                index_sha256=self._bounded_optional_hash(directory, "index"),
            )
        finally:
            os.close(directory)

    @staticmethod
    def _bounded_optional_hash(directory_fd: int, name: str) -> str | None:
        try:
            descriptor = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=directory_fd)
        except FileNotFoundError:
            return None
        try:
            state = os.fstat(descriptor)
            if not stat.S_ISREG(state.st_mode) or state.st_size > 4 * 1024 * 1024:
                return None
            data = _read_bounded(descriptor, 4 * 1024 * 1024)
            after = os.fstat(descriptor)
            lexical = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
            if _file_race_identity(state) != _file_race_identity(after) or _identity(after) != _identity(lexical):
                raise WorkspaceError("Git sentinel changed during bounded inspection")
            return hashlib.sha256(data).hexdigest()
        finally:
            os.close(descriptor)

    @staticmethod
    def _make_directory_path(root_fd: int, relative: str) -> None:
        current = os.dup(root_fd)
        try:
            for part in PurePosixPath(relative).parts:
                try:
                    os.mkdir(part, mode=0o700, dir_fd=current)
                except FileExistsError:
                    pass
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0), dir_fd=current)
                os.close(current)
                current = child
        finally:
            os.close(current)

    @staticmethod
    def _open_parent(root_fd: int, relative: str) -> tuple[int, str]:
        parts = PurePosixPath(relative).parts
        current = os.dup(root_fd)
        try:
            for part in parts[:-1]:
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0), dir_fd=current)
                os.close(current)
                current = child
            return current, parts[-1]
        except BaseException:
            os.close(current)
            raise

    @staticmethod
    def _apply_directory_metadata(root_fd: int, entries: tuple[ManifestEntry, ...] | list[ManifestEntry]) -> None:
        directories = [item for item in entries if item.entry_type == "directory"]
        for entry in sorted(directories, key=lambda item: item.relative_path.count("/"), reverse=True):
            parent, name = SnapshotBackend._open_parent(root_fd, entry.relative_path)
            descriptor = -1
            try:
                descriptor = os.open(name, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0), dir_fd=parent)
                os.fchmod(descriptor, entry.mode)
                os.utime(descriptor, ns=(entry.mtime_ns, entry.mtime_ns))
                os.fsync(descriptor)
            finally:
                if descriptor >= 0:
                    os.close(descriptor)
                os.close(parent)

    def _chmod_tree_read_only(self, root_fd: int) -> None:
        for name in sorted(os.listdir(root_fd)):
            state = os.stat(name, dir_fd=root_fd, follow_symlinks=False)
            if stat.S_ISDIR(state.st_mode):
                child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0), dir_fd=root_fd)
                try:
                    self._chmod_tree_read_only(child)
                    os.fchmod(child, 0o500)
                finally:
                    os.close(child)
            elif stat.S_ISREG(state.st_mode):
                descriptor = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=root_fd)
                try:
                    os.fchmod(descriptor, 0o400)
                finally:
                    os.close(descriptor)
            else:
                raise WorkspaceError("checkpoint finalization encountered an unsafe entry")

    def _payload_paths(
        self,
        root_fd: int,
        parent: PurePosixPath = PurePosixPath(),
        *,
        root_device: int | None = None,
    ) -> set[str]:
        if root_device is None:
            root_device = os.fstat(root_fd).st_dev
        paths: set[str] = set()
        for name in sorted(os.listdir(root_fd)):
            validate_path_component(name)
            relative = parent / name
            text = validate_relative_path(relative.as_posix())
            state = os.stat(name, dir_fd=root_fd, follow_symlinks=False)
            if state.st_dev != root_device:
                raise WorkspaceError("checkpoint payload crossed a mount boundary")
            if stat.S_ISLNK(state.st_mode) or not (
                stat.S_ISDIR(state.st_mode) or stat.S_ISREG(state.st_mode)
            ):
                raise WorkspaceError("checkpoint payload contains an unsafe entry")
            paths.add(text)
            if stat.S_ISDIR(state.st_mode):
                child = os.open(
                    name,
                    os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0),
                    dir_fd=root_fd,
                )
                try:
                    paths.update(
                        self._payload_paths(
                            child,
                            relative,
                            root_device=root_device,
                        )
                    )
                finally:
                    os.close(child)
        return paths


def workspace_exclusion(
    name: str,
    is_directory: bool,
    relative_parent: PurePosixPath,
) -> str | None:
    folded = name.casefold()
    if is_directory and folded in WORKSPACE_EXCLUDED_DIRECTORIES:
        return "git_metadata" if folded == ".git" and relative_parent == PurePosixPath() else "directory_policy"
    if is_directory:
        return None
    if folded == ".git" and relative_parent == PurePosixPath():
        return "git_metadata"
    if folded == ".env" or folded.startswith(".env."):
        return "file_policy"
    if folded in WORKSPACE_EXCLUDED_FILENAMES:
        return "file_policy"
    path = Path(name)
    if path.stem.casefold() in WORKSPACE_SECRET_STEMS:
        return "file_policy"
    if folded.startswith(("credential.", "credentials.", "secret.", "secrets.")):
        return "file_policy"
    if path.suffix.casefold() in WORKSPACE_EXCLUDED_SUFFIXES:
        return "file_policy"
    return None


def validate_path_component(name: str) -> str:
    if not isinstance(name, str):
        raise WorkspaceError("workspace path component is not text")
    try:
        encoded = name.encode("utf-8", errors="strict")
    except UnicodeEncodeError as exc:
        raise WorkspaceError("workspace projection rejects non-UTF-8 path") from exc
    if not name or name in {".", ".."} or b"/" in encoded or any(byte < 32 or byte == 127 for byte in encoded):
        raise WorkspaceError("workspace projection rejects unsafe path component")
    return name


def validate_relative_path(value: str, *, maximum: int = MAX_PATH_BYTES) -> str:
    if not isinstance(value, str) or not value or value.startswith("/") or "\\" in value:
        raise WorkspaceValidationError("workspace relative path is invalid")
    parts = PurePosixPath(value).parts
    if not parts or any(part in {"", ".", ".."} for part in parts):
        raise WorkspaceValidationError("workspace relative path is invalid")
    for part in parts:
        validate_path_component(part)
    if len(value.encode("utf-8")) > maximum:
        raise WorkspaceValidationError("workspace relative path exceeds its byte limit")
    return value


def tree_fingerprint(entries: tuple[ManifestEntry, ...]) -> str:
    payload = [item.to_dict() for item in sorted(entries, key=lambda item: item.relative_path)]
    return hashlib.sha256(TREE_FINGERPRINT_DOMAIN + canonical_json_bytes(payload)).hexdigest()


def _same_projected_tree(left: SnapshotManifest, right: SnapshotManifest) -> bool:
    """Compare projected content while ignoring source-only exclusion evidence."""

    return (
        left.entries == right.entries
        and left.tree_fingerprint == right.tree_fingerprint
        and left.projected_bytes == right.projected_bytes
        and left.file_count == right.file_count
        and left.directory_count == right.directory_count
    )


def manifest_from_dict(raw: Any) -> SnapshotManifest:
    if not isinstance(raw, dict) or set(raw) != {
        "directory_count",
        "entries",
        "exclusions",
        "file_count",
        "policy_version",
        "projected_bytes",
        "tree_fingerprint",
    }:
        raise WorkspaceError("checkpoint manifest fields are invalid")
    if raw["policy_version"] != WORKSPACE_POLICY_VERSION:
        raise WorkspaceError("checkpoint manifest policy is unsupported")
    try:
        entries = tuple(ManifestEntry(**item) for item in raw["entries"])
        exclusions = tuple(ExcludedEntry(**item) for item in raw["exclusions"])
        return SnapshotManifest(
            entries,
            exclusions,
            raw["tree_fingerprint"],
            raw["projected_bytes"],
            raw["file_count"],
            raw["directory_count"],
        )
    except (TypeError, KeyError, WorkspaceValidationError) as exc:
        raise WorkspaceError(f"checkpoint manifest is malformed: {exc}") from exc


def _read_bounded(descriptor: int, maximum: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = os.read(descriptor, min(1024 * 1024, maximum - total + 1))
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
        if total > maximum:
            raise WorkspaceError(f"file exceeds the {maximum}-byte limit")
    return b"".join(chunks)


def _write_all(descriptor: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(descriptor, view)
        if written <= 0:
            raise WorkspaceError("bounded workspace write made no progress")
        view = view[written:]


def _identity(value: os.stat_result) -> tuple[int, int, int]:
    return value.st_dev, value.st_ino, stat.S_IFMT(value.st_mode)


def _file_race_identity(value: os.stat_result) -> tuple[int, int, int, int, int]:
    return value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns


def _directory_race_identity(value: os.stat_result) -> tuple[int, int, int, int]:
    return value.st_dev, value.st_ino, value.st_mtime_ns, value.st_ctime_ns


def _is_sparse(value: os.stat_result) -> bool:
    blocks = getattr(value, "st_blocks", None)
    return bool(value.st_size and blocks is not None and blocks * 512 < value.st_size)


def _looks_binary(data: bytes) -> bool:
    if b"\x00" in data[:4096]:
        return True
    try:
        data.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        return True
    return False
