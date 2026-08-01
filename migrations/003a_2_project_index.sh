#!/usr/bin/env bash

set -Eeuo pipefail

PROJECT_ROOT="/home/stopzodiac/Projects/Aegis"
VENV="$PROJECT_ROOT/.venv"
MIGRATION_DIR="$PROJECT_ROOT/migrations"
BACKUP_DIR="$PROJECT_ROOT/backups/migration_003a_2"
PACKAGE_DIR="$PROJECT_ROOT/aegis/project"
INDEXER_FILE="$PACKAGE_DIR/indexer.py"
INIT_FILE="$PACKAGE_DIR/__init__.py"
DATABASE_DIR="$PROJECT_ROOT/data"
DATABASE_PATH="$DATABASE_DIR/project_index.db"
MARKER="$MIGRATION_DIR/.003a_2_project_index_applied"

fail() {
    echo "ERROR: $1" >&2
    exit 1
}

restore_file() {
    local backup="$1"
    local target="$2"

    if [ -f "$backup" ]; then
        cp "$backup" "$target"
    else
        rm -f "$target"
    fi
}

rollback() {
    echo
    echo "Migration failed. Restoring previous files..."
    restore_file "$BACKUP_DIR/indexer.py.bak" "$INDEXER_FILE"
    restore_file "$BACKUP_DIR/project_init.py.bak" "$INIT_FILE"
    rm -f "$DATABASE_PATH"
    echo "Rollback complete."
}

trap rollback ERR

echo "=================================================="
echo "AEGIS MIGRATION 003A-2 — PROJECT INDEX"
echo "=================================================="

[ -d "$PROJECT_ROOT" ] || fail "Project root not found: $PROJECT_ROOT"
[ -f "$VENV/bin/activate" ] || fail "Virtual environment missing: $VENV"
[ -f "$PACKAGE_DIR/scanner.py" ] || fail "Migration 003A-1 scanner is missing"
[ -f "$PACKAGE_DIR/models.py" ] || fail "Migration 003A-1 models are missing"
[ -f "$PACKAGE_DIR/summary.py" ] || fail "Migration 003A-1 summary module is missing"

cd "$PROJECT_ROOT"
source "$VENV/bin/activate"

mkdir -p "$MIGRATION_DIR" "$BACKUP_DIR" "$DATABASE_DIR" "$PACKAGE_DIR"

if [ -f "$MARKER" ]; then
    echo "Migration already applied. Running validation only..."
    python - <<'PYTHON'
from pathlib import Path
from aegis.project import ProjectIndexer, format_indexed_project

record = ProjectIndexer().index(Path('/home/stopzodiac/Projects/Aegis'))
print(format_indexed_project(record))
print('Validation passed.')
PYTHON
    exit 0
fi

[ -f "$INDEXER_FILE" ] && cp "$INDEXER_FILE" "$BACKUP_DIR/indexer.py.bak"
[ -f "$INIT_FILE" ] && cp "$INIT_FILE" "$BACKUP_DIR/project_init.py.bak"

cat > "$INDEXER_FILE" <<'PYTHON'
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from aegis.project.models import ProjectInfo
from aegis.project.scanner import ProjectScanner

PROJECT_ROOT = Path('/home/stopzodiac/Projects/Aegis')
DEFAULT_DATABASE_PATH = PROJECT_ROOT / 'data' / 'project_index.db'


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True, slots=True)
class IndexedProjectRecord:
    id: int
    name: str
    root: Path
    languages: list[str]
    frameworks: list[str]
    total_files: int
    total_dirs: int
    size_bytes: int
    ignored_entries: int
    is_git_repository: bool
    created_at: str
    updated_at: str

    @property
    def size_megabytes(self) -> float:
        return round(self.size_bytes / 1024 / 1024, 2)


