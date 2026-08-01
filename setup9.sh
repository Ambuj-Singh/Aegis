#!/usr/bin/env bash
###############################################################################
# AEGIS
# STEP 9 - Build Orchestrator
###############################################################################

set -Eeuo pipefail

PROJECT_ROOT="$HOME/Projects/Aegis"
VENV="$PROJECT_ROOT/.venv"

fail() {
    echo "ERROR: $1"
    exit 1
}

echo "==> Entering project"

cd "$PROJECT_ROOT"

[ -f "$VENV/bin/activate" ] || fail "Virtual environment missing"

source "$VENV/bin/activate"

mkdir -p backups

STAMP=$(date +%Y%m%d_%H%M%S)

echo "==> Backing up"

for f in \
    aegis/core/orchestrator.py \
    aegis/core/session.py \
    aegis/cli/__init__.py
do
    [ -f "$f" ] && cp "$f" backups/$(basename "$f").$STAMP.bak
done

###############################################################################
echo "==> Writing Session Manager"

cat > aegis/core/session.py <<'PYTHON'
from aegis.database.database import SessionLocal
from aegis.database.database import ChatSession
from aegis.database.database import ChatMessage


class SessionManager:

    def __init__(self):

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

    def history(self):

        rows = (
            self.db.query(ChatMessage)
            .filter(ChatMessage.session_id == self.session.id)
            .order_by(ChatMessage.id)
            .all()
        )

        return [
            {
                "role": r.role,
                "content": r.content
            }
            for r in rows
        ]

    def save(self, role, content):

        self.db.add(

            ChatMessage(

                session_id=self.session.id,

                role=role,

                content=content

            )

        )

        self.db.commit()
PYTHON

###############################################################################
echo "==> Writing Orchestrator"

cat > aegis/core/orchestrator.py <<'PYTHON'
from aegis.core.session import SessionManager
from aegis.core.llm import llm


SYSTEM_PROMPT = """
You are Aegis.

A local-first AI operating system.

You are an expert software engineer.

Remember everything said during this session.

Be concise.

Be accurate.

Never invent facts.
""".strip()


class Orchestrator:

    def __init__(self):

        self.session = SessionManager()

    def chat(self, prompt: str):

        history = [

            {

                "role": "system",

                "content": SYSTEM_PROMPT

            }

        ]

        history.extend(

            self.session.history()

        )

        history.append(

            {

                "role": "user",

                "content": prompt

            }

        )

        answer = llm.chat(history)

        self.session.save("user", prompt)

        self.session.save("assistant", answer)

        return answer


orchestrator = Orchestrator()
PYTHON

###############################################################################
echo "==> Updating CLI"

cat > aegis/cli/__init__.py <<'PYTHON'
import typer

from aegis.version import __version__
from aegis.config import DEFAULT_MODEL
from aegis.core.orchestrator import orchestrator

app = typer.Typer()


@app.command()
def version():

    typer.echo(__version__)


@app.command()
def chat():

    typer.echo()

    typer.echo(f"🛡️  Aegis v{__version__}")

    typer.echo()

    typer.echo(f"Model    : {DEFAULT_MODEL}")

    typer.echo("Provider : Ollama")

    typer.echo("Storage  : SQLite")

    typer.echo()

    typer.echo("Type exit to quit.")

    typer.echo()

    while True:

        prompt = input("You > ").strip()

        if not prompt:

            continue

        if prompt.lower() in (

            "exit",

            "quit"

        ):

            break

        typer.echo()

        typer.echo("Thinking...\n")

        try:

            answer = orchestrator.chat(prompt)

            typer.echo(answer)

        except Exception as e:

            typer.secho(

                str(e),

                fg="red"

            )

        typer.echo()
PYTHON

###############################################################################

echo "==> Installing"

pip install -e .

python -m compileall aegis

echo

echo "==========================================="

echo "SUCCESS"

echo

echo "Run"

echo

echo "aegis chat"

echo

echo "Ask"

echo

echo "Hello"

echo "My name is Ambuj"

echo "What is my name?"

echo

echo "Exit"

echo

echo "Run again"

echo

echo "aegis chat"

echo

echo "What is my name?"

echo

echo "If it remembers..."

echo

echo "SQLite persistence works."

echo

echo "==========================================="
