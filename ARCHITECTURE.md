# Architecture

## Implemented runtime paths

```text
CLI chat
  -> Orchestrator
     -> Model router
     -> Ollama provider
     -> SQLAlchemy chat session store

CLI plan
  -> Planner agent
     -> optional read-only project-context resolver
        -> persisted aggregate metadata via SQLite read-only mode
        -> fresh aggregate ProjectScanner metadata
     -> Ollama provider

CLI tools
  -> Tool registry
     -> contained filesystem list/read/search tools

CLI project commands / project scanner-indexer Python API
  -> recursive metadata scanner
  -> separate sqlite3 project-index store
```

The `project scan` command uses only the scanner and does not construct or write
to the project-index database. Index, list, show, and remove construct the
project repository lazily. The planner does not sit in the chat path. Tools are invoked only by explicit
CLI commands and are not available to the orchestrator or model. The terminal
implementation remains in source for future redesign but is not registered.

Planner project context contains only aggregate scanner/index metadata. It is
wrapped as explicitly untrusted, deterministic JSON. It contains no filenames,
file contents, environment variables, Git history, or secrets and cannot change
the planner response schema or validation contract.

## Storage

- `aegis.db`: SQLAlchemy tables `sessions` and `messages` for chat history.
- `data/project_index.db`: raw sqlite3 table `indexed_projects`.

The stores intentionally remain separate. Their paths are defined centrally in
`aegis.config`. Schema initialization is explicit and occurs when the relevant
persistence component is instantiated, not during informational imports.
The project root defaults to the current working directory and can be overridden
with `AEGIS_PROJECT_ROOT`.

## Planned, not implemented

Discord, browser and Git integrations, vision input, autonomous tool use,
specialist agents, long-term memory agents, and executable skills are future
work. Empty package directories are placeholders, not working components.
