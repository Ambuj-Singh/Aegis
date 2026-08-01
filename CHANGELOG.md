# Changelog

All notable changes to Aegis are documented here.

## Unreleased

No changes recorded yet.

## 0.1.0b1 - 2026-08-01

First controlled beta release.

### Added

- Installable Typer CLI with chat, planning, coding, and project-index commands.
- Read-only project scanning, metadata context, and bounded source retrieval.
- Validated planner, coder proposal, and read-only reviewer model contracts.
- Approval-gated create, modify, and delete patch application with rollback on
  application failure.
- Separately approved allowlisted validation with bounded output and timeouts.
- Isolated project-index and chat SQLite persistence.
- End-to-end acceptance, packaging, security, and rollback regression coverage.

### Security boundaries

- Source and target paths are project-contained and reject symlink traversal.
- Secrets, databases, generated output, binary files, and non-UTF-8 files are
  excluded from source context.
- Validation never uses a shell and rejected commands never reach process
  creation.
- Reviewer verdicts are advisory and cannot mutate files or run commands.

### Known limitations

- Validation executes approved project-controlled test/build code without an OS
  or network sandbox.
- Validation or review failure does not automatically roll back an applied patch.
- Ollama model output is nondeterministic and requires human review.
- Browser, Discord, Git automation, autonomous remediation, embeddings, and
  long-term memory are not implemented.
