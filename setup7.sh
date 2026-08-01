#!/usr/bin/env bash

###############################################################################
# AEGIS
# STEP 7 - Conversation History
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
[ -f "$VENV/bin/activate" ] || fail "Virtual environment not found: $VENV"

cd "$PROJECT_ROOT"

echo "==> Activating virtual environment"

# shellcheck disable=SC1091
source "$VENV/bin/activate"

mkdir -p "$BACKUP_DIR"

TIMESTAMP="$(date +%Y%m%d_%H%M%S)"

echo "==> Backing up files"

for file in \
    aegis/providers/base.py \
    aegis/providers/ollama.py \
    aegis/core/llm.py \
    aegis/cli/__init__.py
do
    if [ -f "$file" ]; then
        backup_name="$(echo "$file" | tr '/' '_')"
        cp "$file" "$BACKUP_DIR/${backup_name}_${TIMESTAMP}.bak"
    fi
done

echo "==> Writing provider interface"

cat > aegis/providers/base.py <<'PYTHON'
from abc import ABC, abstractmethod
from collections.abc import Sequence
from typing import TypedDict


class ChatMessage(TypedDict):
    role: str
    content: str


class BaseProvider(ABC):
    @abstractmethod
    def chat(self, messages: Sequence[ChatMessage]) -> str:
        """Generate a response using a complete conversation."""
        raise NotImplementedError
PYTHON

echo "==> Writing Ollama provider"

cat > aegis/providers/ollama.py <<'PYTHON'
from collections.abc import Sequence
from typing import Any

import requests

from aegis.config import DEFAULT_MODEL
from aegis.providers.base import BaseProvider, ChatMessage


class OllamaProvider(BaseProvider):
    def __init__(
        self,
        base_url: str = "http://localhost:11434",
        model: str = DEFAULT_MODEL,
        timeout_seconds: int = 600,
    ) -> None:
        self.chat_url = f"{base_url.rstrip('/')}/api/chat"
        self.model = model
        self.timeout_seconds = timeout_seconds

    def chat(self, messages: Sequence[ChatMessage]) -> str:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": list(messages),
            "stream": False,
            "options": {
                "temperature": 0.2,
                "num_ctx": 4096,
            },
        }

        try:
            response = requests.post(
                self.chat_url,
                json=payload,
                timeout=self.timeout_seconds,
            )
            response.raise_for_status()
        except requests.ConnectionError as exc:
            raise RuntimeError(
                "Cannot connect to Ollama at "
                f"{self.chat_url}. Start Ollama with: ollama serve"
            ) from exc
        except requests.Timeout as exc:
            raise RuntimeError(
                f"Ollama did not respond within {self.timeout_seconds} seconds."
            ) from exc
        except requests.HTTPError as exc:
            details = response.text[:500]
            raise RuntimeError(
                f"Ollama returned HTTP {response.status_code}: {details}"
            ) from exc

        data = response.json()

        try:
            content = data["message"]["content"]
        except (KeyError, TypeError) as exc:
            raise RuntimeError(
                f"Unexpected Ollama response: {data}"
            ) from exc

        return str(content).strip()
PYTHON

echo "==> Writing LLM core"

cat > aegis/core/llm.py <<'PYTHON'
from collections.abc import Sequence

from aegis.providers.base import ChatMessage
from aegis.providers.ollama import OllamaProvider


class LLM:
    def __init__(self) -> None:
        self.provider = OllamaProvider()

    def chat(self, messages: Sequence[ChatMessage]) -> str:
        return self.provider.chat(messages)


llm = LLM()
PYTHON

echo "==> Writing interactive chat CLI"

cat > aegis/cli/__init__.py <<'PYTHON'
import typer

from aegis.config import DEFAULT_MODEL
from aegis.core.llm import llm
from aegis.providers.base import ChatMessage
from aegis.version import __version__

app = typer.Typer(
    help="Aegis Personal AI Assistant",
    no_args_is_help=True,
)

SYSTEM_PROMPT = """
You are Aegis, a local-first software-development assistant.

Guidelines:
- Be practical, accurate, and direct.
- Keep simple answers concise.
- Retain relevant information from the current conversation.
- Never claim that you ran commands or edited files unless tools actually did so.
- Do not expose credentials or secrets.
""".strip()


@app.command()
def version() -> None:
    """Show the installed Aegis version."""
    typer.echo(__version__)


@app.command()
def chat() -> None:
    """Start an interactive conversation with Aegis."""

    messages: list[ChatMessage] = [
        {
            "role": "system",
            "content": SYSTEM_PROMPT,
        }
    ]

    typer.echo()
    typer.echo(f"🛡️  Aegis v{__version__}")
    typer.echo()
    typer.echo(f"Model    : {DEFAULT_MODEL}")
    typer.echo("Provider : Ollama")
    typer.echo("Memory   : Current session")
    typer.echo()
    typer.echo("Commands : /clear, /history, exit")
    typer.echo()

    while True:
        try:
            prompt = input("You > ").strip()
        except (EOFError, KeyboardInterrupt):
            typer.echo("\nGoodbye.")
            break

        if not prompt:
            continue

        normalized = prompt.lower()

        if normalized in {"exit", "quit", "/exit", "/quit"}:
            typer.echo("Goodbye.")
            break

        if normalized == "/clear":
            messages = [
                {
                    "role": "system",
                    "content": SYSTEM_PROMPT,
                }
            ]
            typer.echo("Conversation history cleared.\n")
            continue

        if normalized == "/history":
            visible_messages = [
                message
                for message in messages
                if message["role"] != "system"
            ]

            if not visible_messages:
                typer.echo("No conversation history.\n")
                continue

            typer.echo()
            for message in visible_messages:
                label = (
                    "You"
                    if message["role"] == "user"
                    else "Aegis"
                )
                typer.echo(f"{label}: {message['content']}")
            typer.echo()
            continue

        messages.append(
            {
                "role": "user",
                "content": prompt,
            }
        )

        typer.echo()
        typer.echo("Thinking...")
        typer.echo()

        try:
            answer = llm.chat(messages)
        except Exception as exc:
            messages.pop()
            typer.secho(
                f"Provider error: {exc}",
                fg=typer.colors.RED,
                err=True,
            )
            typer.echo()
            continue

        messages.append(
            {
                "role": "assistant",
                "content": answer,
            }
        )

        typer.echo(f"Aegis > {answer}")
        typer.echo()
PYTHON

echo "==> Verifying CLI runner"

cat > aegis/cli/main.py <<'PYTHON'
from aegis.cli import app


def main() -> None:
    app()


if __name__ == "__main__":
    main()
PYTHON

echo "==> Reinstalling Aegis"

python -m pip install -e .

echo "==> Running validation"

python -m compileall -q aegis

VERSION_OUTPUT="$(aegis version)"

if [ "$VERSION_OUTPUT" != "0.1.0" ]; then
    fail "Unexpected version output: $VERSION_OUTPUT"
fi

echo
echo "============================================"
echo "Conversation memory installed successfully."
echo "============================================"
echo
echo "Run:"
echo
echo "  source $VENV/bin/activate"
echo "  aegis chat"
echo
echo "Test:"
echo
echo "  My name is Ambuj."
echo "  What is my name?"
echo
echo "Useful commands:"
echo
echo "  /history"
echo "  /clear"
echo "  exit"