class ProjectIndexRepository:
    def __init__(self, database_path: str | Path = DEFAULT_DATABASE_PATH) -> None:
        self.database_path = Path(database_path).expanduser().resolve()
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path)
        connection.row_factory = sqlite3.Row
        return connection

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.execute(
                '''
                CREATE TABLE IF NOT EXISTS indexed_projects (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    root TEXT NOT NULL UNIQUE,
                    languages_json TEXT NOT NULL,
                    frameworks_json TEXT NOT NULL,
                    total_files INTEGER NOT NULL,
                    total_dirs INTEGER NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    ignored_entries INTEGER NOT NULL,
                    is_git_repository INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                '''
            )
            connection.execute(
                '''
                CREATE INDEX IF NOT EXISTS idx_indexed_projects_name
                ON indexed_projects(name)
                '''
            )
            connection.commit()

    def upsert(self, project: ProjectInfo) -> IndexedProjectRecord:
        now = utc_now_iso()
        root = str(project.root)

        with self._connect() as connection:
            existing = connection.execute(
                'SELECT id, created_at FROM indexed_projects WHERE root = ?',
                (root,),
            ).fetchone()

            if existing is None:
                cursor = connection.execute(
                    '''
                    INSERT INTO indexed_projects (
                        name, root, languages_json, frameworks_json,
                        total_files, total_dirs, size_bytes, ignored_entries,
                        is_git_repository, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ''',
                    (
                        project.name,
                        root,
                        json.dumps(project.languages),
                        json.dumps(project.frameworks),
                        project.total_files,
                        project.total_dirs,
                        project.size_bytes,
                        project.ignored_entries,
                        int(project.is_git_repository),
                        now,
                        now,
                    ),
                )
                project_id = int(cursor.lastrowid)
            else:
                project_id = int(existing['id'])
                connection.execute(
                    '''
                    UPDATE indexed_projects
                    SET name = ?, languages_json = ?, frameworks_json = ?,
                        total_files = ?, total_dirs = ?, size_bytes = ?,
                        ignored_entries = ?, is_git_repository = ?, updated_at = ?
                    WHERE id = ?
                    ''',
                    (
                        project.name,
                        json.dumps(project.languages),
                        json.dumps(project.frameworks),
                        project.total_files,
                        project.total_dirs,
                        project.size_bytes,
                        project.ignored_entries,
                        int(project.is_git_repository),
                        now,
                        project_id,
                    ),
                )

            connection.commit()

        record = self.get_by_id(project_id)
        if record is None:
            raise RuntimeError('Indexed project could not be reloaded.')
        return record

    def get_by_id(self, project_id: int) -> IndexedProjectRecord | None:
        with self._connect() as connection:
            row = connection.execute(
                'SELECT * FROM indexed_projects WHERE id = ?',
                (project_id,),
            ).fetchone()
        return None if row is None else self._to_record(row)

    def get(self, identifier: str) -> IndexedProjectRecord | None:
        value = identifier.strip()
        if not value:
            return None

        if value.isdigit():
            record = self.get_by_id(int(value))
            if record is not None:
                return record

        try:
            resolved_root = str(Path(value).expanduser().resolve())
        except OSError:
            resolved_root = value

        with self._connect() as connection:
            row = connection.execute(
                '''
                SELECT * FROM indexed_projects
                WHERE lower(name) = lower(?) OR root = ?
                ORDER BY updated_at DESC
                LIMIT 1
                ''',
                (value, resolved_root),
            ).fetchone()
        return None if row is None else self._to_record(row)

    def list_all(self) -> list[IndexedProjectRecord]:
        with self._connect() as connection:
            rows = connection.execute(
                'SELECT * FROM indexed_projects ORDER BY updated_at DESC, id DESC'
            ).fetchall()
        return [self._to_record(row) for row in rows]

    def delete(self, identifier: str) -> bool:
        record = self.get(identifier)
        if record is None:
            return False
        with self._connect() as connection:
            connection.execute('DELETE FROM indexed_projects WHERE id = ?', (record.id,))
            connection.commit()
        return True

    @staticmethod
    def _to_record(row: sqlite3.Row) -> IndexedProjectRecord:
        return IndexedProjectRecord(
            id=int(row['id']),
            name=str(row['name']),
            root=Path(str(row['root'])),
            languages=list(json.loads(row['languages_json'])),
            frameworks=list(json.loads(row['frameworks_json'])),
            total_files=int(row['total_files']),
            total_dirs=int(row['total_dirs']),
            size_bytes=int(row['size_bytes']),
            ignored_entries=int(row['ignored_entries']),
            is_git_repository=bool(row['is_git_repository']),
            created_at=str(row['created_at']),
            updated_at=str(row['updated_at']),
        )


