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
     -> optional source retriever (`--with-source` only)
        -> contained candidate enumeration
        -> deterministic keyword scoring
        -> bounded UTF-8 excerpts in a separate untrusted-data wrapper
     -> Ollama provider

CLI code
  -> read-only project-context resolver
  -> bounded source retriever
  -> validated Planner agent result (unless `--no-plan`)
  -> Coder agent
     -> bounded structured JSON proposal validation
     -> contained target and exact patch-header validation
  -> inert human-readable patch and command display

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

Source retrieval is never automatic. It rejects every symlink and excludes
secrets, databases, binary/non-UTF-8 files, generated output, dependencies, and
oversized files. Only relative paths and bounded excerpts enter the source
wrapper; warnings remain outside model context.

The coder path is proposal-only. Project metadata, source excerpts, and the
optional structured planner result use separate untrusted-data boundaries; the
planner's raw response is never forwarded. Proposed target paths reuse source
retrieval containment and exclusions. Existing files are required for modify
and delete; create targets must be absent. Missing create-parent directories
are allowed only beneath permitted, non-symlink ancestors and are never
created. Patch validation checks size and exact old/new headers for the declared
target but does not apply, deeply parse, or simulate diff contents. Suggested
validation commands are display-only strings and are never executed.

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
patch application, additional specialist agents, long-term memory agents, and
executable skills are future work. Empty package directories are placeholders,
not working components.
