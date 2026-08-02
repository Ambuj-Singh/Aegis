from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from aegis import config
from aegis.project.indexer import IndexedProjectRecord
from aegis.project.models import ProjectInfo
from aegis.project.scanner import ProjectScanner


CONTEXT_START = "<AEGIS_PROJECT_CONTEXT_UNTRUSTED_DATA>"
CONTEXT_END = "</AEGIS_PROJECT_CONTEXT_UNTRUSTED_DATA>"


class ProjectContextError(RuntimeError):
    """Raised when a project selector cannot produce safe context."""


@dataclass(frozen=True, slots=True)
class ProjectContextResult:
    context: str
    project_root: Path
    warnings: tuple[str, ...] = ()
    indexed_project_id: int | None = None


class ProjectContextResolver:
    def __init__(
        self,
        database_path: str | Path | None = None,
        scanner: ProjectScanner | None = None,
    ) -> None:
        configured_path = (
            config.PROJECT_INDEX_DATABASE_PATH
            if database_path is None
            else database_path
        )
        self.database_path = Path(configured_path).expanduser().resolve()
        self.scanner = scanner or ProjectScanner()

    def resolve(self, selector: str) -> ProjectContextResult:
        value = selector.strip()
        if not value:
            raise ProjectContextError("Project selector cannot be empty.")

        records = self._read_indexed_projects()

        if value.isdigit():
            matches = [record for record in records if record.id == int(value)]
            if not matches:
                raise ProjectContextError(
                    f"Indexed project not found: {value}"
                )
            return self._from_indexed(matches[0])

        resolved_path = self._resolve_path(value)
        root_matches = [
            record
            for record in records
            if self._normalized_root(record.root) == resolved_path
        ]
        name_matches = [
            record
            for record in records
            if record.name.casefold() == value.casefold()
        ]
        indexed_matches = self._unique_records(root_matches + name_matches)

        if resolved_path.exists():
            if not resolved_path.is_dir():
                raise ProjectContextError(
                    f"Project path is not a directory: {resolved_path}"
                )

            matching_root_ids = {record.id for record in root_matches}
            conflicting = [
                record
                for record in indexed_matches
                if record.id not in matching_root_ids
            ]
            if conflicting:
                self._raise_ambiguous(value, indexed_matches, direct_path=True)

            if root_matches:
                return self._from_indexed(root_matches[0])

            return self._from_direct_path(resolved_path)

        if len(indexed_matches) > 1:
            self._raise_ambiguous(value, indexed_matches)

        if indexed_matches:
            return self._from_indexed(indexed_matches[0])

        if self._looks_like_path(value):
            raise ProjectContextError(
                f"Project path does not exist: {resolved_path}"
            )

        raise ProjectContextError(f"Indexed project not found: {value}")

    def _read_indexed_projects(self) -> list[IndexedProjectRecord]:
        if not self.database_path.exists():
            return []

        uri = f"{self.database_path.as_uri()}?mode=ro"
        try:
            with sqlite3.connect(uri, uri=True) as connection:
                connection.row_factory = sqlite3.Row
                rows = connection.execute(
                    "SELECT * FROM indexed_projects ORDER BY id"
                ).fetchall()
        except sqlite3.Error as exc:
            raise ProjectContextError(
                f"Unable to read project index: {exc}"
            ) from exc

        try:
            return [self._to_record(row) for row in rows]
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ProjectContextError(
                f"Invalid project-index metadata: {exc}"
            ) from exc

    def _from_indexed(
        self,
        record: IndexedProjectRecord,
    ) -> ProjectContextResult:
        warnings: tuple[str, ...] = ()
        live_project: ProjectInfo | None

        try:
            live_project = self.scanner.scan(record.root)
        except (OSError, ValueError) as exc:
            live_project = None
            warnings = (
                f"Live scan unavailable for indexed project {record.id}: {exc}",
            )

        payload = {
            "context_version": 1,
            "live_scan": self._live_metadata(live_project),
            "persisted_metadata": self._persisted_metadata(record),
            "selection": "indexed",
        }
        return ProjectContextResult(
            context=self._format_context(payload),
            project_root=record.root.resolve(),
            warnings=warnings,
            indexed_project_id=record.id,
        )

    def _from_direct_path(self, root: Path) -> ProjectContextResult:
        try:
            project = self.scanner.scan(root)
        except (OSError, ValueError) as exc:
            raise ProjectContextError(
                f"Unable to scan project '{root}': {exc}"
            ) from exc

        payload = {
            "context_version": 1,
            "live_scan": self._live_metadata(project),
            "persisted_metadata": None,
            "selection": "direct_path",
        }
        return ProjectContextResult(
            context=self._format_context(payload),
            project_root=project.root,
        )

    @staticmethod
    def _persisted_metadata(record: IndexedProjectRecord) -> dict[str, object]:
        return {
            "frameworks": record.frameworks,
            "ignored_entries": record.ignored_entries,
            "is_git_repository": record.is_git_repository,
            "languages": record.languages,
            "last_indexed_utc": record.updated_at,
            "name": record.name,
            "project_id": record.id,
            "resolved_root": str(record.root),
            "size_bytes": record.size_bytes,
            "total_directories": record.total_dirs,
            "total_files": record.total_files,
        }

    @staticmethod
    def _live_metadata(project: ProjectInfo | None) -> dict[str, object] | None:
        if project is None:
            return None
        return {
            "frameworks": project.frameworks,
            "ignored_entries": project.ignored_entries,
            "is_git_repository": project.is_git_repository,
            "languages": project.languages,
            "name": project.name,
            "resolved_root": str(project.root),
            "size_bytes": project.size_bytes,
            "total_directories": project.total_dirs,
            "total_files": project.total_files,
        }

    @staticmethod
    def _format_context(payload: dict[str, object]) -> str:
        compact_json = json.dumps(
            payload,
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )
        compact_json = compact_json.replace("<", "\\u003c").replace(
            ">", "\\u003e"
        )
        return f"{CONTEXT_START}\n{compact_json}\n{CONTEXT_END}"

    @staticmethod
    def _resolve_path(value: str) -> Path:
        try:
            return Path(value).expanduser().resolve()
        except OSError as exc:
            raise ProjectContextError(
                f"Cannot resolve project path '{value}': {exc}"
            ) from exc

    @staticmethod
    def _normalized_root(root: Path) -> Path:
        return root.expanduser().resolve()

    @staticmethod
    def _looks_like_path(value: str) -> bool:
        path = Path(value).expanduser()
        return path.is_absolute() or value.startswith((".", "~")) or "/" in value

    @staticmethod
    def _unique_records(
        records: list[IndexedProjectRecord],
    ) -> list[IndexedProjectRecord]:
        return list({record.id: record for record in records}.values())

    @staticmethod
    def _raise_ambiguous(
        selector: str,
        records: list[IndexedProjectRecord],
        direct_path: bool = False,
    ) -> None:
        ids = ", ".join(str(record.id) for record in records)
        suffix = " and a direct path" if direct_path else ""
        raise ProjectContextError(
            f"Ambiguous project selector '{selector}': matches indexed "
            f"project IDs {ids}{suffix}. Use an indexed ID or explicit path."
        )

    @staticmethod
    def _to_record(row: sqlite3.Row) -> IndexedProjectRecord:
        return IndexedProjectRecord(
            id=int(row["id"]),
            name=str(row["name"]),
            root=Path(str(row["root"])),
            languages=list(json.loads(row["languages_json"])),
            frameworks=list(json.loads(row["frameworks_json"])),
            total_files=int(row["total_files"]),
            total_dirs=int(row["total_dirs"]),
            size_bytes=int(row["size_bytes"]),
            ignored_entries=int(row["ignored_entries"]),
            is_git_repository=bool(row["is_git_repository"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )
