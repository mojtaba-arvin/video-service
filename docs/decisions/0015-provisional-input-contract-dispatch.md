# ADR 0015: Versioned provisional-input gates for durable Stage dispatch

- Status: Implemented on main; repository contract tests are present; representative progressive-ingestion performance and deployed acceptance are not claimed
- Date: 2026-12-02
- Scope: PostgreSQL-authoritative incremental-ingestion eligibility for durable workflow Stages
- Non-goals: changing the whole-source default, exposing provisional chunks as final Artifacts, or claiming distributed upload quotas

## Historical implementation checkpoint (2026-12-15)

> This is a dated pre-merge checkpoint. Its pending-CI/review statements below describe that snapshot only; they are superseded by the current status at the top of this ADR and the merged implementation on protected `main`.

The implementation was merged into the then-active `develop` branch at this 2026-12-15 checkpoint; the branch was later retired during the default-branch migration, and the implementation is present on current protected `main`. Follow-up Issue [#344](https://github.com/mojtaba-arvin/video-service/issues/344) is closed. This is repository implementation evidence, not a measured rollout recommendation. The former Issue [#301](https://github.com/mojtaba-arvin/video-service/issues/301) is closed and is not active provider backlog. No representative progressive-ingestion performance or production rollout claim is made by this ADR.

## Context

PR #300 provides a durable chunk ledger, checksum/replay protection, bounded reordering, provisional object storage, and a finalization path that publishes an AVAILABLE source Artifact only after complete assembly and checksum validation. A validated execution-plan node may carry an opt-in versioned input contract. The repository projects that contract into the Stage snapshot. Before this change, readiness discovery did not consult the contract and claim-time rejection alone could turn an early dispatch into a failed task.

## Decision

A progressive Stage is eligible only through an immutable, versioned input contract embedded in the validated execution plan and projected into that Stage's input-contract snapshot. The contract binds one preallocated ingestion UUID to the Job. The PostgreSQL database is authoritative for ingestion state and revision; dispatch intent is committed with the chunk/finalization transition, and Attempt claim re-evaluates the current contiguous prefix under the ingestion-row lock.

Existing whole-source Artifact workflows remain unchanged. Progressive eligibility is opt-in per Stage and must specify the ingestion UUID, a positive minimum byte prefix, a bounded minimum duration, and either PROVISIONAL_PREFIX or COMPLETE_SOURCE mode. COMPLETE_SOURCE requires the finalized immutable source Artifact.

## Durable contract and revision

- Add a monotonically increasing `revision` to each ingestion session. A newly committed chunk, finalization state transition, or cancellation increments it in the same transaction as the state change. Idempotent chunk replays do not increment it.
- Persist the Stage contract version and canonical fields as part of the immutable execution-plan snapshot, bound to one ingestion UUID and Job. The execution-plan fingerprint protects the application-level binding; a separate database trigger making the Stage JSON write-once is not part of this slice.
- Persist each satisfied evaluation's source revision, contract digest, contiguous-prefix byte/duration evidence, decision and timestamp in the same PostgreSQL outbox payload as the dispatch intent. Unsatisfied readiness is recomputed from current committed ingestion state; there is no separate per-Stage last-evaluated row.
- Evaluate the contract from the committed contiguous prefix (stable chunk indices and byte offsets); duration is usable only when all contiguous chunks have valid, continuous time ranges.
- A contract with `require_complete_source=true` is unsatisfied until ingestion is COMPLETE, even if its byte/duration thresholds are already met.

## Transaction boundaries

1. Workflow creation validates the node contract, persists it in the immutable plan, and projects the same contract into its Stage row. The ingestion UUID must belong to the same Job.
2. A newly committed chunk increments the ingestion revision, evaluates bound Stage contracts, and inserts an idempotent `WORKFLOW_PLAN_DISPATCH` outbox row when a Stage becomes eligible—all in the same PostgreSQL transaction as the chunk-ledger insert. The outbox payload records the exact source revision, contract digest, contiguous-prefix evidence and decision.
3. Finalization and cancellation increment the revision. Finalization can satisfy complete-source contracts; cancellation makes the gate unsatisfied and cancels pending dispatch intents.
4. `get_ready_node_ids` recomputes the gate from the current committed ingestion row and contiguous chunks; a Stage below threshold is not advertised as ready.
5. `claim_attempt` independently rechecks the same-Job binding, current ingestion state and contract satisfaction while holding the Stage/Job transaction locks. A stale dispatch message or cancellation race cannot bypass this check.
6. Outbox dedupe identity includes Workflow, Stage, ingestion ID and the newly satisfied ingestion revision. Duplicate chunk deliveries and duplicate dispatch messages cannot create duplicate eligibility transitions.

## Artifact and privacy boundary

- Provisional chunk objects remain private ingestion objects and are not `AVAILABLE` Artifacts.
- Only the existing complete-source finalization path may create the final source Artifact after assembly, full-size verification, and SHA-256 verification.
- Stage input snapshots contain only bounded contract metadata and the ingestion revision; they do not copy source bytes, chunk payloads, signed object URLs, or tenant identifiers into metrics.
- The process-local upload semaphore remains a per-process safety bound, not a distributed tenant quota. Multi-worker fairness/backpressure requires separate PostgreSQL-backed admission and measured acceptance.

## Required acceptance

- A Stage without a progressive contract remains on the existing whole-source path; a COMPLETE_SOURCE contract remains blocked until finalization.
- A progressive Stage remains absent from ready-node discovery below its byte/duration thresholds and becomes ready only after a committed contiguous prefix satisfies the versioned contract.
- A chunk commit and the newly eligible dispatch intent, including its cursor registration, are atomic; rollback exposes neither.
- Duplicate/replayed chunks do not advance revision or create duplicate dispatch intents.
- A new chunk, cancellation, or finalization racing with dispatch/claim cannot make an unsatisfied or cancelled contract eligible.
- PostgreSQL tests exercise the real repository/outbox/Attempt path; SQLite is not evidence for row-lock correctness.
- Provisional chunk objects never appear as final AVAILABLE Artifacts.
- The feature remains default-off unless a Stage explicitly binds a progressive contract. Staging, monitoring, and secret cutover remain external deployment gates. Former Issues #212/#214/#215/#238 are closed as non-repository acceptance; keep the feature default-off until owner-authorized evidence exists.

## Historical evidence boundary — 2026-12-15

The draft implementation at this checkpoint included revision persistence, Stage contract projection from the execution plan, atomic eligibility/outbox evidence, tenant cursor registration, current-state ready-node filtering, and claim-time revalidation. The added PostgreSQL + S3 integration test covers below-threshold rejection, eligible dispatch evidence, cursor registration, and cancellation before stale claim. Exact-head PostgreSQL CI and independent review remain pending. A database-level immutable Stage-contract trigger, long-duration multi-worker upload backpressure, and production staging evidence are not claimed.
