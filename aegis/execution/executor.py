from __future__ import annotations

import hashlib
import os
import re
import stat
import tempfile
from pathlib import Path

from aegis.agents.coder.models import (
    ExpectedFileState,
    PatchChange,
    PatchProposal,
)
from aegis.project.retrieval import SourceRetrievalError, SourceRetriever

from .models import (
    ExecutionPreview,
    ExecutionResult,
    FilePreimage,
    PreparedChange,
    RollbackOutcome,
)
from .patch import PatchError, apply_unified_patch


SHA256_PATTERN = re.compile(r"[0-9a-f]{64}")


class ExecutionError(RuntimeError):
    """Raised when an execution cannot safely begin."""


class PatchExecutor:
    def __init__(
        self,
        project_root: str | Path,
        *,
        retriever: SourceRetriever | None = None,
    ) -> None:
        self.retriever = retriever or SourceRetriever(project_root)
        self.root = self.retriever.root

    def preview(self, proposal: PatchProposal) -> ExecutionPreview:
        self._validate_proposal(proposal)
        prepared: list[PreparedChange] = []
        seen: set[str] = set()
        for change in proposal.changes:
            if not isinstance(change, PatchChange):
                raise ExecutionError("Validated proposal contains a malformed change.")
            normalized, target = self._resolve_change(change.path, change.operation)
            if normalized != change.path:
                raise ExecutionError(
                    f"Proposal target is not normalized: {change.path}"
                )
            if normalized in seen:
                raise ExecutionError(f"Duplicate proposal target: {normalized}")
            seen.add(normalized)
            expected = change.expected_state
            self._validate_expected_state(expected, target, change.operation)
            preimage = self._capture_preimage(target, change.operation)
            self._compare_expected(expected, preimage, normalized)
            try:
                output = apply_unified_patch(
                    change.patch,
                    normalized,
                    change.operation,
                    None if preimage is None else preimage.data,
                )
            except PatchError as exc:
                raise ExecutionError(
                    f"Invalid patch for '{normalized}': {exc}"
                ) from exc
            prepared.append(
                PreparedChange(
                    change=change,
                    target=target,
                    preimage=preimage,
                    output=None if change.operation == "delete" else output,
                )
            )
        return ExecutionPreview(proposal, self.root, tuple(prepared))

    def apply(self, proposal: PatchProposal) -> ExecutionResult:
        preview = self.preview(proposal)
        staged: dict[str, Path] = {}
        applied: list[PreparedChange] = []
        created_directories: list[Path] = []
        warnings: list[str] = []

        try:
            for prepared in preview.changes:
                if prepared.output is None:
                    continue
                staged[prepared.change.path] = self._stage_output(prepared)

            self._verify_preview(preview)

            for prepared in preview.changes:
                if prepared.output is None:
                    continue
                self._verify_prepared_change(prepared)
                self._ensure_parent_directories(
                    prepared.target.parent,
                    created_directories,
                )
                self._verify_prepared_change(prepared)
                staged_path = staged[prepared.change.path]
                self._verify_staged_output(staged_path, prepared.output)
                if prepared.change.operation == "create":
                    self._install_created(staged_path, prepared.target)
                else:
                    self._replace_target(staged_path, prepared.target)
                applied.append(prepared)
                self._fsync_directory(prepared.target.parent, warnings)

            for prepared in preview.changes:
                if prepared.change.operation != "delete":
                    continue
                self._verify_prepared_change(prepared)
                self._unlink_target(prepared.target)
                applied.append(prepared)
                self._fsync_directory(prepared.target.parent, warnings)
            cleanup_errors = self._cleanup_staged(staged.values())
            if cleanup_errors:
                raise ExecutionError("; ".join(cleanup_errors))
        except Exception as exc:
            rollback = self._rollback(applied, created_directories)
            cleanup_errors = self._cleanup_staged(staged.values())
            if cleanup_errors:
                rollback = RollbackOutcome(
                    True,
                    False,
                    (*rollback.errors, *cleanup_errors),
                )
            return ExecutionResult(
                status="failed",
                warnings=tuple(warnings),
                rollback=rollback,
                error=str(exc),
            )
        self._remove_empty_created_directories(created_directories)
        return ExecutionResult(
            status="applied",
            created_files=preview.created_files,
            modified_files=preview.modified_files,
            deleted_files=preview.deleted_files,
            warnings=tuple(warnings),
        )

    @staticmethod
    def _validate_proposal(proposal: PatchProposal) -> None:
        if not isinstance(proposal, PatchProposal):
            raise ExecutionError("Executor requires a validated PatchProposal.")
        if proposal.validation_version != 1:
            raise ExecutionError(
                "Proposal is missing a supported validation marker."
            )
        if not proposal.changes:
            raise ExecutionError("Validated proposal contains no changes.")

    def _resolve_change(self, path: str, operation: str) -> tuple[str, Path]:
        try:
            return self.retriever.resolve_proposal_target(path, operation)
        except SourceRetrievalError as exc:
            raise ExecutionError(f"Unsafe proposal target '{path}': {exc}") from exc

    def _validate_expected_state(
        self,
        expected: ExpectedFileState | None,
        target: Path,
        operation: str,
    ) -> None:
        if not isinstance(expected, ExpectedFileState):
            raise ExecutionError("Proposal target snapshot is missing or malformed.")
        if (
            not isinstance(expected.resolved_path, Path)
            or not isinstance(expected.exists, bool)
        ):
            raise ExecutionError("Proposal target snapshot is missing or malformed.")
        if expected.resolved_path != target:
            raise ExecutionError("Proposal target snapshot resolves to another path.")
        if operation == "create":
            if (
                expected.exists
                or expected.file_type != "absent"
                or any(
                    value is not None
                    for value in (
                        expected.size,
                        expected.mtime_ns,
                        expected.sha256,
                        expected.device,
                        expected.inode,
                    )
                )
            ):
                raise ExecutionError("Create snapshot is malformed or inconsistent.")
            return
        if (
            not expected.exists
            or expected.file_type != "regular"
            or not isinstance(expected.size, int)
            or expected.size < 0
            or not isinstance(expected.mtime_ns, int)
            or not isinstance(expected.device, int)
            or not isinstance(expected.inode, int)
            or not isinstance(expected.sha256, str)
            or SHA256_PATTERN.fullmatch(expected.sha256) is None
        ):
            raise ExecutionError("File snapshot is malformed or inconsistent.")

    def _capture_preimage(
        self,
        target: Path,
        operation: str,
    ) -> FilePreimage | None:
        if operation == "create":
            if os.path.lexists(target):
                raise ExecutionError(f"Create target now exists: {target.name}")
            return None
        descriptor = -1
        try:
            descriptor = os.open(
                target,
                os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
            )
            before = os.fstat(descriptor)
            if not stat.S_ISREG(before.st_mode):
                raise ExecutionError(f"Target is not a regular file: {target.name}")
            with os.fdopen(descriptor, "rb", closefd=False) as stream:
                data = stream.read()
            data.decode("utf-8", errors="strict")
            after = os.fstat(descriptor)
            lexical_after = target.lstat()
        except UnicodeDecodeError as exc:
            raise ExecutionError(f"Target is not strict UTF-8: {target.name}") from exc
        except OSError as exc:
            raise ExecutionError(f"Unable to read target '{target.name}': {exc}") from exc
        finally:
            if descriptor >= 0:
                os.close(descriptor)
        before_identity = (
            before.st_dev,
            before.st_ino,
            before.st_size,
            before.st_mtime_ns,
        )
        after_identity = (
            after.st_dev,
            after.st_ino,
            after.st_size,
            after.st_mtime_ns,
        )
        lexical_identity = (
            lexical_after.st_dev,
            lexical_after.st_ino,
            lexical_after.st_size,
            lexical_after.st_mtime_ns,
        )
        if (
            before_identity != after_identity
            or after_identity != lexical_identity
            or not stat.S_ISREG(lexical_after.st_mode)
            or len(data) != after.st_size
        ):
            raise ExecutionError(f"Target changed while being read: {target.name}")
        state = ExpectedFileState(
            target,
            True,
            "regular",
            after.st_size,
            after.st_mtime_ns,
            hashlib.sha256(data).hexdigest(),
            after.st_dev,
            after.st_ino,
        )
        return FilePreimage(
            data,
            stat.S_IMODE(after.st_mode),
            before.st_atime_ns,
            after.st_mtime_ns,
            state,
        )

    @staticmethod
    def _compare_expected(
        expected: ExpectedFileState,
        current: FilePreimage | None,
        path: str,
    ) -> None:
        state = ExpectedFileState(
            expected.resolved_path,
            False,
            "absent",
        ) if current is None else current.state
        if state != expected:
            raise ExecutionError(f"Proposal target is stale: {path}")

    def _verify_preview(self, preview: ExecutionPreview) -> None:
        for prepared in preview.changes:
            self._verify_prepared_change(prepared)

    def _verify_prepared_change(self, prepared: PreparedChange) -> None:
        normalized, target = self._resolve_change(
            prepared.change.path,
            prepared.change.operation,
        )
        if normalized != prepared.change.path or target != prepared.target:
            raise ExecutionError(
                f"Proposal target changed resolution: {prepared.change.path}"
            )
        current = self._capture_preimage(target, prepared.change.operation)
        expected = prepared.change.expected_state
        if expected is None:
            raise ExecutionError("Proposal target snapshot disappeared.")
        self._compare_expected(expected, current, prepared.change.path)

    def _stage_output(self, prepared: PreparedChange) -> Path:
        if prepared.output is None:
            raise ExecutionError("Cannot stage a delete payload.")
        staging_parent = self._nearest_existing_directory(prepared.target.parent)
        descriptor, raw_path = tempfile.mkstemp(
            prefix=".aegis-executor-",
            suffix=".tmp",
            dir=staging_parent,
        )
        staged = Path(raw_path)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(prepared.output)
                stream.flush()
                os.fsync(stream.fileno())
            mode = 0o644 if prepared.preimage is None else prepared.preimage.mode
            os.chmod(staged, mode, follow_symlinks=False)
            return staged
        except Exception:
            try:
                staged.unlink(missing_ok=True)
            finally:
                raise

    def _nearest_existing_directory(self, directory: Path) -> Path:
        current = directory
        while not current.exists():
            if current == self.root:
                break
            current = current.parent
        if current.is_symlink() or not current.is_dir():
            raise ExecutionError(f"Unsafe staging directory: {current}")
        try:
            current.resolve().relative_to(self.root)
        except ValueError as exc:
            raise ExecutionError("Staging directory is outside project root.") from exc
        return current

    def _ensure_parent_directories(
        self,
        directory: Path,
        created: list[Path],
    ) -> None:
        relative = directory.relative_to(self.root)
        current = self.root
        for part in relative.parts:
            current = current / part
            if os.path.lexists(current):
                if current.is_symlink() or not current.is_dir():
                    raise ExecutionError(f"Unsafe target parent: {current}")
                continue
            try:
                current.mkdir()
                created.append(current)
            except FileExistsError:
                if current.is_symlink() or not current.is_dir():
                    raise ExecutionError(f"Target parent changed: {current}")

    @staticmethod
    def _replace_target(staged: Path, target: Path) -> None:
        os.replace(staged, target)

    @staticmethod
    def _install_created(staged: Path, target: Path) -> None:
        os.link(staged, target, follow_symlinks=False)
        staged.unlink()

    @staticmethod
    def _unlink_target(target: Path) -> None:
        target.unlink()

    @staticmethod
    def _verify_staged_output(staged: Path, expected: bytes) -> None:
        descriptor = -1
        try:
            descriptor = os.open(
                staged,
                os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
            )
            state = os.fstat(descriptor)
            if not stat.S_ISREG(state.st_mode):
                raise ExecutionError("Executor staging artifact is not a regular file.")
            with os.fdopen(descriptor, "rb", closefd=False) as stream:
                data = stream.read()
            lexical = staged.lstat()
        except OSError as exc:
            raise ExecutionError(f"Unable to verify staged output: {exc}") from exc
        finally:
            if descriptor >= 0:
                os.close(descriptor)
        if (
            not stat.S_ISREG(lexical.st_mode)
            or (state.st_dev, state.st_ino) != (lexical.st_dev, lexical.st_ino)
            or data != expected
        ):
            raise ExecutionError("Executor staging artifact changed unexpectedly.")

    def _rollback(
        self,
        applied: list[PreparedChange],
        created_directories: list[Path],
    ) -> RollbackOutcome:
        errors: list[str] = []
        for prepared in reversed(applied):
            try:
                if prepared.change.operation == "create":
                    if os.path.lexists(prepared.target):
                        self._validate_rollback_parent(prepared.target.parent)
                        prepared.target.unlink()
                    continue
                if prepared.preimage is None:
                    raise ExecutionError("Rollback preimage is missing.")
                self._restore_preimage(prepared.target, prepared.preimage)
            except Exception as exc:
                errors.append(f"{prepared.change.path}: {exc}")
        self._remove_empty_created_directories(created_directories, errors)
        return RollbackOutcome(True, not errors, tuple(errors))

    def _restore_preimage(self, target: Path, preimage: FilePreimage) -> None:
        self._validate_rollback_parent(target.parent)
        descriptor, raw_path = tempfile.mkstemp(
            prefix=".aegis-executor-rollback-",
            suffix=".tmp",
            dir=target.parent,
        )
        temporary = Path(raw_path)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(preimage.data)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(temporary, preimage.mode, follow_symlinks=False)
            os.replace(temporary, target)
            os.utime(
                target,
                ns=(preimage.atime_ns, preimage.mtime_ns),
                follow_symlinks=False,
            )
        finally:
            temporary.unlink(missing_ok=True)

    def _validate_rollback_parent(self, directory: Path) -> None:
        if self.root.is_symlink() or not self.root.is_dir():
            raise ExecutionError("Resolved project root is no longer safe.")
        try:
            relative = directory.relative_to(self.root)
        except ValueError as exc:
            raise ExecutionError("Rollback parent is outside project root.") from exc
        current = self.root
        for part in relative.parts:
            current = current / part
            if current.is_symlink() or not current.is_dir():
                raise ExecutionError(f"Unsafe rollback parent: {current}")
        try:
            current.resolve().relative_to(self.root)
        except ValueError as exc:
            raise ExecutionError("Rollback parent escaped project root.") from exc

    @staticmethod
    def _cleanup_staged(paths) -> tuple[str, ...]:
        errors: list[str] = []
        for path in paths:
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                errors.append(f"Unable to remove executor artifact '{path}': {exc}")
        return tuple(errors)

    def _remove_empty_created_directories(
        self,
        directories: list[Path],
        errors: list[str] | None = None,
    ) -> None:
        for directory in reversed(directories):
            try:
                directory.rmdir()
            except OSError as exc:
                if errors is not None and directory.exists():
                    errors.append(f"{directory}: {exc}")

    @staticmethod
    def _fsync_directory(directory: Path, warnings: list[str]) -> None:
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
        try:
            descriptor = os.open(directory, flags)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        except OSError as exc:
            warnings.append(f"Directory fsync unavailable for {directory.name}: {exc}")
