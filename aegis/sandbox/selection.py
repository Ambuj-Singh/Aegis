"""Deterministic Aegis-owned test selection."""

from __future__ import annotations

import hashlib
from pathlib import PurePosixPath
import unicodedata

from aegis.runs.store import canonical_json_bytes
from .models import MAX_SELECTED_TEST_FILES, _relative


class TestSelectionError(ValueError):
    pass


TestSelectionError.__test__ = False


def select_python_tests(
    changed_paths: tuple[str, ...],
    available_paths: tuple[str, ...],
) -> tuple[tuple[str, ...], str]:
    """Select explicit repository-owned tests; the model supplies no selector."""

    available: set[str] = set()
    for value in available_paths:
        normalized = unicodedata.normalize("NFC", value)
        try:
            _relative(normalized, "available test path")
        except ValueError:
            continue
        available.add(normalized)
    selected: set[str] = set()
    for raw in changed_paths:
        path = unicodedata.normalize("NFC", raw)
        try:
            _relative(path, "changed path")
        except ValueError as exc:
            raise TestSelectionError("changed path is unsafe") from exc
        item = PurePosixPath(path)
        if _is_test(path) and path in available:
            selected.add(path)
        if item.suffix.casefold() == ".py":
            expected = f"test_{item.stem}.py"
            selected.update(
                candidate
                for candidate in available
                if candidate.startswith("tests/") and PurePosixPath(candidate).name == expected
            )
    ordered = tuple(sorted(selected, key=lambda value: value.encode("utf-8")))
    if not ordered:
        raise TestSelectionError("no deterministic behavioral tests are available")
    if len(ordered) > MAX_SELECTED_TEST_FILES:
        raise TestSelectionError("deterministic behavioral test selection exceeds its limit")
    digest = hashlib.sha256(
        b"AEGIS-PYTEST-SELECTION-V1\x00" + canonical_json_bytes(list(ordered))
    ).hexdigest()
    return ordered, digest


def _is_test(path: str) -> bool:
    candidate = PurePosixPath(path)
    return path.startswith("tests/") and (
        candidate.name.startswith("test_") or candidate.name.endswith("_test.py")
    ) and candidate.suffix.casefold() == ".py"
