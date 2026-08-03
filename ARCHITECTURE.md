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

CLI run commands
  -> RunService
     -> immutable RunSpecification + mutable RunState
     -> fixed lifecycle, budget, progress, lease, and terminal precedence
     -> one atomic typed controller safe point
     -> bounded exact-action approval request lifecycle
     -> RunStore
        -> per-run revision CAS under POSIX advisory lock
        -> canonical checksummed JSON and same-directory atomic replacement

CLI workspace/checkpoint commands
  -> read-only list/status and shared-lock verification
  -> confirmation-gated workspace discard with revision CAS
  -> WorkspaceService internal lifecycle API
     -> versioned descriptor-relative safe projection
     -> immutable checkpoint payload + independent writable workspace copy
     -> aggregate catalog reservation under fixed lock ordering
     -> persisted phased restore transaction and explicit recovery
     -> typed operation receipt (separate from run-state recording)
  -> WorkspaceStore
     -> catalog/source/workspace POSIX locks
     -> bounded checksummed metadata records and owned payload directories

Internal synchronous controller invocation
  -> explicit run ID + workspace ID + expected source-identity digest
  -> RunService lease and pre-charged durable ControllerAttempt
  -> WorkspaceService mutation lease
  -> injected test-only WorkspaceRootCapability iteration
  -> Aegis-generated manifest, byte, and changed-resource evidence
  -> exact-intent immutable checkpoint while still leased
  -> separately recorded workspace receipt
  -> one RunService safe point with typed ControllerCommitEvidence
  -> workspace/run lease release and bounded invocation exit

Explicit internal production iteration (no public CLI)
  -> controller-issued capability bound to run/workspace/lease/revision,
     baseline, attempt, expiry, and immutable worker-policy digest
  -> deterministic descriptor-relative context projection
  -> one durably pre-charged loopback-only Ollama streaming request
  -> strict versioned complete-content proposal parser
  -> Aegis-generated diffs + in-memory Python static analysis
  -> durably pre-charged, phased workspace application transaction
  -> at most two pre-charged isolated Python-syntax processes
  -> deterministic evidence reviewer
  -> reviewer approval: checkpoint/safe point; rejection: verified rollback

Optional internal behavioral validation (no public CLI)
  -> immutable `python_pytest_explicit_v1` recipe ID only
  -> active fail-closed Linux capability and trusted-runtime verification
  -> Aegis-selected explicit repository test paths
  -> workspace-catalog reservation + persisted validation transaction
  -> copied and independently fingerprinted safe workspace projection
  -> verified backend containment before durable process charge
  -> bounded finalized receipt after process-tree and cleanup verification
  -> pass: deterministic review; failure: existing verified rollback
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
- `$XDG_STATE_HOME/aegis/runs/*.json` (or `~/.local/state/aegis/runs`):
  independent bounded run-control records. An absolute
  `AEGIS_RUN_STATE_ROOT` overrides the Aegis state root.
- `$XDG_STATE_HOME/aegis/workspace-records/*.json`: bounded workspace lifecycle,
  quota, checkpoint-descriptor, lease, restore-transaction, and audit metadata.
- `$XDG_STATE_HOME/aegis/workspace-catalog.json`: bounded discarded-history
  archive count, domain-separated cumulative digest, and at most one explicit
  pending compacted-record deletion.
- `$XDG_STATE_HOME/aegis/workspace-data/<workspace-id>/`: ownership evidence,
  one writable projected tree, and physically separate immutable checkpoint
  payloads/manifests.
- `$XDG_STATE_HOME/aegis/workspace-locks/`: the catalog/quota lock,
  source-identity locks, and existing per-workspace locks.

The stores intentionally remain separate. Their paths are defined centrally in
`aegis.config`. Schema initialization is explicit and occurs when the relevant
persistence component is instantiated, not during informational imports.
The project root defaults to the current working directory and can be overridden
with `AEGIS_PROJECT_ROOT`.

Production application transactions are bounded fields in the existing
workspace record, not a worker journal. Their phases are `preimages_captured`,
`staging_complete`, `install_started`, `writes_installed`, `deletes_applied`,
`application_verified`, `rollback_started`, `rollback_verified`, and
`recovery_required`. Desired bytes are staged in owned storage outside the
projected tree. The immutable committed baseline checkpoint is the durable
rollback material. Interrupted transactions are restored before a pending
attempt can be resolved or replayed.

