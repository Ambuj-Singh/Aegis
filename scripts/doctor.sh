#!/usr/bin/env bash
set -euo pipefail

echo "======================================"
echo " AEGIS DOCTOR"
echo "======================================"

python --version
git --version

if command -v ollama >/dev/null; then
    echo "[OK] Ollama"
else
    echo "[FAIL] Ollama"
fi

if [ -d ".venv" ]; then
    echo "[OK] Virtual Environment"
else
    echo "[FAIL] Missing Virtual Environment"
fi

if [ -f "data/project_index.db" ]; then
    echo "[OK] Project Index"
else
    echo "[WARN] Project Index Missing"
fi

echo
echo "Doctor complete.”

