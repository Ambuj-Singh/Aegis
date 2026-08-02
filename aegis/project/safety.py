"""Reusable lexical path-safety primitives.

Projection and retrieval policies intentionally remain separate.  This module
only contains mechanics that both policies need.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import stat


def lexical_absolute(path: Path) -> Path:
    """Return an absolute lexical path without resolving symlinks."""

    return path if path.is_absolute() else Path.cwd() / path


def first_symlink_component(path: Path) -> Path | None:
    """Return the first symlink in an existing lexical ancestor chain."""

    lexical = lexical_absolute(path)
    current = Path(lexical.anchor)
    for part in lexical.parts[1:]:
        if part in {"", "."}:
            continue
        if part == "..":
            current = current.parent
            continue
        current = current / part
        try:
            information = current.lstat()
        except FileNotFoundError:
            break
        if stat.S_ISLNK(information.st_mode):
            return current
    return None


def reject_symlink_components(
    path: Path,
    error: Callable[[], Exception],
) -> None:
    """Reject a lexical path whose existing ancestors include a symlink."""

    if first_symlink_component(path) is not None:
        raise error()
