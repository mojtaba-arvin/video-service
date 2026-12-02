# ADR 0015: Versioned provisional-input gates for durable Stage dispatch

- Status: Implemented in Draft PR #344; PostgreSQL race acceptance and exact-head CI pending
- Date: 2026-12-02
- Scope: PostgreSQL-authoritative incremental-ingestion eligibility for durable workflow Stages
- Non-goals: changing the whole-source default, exposing provisional chunks as final Artifacts, or claiming distributed upload quotas

## Context

PR #300 provides a durable chunk ledger, checksum/replay protection, bounded reordering, provisional object storage, and a finalization path that publishes an AVAILABLE source Artifact only after complete assembly and checksum validation. `InputContract` currently exists only as an in-memory predicate. The durable dispatcher does not bind that predicate to a Stage, and a caller-side check can become stale before dispatch or Attempt claim.

## Decision

A progressive Stage is eligible only through an immutable, versioned input contract embedded in the validated execution plan and projected into that Stage's input-contract snapshot. The contract binds one preallocated ingestion UUID to the Job. The PostgreSQL database is authoritative for ingestion state and revision; dispatch intent is committed with the chunk/finalization transition, and Attempt claim re-evaluates the current contiguous prefix under the ingestion-row lock.

Existing whole-source Artifact workflows remain unchanged. Progressive eligibility is opt-in per Stage and must specify the ingestion UUID, a positive minimum byte prefix, a bounded minimum duration, and either PROVISIONAL_PREFIX or COMPLETE_SOURCE mode. COMPLETE_SOURCE requires the finalized immutable source Artifact.

## Durable contract and revision

- Add a monotonically increasing `revision` to each ingestion session. A newly committed chunk, finalization state transition, or cancellation increments it in the same transaction as the state change. Idempotent chunk replays do not increment it.
- Persist the Stage's immutable contract version and canonical contract fields together with the bound ingestion ID. The Stage binding is write-once; changing the source or contract requires a new Stage/Workflow revision, not an in-place mutation.
- Persist the last evaluated ingestion revision and satisfaction result. A result is usable only when its evaluated revision equals the ingestion session's current revision.
- Evaluate the contract from the committed contiguous prefix (stable chunk indices and byte offsets); duration is usable only when all contiguous chunks have valid, continuous time ranges.
- A contract with `require_complete_source=true` is unsatisfied until ingestion is COMPLETE, even if its byte/duration thresholds are already met.

## Transaction boundaries

1. Binding locks the Job, Workflow, Stage, and ingestion session in the repository's established order; verifies same-Job ownership; writes the immutable contract and initial evaluation.
2. A newly committed chunk increments the ingestion revision, evaluates every bound Stage contract, updates its satisfaction/revision fields, and inserts an idempotent `WORKFLOW_PLAN_DISPATCH` outbox row when a Stage becomes eligible—all in the same PostgreSQL transaction as the chunk-ledger insert.
3. Finalization and cancellation increment the revision and re-evaluate gates in the same transaction as their state transition. Cancellation makes the gate unsatisfied; finalization can satisfy complete-source contracts.
4. `get_ready_node_ids` consults persisted gate state and rejects stale evaluation revisions.
5. `claim_attempt` rechecks the same binding, current ingestion revision, and contract satisfaction while holding the Stage/Job transaction locks. A stale dispatch message or a race with a new chunk cannot bypass this check.
6. Outbox dedupe identity includes Workflow, Stage, ingestion ID, and the newly satisfied ingestion revision. Duplicate chunk deliveries and duplicate dispatch messages cannot create duplicate eligibility transitions.

## Artifact and privacy boundary

- Provisional chunk objects remain private ingestion objects and are not `AVAILABLE` Artifacts.
- Only the existing complete-source finalization path may create the final source Artifact after assembly, full-size verification, and SHA-256 verification.
- Stage input snapshots contain only bounded contract metadata and the ingestion revision; they do not copy source bytes, chunk payloads, signed object URLs, or tenant identifiers into metrics.
- The process-local upload semaphore remains a per-process safety bound, not a distributed tenant quota. Multi-worker fairness/backpressure requires separate PostgreSQL-backed admission and measured acceptance.

## Required acceptance

- A Stage without a progressive contract remains blocked until source finalization.
- A progressive Stage remains blocked below its byte/duration thresholds and becomes ready only after a committed contiguous prefix satisfies the versioned contract.
- A chunk commit and the newly eligible dispatch intent are atomic; rollback exposes neither.
- Duplicate/replayed chunks do not advance revision or create duplicate dispatch intents.
- A new chunk, cancellation, or finalization racing with dispatch/claim cannot make a stale revision eligible.
- PostgreSQL tests exercise the real repository/outbox/Attempt path; SQLite is not evidence for row-lock correctness.
- Provisional chunk objects never appear as final AVAILABLE Artifacts.
- The feature remains default-off unless a Stage explicitly binds a progressive contract. Staging, monitoring, and secret cutover gates remain #212/#214/#215/#238.

## Evidence boundary

This ADR is a design contract only. It does not claim that Stage binding, revision persistence, outbox coupling, readiness checks, or claim-time enforcement have been implemented. Those require code, migration, PostgreSQL concurrency tests, and exact-head CI under #302.
