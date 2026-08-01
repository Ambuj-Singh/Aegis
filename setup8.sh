#!/usr/bin/env bash

###############################################################################
# AEGIS
# STEP 8 - Persistent SQLite Memory
###############################################################################

set -Eeuo pipefail

PROJECT_ROOT="$HOME/Projects/Aegis"
VENV="$PROJECT_ROOT/.venv"

fail() {
    echo "ERROR: $1"
    exit 1
}

echo "==> Entering project"

cd "$PROJECT_ROOT"

[ -f "$VENV/bin/activate" ] || fail "Virtual environment missing"

source "$VENV/bin/activate"

echo "==> Installing dependency"

pip install sqlalchemy

echo "==> Writing database layer"

cat > aegis/database/database.py <<'PYTHON'
from pathlib import Path
from sqlalchemy import create_engine
from sqlalchemy import Column
from sqlalchemy import Integer
from sqlalchemy import String
from sqlalchemy import Text
from sqlalchemy import DateTime
from sqlalchemy import ForeignKey
from sqlalchemy.orm import declarative_base
from sqlalchemy.orm import relationship
from sqlalchemy.orm import sessionmaker
from datetime import datetime

ROOT = Path(__file__).resolve().parents[2]
DB = ROOT / "aegis.db"

engine = create_engine(f"sqlite:///{DB}")

SessionLocal = sessionmaker(bind=engine)

Base = declarative_base()


class ChatSession(Base):

    __tablename__ = "sessions"

    id = Column(Integer, primary_key=True)

    created_at = Column(DateTime, default=datetime.utcnow)

    updated_at = Column(DateTime, default=datetime.utcnow)


class ChatMessage(Base):

    __tablename__ = "messages"

    id = Column(Integer, primary_key=True)

    session_id = Column(
        Integer,
        ForeignKey("sessions.id")
    )

    role = Column(String)

    content = Column(Text)

    created_at = Column(
        DateTime,
        default=datetime.utcnow
    )

Base.metadata.create_all(engine)
PYTHON

###############################################################################

echo "==> Writing Session Manager"

cat > aegis/core/session.py <<'PYTHON'
from aegis.database.database import *

class SessionManager:

    def __init__(self):

        self.db = SessionLocal()

    def latest(self):

        session = (
            self.db.query(ChatSession)
            .order_by(ChatSession.id.desc())
            .first()
        )

        if session:

            return session

        session = ChatSession()

        self.db.add(session)

        self.db.commit()

        return session

    def save(self, session, role, content):

        self.db.add(
            ChatMessage(
                session_id=session.id,
                role=role,
                content=content
            )
        )

        self.db.commit()

    def load(self, session):

        rows = (
            self.db.query(ChatMessage)
            .filter(ChatMessage.session_id == session.id)
            .order_by(ChatMessage.id)
            .all()
        )

        history = []

        for r in rows:

            history.append(
                {
                    "role": r.role,
                    "content": r.content
                }
            )

        return history
PYTHON

###############################################################################

echo "==> Reinstalling"

pip install -e .

echo
echo "======================================================"
echo "DONE"
echo
echo "Database created:"
echo
echo "aegis.db"
echo
echo "======================================================"
