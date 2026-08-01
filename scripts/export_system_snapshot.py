#!/usr/bin/env python3

"""
Aegis Disaster Recovery Snapshot

Creates a complete snapshot of the current development
environment so it can be restored on another machine.

Author: Aegis
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import socket
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path.cwd()
OUTPUT = ROOT / "restore_snapshot"
OUTPUT.mkdir(exist_ok=True)


def run(cmd):
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=20,
        )
        return result.stdout.strip()
    except Exception:
        return None


def save(filename, content):
    if content:
        (OUTPUT / filename).write_text(
            content,
            encoding="utf-8",
        )


print("=" * 60)
print("Creating Disaster Recovery Snapshot")
print("=" * 60)

manifest = {}

############################################################
# General
############################################################

manifest["generated"] = datetime.utcnow().isoformat() + "Z"

manifest["system"] = {
    "hostname": socket.gethostname(),
    "platform": platform.platform(),
    "machine": platform.machine(),
    "processor": platform.processor(),
    "python": platform.python_version(),
    "python_executable": sys.executable,
    "virtualenv": os.environ.get("VIRTUAL_ENV"),
    "cwd": str(ROOT),
}

############################################################
# Requirements
############################################################

save(
    "requirements.txt",
    run([sys.executable, "-m", "pip", "freeze"]),
)

############################################################
# Git
############################################################

git = {
    "version": run(["git", "--version"]),
    "branch": run(["git", "branch", "--show-current"]),
    "commit": run(["git", "rev-parse", "HEAD"]),
    "remote": run(["git", "remote", "-v"]),
}

manifest["git"] = git

save(
    "git_config.txt",
    run(["git", "config", "--list"]),
)

############################################################
# Ollama
############################################################

manifest["ollama"] = {
    "version": run(["ollama", "--version"]),
}

save(
    "ollama_models.txt",
    run(["ollama", "list"]),
)

############################################################
# VS Code
############################################################

save(
    "vscode_extensions.txt",
    run(["code", "--list-extensions"]),
)

############################################################
# Linux Packages
############################################################

apt = run(["apt-mark", "showmanual"])

if apt:
    save(
        "apt_packages.txt",
        apt,
    )

############################################################
# Hardware
############################################################

hardware = {
    "cpu": run(["lscpu"]),
    "memory": run(["free", "-h"]),
    "disk": run(["df", "-h"]),
}

manifest["hardware"] = hardware

save("cpu.txt", hardware["cpu"])
save("memory.txt", hardware["memory"])
save("disk.txt", hardware["disk"])

############################################################
# NVIDIA
############################################################

save(
    "nvidia.txt",
    run(["nvidia-smi"]),
)

############################################################
# Java
############################################################

save(
    "java_version.txt",
    run(["java", "-version"]),
)

############################################################
# Docker
############################################################

save(
    "docker_version.txt",
    run(["docker", "--version"]),
)

save(
    "docker_images.txt",
    run(["docker", "images"]),
)

save(
    "docker_containers.txt",
    run(["docker", "ps", "-a"]),
)

############################################################
# Node
############################################################

node = {
    "node": run(["node", "--version"]),
    "npm": run(["npm", "--version"]),
    "pnpm": run(["pnpm", "--version"]),
}

manifest["node"] = node

############################################################
# Build Tools
############################################################

manifest["build_tools"] = {
    "gcc": run(["gcc", "--version"]),
    "cmake": run(["cmake", "--version"]),
    "make": run(["make", "--version"]),
}

############################################################
# Databases
############################################################

dbs = []

for db in ROOT.rglob("*.db"):
    dbs.append({
        "path": str(db.relative_to(ROOT)),
        "size": db.stat().st_size,
    })

manifest["sqlite"] = dbs

############################################################
# Environment Variables
############################################################

interesting = [
    "OLLAMA_HOST",
    "OLLAMA_BASE_URL",
    "MODEL",
    "EMBED_MODEL",
    "PATH",
]

manifest["environment"] = {}

for key in interesting:
    if key in os.environ:
        manifest["environment"][key] = os.environ[key]

############################################################
# Project Statistics
############################################################

files = 0
dirs = 0

for p in ROOT.rglob("*"):
    if p.is_file():
        files += 1
    elif p.is_dir():
        dirs += 1

manifest["project"] = {
    "files": files,
    "directories": dirs,
}

############################################################
# Shell Config
############################################################

home = Path.home()

for name in [
    ".bashrc",
    ".profile",
    ".zshrc",
]:
    path = home / name
    if path.exists():
        shutil.copy2(
            path,
            OUTPUT / name,
        )

############################################################
# Save Manifest
############################################################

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

############################################################
# Summary
############################################################

print()
print("=" * 60)
print("Snapshot Complete")
print("=" * 60)

for f in sorted(OUTPUT.iterdir()):
    print("✓", f.name)

print()
print("Total files:", len(list(OUTPUT.iterdir())))
print()
print("Restore snapshot created successfully.")
