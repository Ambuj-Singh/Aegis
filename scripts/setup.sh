#!/usr/bin/env bash
set -euo pipefail

echo "Setting up Aegis..."

python -m venv .venv

source .venv/bin/activate

python -m pip install --upgrade pip

if [ -f requirements.txt ]; then
    pip install -r requirements.txt
fi

echo "Setup complete."