Validation adds no database or independent quota catalog. One active validation
transaction and at most 64 recent finalized receipts live in the workspace
record; older receipts compact through the domain-separated
`AEGIS-VALIDATION-RECEIPT-ARCHIVE-V1` chain. Input and writable reservations
are categories of the existing workspace reservation. The catalog lock checks
the 2 GiB outer ceiling and a 768 MiB validation sub-ceiling atomically. Four
maximum 192 MiB reservations fit exactly; each includes at most 127 MiB copied
input, 63 MiB private writable capacity, and 2 MiB metadata/overhead.

The Linux backend is fail closed. Project code may execute only after a small
Aegis-owned supervisor verifies user, mount, PID and network namespaces,
private propagation, pivot root, enumerated read-only input/runtime binds,
private tmpfs/proc/minimal devices, UID/GID mapping and capability drop,
rlimits, `no_new_privs`, a verified x86-64 libseccomp default-deny policy, final
namespace identities, and a delegated cgroup v2 subtree with pids, memory, CPU
accounting and `cgroup.kill`. The active Aegis environment, PATH, host/user/
project environments, editable installs, and package caches are never trusted
runtimes. Any missing control produces `sandbox_unavailable` before project
code is imported.

Run and workspace locking remain independent. A run-record lock is acquired
and released alone. Workspace/sandbox order is catalog lock, workspace lock,
sandbox runtime lock, then cgroup operation. No callback into `RunService`
occurs while a workspace lock is held; durable transaction IDs reconcile the
separate records without a cross-store transaction claim.

Production model, application, and validation-process counters are charged in
the run record before the corresponding non-replayable action. Written-byte
budget means logical bytes in the final accepted changed tree. Physical staging
and rollback bytes are bounded diagnostic evidence and do not double-charge
logical written-byte usage. Worker results cannot provide fingerprints,
revisions, timestamps, roots, checkpoint IDs, or lease IDs.

### Bounded run-control foundation

Run IDs, canonical UTC-millisecond timestamps, revisions, audit sequence
numbers, and progress iteration numbers are assigned by `RunService`. Creation
requests cannot choose filesystem-facing identity or ordering fields. The
immutable specification contains the goal, domain, opaque resource scopes,
exact authorization grants, criterion definitions, and budget limits. Mutable
state contains lifecycle/control state, usage, active-runtime accounting,
criterion evaluations, monotonic counters, computed progress, lease state, and
bounded audit/progress evidence and one-time approval records.

`blocked` is recoverable and holds no lease. Terminal states are `succeeded`,
`failed`, `stagnated`, `budget_exhausted`, and `cancelled`. At an atomic
controller safe point, fixed precedence is stop, successful required criteria,
unrecoverable failure, stagnation, unavailable next-action budget, then
temporary blocking. Empty required-criterion sets need an explicit trusted
`goal_complete` declaration and never succeed merely by being empty.
Next-action requirements are typed trusted-controller data, not model JSON or
prose. One safe point validates and commits runtime, budgets, criterion state,
progress, lease renewal, audit evidence, and lifecycle as one revision; any
invalid field rejects the complete non-expiry mutation.

Active runtime is persisted as accumulated integer milliseconds plus the
current running interval start. Paused and blocked time is excluded. Exact-limit
results may be recorded and may succeed. A worker mutation after the deadline
rejects its payload while atomically capping runtime at the configured maximum,
clearing the lease, and applying stop/success/exhaustion precedence. Status
computes deadline state ephemerally without writing.

Run audit and progress windows contain at most 128 and 32 recent entries. Older
entries are folded during the same atomic mutation into separate chains:

```text
SHA256(versioned_domain_prefix || previous_32_byte_digest || canonical_entry)
```

The initial digest is `SHA256(versioned_domain_prefix)`. Audit uses
`AEGIS-RUN-AUDIT-ARCHIVE-V1\0`; progress uses
`AEGIS-RUN-PROGRESS-ARCHIVE-V1\0`; approvals use
`AEGIS-RUN-APPROVAL-ARCHIVE-V1\0`. Archived counts make compaction explicit,
and the chains cannot mix domains. These hashes and the state-envelope checksum
detect corruption only; they do not authenticate a record against an attacker
who can rewrite the directory.

