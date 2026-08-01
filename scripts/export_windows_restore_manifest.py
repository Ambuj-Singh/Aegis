#!/usr/bin/env python3

"""
Aegis Windows Restore Manifest Generator

Creates a complete snapshot of the current development environment
so the project can be restored easily on Windows or another machine.
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path.cwd()
OUTPUT = ROOT / "restore_manifest"

OUTPUT.mkdir(exist_ok=True)


def run(command):
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            check=True,
        )
        return result.stdout.strip()
    except Exception:
        return None


def write_file(name: str, content: str | None):
    if content:
        (OUTPUT / name).write_text(content, encoding="utf-8")


# -------------------------------------------------------
# General Information
# -------------------------------------------------------

manifest = {
    "generated_at": datetime.now().isoformat(),
    "project_root": str(ROOT),
    "platform": platform.platform(),
    "python_version": platform.python_version(),
    "python_executable": sys.executable,
    "virtual_environment": os.environ.get("VIRTUAL_ENV"),
}

# -------------------------------------------------------
# Python Dependencies (uses current venv)
# -------------------------------------------------------

requirements = run(
    [sys.executable, "-m", "pip", "freeze"]
)

write_file("requirements.txt", requirements)

manifest["pip_package_count"] = (
    len(requirements.splitlines())
    if requirements
    else 0
)

# -------------------------------------------------------
# Git
# -------------------------------------------------------

manifest["git"] = {
    "version": run(["git", "--version"]),
    "branch": run(["git", "branch", "--show-current"]),
    "commit": run(["git", "rev-parse", "HEAD"]),
    "remote": run(["git", "remote", "-v"]),
}

write_file(
    "git_config.txt",
    run(["git", "config", "--list"]),
)

# -------------------------------------------------------
# Ollama
# -------------------------------------------------------

manifest["ollama"] = {
    "version": run(["ollama", "--version"]),
}

write_file(
    "ollama_models.txt",
    run(["ollama", "list"]),
)

# -------------------------------------------------------
# VS Code Extensions
# -------------------------------------------------------

write_file(
    "vscode_extensions.txt",
    run(["code", "--list-extensions"]),
)

# -------------------------------------------------------
# Environment Variables
# -------------------------------------------------------

interesting = [
    "OLLAMA_HOST",
    "OLLAMA_BASE_URL",
    "MODEL",
    "EMBED_MODEL",
    "PATH",
]

manifest["environment"] = {
    key: os.environ[key]
    for key in interesting
    if key in os.environ
}

# -------------------------------------------------------
# SQLite Databases
# -------------------------------------------------------

databases = []

for db in ROOT.rglob("*.db"):
    databases.append(
        {
            "path": str(db.relative_to(ROOT)),
            "size_bytes": db.stat().st_size,
        }
    )

manifest["sqlite_databases"] = databases

# -------------------------------------------------------
# Project Statistics
# -------------------------------------------------------

file_count = 0
dir_count = 0

for path in ROOT.rglob("*"):
    if path.is_file():
        file_count += 1
    elif path.is_dir():
        dir_count += 1

manifest["project"] = {
    "files": file_count,
    "directories": dir_count,
}

# -------------------------------------------------------
# System Tools
# -------------------------------------------------------

tools = [
    "python",
    "git",
    "ollama",
    "node",
    "npm",
    "pnpm",
    "docker",
    "cmake",
    "gcc",
]

manifest["installed_tools"] = {
    tool: shutil.which(tool)
    for tool in tools
}

# -------------------------------------------------------
# Write Manifest
# -------------------------------------------------------

with open(
    OUTPUT / "restore_manifest.json",
    "w",
    encoding="utf-8",
) as f:
    json.dump(
        manifest,
        f,
        indent=4,
    )

print("=" * 60)
print("Aegis Restore Manifest Generated")
print("=" * 60)

for file in sorted(OUTPUT.iterdir()):
    print("✓", file.name)

print("\nDone.")

