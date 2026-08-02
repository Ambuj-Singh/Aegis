import pytest

from aegis.execution.patch import (
    HunkCountMismatchError,
    PatchError,
    apply_unified_patch,
    canonicalize_unified_diff_hunk_counts,
    parse_unified_patch,
)


def test_valid_create_modify_and_delete_patches() -> None:
    created = apply_unified_patch(
        "--- /dev/null\n+++ b/new.py\n@@ -0,0 +1 @@\n+value = 1",
        "new.py",
        "create",
        None,
    )
    modified = apply_unified_patch(
        "--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-old\n+new",
        "app.py",
        "modify",
        b"old\n",
    )
    deleted = apply_unified_patch(
        "--- a/app.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-old",
        "app.py",
        "delete",
        b"old\n",
    )
    assert created == b"value = 1\n"
    assert modified == b"new\n"
    assert deleted == b""


@pytest.mark.parametrize(
    "patch",
    [
        "not a patch",
        "--- a/app.py\n+++ b/app.py",
        "--- a/app.py\n+++ b/app.py\n@@ malformed @@\n-old\n+new",
        "--- a/app.py\n+++ b/app.py\n@@ -1,2 +1 @@\n-old\n+new",
        (
            "--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-old\n+new\n"
            "--- a/other.py\n+++ b/other.py"
        ),
    ],
)
def test_malformed_and_multifile_patches_are_rejected(patch: str) -> None:
    with pytest.raises(PatchError):
        parse_unified_patch(patch, "app.py", "modify")


def test_wrong_headers_are_rejected() -> None:
    patch = "--- a/other.py\n+++ b/other.py\n@@ -1 +1 @@\n-old\n+new"
    with pytest.raises(PatchError, match="headers do not exactly match"):
        parse_unified_patch(patch, "app.py", "modify")


def test_context_mismatch_and_partial_hunks_are_rejected() -> None:
    mismatch = "--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-wrong\n+new"
    partial = (
        "--- a/app.py\n+++ b/app.py\n@@ -1,2 +1,2 @@\n one\n-missing\n+new"
    )
    with pytest.raises(PatchError, match="context does not match"):
        apply_unified_patch(mismatch, "app.py", "modify", b"old\n")
    with pytest.raises(PatchError, match="partially applicable"):
        apply_unified_patch(partial, "app.py", "modify", b"one\n")


def test_overlapping_and_ambiguous_hunks_are_rejected() -> None:
    overlapping = (
        "--- a/app.py\n+++ b/app.py\n"
        "@@ -1 +1 @@\n-one\n+ONE\n"
        "@@ -1 +1 @@\n-one\n+again"
    )
    ambiguous = (
        "--- a/app.py\n+++ b/app.py\n"
        "@@ -1 +2 @@\n-one\n+ONE"
    )
    with pytest.raises(PatchError, match="overlaps"):
        apply_unified_patch(overlapping, "app.py", "modify", b"one\n")
    with pytest.raises(PatchError, match="ambiguous"):
        apply_unified_patch(ambiguous, "app.py", "modify", b"one\n")


@pytest.mark.parametrize(
    "patch",
    [
        (
            "--- a/app.py\n+++ b/app.py\n"
            "@@ -1,2 +1,2 @@\n-one\n+ONE\n two\n"
            "@@ -2 +2 @@\n-two\n+TWO"
        ),
        (
            "--- a/app.py\n+++ b/app.py\n"
            "@@ -3 +3 @@\n-three\n+THREE\n"
            "@@ -1 +1 @@\n-one\n+ONE"
        ),
    ],
    ids=["overlapping", "out-of-order"],
)
def test_parser_rejects_overlapping_and_out_of_order_hunks(patch: str) -> None:
    with pytest.raises(PatchError, match="overlaps or is out of order"):
        parse_unified_patch(patch, "app.py", "modify")


def test_newline_style_and_missing_final_newline_are_preserved() -> None:
    crlf_patch = (
        "--- a/app.py\n+++ b/app.py\n@@ -1,2 +1,3 @@\n one\n+middle\n two"
    )
    no_newline_patch = (
        "--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n"
        "-old\n\\ No newline at end of file\n"
        "+new\n\\ No newline at end of file"
    )
    assert apply_unified_patch(
        crlf_patch, "app.py", "modify", b"one\r\ntwo\r\n"
    ) == b"one\r\nmiddle\r\ntwo\r\n"
    assert apply_unified_patch(
        no_newline_patch, "app.py", "modify", b"old"
    ) == b"new"


def test_hunk_count_mismatch_has_a_dedicated_error_type() -> None:
    patch = "--- a/app.py\n+++ b/app.py\n@@ -1,9 +1,9 @@\n-old\n+new"
    with pytest.raises(
        HunkCountMismatchError,
        match="Hunk line counts do not match its header",
    ):
        parse_unified_patch(patch, "app.py", "modify")


def test_canonicalizer_corrects_exact_calculator_patch_counts_only() -> None:
    patch = (
        "--- a/calculator.py\n"
        "+++ b/calculator.py\n"
        "@@ -1,3 +1,6 @@\n"
        " def add(left: int, right: int) -> int:\n"
        "     return left + right\n"
        "- \n"
        "+def subtract(left: int, right: int) -> int:\n"
        "+    return left - right"
    )
    expected = patch.replace("@@ -1,3 +1,6 @@", "@@ -1,3 +1,4 @@")

    canonical = canonicalize_unified_diff_hunk_counts(
        patch,
        "calculator.py",
        "modify",
    )

    assert canonical == expected
    assert canonical.encode("utf-8") == expected.encode("utf-8")
    parse_unified_patch(canonical, "calculator.py", "modify")


