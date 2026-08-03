# Aegis

Aegis 0.1.0b1 is a controlled first beta of a local-first AI-assisted software
engineering CLI backed by a local Ollama service. It provides a complete,
human-approved plan → propose → apply → validate → review workflow.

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
aegis run create "Maintain a bounded control record" --domain example
aegis run list
aegis run status RUN_ID
aegis run approvals RUN_ID
aegis run approve RUN_ID REQUEST_ID --if-revision REVISION
aegis run reject RUN_ID REQUEST_ID --if-revision REVISION
aegis run cancel RUN_ID
aegis workspace list
aegis workspace list --include-discarded
aegis workspace status WORKSPACE_ID
aegis workspace verify WORKSPACE_ID
aegis workspace discard WORKSPACE_ID --if-revision REVISION
aegis checkpoint list WORKSPACE_ID
aegis checkpoint status WORKSPACE_ID CHECKPOINT_ID
aegis checkpoint verify WORKSPACE_ID CHECKPOINT_ID
python -m aegis.cli --help
pytest
```

`aegis version` must report `0.1.0b1`. The default coding model is
`qwen3-coder:latest`; chat routing uses `gemma3:4b`. See the
[beta guide](docs/BETA.md) for WSL/Linux setup, required model pulls, the demo,
and the complete first-run walkthrough.

## Configuration

| Variable | Default |
|---|---|
| `AEGIS_PROJECT_ROOT` | Current working directory |
| `AEGIS_OLLAMA_URL` | `http://localhost:11434` |
| `AEGIS_FAST_MODEL` | `gemma3:4b` |
| `AEGIS_CODING_MODEL` | `qwen3-coder:latest` |
| `AEGIS_VISION_MODEL` | `qwen3-vl:8b` |
| `AEGIS_RUN_STATE_ROOT` | `$XDG_STATE_HOME/aegis`, or `~/.local/state/aegis` |

Whitespace-only Ollama/model overrides fall back to their defaults. Database
locations are derived from `AEGIS_PROJECT_ROOT`: `aegis.db` stores chat history
and `data/project_index.db` stores the separate project index. Informational
imports and help/version commands do not create either database.

Bounded run-control records and disposable-workspace metadata use independent,
checksummed JSON records outside the project. Workspace payloads and immutable
checkpoints live under the same configured state root but remain separate from
the run records and both SQLite databases.
An absolute `AEGIS_RUN_STATE_ROOT` takes precedence. Otherwise an absolute,
control-character-free `XDG_STATE_HOME` selects `$XDG_STATE_HOME/aegis`;
invalid or relative XDG values fall back to `~/.local/state/aegis`. A relative
or malformed explicit override fails closed. Read-only run status/list
operations never create the state root or lock files.

The immutable authorization manifest remains the standing policy for a run.
Actions already granted for an exact capability and scope continue without a
new approval record. Trusted future controller code may represent an action
outside that manifest as one bounded, exact-action approval request. Aegis
computes its fingerprint from canonical bounded metadata and stores only the
fingerprint and a safe summary—not the underlying command, content, patch,
prompt, credential, or payload. Request creation atomically blocks the run and
releases its lease. Approval is single-use, does not broaden the permanent
manifest, and never starts or resumes a worker. Rejecting, expiring, or
cancelling a request cannot authorize it. At its expiry timestamp an approved
request is unusable; explicit internal expiry processing finalizes eligible
pending and approved-but-unconsumed requests so bounded retention can compact
them. Read-only views report effective expiry without changing state.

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
coder model for complete desired UTF-8 file contents. Aegis validates those
contents and generates canonical unified diffs deterministically. `--no-plan`
skips only the planner. Generated patches and suggested validation commands are
displayed as untrusted review material. A create
proposal may name missing parent directories when every existing ancestor and
the complete target path are permitted; the command does not create those
directories. Limits are configurable with the source options plus
`--max-changes` and `--max-patch-bytes`.

Replacement is allowed only when the complete original file was retrieved
without truncation and still matches a fresh no-follow read. The current patch
format preserves representable LF, CRLF, mixed unchanged-line, and final-newline
states, but rejects newline conversions it cannot reproduce byte-for-byte.
Empty-file creation and deletion are also rejected by the current strict hunk
format rather than silently approximated.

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
- Read-only desired-content proposals with deterministic Aegis-generated diffs
  and optional planner bypass.