Mutation uses bounded canonical JSON, a 2 MiB exact file limit, POSIX `fcntl`
locks, no-follow regular-file checks, restrictive modes, file and directory
`fsync`, and same-directory atomic replacement. This implementation is
explicitly POSIX/WSL-only and fails closed without the required primitives.
Unlocked read-only status can see a complete old or complete new per-run file,
never a partial replacement; it is not a transaction across multiple runs.
Status/list never creates directories or lock files and never recovers leases.
List is UUID-filename-only, ordered, limited, cursor-based, and scan-bounded.

A lease requires matching ID and owner for worker mutations; PID is diagnostic
only. It is concurrency coordination, not protection from another process under
the same OS account. Normal CLI output hides lease identity, owner, PID, opaque
locators, criterion evidence, and authorization internals. Default status shows
only a goal SHA-256 and byte count; list never displays goal text. Run records
are not secret storage, and goals, locators, criterion descriptions, and
evidence must not contain credentials or other secrets.

### Exact-action approvals

The immutable authorization manifest is never changed by an approval. An
already authorized capability/scope pair needs no approval record. When trusted
controller code identifies an action outside the manifest, it supplies a typed
bounded action descriptor containing a capability, existing scope ID, action
type, and canonical scalar metadata. `RunService` computes a domain-neutral
SHA-256 fingerprint over the run ID and canonical descriptor. The metadata is
not persisted; records contain only the fingerprint and a bounded safe summary.
They must not contain raw commands, source, patches, prompts, credentials,
messages, file contents, or unrestricted payloads.

Creating a request, changing the run to `blocked/approval_pending`, accruing
runtime, clearing the lease, appending audit evidence, and assigning the request
UUID/timestamps occur under one lock and revision write. Public approval and
rejection require revision CAS and confirmation. Approval leaves the run
blocked and eligible only for a later explicit internal resume; rejection uses
`approval_rejected`. Status/list expiry detection is read-only, while explicit
internal expiry processing atomically finalizes eligible pending and
approved-but-unconsumed records. The expiry boundary is inclusive: a request is
unusable when the service clock is equal to or later than `expires_at_utc`.
Terminal transitions explicitly cancel any remaining pending or
approved-but-unconsumed request in the same revision.

An approved request is usable once, before expiry, and only when a typed future
controller call recomputes the same capability, scope, action type, and action
fingerprint for the same run. A mismatch leaves it approved and unconsumed.
Consumption records an audit event but executes no action. Retained approvals
are bounded to 128, pending approvals to 32, and final records compact through
their own domain-separated archive chain. Pending and unexpired approved
records are retained; explicitly expired approved records are final and
compactable.

### Checkpoints and disposable workspaces

Workspace projection policy version 1 is deliberately independent from source
retrieval policy. Retrieval selects small model-context excerpts; projection
builds a restorable safe tree. Projection enumerates deterministic directory
entries through no-follow descriptors, checks pre/post identities and the
source-root device, and performs bounded descriptor reads and writes. Included
symlinks, hardlinks, sparse or special files, mount crossings, non-UTF-8/control
paths, and unsupported xattrs/ACLs fail closed. Generated/dependency trees,
Git metadata, databases, build artifacts, and credential-like paths are skipped
by path/name policy only. Every skipped entry is retained as bounded manifest
metadata; Aegis does not claim complete secret detection.

The tree fingerprint is
`SHA256("AEGIS-WORKSPACE-TREE-V1\\0" || canonical_sorted_entries)`. Each entry
contains the exact relative UTF-8 path, type, supported permission mode, size,
file-content SHA-256, and modification timestamp. Atime, ctime, inode, UID/GID,
ACLs, and xattrs are outside portable snapshot identity. Device/inode values are
race and source-identity evidence only. “Exact restore” therefore means the
declared projection and supported metadata, not every host-filesystem property;
ordinary source reads may update atime.

