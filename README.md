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
aegis plan "Add an API endpoint" --project 1
aegis plan "Add an API endpoint" --project ./example-project
aegis plan "Add JWT authentication" --project . --with-source
aegis code "Add JWT authentication" --project .
aegis code "Add JWT authentication" --project . --no-plan
aegis code "Add JWT authentication" --project . --apply
aegis code "Add JWT authentication" --project . --apply --dry-run
aegis code "Add JWT authentication" --project . --apply --validate
aegis code "Add JWT authentication" --project . --review
aegis code "Add JWT authentication" --project . --apply --validate --review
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
Planner project context is also read-only: indexed metadata is queried through
a read-only SQLite connection, direct paths are never indexed, and fresh scans
include aggregate metadata only—not filenames or source contents.
Source retrieval is opt-in with `--with-source`. It applies strict containment,
secret/binary/generated-file exclusions, deterministic relevance scoring, and
encoded context limits. Use `--max-files`, `--max-file-bytes`, and
`--max-context-bytes` to reduce or expand the defaults.

`aegis code` is a strictly read-only proposal command. It always retrieves
bounded permitted source, runs the validated planner by default, and asks the
coder model for structured unified-diff proposals. `--no-plan` skips only the
planner. Proposed patches and validation commands are displayed as untrusted
review material; Aegis does not apply, simulate, or execute them. A create
proposal may name missing parent directories when every existing ancestor and
the complete target path are permitted; the command does not create those
directories. Limits are configurable with the source options plus
`--max-changes` and `--max-patch-bytes`.

Patch application is opt-in with `--apply`. Aegis validates the complete
proposal and previews all resulting changes before asking for explicit,
default-negative confirmation; `--yes` is the non-interactive approval flag.
`--dry-run` requires `--apply` and performs no writes or temporary-file
creation. Application uses an in-process unified-diff parser, stale-file hashes,
contained temporary files, atomic per-file replacement, and transaction-style
rollback. Suggested validation commands remain display-only unless `--validate`
is supplied and the separate validation phase is approved.

Validation remains opt-in after application. Add `--validate` to classify every
suggested command against a narrow allowlist and request a second confirmation;
`--yes` approves both application and validation non-interactively. Commands
run without a shell, with a fixed project-root working directory, no stdin, a
sanitized environment, bounded output, and a per-command timeout. Rejected
commands never execute. Validation stops on the first failure unless
`--continue-on-validation-failure` is supplied. A failed validation does not
roll back an applied patch.

Review is separately opt-in with `--review`. Without `--apply`, the reviewer
assesses the validated proposal without writing files or running commands. With
`--apply`, review occurs only after successful application and after validation
when validation was requested. The reviewer receives separately delimited,
bounded, structured evidence and returns a strictly validated verdict and
findings. A verdict never changes the proposal, executes remediation, rejects an
application, reruns validation, or triggers rollback. Invalid reviewer output is
reported as a review failure; an already applied patch remains applied.

## Implemented

- Streaming chat through Ollama with keyword-based model routing.
- Persistent chat history in a local SQLAlchemy/SQLite database.
- A planner that parses and validates structured model output.
- Optional read-only indexed or direct-path project context for planning.
- Opt-in bounded source retrieval for project-aware planning.
- Read-only, validated coder patch proposals with optional planner bypass.
- Approval-gated patch preview and application with stale-state protection and
  rollback.
- Separately approved allowlisted validation with timeouts and bounded output.
- Opt-in read-only pre-apply and post-apply structured review.
- Project scanning, summaries, and CLI management of a separate SQLite project
  index.
- Project-contained file listing, reading, and text search tools.

## Incomplete or deliberately disabled

- Tools are manual CLI utilities and are not connected to the orchestrator.
- The terminal tool is not registered because its current allowlist is not a
  sufficient execution sandbox.
- Validation is an initial allowlisted process policy, not an OS sandbox.
- Vision input, Discord, browser/Git integrations, autonomous remediation,
  additional specialist agents, memory agents, and skill execution are not
  implemented.

Runtime database files are created only when their corresponding persistence
features are used. See `ARCHITECTURE.md` for boundaries and storage details.
Paths default to the current working directory; set `AEGIS_PROJECT_ROOT` to
select a project explicitly.
