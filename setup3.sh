#!/usr/bin/env bash

###############################################################################
# AEGIS
# STEP 3 - Initialize Python Project
###############################################################################

set -Eeuo pipefail

PROJECT_ROOT="$HOME/Projects/Aegis"

echo "==> Entering project"

cd "$PROJECT_ROOT"

###############################################################################
echo "==> Creating directories"

mkdir -p aegis
mkdir -p tests
mkdir -p docs

###############################################################################
echo "==> Creating Python package"

touch aegis/__init__.py

###############################################################################
echo "==> version.py"

cat > aegis/version.py <<'EOF'
__version__ = "0.1.0"
EOF

###############################################################################
echo "==> config.py"

cat > aegis/config.py <<'EOF'
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

OLLAMA_URL = "http://localhost:11434"

DEFAULT_MODEL = "qwen3-vl:8b"
EOF

###############################################################################
echo "==> cli.py"

cat > aegis/cli.py <<'EOF'
import typer

app = typer.Typer(help="Aegis AI Assistant")

@app.command()
def chat():
    print("🛡️  Aegis v0.1")
    print()
    print("Chat interface coming soon...")

@app.command()
def version():
    from .version import __version__
    print(__version__)
EOF

###############################################################################
echo "==> main.py"

cat > aegis/main.py <<'EOF'
from .cli import app

if __name__ == "__main__":
    app()
EOF

###############################################################################
echo "==> README.md"

cat > README.md <<'EOF'
# Aegis

Personal Local AI Assistant

Current milestone:
- Python package initialized
EOF

###############################################################################
echo "==> requirements.txt"

cat > requirements.txt <<'EOF'
typer
rich
httpx
aiohttp
pydantic
python-dotenv
orjson
sqlalchemy
aiosqlite
GitPython
watchdog
psutil
discord.py
playwright
EOF

###############################################################################
echo "==> pyproject.toml"

cat > pyproject.toml <<'EOF'
[build-system]
requires = ["setuptools>=68", "wheel"]
build-backend = "setuptools.build_meta"

[project]
name = "aegis"
version = "0.1.0"
description = "Personal Local AI Assistant"
requires-python = ">=3.13"

dependencies = [
    "typer",
    "rich",
    "httpx",
    "aiohttp",
    "pydantic",
    "python-dotenv",
    "orjson",
    "sqlalchemy",
    "aiosqlite",
    "GitPython",
    "watchdog",
    "psutil",
    "discord.py",
    "playwright"
]

[project.scripts]
aegis = "aegis.cli:app"

[tool.setuptools]
packages = ["aegis"]
EOF

###############################################################################
echo "==> Installing package"

source .venv/bin/activate

pip install -e .

###############################################################################
echo
echo "========================================="
echo "Aegis Python project initialized."
echo
echo "Try:"
echo
echo "aegis version"
echo
echo "========================================="
