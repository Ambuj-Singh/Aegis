import json
from dataclasses import dataclass
import hashlib
import ipaddress
import time
from collections.abc import Iterator, Sequence
from typing import Any
from urllib.parse import urlsplit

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


MAX_PRODUCTION_MODEL_REQUEST_BYTES = 64 * 1024
MAX_PRODUCTION_MODEL_RESPONSE_BYTES = 256 * 1024


class ProductionProviderError(RuntimeError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class ProductionProviderResult:
    content: bytes
    provider_kind: str
    model_identifier_sha256: str
    result_code: str
    duration_milliseconds: int
    request_bytes: int
    response_bytes: int


class LocalOllamaProductionProvider:
    """Strict loopback-only, synchronously closed production adapter."""

    kind = "local_ollama"

    def __init__(self, endpoint: str, model: str) -> None:
        parsed = urlsplit(endpoint)
        if (
            parsed.scheme != "http"
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or parsed.path not in {"", "/"}
        ):
            raise ValueError("production Ollama endpoint must be credential-free loopback HTTP")
        try:
            address = ipaddress.ip_address(parsed.hostname or "")
        except ValueError as exc:
            raise ValueError("production Ollama endpoint must use a literal IP address") from exc
        if not address.is_loopback:
            raise ValueError("production Ollama endpoint is not loopback")
        if parsed.port is None or not 1 <= parsed.port <= 65535:
            raise ValueError("production Ollama endpoint requires an explicit port")
        if not model or len(model.encode("utf-8")) > 128 or any(
            ord(character) < 32 or ord(character) == 127 for character in model
        ):
            raise ValueError("production Ollama model identifier is invalid")
        self._chat_url = endpoint.rstrip("/") + "/api/chat"
        self._model = model
        self.model_identifier_sha256 = hashlib.sha256(model.encode("utf-8")).hexdigest()

    def request(
        self,
        messages: Sequence[ChatMessage],
        *,
        deadline_monotonic: float,
        max_request_bytes: int = MAX_PRODUCTION_MODEL_REQUEST_BYTES,
        max_response_bytes: int = MAX_PRODUCTION_MODEL_RESPONSE_BYTES,
    ) -> ProductionProviderResult:
        payload: dict[str, Any] = {
            "keep_alive": OLLAMA_KEEP_ALIVE,
            "messages": list(messages),
            "model": self._model,
            "options": {"num_ctx": 4096, "temperature": 0.2},
            "stream": True,
        }
        encoded = json.dumps(
            payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True
        ).encode("utf-8")
        if not 1 <= len(encoded) <= max_request_bytes:
            raise ProductionProviderError("request_limit_exceeded")
        remaining = deadline_monotonic - time.monotonic()
        if remaining <= 0:
            raise ProductionProviderError("model_timeout")
        started = time.monotonic()
        session = requests.Session()
        session.trust_env = False
        response = None
        received = bytearray()
        try:
            response = session.post(
                self._chat_url,
                data=encoded,
                headers={"Content-Type": "application/json"},
                stream=True,
                allow_redirects=False,
                timeout=(min(5.0, remaining), min(10.0, remaining)),
            )
            if 300 <= response.status_code < 400:
                raise ProductionProviderError("redirect_rejected")
            if response.status_code < 200 or response.status_code >= 300:
                raise ProductionProviderError("provider_http_error")
            for raw_line in response.iter_lines(decode_unicode=False):
                if time.monotonic() >= deadline_monotonic:
                    raise ProductionProviderError("model_timeout")
                if not raw_line:
                    continue
                try:
                    chunk = json.loads(raw_line)
                except (json.JSONDecodeError, UnicodeError) as exc:
                    raise ProductionProviderError("invalid_provider_stream") from exc
                if not isinstance(chunk, dict) or chunk.get("error"):
                    raise ProductionProviderError("provider_stream_error")
                content = (chunk.get("message") or {}).get("content", "")
                if not isinstance(content, str):
                    raise ProductionProviderError("invalid_provider_stream")
                try:
                    content_bytes = content.encode("utf-8", errors="strict")
                except UnicodeError as exc:
                    raise ProductionProviderError("invalid_provider_stream") from exc
                if len(received) + len(content_bytes) > max_response_bytes:
                    raise ProductionProviderError("response_limit_exceeded")
                received.extend(content_bytes)
                if chunk.get("done"):
                    break
            if not received:
                raise ProductionProviderError("empty_provider_response")
            duration = min(int((time.monotonic() - started) * 1000), 2**31 - 1)
            return ProductionProviderResult(
                bytes(received),
                self.kind,
                self.model_identifier_sha256,
                "completed",
                duration,
                len(encoded),
                len(received),
            )
        except requests.Timeout as exc:
            raise ProductionProviderError("model_timeout") from exc
        except requests.RequestException as exc:
            raise ProductionProviderError("model_unavailable") from exc
        finally:
            if response is not None:
                response.close()
            session.close()
