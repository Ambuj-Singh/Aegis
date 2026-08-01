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
