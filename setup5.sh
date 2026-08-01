#!/usr/bin/env bash

###############################################################################
# AEGIS
# STEP 5 - Interactive Chat CLI
###############################################################################

set -Eeuo pipefail

PROJECT_ROOT="$HOME/Projects/Aegis"

echo "==> Entering project"

cd "$PROJECT_ROOT"

echo "==> Activating virtual environment"

source .venv/bin/activate

###############################################################################
echo "==> Backing up existing files"

mkdir -p backups

timestamp=$(date +%Y%m%d_%H%M%S)

cp aegis/cli/__init__.py "backups/cli_init_${timestamp}.bak"

###############################################################################
echo "==> Writing CLI"

cat > aegis/cli/__init__.py <<'EOF'
import typer

from aegis.version import __version__
from aegis.config import DEFAULT_MODEL

app = typer.Typer(
    help="Aegis Personal AI Assistant",
    no_args_is_help=True,
)

@app.command()
def version():
    typer.echo(__version__)

@app.command()
def chat():

    typer.echo("")
    typer.echo("🛡️  Aegis v{}".format(__version__))
    typer.echo("")
    typer.echo(f"Model    : {DEFAULT_MODEL}")
    typer.echo("Provider : Ollama")
    typer.echo("")
    typer.echo("Type 'exit' to quit.")
    typer.echo("")

    while True:

        try:

            user = input("You > ").strip()

        except (KeyboardInterrupt, EOFError):

            typer.echo("\nGoodbye.")
            break

        if not user:
            continue

        if user.lower() in ("exit", "quit"):

            typer.echo("Goodbye.")

            break

        typer.echo("")
        typer.echo("Aegis > (LLM integration in next milestone)")
        typer.echo("")
EOF

###############################################################################
echo "==> Reinstalling package"

pip install -e .

###############################################################################
echo "==> Testing"

python -m aegis.cli.main version

echo
echo "========================================="
echo "SUCCESS"
echo
echo "Run:"
echo
echo "aegis chat"
echo
echo "========================================="
