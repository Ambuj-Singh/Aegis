# Architecture

Aegis 0.1.0b1 packages the implemented paths below as a controlled beta. The
canonical distribution version is the literal in `aegis/version.py`; setuptools
reads that attribute dynamically without importing runtime CLI components.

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
     -> bounded desired-content JSON validation
     -> complete-source, containment, and target-state validation
     -> deterministic in-memory unified-diff generation and verification
  -> inert human-readable patch and command display
  -> optional approval-gated executor (`--apply`)
     -> strict in-process unified-diff parsing
     -> complete in-memory result calculation
     -> stale-state and containment revalidation
     -> staged per-file atomic replacement
     -> transaction-style rollback on failure
  -> optional separately approved validation (`--validate`, after apply only)
     -> complete command classification before confirmation
     -> executable/wrapper identity capture and immediate revalidation
     -> shell-free argv execution in a sanitized environment
     -> bounded output, timeout, and process-group cleanup
  -> optional read-only reviewer (`--review`)
     -> pre-apply validated proposal evidence, or
     -> post-apply executor and optional validation evidence
     -> separately delimited deterministic untrusted-data wrappers
     -> bounded and strictly validated structured review result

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

Coder generation is proposal-only. Project metadata, source excerpts, and the
optional structured planner result use separate untrusted-data boundaries; the
planner's raw response is never forwarded. The model supplies complete desired
UTF-8 contents for create and replace operations and no content for delete. It
cannot supply patch headers, hunks, coordinates, or counts. Proposed target
paths reuse source-retrieval containment and exclusions. Replacement requires a
complete, non-truncated retrieved source that exactly matches a fresh no-follow
read. Delete targets are captured completely; create targets must remain absent.
Missing create-parent directories are allowed only beneath permitted,
non-symlink ancestors and are never created during proposal generation.

Aegis generates unified diffs deterministically in memory, emits explicit hunk
counts, runs the strict parser, and verifies in memory that applying each patch
produces the exact desired bytes. The existing executor independently repeats
strict parsing, applicability, containment, and stale-state validation. The
current patch representation preserves compatible LF/CRLF and final-newline
states but rejects unrepresentable newline conversions and empty create/delete
operations. Suggested validation commands are display-only strings until the
separate approved validation phase.

Execution is never automatic. Without `--apply`, coder output remains a
read-only proposal. With `--apply`, every change must carry a generation-time
snapshot and pass another complete preview before default-negative confirmation.
Targets are checked again after staging and immediately before mutation. All
create/modify payloads are calculated in memory and staged before replacements;
deletes follow staging and replacements. Failures restore original bytes, mode,
and timestamps where supported, remove created files, and clean temporary
artifacts. This is transactional rollback with atomic replacement per file, not
simultaneous multi-file filesystem atomicity. Validation commands remain inert
unless separately approved after a successful apply.

Validation commands become executable only when `--validate` follows a
successful apply. The runner parses without a shell, rejects commands outside a
narrow grammar, fixes the working directory to the project root, supplies no
stdin, and constructs a minimal environment rather than inheriting user or
credential variables. Rejected commands never reach process creation. Allowed
commands execute sequentially with per-stream output bounds and a timeout; on
POSIX, each command receives a new process group so timeout cleanup includes
children. Validation failure leaves the applied patch in place and is reported
as a separate failed phase.

Approved pytest, npm, Make, Gradle, and Maven validation runs execute
project-controlled code. The allowlist rejects direct network and installation
commands, but it is not a container, network namespace, or filesystem sandbox.

Review is never automatic. Pre-apply review receives validated planner and coder
fields plus bounded source context. Post-apply review runs only after successful
application and, when requested, after validation; source context is refreshed
read-only at that point. Executor paths and validation classifications/results
are supplied as structured evidence without absolute executable paths,
environment variables, expected-state paths, database contents, Git history, or
unbounded output. Planner raw responses are never forwarded.

Every reviewer evidence class has its own delimiter and deterministic compact
JSON encoding. Delimiter characters within untrusted source, patches, commands,
or output are escaped. Validation output receives an additional deterministic
review-evidence bound with explicit truncation flags, and the exact UTF-8 user
payload is subject to a complete evidence limit. Reviewer JSON is itself
untrusted and must pass fixed verdict, severity, category, count, text, path,
duplicate, and encoded-byte checks.

The reviewer has no executor, validation-runner, subprocess, Git, database, or
write capability. Its verdict is advisory: it cannot mutate or reject a patch,
run remediation, revalidate, or trigger rollback. Reviewer failure after apply
is reported separately and leaves the applied patch and validation result
unchanged.

## Storage

- `aegis.db`: SQLAlchemy tables `sessions` and `messages` for chat history.
- `data/project_index.db`: raw sqlite3 table `indexed_projects`.

The stores intentionally remain separate. Their paths are defined centrally in
`aegis.config`. Schema initialization is explicit and occurs when the relevant
persistence component is instantiated, not during informational imports.
The project root defaults to the current working directory and can be overridden
with `AEGIS_PROJECT_ROOT`.

The Ollama endpoint and configured model names retain local defaults and may be
overridden with `AEGIS_OLLAMA_URL`, `AEGIS_FAST_MODEL`,
`AEGIS_CODING_MODEL`, and `AEGIS_VISION_MODEL`. Empty or whitespace-only values
fall back to defaults. These settings introduce no credentials or remote-provider
configuration.

Release builds are produced from isolated source copies. The wheel contains the
runtime `aegis` packages; the source distribution additionally includes the beta
and security documentation, deterministic demo, beta check script, and tests.
Databases, caches, virtual environments, executor artifacts, backups, restore
snapshots, local model files, and generated test/build output are excluded.

## Planned, not implemented

Discord, browser and Git integrations, vision input, autonomous tool use,
reviewer-driven remediation, broader sandboxing, additional specialist agents,
long-term memory agents, and executable skills are future work. Remaining empty
package directories are placeholders, not working components.
