#!/usr/bin/env bash
set -euo pipefail

source .venv/bin/activate

git pull

pip install -U -r requirements.txt

echo "Updated."

