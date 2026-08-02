from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from aegis.project.scanner import LANGUAGE_BY_EXTENSION


SOURCE_CONTEXT_START = "<AEGIS_SOURCE_CONTEXT_UNTRUSTED_DATA>"
SOURCE_CONTEXT_END = "</AEGIS_SOURCE_CONTEXT_UNTRUSTED_DATA>"

DEFAULT_MAX_FILES = 5
DEFAULT_MAX_FILE_BYTES = 50_000
DEFAULT_MAX_CONTEXT_BYTES = 12_000
DEFAULT_MAX_MATCHES_PER_FILE = 20
DEFAULT_MAX_CANDIDATE_FILES = 1_000
BINARY_SAMPLE_BYTES = 4_096

EXCLUDED_DIRECTORIES = frozenset(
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
EXCLUDED_FILENAMES = frozenset(
    {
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
SECRET_STEMS = frozenset(
    {"credential", "credentials", "passwd", "password", "secret", "secrets"}
)
EXCLUDED_SUFFIXES = frozenset(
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
PRIVATE_KEY_MARKERS = (
    "-----BEGIN PRIVATE KEY-----",
    "-----BEGIN RSA PRIVATE KEY-----",
    "-----BEGIN DSA PRIVATE KEY-----",
    "-----BEGIN EC PRIVATE KEY-----",
    "-----BEGIN OPENSSH PRIVATE KEY-----",
)
STOP_WORDS = frozenset(
    {
        "a",
        "add",
        "an",
        "and",
        "for",
        "in",
        "of",
        "on",
        "the",
        "to",
        "with",
    }
)
FALLBACK_PRIORITY = {
    "pyproject.toml": 5,
    "package.json": 5,
    "requirements.txt": 5,
    "readme.md": 4,
    "main.py": 3,
    "app.py": 3,
    "index.ts": 3,
    "index.js": 3,
}


class SourceRetrievalError(RuntimeError):
    """Raised when a safe source retrieval operation cannot be completed."""


@dataclass(frozen=True, slots=True)
class RetrievalLimits:
    max_files: int = DEFAULT_MAX_FILES
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES
    max_context_bytes: int = DEFAULT_MAX_CONTEXT_BYTES
    max_matches_per_file: int = DEFAULT_MAX_MATCHES_PER_FILE
    max_candidate_files: int = DEFAULT_MAX_CANDIDATE_FILES

    def __post_init__(self) -> None:
        for name in (
            "max_files",
            "max_file_bytes",
            "max_context_bytes",
            "max_matches_per_file",
            "max_candidate_files",
        ):
            if getattr(self, name) < 1:
                raise ValueError(f"{name} must be a positive integer.")


@dataclass(frozen=True, slots=True)
class SourceCandidate:
    relative_path: Path
    language: str
    size_bytes: int


@dataclass(frozen=True, slots=True)
class CandidateListing:
    candidates: tuple[SourceCandidate, ...]
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SearchMatch:
    relative_path: Path
    line_number: int
    line: str


@dataclass(frozen=True, slots=True)
class SearchResult:
    matches: tuple[SearchMatch, ...]
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class BoundedFileRead:
    relative_path: Path
    language: str
    content: str
    start_line: int
    end_line: int
    truncated: bool


@dataclass(frozen=True, slots=True)
class ScoredCandidate:
    candidate: SourceCandidate
    relevance_score: int


@dataclass(frozen=True, slots=True)
class RetrievedSource:
    relative_path: Path
    language: str
    content_excerpt: str
    truncated: bool
    relevance_score: int


@dataclass(frozen=True, slots=True)
class SourceRetrievalResult:
    context: str
    files: tuple[RetrievedSource, ...]
    warnings: tuple[str, ...] = ()


class SourceRetriever:
    def __init__(
        self,
        project_root: str | Path,
        limits: RetrievalLimits | None = None,
    ) -> None:
        requested_root = Path(project_root).expanduser()
        self._reject_root_symlinks(requested_root)
        self.root = requested_root.resolve()
        if not self.root.exists():
            raise SourceRetrievalError(
                f"Project path does not exist: {self.root}"
            )
        if not self.root.is_dir():
            raise SourceRetrievalError(
                f"Project path is not a directory: {self.root}"
            )
        self.limits = limits or RetrievalLimits()

    @staticmethod
    def _reject_root_symlinks(requested_root: Path) -> None:
        lexical = (
            requested_root
            if requested_root.is_absolute()
            else Path.cwd() / requested_root
        )
        current = Path(lexical.anchor)
        for part in lexical.parts[1:]:
            if part in ("", "."):
                continue
            if part == "..":
                current = current.parent
                continue
            current = current / part
            if current.is_symlink():
                raise SourceRetrievalError(
                    f"Project root cannot traverse a symlink: {requested_root}"
                )

    def list_candidates(self) -> CandidateListing:
        candidates: list[SourceCandidate] = []
        warnings: list[str] = []
        limit_reached = self._walk_directory(
            self.root,
            candidates,
            warnings,
        )
        if limit_reached:
            warnings.append(
                "Candidate scan truncated at "
                f"{self.limits.max_candidate_files} files."
            )
        candidates.sort(key=lambda item: item.relative_path.as_posix())
        return CandidateListing(tuple(candidates), tuple(warnings))

    def search_text(self, query: str) -> SearchResult:
        normalized = query.casefold().strip()
        if not normalized:
            raise SourceRetrievalError("Search query cannot be empty.")

        listing = self.list_candidates()
        matches: list[SearchMatch] = []
        for candidate in listing.candidates:
            text = self._read_candidate_text(candidate)
            file_matches = 0
            for line_number, line in enumerate(text.splitlines(), start=1):
                if normalized not in line.casefold():
                    continue
                matches.append(
                    SearchMatch(candidate.relative_path, line_number, line)
                )
                file_matches += 1
                if file_matches >= self.limits.max_matches_per_file:
                    break
        return SearchResult(tuple(matches), listing.warnings)

    def read_range(
        self,
        relative_path: str | Path,
        start_line: int = 1,
        end_line: int | None = None,
        max_bytes: int | None = None,
    ) -> BoundedFileRead:
        if start_line < 1:
            raise SourceRetrievalError("start_line must be at least 1.")
        if end_line is not None and end_line < start_line:
            raise SourceRetrievalError("end_line must not precede start_line.")
        byte_limit = self.limits.max_file_bytes if max_bytes is None else max_bytes
        if byte_limit < 1:
            raise SourceRetrievalError("max_bytes must be a positive integer.")

        path, relative = self._resolve_requested_file(relative_path)
        candidate, text = self._inspect_allowed_file(path, relative)
        lines = text.splitlines(keepends=True)
        requested_end = len(lines) if end_line is None else min(end_line, len(lines))
        excerpt = "".join(lines[start_line - 1:requested_end])
        bounded, byte_truncated = self._truncate_utf8(excerpt, byte_limit)
        actual_lines = bounded.count("\n")
        if bounded and not bounded.endswith("\n"):
            actual_lines += 1
        actual_end = start_line + max(actual_lines - 1, 0)
        truncated = (
            start_line > 1
            or requested_end < len(lines)
            or byte_truncated
        )
        return BoundedFileRead(
            relative_path=candidate.relative_path,
            language=candidate.language,
            content=bounded,
            start_line=start_line,
            end_line=actual_end,
            truncated=truncated,
        )

    def validate_proposal_target(
        self,
        relative_path: str,
        operation: str,
    ) -> str:
        """Validate a proposed target without modifying or creating it."""
        normalized, _ = self.resolve_proposal_target(relative_path, operation)
        return normalized

    def resolve_proposal_target(
        self,
        relative_path: str,
        operation: str,
    ) -> tuple[str, Path]:
        """Resolve a proposal target after applying the retrieval policy."""
        if self.root.is_symlink() or not self.root.is_dir():
            raise SourceRetrievalError(
                "Resolved project root is no longer a safe directory."
            )
        normalized = self._normalize_proposal_path(relative_path)
        parts = PurePosixPath(normalized).parts
        if any(part.casefold() in EXCLUDED_DIRECTORIES for part in parts[:-1]):
            raise SourceRetrievalError(
                f"Proposal target uses an excluded directory: {normalized}"
            )
        if self._excluded_file_name(Path(parts[-1])):
            raise SourceRetrievalError(
                f"Proposal target is an excluded file: {normalized}"
            )

        lexical = self.root.joinpath(*parts)
        current = self.root
        for part in parts:
            current = current / part
            if current.is_symlink():
                raise SourceRetrievalError(
                    f"Symlink traversal is not allowed: {normalized}"
                )

        resolved = lexical.resolve(strict=False)
        try:
            resolved.relative_to(self.root)
        except ValueError as exc:
            raise SourceRetrievalError(
                f"Proposal target is outside project root: {normalized}"
            ) from exc

        parent = lexical.parent
        while parent != self.root and not parent.exists():
            parent = parent.parent
        if parent.exists() and not parent.is_dir():
            raise SourceRetrievalError(
                f"Proposal target parent is not a directory: {normalized}"
            )

        if operation == "create":
            if lexical.exists():
                raise SourceRetrievalError(
                    f"Create target already exists: {normalized}"
                )
        elif operation in {"modify", "delete"}:
            self.read_range(normalized)
        else:
            raise SourceRetrievalError(
                f"Unsupported proposal operation: {operation}"
            )
        return normalized, resolved

    @staticmethod
    def _normalize_proposal_path(relative_path: str) -> str:
        value = relative_path.strip()
        if (
            not value
            or "\\" in value
            or any(
                ord(character) < 32 or ord(character) == 127
                for character in value
            )
        ):
            raise SourceRetrievalError(
                "Proposal target must be a relative POSIX path."
            )
        raw_parts = value.split("/")
        if value.startswith("/") or any(part == ".." for part in raw_parts):
            raise SourceRetrievalError(
                f"Proposal target must remain inside the project: {relative_path}"
            )
        normalized = PurePosixPath(value).as_posix()
        if normalized in {"", "."}:
            raise SourceRetrievalError(
                "Proposal target must name a file."
            )
        return normalized

    def select_relevant(
        self,
        goal: str,
    ) -> tuple[tuple[ScoredCandidate, ...], tuple[str, ...]]:
        listing = self.list_candidates()
        tokens = self._goal_tokens(goal)
        scored: list[ScoredCandidate] = []

        for candidate in listing.candidates:
            path_text = candidate.relative_path.as_posix().casefold()
            content = self._read_candidate_text(candidate).casefold()
            path_score = sum(10 for token in tokens if token in path_text)
            occurrences = sum(content.count(token) for token in tokens)
            content_score = min(
                occurrences,
                self.limits.max_matches_per_file,
            )
            scored.append(
                ScoredCandidate(candidate, path_score + content_score)
            )

        if any(item.relevance_score > 0 for item in scored):
            scored = [item for item in scored if item.relevance_score > 0]
        else:
            scored = [
                ScoredCandidate(
                    item.candidate,
                    FALLBACK_PRIORITY.get(
                        item.candidate.relative_path.name.casefold(),
                        0,
                    ),
                )
                for item in scored
            ]

        scored.sort(
            key=lambda item: (
                -item.relevance_score,
                item.candidate.relative_path.as_posix(),
            )
        )
        return tuple(scored), listing.warnings

    def retrieve(self, goal: str) -> SourceRetrievalResult:
        scored, initial_warnings = self.select_relevant(goal)
        warnings = list(initial_warnings)
        selected = scored[:self.limits.max_files]
        if len(scored) > len(selected):
            warnings.append(
                f"Source selection truncated to {self.limits.max_files} files."
            )

        retrieved: list[RetrievedSource] = []
        empty_context = self._format_context(())
        if self._context_size(empty_context) > self.limits.max_context_bytes:
            raise SourceRetrievalError(
                "max_context_bytes is too small for the source context wrapper."
            )

        for scored_candidate in selected:
            read = self.read_range(scored_candidate.candidate.relative_path)
            source = RetrievedSource(
                relative_path=read.relative_path,
                language=read.language,
                content_excerpt=read.content,
                truncated=read.truncated,
                relevance_score=scored_candidate.relevance_score,
            )
            candidate_files = (*retrieved, source)
            if self._fits_context(candidate_files):
                retrieved.append(source)
                if source.truncated:
                    warnings.append(
                        f"Source excerpt truncated: {source.relative_path.as_posix()}"
                    )
                continue

            fitted = self._fit_source_excerpt(retrieved, source)
            if fitted is None:
                warnings.append(
                    "Source omitted because the context limit was reached: "
                    f"{source.relative_path.as_posix()}"
                )
            else:
                retrieved.append(fitted)
                warnings.append(
                    "Source excerpt truncated by the total context limit: "
                    f"{source.relative_path.as_posix()}"
                )
            break

        context = self._format_context(tuple(retrieved))
        if self._context_size(context) > self.limits.max_context_bytes:
            raise SourceRetrievalError("Serialized source context exceeds its limit.")
        return SourceRetrievalResult(
            context=context,
            files=tuple(retrieved),
            warnings=tuple(warnings),
        )

    def _walk_directory(
        self,
        directory: Path,
        candidates: list[SourceCandidate],
        warnings: list[str],
    ) -> bool:
        try:
            entries = sorted(directory.iterdir(), key=lambda path: path.name.casefold())
        except OSError as exc:
            warnings.append(f"Directory skipped because it cannot be read: {exc}")
            return False

        for entry in entries:
            relative = entry.relative_to(self.root)
            if entry.is_symlink():
                warnings.append(f"Symlink skipped: {relative.as_posix()}")
                continue
            if entry.is_dir():
                if entry.name.casefold() in EXCLUDED_DIRECTORIES:
                    continue
                if self._walk_directory(entry, candidates, warnings):
                    return True
                continue
            if not entry.is_file() or self._excluded_file_name(entry):
                continue
            if len(candidates) >= self.limits.max_candidate_files:
                return True
            try:
                candidate, _ = self._inspect_allowed_file(entry, relative)
            except SourceRetrievalError as exc:
                if "too large" in str(exc):
                    warnings.append(str(exc))
                continue
            candidates.append(candidate)
        return False

    def _resolve_requested_file(
        self,
        requested: str | Path,
    ) -> tuple[Path, Path]:
        value = Path(requested)
        lexical = value if value.is_absolute() else self.root / value
        try:
            relative_lexical = lexical.relative_to(self.root)
        except ValueError as exc:
            raise SourceRetrievalError(
                f"Source path is outside project root: {requested}"
            ) from exc

        current = self.root
        for part in relative_lexical.parts:
            current = current / part
            if current.is_symlink():
                raise SourceRetrievalError(
                    f"Symlink traversal is not allowed: {relative_lexical}"
                )

        resolved = lexical.resolve()
        try:
            relative = resolved.relative_to(self.root)
        except ValueError as exc:
            raise SourceRetrievalError(
                f"Source path is outside project root: {requested}"
            ) from exc
        if not resolved.exists():
            raise SourceRetrievalError(f"Source file does not exist: {relative}")
        if not resolved.is_file():
            raise SourceRetrievalError(f"Source path is not a file: {relative}")
        return resolved, relative

    def _inspect_allowed_file(
        self,
        path: Path,
        relative: Path,
    ) -> tuple[SourceCandidate, str]:
        resolved = path.resolve()
        try:
            resolved.relative_to(self.root)
        except ValueError as exc:
            raise SourceRetrievalError(
                f"Source path is outside project root: {relative}"
            ) from exc
        if path.is_symlink():
            raise SourceRetrievalError(
                f"Symlink traversal is not allowed: {relative}"
            )
        if self._excluded_file_name(path):
            raise SourceRetrievalError(f"Source file is excluded: {relative}")
        try:
            size = path.stat().st_size
        except OSError as exc:
            raise SourceRetrievalError(
                f"Unable to read source file '{relative}': {exc}"
            ) from exc
        if size > self.limits.max_file_bytes:
            raise SourceRetrievalError(
                f"Source file is too large and was skipped: {relative} "
                f"({size} > {self.limits.max_file_bytes} bytes)"
            )
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise SourceRetrievalError(
                f"Unable to read source file '{relative}': {exc}"
            ) from exc
        if b"\x00" in data[:BINARY_SAMPLE_BYTES]:
            raise SourceRetrievalError(f"Binary source file is excluded: {relative}")
        try:
            text = data.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise SourceRetrievalError(
                f"Non-UTF-8 source file is excluded: {relative}"
            ) from exc
        if any(marker in text for marker in PRIVATE_KEY_MARKERS):
            raise SourceRetrievalError(
                f"Private-key source file is excluded: {relative}"
            )
        language = LANGUAGE_BY_EXTENSION.get(path.suffix.casefold())
        if language is None:
            language = path.suffix.lstrip(".").upper() or "Text"
        return SourceCandidate(relative, language, size), text

    def _read_candidate_text(self, candidate: SourceCandidate) -> str:
        path, relative = self._resolve_requested_file(candidate.relative_path)
        _, text = self._inspect_allowed_file(path, relative)
        return text

    @staticmethod
    def _excluded_file_name(path: Path) -> bool:
        name = path.name.casefold()
        if name == ".env" or name.startswith(".env."):
            return True
        if name in EXCLUDED_FILENAMES:
            return True
        if path.stem.casefold() in SECRET_STEMS:
            return True
        if name.startswith(("credential.", "credentials.", "secret.", "secrets.")):
            return True
        return path.suffix.casefold() in EXCLUDED_SUFFIXES

    @staticmethod
    def _goal_tokens(goal: str) -> tuple[str, ...]:
        tokens = {
            token.casefold()
            for token in re.findall(r"[A-Za-z0-9_]+", goal)
            if len(token) > 1 and token.casefold() not in STOP_WORDS
        }
        return tuple(sorted(tokens))

    def _fit_source_excerpt(
        self,
        existing: list[RetrievedSource],
        source: RetrievedSource,
    ) -> RetrievedSource | None:
        content = source.content_excerpt
        low = 0
        high = len(content)
        best: RetrievedSource | None = None
        while low <= high:
            middle = (low + high) // 2
            candidate = RetrievedSource(
                relative_path=source.relative_path,
                language=source.language,
                content_excerpt=content[:middle],
                truncated=True,
                relevance_score=source.relevance_score,
            )
            if self._fits_context((*existing, candidate)):
                best = candidate
                low = middle + 1
            else:
                high = middle - 1
        return best

    def _fits_context(self, files: tuple[RetrievedSource, ...]) -> bool:
        return self._context_size(self._format_context(files)) <= (
            self.limits.max_context_bytes
        )

    @staticmethod
    def _format_context(files: tuple[RetrievedSource, ...]) -> str:
        payload = {
            "context_version": 1,
            "files": [
                {
                    "content_excerpt": source.content_excerpt,
                    "language": source.language,
                    "relative_path": source.relative_path.as_posix(),
                    "relevance_score": source.relevance_score,
                    "truncated": source.truncated,
                }
                for source in files
            ],
        }
        compact = json.dumps(
            payload,
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )
        compact = compact.replace("<", "\\u003c").replace(">", "\\u003e")
        return f"{SOURCE_CONTEXT_START}\n{compact}\n{SOURCE_CONTEXT_END}"

    @staticmethod
    def _context_size(context: str) -> int:
        return len(context.encode("utf-8"))

    @staticmethod
    def _truncate_utf8(text: str, max_bytes: int) -> tuple[str, bool]:
        encoded = text.encode("utf-8")
        if len(encoded) <= max_bytes:
            return text, False
        bounded = encoded[:max_bytes].decode("utf-8", errors="ignore")
        return bounded, True