The projection caps are exactly 5,000 files, 2,000 directories, 16 MiB per
file, 256 MiB total content, 4 MiB per manifest, 2,048 excluded entries, and
1,024 UTF-8 bytes per included or excluded path. Catalog/storage caps are 128
active workspace records, 128 recent discarded records, 32 checkpoint
descriptors per workspace, 2 MiB per workspace metadata record, 4 KiB per
catalog record, 2 KiB per canonical archive summary, and 2 GiB aggregate
reserved bytes. The global catalog lock makes each
reservation visible before payload writes. Initial preparation reserves the
origin checkpoint, writable tree, and staging/rollback overhead; checkpoint and
restore operations reserve their transient payloads before writing. Free-space
observation is advisory; the persisted reservation is authoritative. Crashed
preparations retain capacity until explicit abandonment/discard.

Discard uses persisted `deletion_started`, `payload_deleted`, and
`control_cleanup_started` phases. The reservation and active slot are retained
through safe payload deletion and removal of the owned control directory. Only
the final canonical record replacement changes lifecycle to `discarded` and
releases the reservation. A crash before that point leaves an explicit
`discarding` record for internal recovery; a crash after it leaves a durable
discarded record with zero reservation.

Discarded history is ordered by discard timestamp and workspace UUID. When the
recent window is full, the oldest fully discarded record is folded into:

```text
SHA256(
  "AEGIS-WORKSPACE-CATALOG-ARCHIVE-V1\\0"
  || previous_digest
  || canonical_safe_discarded_summary
)
```

The catalog first persists the updated count/digest and pending deletion ID,
then removes the individual record, then clears the pending ID. A crash is
therefore explicit and idempotently completed by the next catalog mutation.
Read-only list/status operations neither compact nor reconcile. Default listing
filters discarded records; `--include-discarded` shows only the retained window
plus aggregate archive evidence.

The fixed acquisition order is catalog/quota, optional source identity, then
workspace. Long verification opens the already-existing workspace lock shared;
restore/discard metadata mutations use it exclusively. Status/list never create
storage or locks. A missing lock for an existing record is corruption. Active
leases and transitional/recovery states refuse stable verification.

Origin and internal checkpoint files are ordinary bounded copies finalized
read-only, never hardlinks to the writable workspace; regular-file inode
independence is verified. Read-only mode and ownership nonces/checksums are
coordination/integrity evidence, not authentication against the same OS user.
Normal `.git` directories contribute only bounded read-only `HEAD`/`index`
hashes; a linked-worktree `.git` file contributes only its own bounded hash and
is never parsed to external metadata. `.git` itself is never projected.

Portable restore is explicitly not a single atomic directory exchange. Before
each rename it persists and fsyncs one of the fixed phases
`staging_created`, `current_tree_moved`, `replacement_installed`, or
`replacement_verified`; rollback similarly records `rollback_started` and
`rollback_completed`. The previous tree is quarantined intact until the full
replacement verifies and durable metadata advances. Ordinary failures attempt
rollback. Crash injection leaves `recovery_required`; status/verify do not
repair it. Explicit internal recovery rolls back phases before durable
replacement verification and completes an already verified replacement after
rechecking it against the immutable checkpoint. Restore/recovery are not public
CLI commands.

Workspace operations return typed receipts containing workspace/checkpoint IDs,
workspace revision, fixed event kind, UTC timestamp, and a domain-separated
operation fingerprint. `RunService.record_workspace_event()` validates that
receipt and performs a separate run-store audit mutation. The two stores are
not one transaction: failed run recording never rolls back completed workspace
work, and failed workspace work emits no success receipt. Source paths remain
private workspace metadata and are absent from default CLI output and run audit
events.

### Synchronous persistent controller foundation

The controller is an explicitly invoked, in-process coordinator, not a daemon
or autonomous coding agent. It accepts exactly one explicit workspace ID and
verifies run ownership, source-identity binding, the finalized and verified
origin checkpoint, transaction-free lifecycle, and the exact store-derived
tree root. Callers cannot provide an execution path. The injected iteration
worker exists for tests only and receives a contained workspace capability; its
result cannot contain fingerprints, revisions, timestamps, lease IDs,
checkpoint IDs, or filesystem roots.

Each invocation is structurally bounded to 8 iterations, 16 KiB per canonical
iteration result, 64 semantic observations, 2 recovery attempts, and 8
reconciliation operations. All loops use those fixed counts. There are no
threads, retries waiting on external state, background processes, model calls,
commands, Git operations, network access, or database integration.

