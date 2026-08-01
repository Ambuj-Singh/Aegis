#!/usr/bin/env bash
###############################################################################
# AEGIS
# STEP 6 - Ollama Provider + LLM Core
###############################################################################

set -Eeuo pipefail

PROJECT_ROOT="$HOME/Projects/Aegis"

echo "==> Entering project"
cd "$PROJECT_ROOT"

echo "==> Activating virtual environment"
source .venv/bin/activate

echo "==> Installing requests"
pip install requests
pip install -e .

###############################################################################
echo "==> Writing Provider Base"

cat > aegis/providers/base.py <<'EOF'
from abc import ABC, abstractmethod

class BaseProvider(ABC):

    @abstractmethod
    def generate(self, prompt: str) -> str:
        pass
EOF

###############################################################################
echo "==> Writing Ollama Provider"

cat > aegis/providers/ollama.py <<'EOF'
import requests

from aegis.config import DEFAULT_MODEL


class OllamaProvider:

    def __init__(self):

        self.url = "http://localhost:11434/api/chat"

    def generate(self, prompt: str) -> str:

        payload = {
            "model": DEFAULT_MODEL,
            "messages": [
                {
                    "role": "user",
                    "content": prompt
                }
            ],
            "stream": False
        }

        response = requests.post(
            self.url,
            json=payload,
            timeout=300
        )

        response.raise_for_status()

        data = response.json()

        return data["message"]["content"].strip()
EOF

###############################################################################
echo "==> Writing LLM"

cat > aegis/core/llm.py <<'EOF'
from aegis.providers.ollama import OllamaProvider


class LLM:

    def __init__(self):

        self.provider = OllamaProvider()

    def generate(self, prompt: str):

        return self.provider.generate(prompt)


llm = LLM()
EOF

###############################################################################
echo "==> Updating Chat CLI"

cat > aegis/cli/__init__.py <<'EOF'
import typer

from aegis.version import __version__
from aegis.config import DEFAULT_MODEL
from aegis.core.llm import llm

app = typer.Typer()


@app.command()
def version():
    typer.echo(__version__)


@app.command()
def chat():

    typer.echo("")
    typer.echo(f"🛡️  Aegis v{__version__}")
    typer.echo("")
    typer.echo(f"Model : {DEFAULT_MODEL}")
    typer.echo("Provider : Ollama")
    typer.echo("")
    typer.echo("Type 'exit' to quit.")
    typer.echo("")

    while True:

        try:
            prompt = input("You > ").strip()

        except (EOFError, KeyboardInterrupt):

            typer.echo("\nGoodbye.")
            break

        if not prompt:
            continue

        if prompt.lower() in ("exit", "quit"):

            typer.echo("Goodbye.")
            break

        typer.echo("")
        typer.echo("Thinking...\n")

        try:

            answer = llm.generate(prompt)

            typer.echo(answer)

        except Exception as e:

            typer.secho(
                f"Provider Error: {e}",
                fg="red"
            )

        typer.echo("")
EOF

###############################################################################
echo "==> Reinstalling"

pip install -e .

###############################################################################
echo
echo "======================================================="
echo "DONE"
echo
echo "Run:"
echo
echo "ollama serve"
echo
echo "Then:"
echo
echo "aegis chat"
echo
echo "======================================================="
