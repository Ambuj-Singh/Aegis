#!/usr/bin/env bash
set -euo pipefail

echo "Repairing..."

python -m pip install --upgrade pip

pip install -r requirements.txt --force-reinstall

echo "Repair complete."