@pytest.mark.parametrize(
    ("operation", "path", "patch", "expected_header"),
    [
        (
            "create",
            "new.py",
            "--- /dev/null\n+++ b/new.py\n@@ -0,0 +1,9 @@\n+one\n+two",
            "@@ -0,0 +1,2 @@",
        ),
        (
            "modify",
            "app.py",
            "--- a/app.py\n+++ b/app.py\n@@ -1,9 +1,9 @@\n-old\n+new",
            "@@ -1,1 +1,1 @@",
        ),
        (
            "delete",
            "app.py",
            "--- a/app.py\n+++ /dev/null\n@@ -1,9 +0,0 @@\n-one\n-two",
            "@@ -1,2 +0,0 @@",
        ),
    ],
)
def test_canonicalizer_handles_create_modify_and_delete_zero_line_ranges(
    operation: str,
    path: str,
    patch: str,
    expected_header: str,
) -> None:
    canonical = canonicalize_unified_diff_hunk_counts(patch, path, operation)
    assert canonical.splitlines()[2] == expected_header
    assert canonical.splitlines()[3:] == patch.splitlines()[3:]
    parse_unified_patch(canonical, path, operation)


def test_canonicalizer_handles_multiple_hunks_suffixes_and_line_endings() -> None:
    patch = (
        "--- a/app.py\r\n"
        "+++ b/app.py\r\n"
        "@@ -1,99 +1,88 @@ first suffix\r\n"
        "-one\r\n"
        "+ONE\r\n"
        "@@ -4 +4 @@ second suffix\r\n"
        "-four\r\n"
        "+FOUR\r\n"
    )
    expected = patch.replace(
        "@@ -1,99 +1,88 @@",
        "@@ -1,1 +1,1 @@",
    ).replace(
        "@@ -4 +4 @@",
        "@@ -4,1 +4,1 @@",
    )

    canonical = canonicalize_unified_diff_hunk_counts(patch, "app.py", "modify")

    assert canonical == expected
    assert canonical.count("\r\n") == patch.count("\r\n")
    parse_unified_patch(canonical, "app.py", "modify")


def test_canonicalizer_ignores_and_preserves_no_newline_markers() -> None:
    patch = (
        "--- a/app.py\n+++ b/app.py\n@@ -1,9 +1,9 @@\n"
        "-old\n\\ No newline at end of file\n"
        "+new\n\\ No newline at end of file"
    )
    canonical = canonicalize_unified_diff_hunk_counts(patch, "app.py", "modify")

    assert canonical == patch.replace("@@ -1,9 +1,9 @@", "@@ -1,1 +1,1 @@")
    assert canonical.count("\\ No newline at end of file") == 2
    parse_unified_patch(canonical, "app.py", "modify")


@pytest.mark.parametrize(
    "patch",
    [
        "not a patch",
        "--- a/app.py\n+++ b/other.py\n@@ -1,9 +1,9 @@\n-old\n+new",
        (
            "--- a/app.py\n+++ b/app.py\n@@ -1,9 +1,9 @@\n-old\n+new\n"
            "--- a/other.py\n+++ b/other.py\n@@ -1 +1 @@\n-old\n+new"
        ),
        "--- a/app.py\n+++ b/app.py\n@@ malformed @@\n-old\n+new",
        "--- a/app.py\n+++ b/app.py\n@@ -0,1 +1,9 @@\n-old\n+new",
        "--- a/app.py\n+++ b/app.py\n@@ -1,9 +1,9 @@\n!bad",
        (
            "--- a/app.py\n+++ b/app.py\n@@ -1,9 +1,9 @@\n"
            "\\ No newline at end of file\n-old\n+new"
        ),
        (
            "--- a/app.py\n+++ b/app.py\n"
            "@@ -1,9 +1,9 @@\n-one\n+ONE\n"
            "@@ -1,9 +1,9 @@\n-one\n+again"
        ),
        (
            "--- a/app.py\n+++ b/app.py\n"
            "@@ -3,9 +3,9 @@\n-three\n+THREE\n"
            "@@ -1,9 +1,9 @@\n-one\n+ONE"
        ),
        (
            "--- a/app.py\n+++ b/app.py\n@@ -1,9 +1,9 @@\n-old\n+new\n"
            "unexpected content"
        ),
    ],
    ids=[
        "missing-headers",
        "wrong-target",
        "multi-file-after-mismatch",
        "malformed-hunk-header",
        "invalid-start",
        "invalid-prefix",
        "malformed-marker",
        "overlap-after-mismatch",
        "out-of-order-after-mismatch",
        "unexpected-content",
    ],
)
def test_non_count_defects_never_produce_canonicalized_output(patch: str) -> None:
    with pytest.raises(PatchError):
        canonicalize_unified_diff_hunk_counts(patch, "app.py", "modify")


def test_canonicalizer_rejects_a_patch_without_count_mismatches() -> None:
    patch = "--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-old\n+new"
    with pytest.raises(PatchError, match="does not contain a hunk count mismatch"):
        canonicalize_unified_diff_hunk_counts(patch, "app.py", "modify")
