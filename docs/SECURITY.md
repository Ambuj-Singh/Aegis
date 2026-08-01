# Security Model

Aegis 0.1.0b1 uses layered validation and explicit human approval. These
controls reduce accidental scope expansion but do not form an operating-system
sandbox.

## Project and source boundaries

- Project roots and requested paths are normalized and resolved before use.
- Source retrieval and patch targets must remain beneath the selected root.
- Symlinks are not traversed, including symlinks whose targets remain inside the
  project.
- Source retrieval excludes `.git`, virtual environments, dependencies,
  generated/build output, caches, databases, binary or non-UTF-8 files, private
  keys, environment files, credentials, and oversized files.
- Only bounded relative-path source excerpts enter model context.
- Environment variables, Git history, database contents, and secrets are not
  intentional model inputs.

Retrieved source, planner data, coder patches, executor evidence, validation
output, and reviewer output are all treated as untrusted data. Their wrappers
use deterministic JSON, distinct delimiters, delimiter escaping, and exact
UTF-8 byte limits.

## Patch proposals and application

- Coder output must match a strict structured JSON contract.
- Operations are limited to create, modify, and delete.
- Every unified diff may address exactly one normalized declared target.
- Patch headers must exactly match the target and operation.
- Existing targets receive content hashes and filesystem identity snapshots.
- All targets are revalidated immediately before mutation.
- Create and modify results are calculated in memory and staged before mutation.
- Deletes occur after create/modify outputs have been staged.
- Stale, malformed, overlapping, ambiguous, partially applicable, or
  context-mismatched patches are rejected.

Application requires explicit confirmation unless `--yes` is supplied.
`--dry-run` is strictly non-mutating.

## Rollback guarantees and limits

If application fails after mutation starts, Aegis attempts to restore exact
original bytes and remove created files, temporary artifacts, and empty
executor-created directories. File modes and timestamps are restored where the
platform supports them. Rollback success or failure is reported explicitly.

Multi-file application is transaction-like, but the filesystem does not provide
simultaneous atomicity across every target. Process termination, device failure,
permissions changes, or concurrent external mutation can prevent complete
rollback. Validation or review failure occurs after successful application and
does not trigger rollback.

## Validation boundary

Validation is opt-in after successful application and requires a separate
confirmation unless `--yes` is supplied. Commands are classified before
confirmation and revalidated before launch.

Allowed command families are narrowly constrained forms of:

- `pytest`
- `python -m pytest`
- `python -m compileall`
- `ruff check`
- `mypy`
- selected npm test/lint/build scripts
- `npx --no-install` with restricted ESLint or TypeScript arguments
- selected Make targets
- project-contained, non-symlinked Gradle and Maven wrappers

Rejected classes include shells, shell operators, substitutions, redirection,
environment assignments, absolute executables, traversal, response files,
arbitrary Python scripts/modules, package installation, network clients, Git
mutation, Docker, privilege escalation, and filesystem mutation utilities.

Execution uses argv lists, `shell=False`, no stdin, a fixed project-root working
directory, a minimal environment, per-stream output limits, timeouts, and POSIX
process-group cleanup. Rejected commands never reach process creation.

Approved tests and build scripts still execute project-controlled code. They may
write build/test artifacts and access resources permitted by the operating
system. Aegis 0.1.0b1 has no container, filesystem sandbox, or network namespace.

## Reviewer boundary

Review is opt-in. The reviewer receives only validated structured planner and
coder fields, bounded source, relative executor results, and bounded validation
evidence. It receives no expected-state absolute paths, executable identities,
environment, databases, or Git history.

Reviewer output is validated against fixed verdict, severity, category, count,
path, duplicate, text, and encoded-byte constraints. The reviewer has no
executor, subprocess, validation runner, Git, database, or mutation access. Its
verdict is advisory and cannot reject, modify, remediate, revalidate, or roll
back a change.

## Reporting security issues

This repository does not currently document a private security-reporting
channel. Do not include secrets or exploit data in model prompts or public issue
reports. Coordinate a private channel with the repository owner before sharing
sensitive details.
