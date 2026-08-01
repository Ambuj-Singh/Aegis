from datetime import datetime, timezone

from sqlalchemy import create_engine
from sqlalchemy import Column
from sqlalchemy import Integer
from sqlalchemy import String
from sqlalchemy import Text
from sqlalchemy import DateTime
from sqlalchemy import ForeignKey
from sqlalchemy.orm import declarative_base
from sqlalchemy.orm import sessionmaker

from aegis.config import DATABASE_PATH

engine = create_engine(f"sqlite:///{DATABASE_PATH}")

SessionLocal = sessionmaker(bind=engine)

Base = declarative_base()


class ChatSession(Base):

    __tablename__ = "sessions"

    id = Column(Integer, primary_key=True)

    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))

    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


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
        default=lambda: datetime.now(timezone.utc)
    )

def initialize_database() -> None:
    """Create the chat tables when chat persistence is first needed."""
    Base.metadata.create_all(engine)
