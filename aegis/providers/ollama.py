import json
from collections.abc import Iterator, Sequence
from typing import Any

import requests

from aegis.config import (
    OLLAMA_KEEP_ALIVE,
    OLLAMA_TIMEOUT_SECONDS,
    OLLAMA_URL,
)
from aegis.providers.base import BaseProvider, ChatMessage


class OllamaProvider(BaseProvider):

    def __init__(
        self,
        base_url: str = OLLAMA_URL,
        timeout_seconds: int = OLLAMA_TIMEOUT_SECONDS,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.chat_url = f"{self.base_url}/api/chat"
        self.tags_url = f"{self.base_url}/api/tags"
        self.timeout_seconds = timeout_seconds

    def installed_models(self) -> set[str]:
        try:
            response = requests.get(
                self.tags_url,
                timeout=10,
            )
            response.raise_for_status()
        except requests.RequestException as exc:
            raise RuntimeError(
                "Cannot reach Ollama. Make sure the existing Ollama service "
                "is running at http://localhost:11434."
            ) from exc

        data = response.json()

        return {
            str(model.get("name") or model.get("model"))
            for model in data.get("models", [])
        }

    def chat_stream(
        self,
        messages: Sequence[ChatMessage],
        model: str,
    ) -> Iterator[str]:

        payload: dict[str, Any] = {
            "model": model,
            "messages": list(messages),
            "stream": True,
            "keep_alive": OLLAMA_KEEP_ALIVE,
            "options": {
                "temperature": 0.2,
                "num_ctx": 4096,
            },
        }

        try:
            with requests.post(
                self.chat_url,
                json=payload,
                stream=True,
                timeout=(10, self.timeout_seconds),
            ) as response:

                response.raise_for_status()

                for raw_line in response.iter_lines(
                    decode_unicode=True
                ):
                    if not raw_line:
                        continue

                    try:
                        chunk = json.loads(raw_line)
                    except json.JSONDecodeError as exc:
                        raise RuntimeError(
                            f"Invalid Ollama stream chunk: {raw_line[:200]}"
                        ) from exc

                    error = chunk.get("error")
                    if error:
                        raise RuntimeError(str(error))

                    message = chunk.get("message") or {}
                    content = message.get("content") or ""

                    if content:
                        yield str(content)

                    if chunk.get("done"):
                        break

        except requests.ConnectionError as exc:
            raise RuntimeError(
                f"Cannot connect to Ollama at {self.chat_url}."
            ) from exc
        except requests.Timeout as exc:
            raise RuntimeError(
                "Ollama response timed out."
            ) from exc
        except requests.HTTPError as exc:
            details = exc.response.text[:500] if exc.response else ""
            raise RuntimeError(
                f"Ollama HTTP error: {details}"
            ) from exc
