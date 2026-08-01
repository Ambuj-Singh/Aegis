import time
from collections.abc import Iterator

from aegis.config import MAX_HISTORY_MESSAGES
from aegis.core.llm import llm
from aegis.core.session import SessionManager
from aegis.providers.base import ChatMessage


SYSTEM_PROMPT = """
You are Aegis, a local-first software-development assistant.

Rules:
- Answer normal questions briefly and directly.
- Give detailed technical answers when requested.
- Use conversation context when relevant.
- Never claim to have executed commands or changed files unless a tool did so.
- Never expose credentials or secrets.
""".strip()


class Orchestrator:

    def __init__(self) -> None:
        self._session: SessionManager | None = None
        self.last_model: str | None = None
        self.last_elapsed_seconds: float | None = None

    @property
    def session(self) -> SessionManager:
        if self._session is None:
            self._session = SessionManager()
        return self._session

    def close(self) -> None:
        if self._session is not None:
            self._session.close()
            self._session = None

    def chat_stream(
        self,
        prompt: str,
    ) -> Iterator[str]:

        model = llm.choose_model(prompt)
        self.last_model = model

        history: list[ChatMessage] = [
            {
                "role": "system",
                "content": SYSTEM_PROMPT,
            }
        ]

        history.extend(
            self.session.history(
                limit=MAX_HISTORY_MESSAGES
            )
        )

        history.append(
            {
                "role": "user",
                "content": prompt,
            }
        )

        started = time.perf_counter()
        parts: list[str] = []

        try:
            for chunk in llm.chat_stream(
                messages=history,
                model=model,
            ):
                parts.append(chunk)
                yield chunk
        except Exception:
            raise

        answer = "".join(parts).strip()

        self.last_elapsed_seconds = (
            time.perf_counter() - started
        )

        if not answer:
            raise RuntimeError(
                "Ollama returned an empty response."
            )

        self.session.save("user", prompt)
        self.session.save("assistant", answer)


orchestrator = Orchestrator()
