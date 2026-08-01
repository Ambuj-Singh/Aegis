import os
from pathlib import Path
from subprocess import run
import sys

from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker

from aegis.core import session as session_module
from aegis.database import database


def test_database_import_does_not_initialize_schema(tmp_path: Path) -> None:
    env = os.environ.copy()
    env["AEGIS_PROJECT_ROOT"] = str(tmp_path)
    result = run(
        [sys.executable, "-c", "import aegis.database.database"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert not (tmp_path / "aegis.db").exists()


def test_session_initializes_schema_and_closes(monkeypatch, tmp_path: Path) -> None:
    path = tmp_path / "chat.db"
    test_engine = create_engine(f"sqlite:///{path}")
    factory = sessionmaker(bind=test_engine)
    monkeypatch.setattr(database, "engine", test_engine)
    monkeypatch.setattr(database, "SessionLocal", factory)
    monkeypatch.setattr(session_module, "SessionLocal", factory)

    manager = session_module.SessionManager()
    assert set(inspect(test_engine).get_table_names()) == {"messages", "sessions"}
    manager.close()
    manager.close()
    assert manager._closed is True
