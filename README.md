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

Project inspection and indexing commands:

```bash
aegis project scan /path/to/project
aegis project index /path/to/project
aegis project list
aegis project show 1
aegis project remove 1
```

`project scan` is read-only. The other project commands use the separate
project-index database configured by `PROJECT_INDEX_DATABASE_PATH`.

## Implemented

- Streaming chat through Ollama with keyword-based model routing.
- Persistent chat history in a local SQLAlchemy/SQLite database.
- A planner that parses and validates structured model output.
- Project scanning, summaries, and CLI management of a separate SQLite project
  index.
- Project-contained file listing, reading, and text search tools.

## Incomplete or deliberately disabled

- Tools are manual CLI utilities and are not connected to the orchestrator.
- The terminal tool is not registered because its current allowlist is not a
  sufficient execution sandbox.
- Vision input, Discord, browser/Git integrations, specialist agents, memory
  agents, and skill execution are not implemented.

Runtime database files are created only when their corresponding persistence
features are used. See `ARCHITECTURE.md` for boundaries and storage details.
Paths default to the current working directory; set `AEGIS_PROJECT_ROOT` to
select a project explicitly.
