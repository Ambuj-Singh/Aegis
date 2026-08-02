from __future__ import annotations

from pathlib import Path

import pytest

from aegis.execution.diff import DiffGenerationError, generate_unified_diff
from aegis.execution.patch import apply_unified_patch, parse_unified_patch


def assert_exact_patch(
    path: str,
    operation: str,
    original: bytes | None,
    desired: bytes | None,
) -> str:
    patch = generate_unified_diff(path, operation, original, desired)
    parsed = parse_unified_patch(patch, path, operation)
    assert parsed.hunks
    assert apply_unified_patch(patch, path, operation, original) == (
        b"" if desired is None else desired
    )
    return patch


def test_deterministic_create_diff() -> None:
    patch = assert_exact_patch("new.py", "create", None, b"one\ntwo\n")
    assert patch == (
        "--- /dev/null\n"
        "+++ b/new.py\n"
        "@@ -0,0 +1,2 @@\n"
        "+one\n"
        "+two\n"
    )


def test_deterministic_replace_diff() -> None:
    patch = assert_exact_patch(
        "app.py",
        "modify",
        b"before\nkeep\n",
        b"after\nkeep\n",
    )
    assert patch == (
        "--- a/app.py\n"
        "+++ b/app.py\n"
        "@@ -1,2 +1,2 @@\n"
        "-before\n"
        "+after\n"
        " keep\n"
    )


def test_deterministic_delete_diff() -> None:
    patch = assert_exact_patch("old.py", "delete", b"one\ntwo\n", None)
    assert patch == (
        "--- a/old.py\n"
        "+++ /dev/null\n"
        "@@ -1,2 +0,0 @@\n"
        "-one\n"
        "-two\n"
    )


def test_calculator_diff_is_canonical_and_exact() -> None:
    original = (
        "def add(left: int, right: int) -> int:\n"
        "    return left + right\n"
    ).encode()
    desired = (
        "def add(left: int, right: int) -> int:\n"
        "    return left + right\n"
        "\n"
        "\n"
        "def subtract(left: int, right: int) -> int:\n"
        "    return left - right\n"
    ).encode()

    patch = assert_exact_patch("calculator.py", "modify", original, desired)

    assert patch == (
        "--- a/calculator.py\n"
        "+++ b/calculator.py\n"
        "@@ -1,2 +1,6 @@\n"
        " def add(left: int, right: int) -> int:\n"
        "     return left + right\n"
        "+\n"
        "+\n"
        "+def subtract(left: int, right: int) -> int:\n"
        "+    return left - right\n"
    )


def test_multiple_hunks_have_exact_coordinates_and_counts() -> None:
    original = "".join(f"line {number}\n" for number in range(1, 15)).encode()
    desired_lines = [f"line {number}\n" for number in range(1, 15)]
    desired_lines[0] = "first changed\n"
    desired_lines[-1] = "last changed\n"
    desired = "".join(desired_lines).encode()

    patch = assert_exact_patch("many.txt", "modify", original, desired)

    assert "@@ -1,4 +1,4 @@" in patch
    assert "@@ -11,4 +11,4 @@" in patch
    assert patch.count("@@ ") == 2


def test_blank_lines_trailing_blank_lines_and_unicode() -> None:
    desired = "alpha\n\nβeta 😀\n\n".encode("utf-8")
    patch = assert_exact_patch("unicode.txt", "create", None, desired)
    assert "+\n+βeta 😀\n+\n" in patch


@pytest.mark.parametrize(
    ("original", "desired"),
    [
        (b"old\nkeep\n", b"new\nkeep\n"),
        (b"old\r\nkeep\r\n", b"new\r\nkeep\r\n"),
        (b"old\rkeep\r", b"new\rkeep\r"),
    ],
)
def test_representable_line_endings_are_exact(
    original: bytes,
    desired: bytes,
) -> None:
    assert_exact_patch("lines.txt", "modify", original, desired)


def test_mixed_unchanged_line_endings_are_preserved() -> None:
    original = b"change\r\nlf stays\ncrlf stays\r\n"
    desired = b"changed\r\nlf stays\ncrlf stays\r\n"
    assert_exact_patch("mixed.txt", "modify", original, desired)


@pytest.mark.parametrize(
    ("original", "desired"),
    [
        (b"old", b"new"),
        (b"old\n", b"new"),
        (b"old", b"new\n"),
    ],
)
def test_final_newline_state_is_exact(original: bytes, desired: bytes) -> None:
    patch = assert_exact_patch("ending.txt", "modify", original, desired)
    if not original.endswith((b"\n", b"\r")) or not desired.endswith(
        (b"\n", b"\r")
    ):
        assert "\\ No newline at end of file" in patch


@pytest.mark.parametrize(
    ("operation", "original", "desired"),
    [
        ("create", None, b"created\r\n"),
        ("modify", b"old\n", b"new\r\n"),
        ("modify", b"old\r\n", b"new\n"),
    ],
)
def test_unrepresentable_newline_conversion_is_rejected(
    operation: str,
    original: bytes | None,
    desired: bytes,
) -> None:
    with pytest.raises(DiffGenerationError, match="cannot be represented exactly"):
        generate_unified_diff("lines.txt", operation, original, desired)


@pytest.mark.parametrize(
    ("operation", "original", "desired", "message"),
    [
        ("create", None, b"", "Empty-file creation"),
        ("delete", b"", None, "Empty-file deletion"),
        ("modify", b"same", b"same", "identical"),
    ],
)
def test_empty_and_unchanged_limitations_are_consistent(
    operation: str,
    original: bytes | None,
    desired: bytes | None,
    message: str,
) -> None:
    with pytest.raises(DiffGenerationError, match=message):
        generate_unified_diff("empty.txt", operation, original, desired)


def test_generation_is_deterministic_and_read_only(tmp_path: Path) -> None:
    source = tmp_path / "app.py"
    source.write_bytes(b"old\n")
    before = source.stat()

    first = generate_unified_diff("app.py", "modify", b"old\n", b"new\n")
    second = generate_unified_diff("app.py", "modify", b"old\n", b"new\n")

    after = source.stat()
    assert first == second
    assert source.read_bytes() == b"old\n"
    assert (before.st_mtime_ns, before.st_size) == (after.st_mtime_ns, after.st_size)
