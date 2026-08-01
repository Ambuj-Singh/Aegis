#!/usr/bin/env bash

###############################################################################
# AEGIS
# STEP 10 - Model Router + Streaming + Context Limit
###############################################################################

set -Eeuo pipefail

PROJECT_ROOT="$HOME/Projects/Aegis"
VENV="$PROJECT_ROOT/.venv"
BACKUP_DIR="$PROJECT_ROOT/backups"

fail() {
    echo "ERROR: $1" >&2
    exit 1
}

echo "==> Checking project"

[ -d "$PROJECT_ROOT" ] || fail "Project not found: $PROJECT_ROOT"
[ -f "$VENV/bin/activate" ] || fail "Virtual environment missing: $VENV"

cd "$PROJECT_ROOT"

# shellcheck disable=SC1091
source "$VENV/bin/activate"

mkdir -p "$BACKUP_DIR"

TIMESTAMP="$(date +%Y%m%d_%H%M%S)"

echo "==> Backing up files"

for file in \
    aegis/config.py \
    aegis/providers/base.py \
    aegis/providers/ollama.py \
    aegis/core/llm.py \
    aegis/core/session.py \
    aegis/core/orchestrator.py \
    aegis/cli/__init__.py
do
    if [ -f "$file" ]; then
        backup_name="$(echo "$file" | tr '/' '_')"
        cp "$file" "$BACKUP_DIR/${backup_name}_${TIMESTAMP}.bak"
    fi
done

###############################################################################
echo "==> Writing model configuration"

cat > aegis/config.py <<'PYTHON'
from pathlib import Path

PROJECT_ROOT = Path("/home/stopzodiac/Projects/Aegis")

OLLAMA_URL = "http://localhost:11434"

FAST_MODEL = "gemma3:4b"
CODING_MODEL = "qwen3-coder:latest"
VISION_MODEL = "qwen3-vl:8b"

DEFAULT_MODEL = FAST_MODEL

DATABASE_PATH = PROJECT_ROOT / "aegis.db"

MAX_HISTORY_MESSAGES = 10
OLLAMA_TIMEOUT_SECONDS = 1800
OLLAMA_KEEP_ALIVE = "10m"
PYTHON

###############################################################################
echo "==> Writing provider interface"

cat > aegis/providers/base.py <<'PYTHON'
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
PYTHON

###############################################################################
echo "==> Writing Ollama streaming provider"

cat > aegis/providers/ollama.py <<'PYTHON'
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
PYTHON

###############################################################################
echo "==> Writing model router and LLM core"

cat > aegis/core/llm.py <<'PYTHON'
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
PYTHON

###############################################################################
echo "==> Limiting SQLite history"

cat > aegis/core/session.py <<'PYTHON'
from aegis.config import MAX_HISTORY_MESSAGES
from aegis.database.database import (
    ChatMessage,
    ChatSession,
    SessionLocal,
)


class SessionManager:

    def __init__(self) -> None:
        self.db = SessionLocal()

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
PYTHON

###############################################################################
echo "==> Writing streaming orchestrator"

cat > aegis/core/orchestrator.py <<'PYTHON'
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
        self.session = SessionManager()
        self.last_model: str | None = None
        self.last_elapsed_seconds: float | None = None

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
PYTHON

###############################################################################
echo "==> Updating CLI"

cat > aegis/cli/__init__.py <<'PYTHON'
import typer

from aegis.config import (
    CODING_MODEL,
    FAST_MODEL,
    VISION_MODEL,
)
from aegis.core.llm import llm
from aegis.core.orchestrator import orchestrator
from aegis.version import __version__

app = typer.Typer(
    help="Aegis Personal AI Assistant",
    no_args_is_help=True,
)


@app.command()
def version() -> None:
    """Show the installed Aegis version."""
    typer.echo(__version__)


@app.command()
def models() -> None:
    """Show configured and installed Ollama models."""

    configured = {
        "Fast": FAST_MODEL,
        "Coding": CODING_MODEL,
        "Vision": VISION_MODEL,
    }

    try:
        installed = llm.installed_models()
    except Exception as exc:
        typer.secho(
            f"Ollama error: {exc}",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(code=1)

    typer.echo()

    for purpose, model in configured.items():
        mark = "✓" if model in installed else "✗"
        typer.echo(f"{mark} {purpose:<7} {model}")

    typer.echo()


@app.command()
def chat() -> None:
    """Start an interactive conversation with Aegis."""

    typer.echo()
    typer.echo(f"🛡️  Aegis v{__version__}")
    typer.echo()
    typer.echo(f"Fast model   : {FAST_MODEL}")
    typer.echo(f"Coding model : {CODING_MODEL}")
    typer.echo(f"Vision model : {VISION_MODEL}")
    typer.echo("Storage      : SQLite")
    typer.echo()
    typer.echo("Type exit to quit.")
    typer.echo()

    while True:
        try:
            prompt = input("You > ").strip()
        except (EOFError, KeyboardInterrupt):
            typer.echo("\nGoodbye.")
            break

        if not prompt:
            continue

        if prompt.lower() in {
            "exit",
            "quit",
            "/exit",
            "/quit",
        }:
            typer.echo("Goodbye.")
            break

        selected_model = llm.choose_model(prompt)

        typer.echo()
        typer.echo(f"Aegis [{selected_model}] > ", nl=False)

        try:
            for chunk in orchestrator.chat_stream(prompt):
                typer.echo(chunk, nl=False)
        except Exception as exc:
            typer.echo()
            typer.secho(
                f"Provider error: {exc}",
                fg=typer.colors.RED,
                err=True,
            )
            typer.echo()
            continue

        typer.echo()

        if orchestrator.last_elapsed_seconds is not None:
            typer.echo(
                f"[Completed in "
                f"{orchestrator.last_elapsed_seconds:.1f}s]"
            )

        typer.echo()
PYTHON

###############################################################################
echo "==> Reinstalling Aegis"

python -m pip install -e .

echo "==> Validating Python files"

python -m compileall -q aegis

echo "==> Checking Ollama"

curl -fs http://localhost:11434/api/tags >/dev/null \
    || fail "Ollama is not reachable on localhost:11434"

echo "==> Checking configured models"

aegis models

echo
echo "=================================================="
echo "STEP 10 INSTALLED"
echo "=================================================="
echo
echo "Run:"
echo
echo "  aegis chat"
echo
echo "Tests:"
echo
echo "  Hello"
echo "    -> should use gemma3:4b"
echo
echo "  Write a Python function to reverse a list"
echo "    -> should use qwen3-coder:latest"
echo
echo "The response should now stream immediately."
echo
