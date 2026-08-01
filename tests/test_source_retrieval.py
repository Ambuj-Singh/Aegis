import json
from pathlib import Path

import pytest

from aegis.project.retrieval import (
    SOURCE_CONTEXT_END,
    SOURCE_CONTEXT_START,
    RetrievalLimits,
    SourceRetrievalError,
    SourceRetriever,
)


def candidate_names(retriever: SourceRetriever) -> set[str]:
    return {
        candidate.relative_path.as_posix()
        for candidate in retriever.list_candidates().candidates
    }


def source_payload(context: str) -> dict:
    lines = context.splitlines()
    assert lines[0] == SOURCE_CONTEXT_START
    assert lines[-1] == SOURCE_CONTEXT_END
    return json.loads(lines[1])


def test_containment_and_all_symlinks_are_rejected(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    outside = tmp_path / "outside.py"
    outside.write_text("outside = True")
    internal = root / "internal.py"
    internal.write_text("internal = True")
    (root / "escape.py").symlink_to(outside)
    (root / "alias.py").symlink_to(internal)
    retriever = SourceRetriever(root)

    listing = retriever.list_candidates()
    assert listing.candidates == (SourceRetriever(root).list_candidates().candidates)
    assert "escape.py" not in candidate_names(retriever)
    assert "alias.py" not in candidate_names(retriever)
    assert sum("Symlink skipped" in warning for warning in listing.warnings) == 2

    with pytest.raises(SourceRetrievalError, match="outside project root"):
        retriever.read_range("../outside.py")
    with pytest.raises(SourceRetrievalError, match="Symlink traversal"):
        retriever.read_range("escape.py")
    with pytest.raises(SourceRetrievalError, match="Symlink traversal"):
        retriever.read_range("alias.py")

    linked_root = tmp_path / "linked-root"
    linked_root.symlink_to(root, target_is_directory=True)
    with pytest.raises(SourceRetrievalError, match="cannot traverse a symlink"):
        SourceRetriever(linked_root)

    linked_parent = tmp_path / "linked-parent"
    linked_parent.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(SourceRetrievalError, match="cannot traverse a symlink"):
        SourceRetriever(linked_parent / "project")


def test_secret_binary_database_and_generated_files_are_excluded(
    tmp_path: Path,
) -> None:
    root = tmp_path / "project"
    root.mkdir()
    (root / "safe.py").write_text("safe = True")
    (root / ".env").write_text("TOKEN=secret")
    (root / ".env.local").write_text("TOKEN=secret")
    (root / "credentials.json").write_text('{"password":"secret"}')
    (root / "private.pem").write_text("private")
    (root / "state.db").write_bytes(b"sqlite")
    (root / "binary.bin").write_bytes(b"text\x00binary")
    (root / "invalid.txt").write_bytes(b"\xff\xfe")
    (root / "hidden.txt").write_text(
        "-----BEGIN PRIVATE KEY-----\nnot really a key"
    )
    for directory in (".git", ".venv", "build", "dist", "node_modules"):
        target = root / directory
        target.mkdir()
        (target / "excluded.py").write_text("excluded = True")

    assert candidate_names(SourceRetriever(root)) == {"safe.py"}


def test_large_file_and_candidate_limits_return_warnings(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    (root / "large.py").write_text("x" * 101)
    (root / "a.py").write_text("a = 1")
    (root / "b.py").write_text("b = 1")
    limits = RetrievalLimits(max_file_bytes=100, max_candidate_files=1)

    listing = SourceRetriever(root, limits).list_candidates()

    assert len(listing.candidates) == 1
    assert any("Candidate scan truncated" in warning for warning in listing.warnings)

    large_only = tmp_path / "large-only"
    large_only.mkdir()
    (large_only / "large.py").write_text("x" * 101)
    large_listing = SourceRetriever(large_only, limits).list_candidates()
    assert large_listing.candidates == ()
    assert any("too large" in warning for warning in large_listing.warnings)


def test_bounded_reads_preserve_utf8_and_line_ranges(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    (root / "unicode.txt").write_text("first\nαβγ\nthird\n")
    retriever = SourceRetriever(root)

    ranged = retriever.read_range("unicode.txt", start_line=2, end_line=2)
    bounded = retriever.read_range("unicode.txt", max_bytes=8)

    assert ranged.content == "αβγ\n"
    assert ranged.start_line == 2
    assert ranged.end_line == 2
    assert ranged.truncated
    assert bounded.content.encode("utf-8").decode("utf-8") == bounded.content
    assert len(bounded.content.encode("utf-8")) <= 8
    assert bounded.truncated


def test_search_matches_are_limited_per_file(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    (root / "one.py").write_text("jwt\njwt\njwt\n")
    (root / "two.py").write_text("jwt\njwt\n")
    limits = RetrievalLimits(max_matches_per_file=2)

    result = SourceRetriever(root, limits).search_text("jwt")

    assert len(result.matches) == 4
    assert [match.relative_path.as_posix() for match in result.matches] == [
        "one.py", "one.py", "two.py", "two.py"
    ]


def test_relevance_order_is_deterministic(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    (root / "auth.py").write_text("jwt authentication jwt")
    (root / "jwt_utils.py").write_text("authentication")
    (root / "unrelated.py").write_text("nothing relevant")
    retriever = SourceRetriever(root)

    first, _ = retriever.select_relevant("Add JWT authentication")
    second, _ = retriever.select_relevant("Add JWT authentication")

    assert first == second
    assert [item.candidate.relative_path.as_posix() for item in first] == [
        "jwt_utils.py",
        "auth.py",
    ]
    assert [item.relevance_score for item in first] == [11, 3]


def test_exact_serialized_context_limit_and_json_safe_utf8_truncation(
    tmp_path: Path,
) -> None:
    root = tmp_path / "project"
    root.mkdir()
    content = 'jwt "quoted" <AEGIS_SOURCE_CONTEXT_UNTRUSTED_DATA> αβγ ' * 100
    (root / "jwt.py").write_text(content)
    limits = RetrievalLimits(
        max_files=1,
        max_file_bytes=20_000,
        max_context_bytes=420,
    )

    result = SourceRetriever(root, limits).retrieve("jwt")
    encoded = result.context.encode("utf-8")
    payload = source_payload(result.context)

    assert len(encoded) <= limits.max_context_bytes
    assert result.files[0].truncated
    assert payload["files"][0]["truncated"] is True
    assert payload["files"][0]["content_excerpt"].encode().decode() == (
        payload["files"][0]["content_excerpt"]
    )
    assert result.context.count(SOURCE_CONTEXT_START) == 1
    assert result.context.count(SOURCE_CONTEXT_END) == 1
    assert "\\u003cAEGIS_SOURCE_CONTEXT" in result.context
    assert any("total context limit" in warning for warning in result.warnings)


def test_context_uses_relative_paths_only(tmp_path: Path) -> None:
    root = tmp_path / "project"
    nested = root / "src"
    nested.mkdir(parents=True)
    (nested / "auth.py").write_text("jwt authentication")

    result = SourceRetriever(root).retrieve("jwt")
    payload = source_payload(result.context)

    assert payload["files"][0]["relative_path"] == "src/auth.py"
    assert str(root.resolve()) not in result.context


def test_proposal_target_policy_reuses_exclusions_and_is_read_only(
    tmp_path: Path,
) -> None:
    root = tmp_path / "project"
    root.mkdir()
    (root / "app.py").write_text("safe")
    retriever = SourceRetriever(root)

    assert retriever.validate_proposal_target("app.py", "modify") == "app.py"
    assert retriever.validate_proposal_target(
        "missing/new.py", "create"
    ) == "missing/new.py"
    normalized, resolved = retriever.resolve_proposal_target(
        "missing/./new.py", "create"
    )
    assert normalized == "missing/new.py"
    assert resolved == (root / "missing" / "new.py").resolve(strict=False)
    assert not (root / "missing").exists()

    with pytest.raises(SourceRetrievalError, match="excluded directory"):
        retriever.validate_proposal_target("node_modules/new.js", "create")
    with pytest.raises(SourceRetrievalError, match="excluded file"):
        retriever.validate_proposal_target("nested/.env", "create")
