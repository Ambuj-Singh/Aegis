from collections.abc import Iterator, Sequence

from aegis.config import (
    CODING_MODEL,
    FAST_MODEL,
    VISION_MODEL,
)
from aegis.providers.base import ChatMessage
from aegis.providers.ollama import OllamaProvider


CODING_KEYWORDS = {
    "android",
    "api",
    "architecture",
    "bash",
    "bug",
    "build",
    "class",
    "code",
    "compile",
    "compose",
    "debug",
    "docker",
    "error",
    "exception",
    "fix",
    "function",
    "git",
    "gradle",
    "java",
    "javascript",
    "kotlin",
    "linux",
    "python",
    "react",
    "refactor",
    "script",
    "security",
    "spring",
    "sql",
    "terminal",
    "test",
    "typescript",
}


class ModelRouter:

    def choose_model(
        self,
        prompt: str,
        has_image: bool = False,
    ) -> str:

        if has_image:
            return VISION_MODEL

        normalized = prompt.lower()

        if any(
            keyword in normalized
            for keyword in CODING_KEYWORDS
        ):
            return CODING_MODEL

        return FAST_MODEL


class LLM:

    def __init__(self) -> None:
        self.provider = OllamaProvider()
        self.router = ModelRouter()

    def installed_models(self) -> set[str]:
        return self.provider.installed_models()

    def choose_model(
        self,
        prompt: str,
        has_image: bool = False,
    ) -> str:
        return self.router.choose_model(
            prompt=prompt,
            has_image=has_image,
        )

    def chat_stream(
        self,
        messages: Sequence[ChatMessage],
        model: str,
    ) -> Iterator[str]:
        return self.provider.chat_stream(
            messages=messages,
            model=model,
        )


llm = LLM()
