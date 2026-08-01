# Aegis

Aegis is an early local-first AI assistant prototype. Its current working
surface is a Typer command-line application backed by a local Ollama service.

## Installation

Aegis requires Python 3.12 or newer and a separately installed Ollama service.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
```

Useful commands:

```bash
aegis version
aegis models
aegis chat
aegis plan "Describe a safe implementation plan"
aegis tools list
python -m aegis.cli --help
pytest
```

## Implemented

- Streaming chat through Ollama with keyword-based model routing.
- Persistent chat history in a local SQLAlchemy/SQLite database.
- A planner that parses and validates structured model output.
- Project scanning, summaries, and a separate SQLite project index.
- Project-contained file listing, reading, and text search tools.

## Incomplete or deliberately disabled

- Tools are manual CLI utilities and are not connected to the orchestrator.
- The terminal tool is not registered because its current allowlist is not a
  sufficient execution sandbox.
- Project indexing has a Python API but no CLI command.
- Vision input, Discord, browser/Git integrations, specialist agents, memory
  agents, and skill execution are not implemented.

Runtime database files are created only when their corresponding persistence
features are used. See `ARCHITECTURE.md` for boundaries and storage details.
Paths default to the current working directory; set `AEGIS_PROJECT_ROOT` to
select a project explicitly.