- Approval-gated patch preview and application with stale-state protection and
  rollback.
- Separately approved allowlisted validation with timeouts and bounded output.
- Opt-in read-only pre-apply and post-apply structured review.
- Project scanning, summaries, and CLI management of a separate SQLite project
  index.
- Project-contained file listing, reading, and text search tools.
- Bounded persistent run-control records with immutable specifications,
  revision-CAS updates, leases, budgets, deterministic progress, and an atomic
  controller safe point.
- Domain-neutral, expiring, exact-action approval control records with
  confirmation-gated CLI resolution and single-use typed consumption.
- A POSIX-only disposable-workspace foundation with descriptor-relative source
  projection, immutable origin/internal checkpoints, exact fingerprints,
  aggregate storage reservations, leases, crash-recoverable internal restore,
  and typed receipts for separately recorded run audit events.
- Read-only, redacted workspace/checkpoint list, status, and verify commands,
  plus confirmation-gated discard. Checkpoint addressing always includes the
  owning workspace ID.
- Synchronous persistent-controller state coordination with explicitly bounded
  invocation, exact workspace binding, pre-charged attempts, deterministic
  checkpoint intents, and crash reconciliation across the separate run and
  workspace stores.
- One explicitly invoked production iteration worker that collects bounded
  context through a lease-bound disposable-workspace capability, requests one
  proposal from an explicitly configured loopback-only Ollama provider, parses
  complete-file-content JSON, generates deterministic diffs, runs bounded
  Python static checks, applies one crash-recoverable workspace transaction,
  optionally runs the narrow isolated Python-syntax recipe, and performs a
  deterministic evidence review before controller checkpoint commitment.
- A fail-closed behavioral-validation foundation with immutable pytest recipe
  policy, active Linux capability probing, trusted-runtime identity contracts,
  deterministic Aegis-owned test selection, copied validation inputs, workspace-
  owned reservations and transactions, bounded finalized receipts, redaction,
  cleanup/recovery coordination, and production-worker outcome mapping. This is
  not evidence that behavioral pytest is operational on a particular host.

## Incomplete or deliberately disabled

- Tools are manual CLI utilities and are not connected to the orchestrator.
- The terminal tool is not registered because its current allowlist is not a
  sufficient execution sandbox.
- Validation is an initial allowlisted process policy, not an OS sandbox.
- Vision input, Discord, browser/Git integrations, autonomous remediation,
  additional specialist agents, memory agents, and skill execution are not
  implemented.
- Run and workspace records do not start a worker, scheduler, daemon, model,
  command, network request, or autonomous action. Workspace creation,
  checkpoint creation, leasing, restore, and recovery are internal APIs in this
  milestone; restore and recovery are deliberately absent from the CLI.
- The controller has no CLI start/run command and is not a continuous autonomous
  coding loop. Production integration is service-only and performs one bounded
  coding iteration. It has no planner call, model retry, model reviewer,
  remediation loop, project-test execution, Git operation, dependency install,
  source restoration, external network provider, scheduler, or daemon. The
  older injected worker remains test-only.
- `python_pytest_explicit_v1` is unavailable unless an administrator has
  separately provided a verified read-only validation runtime and a delegated
  cgroup v2 subtree, and every mandatory namespace, pivot-root, mount, cgroup-
  kill, and seccomp probe succeeds. Missing any control returns
  `sandbox_unavailable`; syntax validation is never a weaker project-execution
  fallback.

Controller invocations are synchronous and finite: at most 8 iterations, a
16 KiB canonical iteration result, 64 semantic observations, 2 recovery
attempts, and 8 reconciliation operations per invocation. One iteration is
charged durably before worker mutation. Every accepted result receives an
exact-intent immutable checkpoint before the committing run safe point. The
workspace lease remains held from mutation through fingerprint capture,
checkpoint finalization, receipt recording, and safe-point commitment. Run and
workspace writes remain separate CAS operations and are not one transaction.
Controller checkpoints progress through `preparing`,
`finalized_uncommitted`, and `committed`. A checkpoint is committed only when
exact typed run evidence names its checkpoint, intent, attempt, iteration, and
tree fingerprint. Resolved uncommitted checkpoints are metadata-first retired,
their payload is safely removed, and only then are their reservation and active
checkpoint slot released. At most 16 safe retired summaries are retained;
older summaries fold into a domain-separated count/digest archive.

