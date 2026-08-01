import pytest

from aegis.execution.patch import PatchError, apply_unified_patch, parse_unified_patch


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