class ProjectIndexer:
    def __init__(
        self,
        scanner: ProjectScanner | None = None,
        repository: ProjectIndexRepository | None = None,
    ) -> None:
        self.scanner = scanner or ProjectScanner()
        self.repository = repository or ProjectIndexRepository()

    def index(self, root: str | Path) -> IndexedProjectRecord:
        return self.repository.upsert(self.scanner.scan(root))

    def list_projects(self) -> list[IndexedProjectRecord]:
        return self.repository.list_all()

    def get_project(self, identifier: str) -> IndexedProjectRecord | None:
        return self.repository.get(identifier)

    def delete_project(self, identifier: str) -> bool:
        return self.repository.delete(identifier)


def format_indexed_project(record: IndexedProjectRecord) -> str:
    return '\n'.join(
        [
            f'ID          : {record.id}',
            f'Project     : {record.name}',
            f'Root        : {record.root}',
            f'Git         : {"Yes" if record.is_git_repository else "No"}',
            f'Files       : {record.total_files}',
            f'Directories : {record.total_dirs}',
            f'Ignored     : {record.ignored_entries}',
            f'Size        : {record.size_megabytes} MB',
            f'Languages   : {", ".join(record.languages) or "Unknown"}',
            f'Frameworks  : {", ".join(record.frameworks) or "Unknown"}',
            f'Indexed     : {record.updated_at}',
        ]
    )
PYTHON

cat > "$INIT_FILE" <<'PYTHON'
from aegis.project.indexer import (
    IndexedProjectRecord,
    ProjectIndexer,
    ProjectIndexRepository,
    format_indexed_project,
)
from aegis.project.models import FileInfo, ProjectInfo
from aegis.project.scanner import ProjectScanner
from aegis.project.summary import format_project_summary

__all__ = [
    'FileInfo',
    'IndexedProjectRecord',
    'ProjectInfo',
    'ProjectIndexer',
    'ProjectIndexRepository',
    'ProjectScanner',
    'format_indexed_project',
    'format_project_summary',
]
PYTHON

python -m compileall -q "$PACKAGE_DIR"

python - <<'PYTHON'
from pathlib import Path

from aegis.project import ProjectIndexer, format_indexed_project

root = Path('/home/stopzodiac/Projects/Aegis').resolve()
indexer = ProjectIndexer()
record = indexer.index(root)

assert record.id > 0
assert record.name == 'Aegis'
assert record.root == root
assert record.total_files > 0
assert record.total_dirs > 0
assert 'Python' in record.languages

loaded_by_name = indexer.get_project('Aegis')
assert loaded_by_name is not None
assert loaded_by_name.id == record.id

loaded_by_root = indexer.get_project(str(root))
assert loaded_by_root is not None
assert loaded_by_root.id == record.id

all_projects = indexer.list_projects()
assert any(item.id == record.id for item in all_projects)

print(format_indexed_project(record))
print()
print('Project index validation passed.')
PYTHON

date --iso-8601=seconds > "$MARKER"
trap - ERR

echo
echo "=================================================="
echo "MIGRATION 003A-2 COMPLETED SUCCESSFULLY"
echo "=================================================="
echo
echo "Database: $DATABASE_PATH"
echo "Module:   $INDEXER_FILE"
echo