Run records are not secret storage. Do not put credentials, tokens, private
keys, or other secrets in goals, scope locators, criterion descriptions, or
criterion evidence or approval summaries. Default status output hashes the goal and hides locators,
evidence, authorization details, lease identities, owners, and diagnostic PIDs;
`--show-goal` is an explicit disclosure option. List output never includes the
goal or locators.

Runtime database files are created only when their corresponding persistence
features are used. See `ARCHITECTURE.md` for boundaries and storage details.
Paths default to the current working directory; set `AEGIS_PROJECT_ROOT` to
select a project explicitly.

The production provider accepts only credential-free `http` endpoints whose
host is a literal loopback IP address and whose port is explicit. Redirects and
environment proxies are disabled, request/response bytes are bounded while
streaming, and the response is synchronously closed before controller leases
can be released. Validation is separate: its only recipe passes proposed Python
bytes to an Aegis-owned isolated-interpreter AST helper. It fails closed unless
POSIX resource limits and a new network namespace can be established. It does
not run pytest or import workspace modules.

Behavioral validation never accepts a command, executable, argv, environment,
mount, selector, or resource limit from the model. Aegis derives explicit test
files, copies the safe workspace projection under stricter limits, and requires
a finalized cleanup-verified receipt before review. Fake-backend tests prove
orchestration only; real isolation evidence comes exclusively from marked tests
on a host with the complete trusted runtime and kernel capabilities.

## Beta safety and limitations

Read [docs/SECURITY.md](docs/SECURITY.md) before applying generated changes.
Validation uses a narrow allowlist and never invokes a shell, but approved
project tests and build scripts execute project-controlled code without an OS or
network sandbox. Application failures attempt rollback; validation or reviewer
failures occur after successful application and do not roll back automatically.
Reviewer verdicts are advisory. Browser, Discord, Git integration, autonomous
remediation, embeddings, and long-term memory are outside this beta.

The bounded run store requires POSIX/WSL `fcntl` locking and no-follow
filesystem primitives and fails closed when they are unavailable. Its payload
SHA-256 detects accidental corruption; it is not authentication or tamper
resistance against another process with state-directory write access. A lease
coordinates trusted controllers but is not an authentication credential.

Disposable workspace projection uses a distinct, versioned policy rather than
the source-retrieval context policy. It excludes Git metadata, generated/build
directories, virtual environments, dependency trees, databases, binary build
artifacts, and credential-like paths by name; every skipped entry is recorded
in bounded manifest metadata. This is not content-based secret detection.
Symlinks, hardlinks, sparse files, mount crossings, special files, unsupported
xattrs/ACLs, non-UTF-8 paths, and control-character paths fail closed.

Exact workspace limits are 128 active records, 128 recent discarded records,
32 checkpoints per workspace, 5,000 projected files, 2,000 projected
directories, 16 MiB per file, 256 MiB per projection, 4 MiB per manifest, 2 MiB
per workspace metadata record, 4 KiB per catalog record, 2 KiB per archived
summary, and 2 GiB of
aggregate reserved workspace/checkpoint capacity. Creation reserves origin,
writable, staging, and rollback capacity before copying. A crash-retained
preparation keeps its visible reservation until explicit inspection and
discard. Snapshot exactness covers relative UTF-8 paths, entry type, supported
permission mode, size, SHA-256 content, and modification time. It excludes
atime, ctime, inode, UID/GID, ACLs, and extended attributes. Source reads may
change atime under the host filesystem policy.

Default workspace listing shows active records only. `--include-discarded`
adds the bounded recent discarded window and the archived discarded count and
cumulative SHA-256. On the 129th completed discard, the oldest safe historical
summary is folded into `AEGIS-WORKSPACE-CATALOG-ARCHIVE-V1` and its individual
record is removed only after the archive update is durable. Interrupted discard
or compaction work remains explicit and requires an internal recovery call;
list and status never repair it.

Release history is recorded in [CHANGELOG.md](CHANGELOG.md). Run
`scripts/beta_check.sh` for the temporary-only release verification workflow.
