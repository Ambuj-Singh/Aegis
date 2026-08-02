# Aegis 0.1.0b1 Beta Guide

Aegis 0.1.0b1 is intended for controlled local evaluation on WSL or Linux. It
provides a human-approved coding workflow; it is not an autonomous or
OS-sandboxed coding agent.

## Requirements

- Python 3.12 or newer
- A local Ollama service
- Git for obtaining and inspecting the source repository
- A POSIX environment for complete process-group timeout cleanup

The coding workflow uses `qwen3-coder:latest` by default. Chat routing uses
`gemma3:4b`. `qwen3-vl:8b` is listed by the model-status command but vision input
is not implemented in this beta.

```bash
ollama pull qwen3-coder:latest
ollama pull gemma3:4b
```

## WSL/Linux installation

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install '.[dev]'
aegis version
aegis models
```

The expected version is `0.1.0b1`.

## Configuration

Whitespace-only values for the four Ollama/model overrides fall back to their
documented defaults.

| Variable | Default | Purpose |
|---|---|---|
| `AEGIS_PROJECT_ROOT` | Process working directory | Root for chat and project-index database paths and manual filesystem tools |
| `AEGIS_OLLAMA_URL` | `http://localhost:11434` | Ollama HTTP endpoint |
| `AEGIS_FAST_MODEL` | `gemma3:4b` | Chat model for non-coding prompts |
| `AEGIS_CODING_MODEL` | `qwen3-coder:latest` | Planner, coder, and reviewer model |
| `AEGIS_VISION_MODEL` | `qwen3-vl:8b` | Reserved configured vision model; vision input is unavailable |

With `AEGIS_PROJECT_ROOT=/work/aegis-runtime`, chat data is stored at
`/work/aegis-runtime/aegis.db` and the separate project index is stored at
`/work/aegis-runtime/data/project_index.db`. Informational imports, version, and
help commands do not create either database.

## First-run walkthrough

Always copy the demo before applying a proposal:

```bash
demo_root="$(mktemp -d)/demo-python-project"
cp -R examples/demo-python-project "$demo_root"
python -m pytest -q "$demo_root/test_calculator.py"

aegis project scan "$demo_root"
aegis plan \
  "Add subtraction to calculator.py, create status.py, update test_calculator.py, then remove legacy.py" \
  --project "$demo_root" --with-source
aegis code \
  "Add subtraction to calculator.py, create status.py, update test_calculator.py, then remove legacy.py" \
  --project "$demo_root"
aegis code \
  "Add subtraction to calculator.py, create status.py, update test_calculator.py, then remove legacy.py" \
  --project "$demo_root" --review
aegis code \
  "Add subtraction to calculator.py, create status.py, update test_calculator.py, then remove legacy.py" \
  --project "$demo_root" --apply --dry-run
```

After inspecting the generated patch, application can be requested with
`--apply`. Aegis asks before modifying files. Adding `--validate` requests a
second confirmation before any allowlisted commands run. Adding `--review`
performs advisory review after successful application and after validation when
requested.

The intended demonstration outcome is:

- Created: `status.py`, containing `STATUS = "ready"`.
- Modified: `calculator.py`, retaining `add()` and adding `subtract()`.
- Deleted: `legacy.py`.
- Tests: `python -m pytest -q test_calculator.py` passes after
  `test_calculator.py` is updated to cover subtraction and status.

The model proposes complete desired UTF-8 contents; Aegis generates the unified
diffs deterministically and verifies their exact in-memory results. Replacement
targets must have been retrieved completely. The current patch representation
rejects unrepresentable newline conversions and empty-file create/delete
operations. The automated beta acceptance suite uses deterministic model
transport stubs to reproduce the exact create/replace/delete result without
touching the checked-in demo. Git integration is planned as a separate milestone
and is not part of this workflow.

## Workflow behavior

- Proposal-only and pre-apply review are read-only.
- `--apply` previews the validated result and asks for confirmation.
- `--apply --dry-run` performs no writes, directory creation, temporary-file
  creation, or command execution.
- `--validate` is available only after application and has a separate approval.
- `--review` is opt-in and cannot alter the proposal or applied files.
- Application failure attempts transactional rollback.
- Validation and reviewer failures leave a successfully applied patch in place.

## Reproducible beta check

From any working directory:

```bash
/path/to/Aegis/scripts/beta_check.sh
```

The script uses temporary source, build, and virtual-environment directories,
cleans them on exit, and does not activate or alter the caller's environment.

## Beta checklist

- [x] Package and console script install from a wheel.
- [x] Version and distribution metadata agree on `0.1.0b1`.
- [x] Planner, coder, executor, validation, and reviewer workflow is integrated.
- [x] Proposal-only, review-only, cancellation, and dry-run are non-mutating.
- [x] Create, modify, and delete application is acceptance-tested.
- [x] Validation and reviewer failure behavior is acceptance-tested.
- [x] Project scan and index lifecycle is acceptance-tested.
- [x] Source, patch, validation, rollback, and reviewer security regressions run.
- [x] Informational commands are persistence-free.
- [ ] OS-level execution and network sandboxing; not part of this beta.
- [ ] Autonomous remediation; not part of this beta.

## Troubleshooting

- `Cannot connect to Ollama`: confirm `ollama serve` is running and check
  `AEGIS_OLLAMA_URL`.
- Missing model marks in `aegis models`: pull the configured model name or set
  the corresponding environment override.
- Project lookup failure: use an absolute/direct path or run `aegis project
  index <path>` and then select the reported ID.
- Failed validation: inspect retained stdout/stderr. The patch remains applied.
- Failed reviewer output: inspect the proposal and applied files manually. The
  reviewer does not roll back.
