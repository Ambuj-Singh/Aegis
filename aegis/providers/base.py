from abc import ABC, abstractmethod
from collections.abc import Iterator, Sequence
from typing import TypedDict


class ChatMessage(TypedDict):
    role: str
    content: str


class BaseProvider(ABC):

    @abstractmethod
    def chat_stream(
        self,
        messages: Sequence[ChatMessage],
        model: str,
    ) -> Iterator[str]:
        """Yield assistant response text as it is generated."""
        raise NotImplementedError
