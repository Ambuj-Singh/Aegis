from aegis.config import MAX_HISTORY_MESSAGES
from aegis.database.database import (
    ChatMessage,
    ChatSession,
    SessionLocal,
    initialize_database,
)


class SessionManager:

    def __init__(self) -> None:
        initialize_database()
        self.db = SessionLocal()
        self._closed = False

        session = (
            self.db.query(ChatSession)
            .order_by(ChatSession.id.desc())
            .first()
        )

        if session is None:
            session = ChatSession()
            self.db.add(session)
            self.db.commit()
            self.db.refresh(session)

        self.session = session

    def history(
        self,
        limit: int = MAX_HISTORY_MESSAGES,
    ) -> list[dict[str, str]]:

        rows = (
            self.db.query(ChatMessage)
            .filter(
                ChatMessage.session_id == self.session.id
            )
            .order_by(ChatMessage.id.desc())
            .limit(limit)
            .all()
        )

        rows.reverse()

        return [
            {
                "role": row.role,
                "content": row.content,
            }
            for row in rows
        ]

    def save(
        self,
        role: str,
        content: str,
    ) -> None:

        self.db.add(
            ChatMessage(
                session_id=self.session.id,
                role=role,
                content=content,
            )
        )

        self.db.commit()

    def message_count(self) -> int:
        return (
            self.db.query(ChatMessage)
            .filter(
                ChatMessage.session_id == self.session.id
            )
            .count()
        )

    def close(self) -> None:
        if not self._closed:
            self.db.close()
            self._closed = True

    def __enter__(self) -> "SessionManager":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
