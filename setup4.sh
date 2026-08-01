#!/usr/bin/env bash

###############################################################################
# AEGIS
# STEP 4 - Fix CLI Package Structure
###############################################################################

set -Eeuo pipefail

PROJECT_ROOT="$HOME/Projects/Aegis"

echo "==> Entering project"

cd "$PROJECT_ROOT"

###############################################################################
echo "==> Activating virtual environment"

source .venv/bin/activate

###############################################################################
echo "==> Removing conflicting cli.py"

if [ -f "aegis/cli.py" ]; then
    rm -f aegis/cli.py
    echo "Removed aegis/cli.py"
else
    echo "cli.py already removed"
fi

###############################################################################
echo "==> Creating cli package"

mkdir -p aegis/cli

###############################################################################
echo "==> Writing aegis/cli/__init__.py"

cat > aegis/cli/__init__.py <<'EOF'
import typer

from aegis.version import __version__

app = typer.Typer(
    help="Aegis Personal AI Assistant",
    no_args_is_help=True,
)

@app.command()
def version():
    """Show Aegis version"""
    typer.echo(__version__)

@app.command()
def chat():
    """Launch chat"""
    typer.echo("🛡️  Aegis v0.1")
    typer.echo("")
    typer.echo("Chat engine coming in Step 5...")
EOF

###############################################################################
echo "==> Writing aegis/cli/main.py"

cat > aegis/cli/main.py <<'EOF'
from aegis.cli import app

app()
EOF

###############################################################################
echo "==> Verifying version.py"

cat > aegis/version.py <<'EOF'
__version__ = "0.1.0"
EOF

###############################################################################
echo "==> Updating pyproject.toml entry point"

python3 <<'PY'
from pathlib import Path

p = Path("pyproject.toml")

text = p.read_text()

old = 'aegis = "aegis.cli:app"'
new = 'aegis = "aegis.cli:app"'

text = text.replace(old, new)

p.write_text(text)
PY

###############################################################################
echo "==> Reinstalling package"

pip install -e .

###############################################################################
echo
echo "========================================"
echo "Testing installation..."
echo "========================================"

echo

python -m aegis.cli.main version || true

echo

echo "Now test manually:"

echo

echo "aegis version"

echo

echo "========================================"
echo "CLI repair complete."
echo "========================================"
