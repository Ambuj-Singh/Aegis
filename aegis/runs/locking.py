"""Fail-closed POSIX advisory locking for run mutations."""

from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import stat
from typing import Iterator


class LockingUnavailableError(RuntimeError):
    """Required no-follow POSIX locking primitives are unavailable."""


def require_supported_platform() -> None:
    if os.name != "posix" or not hasattr(os, "O_NOFOLLOW"):
        raise LockingUnavailableError(
            "bounded run storage requires POSIX fcntl and O_NOFOLLOW support"
        )
    try:
        import fcntl  # noqa: F401
    except ImportError as exc:  # pragma: no cover - non-POSIX defensive path
        raise LockingUnavailableError(
            "bounded run storage requires POSIX fcntl locking"
        ) from exc


@contextmanager
def exclusive_lock(lock_directory: Path, filename: str) -> Iterator[None]:
    """Lock one regular no-follow file; callers create the directory."""

    require_supported_platform()
    import fcntl

    directory_fd = os.open(
        lock_directory,
        os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
    )
    file_fd = -1
    try:
        file_fd = os.open(
            filename,
            os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW,
            0o600,
            dir_fd=directory_fd,
        )
        information = os.fstat(file_fd)
        if not stat.S_ISREG(information.st_mode):
            raise LockingUnavailableError("run lock is not a regular file")
        if information.st_mode & 0o077:
            raise LockingUnavailableError("run lock permissions are not restrictive")
        fcntl.flock(file_fd, fcntl.LOCK_EX)
        yield
    finally:
        if file_fd >= 0:
            try:
                fcntl.flock(file_fd, fcntl.LOCK_UN)
            finally:
                os.close(file_fd)
        os.close(directory_fd)


@contextmanager
def existing_lock(
    lock_directory: Path,
    filename: str,
    *,
    shared: bool,
) -> Iterator[None]:
    """Open and lock an existing regular lock file without creating it."""

    require_supported_platform()
    import fcntl

    directory_fd = os.open(
        lock_directory,
        os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
    )
    file_fd = -1
    try:
        file_fd = os.open(
            filename,
            os.O_RDONLY | os.O_NOFOLLOW,
            dir_fd=directory_fd,
        )
        information = os.fstat(file_fd)
        if not stat.S_ISREG(information.st_mode):
            raise LockingUnavailableError("workspace lock is not a regular file")
        if information.st_mode & 0o077:
            raise LockingUnavailableError(
                "workspace lock permissions are not restrictive"
            )
        fcntl.flock(file_fd, fcntl.LOCK_SH if shared else fcntl.LOCK_EX)
        yield
    finally:
        if file_fd >= 0:
            try:
                fcntl.flock(file_fd, fcntl.LOCK_UN)
            finally:
                os.close(file_fd)
        os.close(directory_fd)
