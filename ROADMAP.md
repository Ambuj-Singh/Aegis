# Roadmap

## Controlled beta status

- [x] Aegis 0.1.0b1 release metadata and documentation
- [x] End-to-end deterministic acceptance coverage
- [x] Isolated wheel and source-distribution verification
- [x] Fresh installed-wheel CLI and import smoke checks
- [x] Reproducible temporary-only beta check

## Implemented foundations

- [x] Python package and CLI bootstrap
- [x] Ollama streaming provider and model routing
- [x] Interactive chat
- [x] SQLite chat history
- [x] Structured planner
- [x] Contained filesystem tools
- [x] Project scanner and project-index Python API
- [x] Project scanning and index-management CLI
- [x] Read-only project context for planner requests
- [x] Opt-in safe source retrieval for planner requests
- [x] Read-only coder patch proposals with validated target paths and limits
- [x] Approval-based patch executor with dry run and rollback
- [x] Separately approved allowlisted validation runner
- [x] Opt-in read-only reviewer for proposed and applied changes
- [x] Stabilization test baseline
- [x] Bounded run-control foundation (no worker or execution)
- [x] Domain-neutral exact-action approval control records
- [x] Versioned safe source projection and disposable workspace store
- [x] Immutable inode-independent origin and internal checkpoints
- [x] Aggregate reservations, leases, shared verification, and safe discard
- [x] Bounded recent discarded history and domain-separated catalog compaction
- [x] Persisted phased restore with explicit internal crash recovery
- [x] Redacted workspace/checkpoint inspection CLI and split run receipts
- [x] Synchronous persistent-controller state coordination and bounded crash reconciliation
- [x] One bounded production iteration worker inside disposable workspaces
- [x] Loopback-only bounded Ollama proposal access with durable pre-action accounting
- [x] Crash-recoverable application transaction and deterministic evidence review
- [x] Fail-closed behavioral-sandbox policy, persistence, selection, receipts and worker integration
- [x] Active Linux capability detection and trusted-runtime identity contract

## Incomplete or disabled

- [ ] Safe terminal execution model (current tool is not registered)
- [ ] Vision input path
- [ ] Explicit chat session selection and lifecycle commands
- [ ] Provisioned and verified production sandbox supervisor/runtime on a supported host
- [ ] Real-host evidence for sandboxed project-test execution beyond syntax checking
- [ ] Public workspace creation, checkpoint creation, restore, and recovery
- [ ] Native Git worktree/checkpoint adapter

## Planned

- [x] Trusted bounded-run controller foundation with an injected test-only worker
- [x] Controller integration with one separately authorized production iteration
- [ ] Additional production capabilities beyond one coding iteration

- [ ] Discord interface
- [ ] Git integration
- [ ] Browser integration
- [ ] Tool-enabled orchestration
- [ ] Researcher, security, and memory agents
- [ ] Reviewer-driven remediation and follow-up workflows
- [ ] Skill execution and distillation