The exact iteration protocol is:

1. Validate the explicit run/workspace/source binding and durable baseline.
2. Acquire or explicitly reconcile the run lease, then acquire the workspace
   lease.
3. Persist `ControllerAttempt` and charge exactly one iteration before calling
   the worker.
4. Execute once through the workspace-root capability.
5. Independently project the leased tree, measure written bytes and derive
   path-free changed-resource hashes, then stage those facts in run state.
6. Create or locate the exact-intent immutable checkpoint while retaining the
   workspace lease.
7. Record its typed receipt as a separate best-effort run audit mutation.
8. Commit one run safe point containing `ControllerCommitEvidence`, then
   release the workspace lease. A finite invocation that remains runnable
   explicitly releases the run lease into `paused` state.

Checkpoint intent is
`SHA256("AEGIS-CONTROLLER-CHECKPOINT-INTENT-V1\\0" || canonical fields)`
over run ID, workspace ID, Aegis-generated attempt ID, charged iteration
sequence, resulting tree fingerprint, and internal checkpoint kind. The
checkpoint UUID is deterministically derived from that intent and the complete
intent is stored in bounded safe metadata. Exact-intent lookup therefore finds
the finalized checkpoint or attempts the same identity; equal tree content at
different iterations does not alias.

Controller checkpoint metadata distinguishes `preparing`,
`finalized_uncommitted`, `committed`, and the transient
`retired_uncommitted` cleanup phase. Origin checkpoints retain their existing
`finalized` semantics. Finalization alone is not commitment: only exact
`ControllerCommitEvidence` matching checkpoint ID, intent, attempt, iteration,
and resulting tree permits the workspace classification to advance to
`committed`.

`RunState` retains at most one pending attempt and 32 typed commit-evidence
records. Each commit names the workspace revision, checkpoint ID, complete
intent fingerprint, resulting tree fingerprint, charged iteration sequence,
and committed run revision. These fields—not human audit text—select the last
committed recovery baseline. An origin checkpoint is selected only when no
controller commit exists.

A crash before commitment leaves the pre-charged attempt pending. After both
leases expire, their recoveries are independent CAS writes. The controller
restores only the checkpoint named by pending or committed run evidence,
verifies the restored fingerprint, resolves the charged attempt without
replaying it, and stops. A checkpoint finalized before a failed receipt or safe
point remains an orphaned exact-intent checkpoint; it is never treated as
committed merely because it is newest or has equal content. Completed
workspace work is never rolled back because receipt recording failed, and the
stores are never described as one transaction.

After baseline restoration, the run safe point moves the charged attempt into
one bounded `last_resolved_controller_attempt` field. This proves the attempt
cannot later commit. Retirement first persists `retired_uncommitted` plus the
exact byte reservation to release, then removes only the owned checkpoint
payload, and finally performs one CAS update that removes the active descriptor,
releases capacity/reservation, and appends bounded historical evidence. A crash
before payload deletion repeats safe deletion; a crash after deletion repeats
only the final CAS. Reservation is never released before payload cleanup.

The recent retired-history window is exactly 16 summaries. Each contains only
checkpoint, intent, attempt, iteration, fixed timestamps, tree fingerprint,
and fixed retirement reason. Older summaries fold through
`AEGIS-RETIRED-CONTROLLER-CHECKPOINT-ARCHIVE-V1\0` into a count and cumulative
SHA-256. Retired payload-free checkpoints no longer count against the 32
payload checkpoint slots. Read-only status and verification never retire or
recover checkpoints.

Existing safe-point precedence remains authoritative after an accepted
iteration. Pending or approved-but-unconsumed approvals prevent controller
work; the controller never consumes, resolves, expires, or cancels approvals.
Stop and pause intents prevent the next mutation. Budget exhaustion prevents
starting another attempt. Model/action counters are accepted only from the
validated bounded result, while iteration attempts, runtime, written bytes,
changed resources, identities, timestamps, revisions, and fingerprints are
assigned or measured by Aegis.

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

The controller foundation does not include a production worker, scheduler,
daemon, open-ended retry loop, model invocation, command execution, networking,
Git subprocess, source restoration, or autonomous patch application. Its
iteration interface and controller methods remain internal pending separately
authorized capability integration.
