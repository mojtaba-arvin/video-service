# ADR 0014: Atomic workflow capacity reservations

- Status: Proposed for implementation under issue #306
- Date: 2026-12-01
- Scope: PostgreSQL-authoritative durable workflow dispatch
- Non-goals: enabling GPU/Spot adapters, changing production worker providers, or treating Redis/Celery counters as authoritative

## Context

The scheduler policy in ADR 0011 is deterministic and explainable, but it does not reserve capacity. PR #316 adds an atomic per-tenant active-Job quota; that is not an Attempt-level CPU reservation and does not prevent global CPU overcommit. A durable reservation must be created before an Attempt begins work, survive duplicate delivery, and be released only by the lease owner or a fenced recovery transaction.

## Decision

Use PostgreSQL as the only source of truth for pool capacity, tenant Attempt/CPU budgets, and reservation lifecycle. A reservation is unique to one Attempt and stores the Job, Workflow, Stage, tenant, pool, CPU units, lease owner/token hash, expiry, state, and the scheduling decision/reason codes.

The first production-capable pool is a single CPU pool. GPU and Spot remain unavailable unless their adapter, idempotency, checkpoint, and recovery contracts are independently verified. With no enabled CPU pool, the current repository deliberately treats reservation enforcement as inactive and permits an unreserved Attempt; this is not evidence of capacity admission and must not be used to claim CPU isolation. Once a CPU pool is enabled, tenant ownership and a tenant capacity policy are mandatory, and missing policy or insufficient capacity defers the claim rather than admitting it unreserved. Pool capacity is configured explicitly; missing capacity data fails closed rather than being treated as zero-cost or unlimited.

## Transaction boundary

The Attempt claim transaction is the admission boundary because the workflow executor claims an Attempt before invoking the operation. In one PostgreSQL transaction:

1. Lock the target Stage first. Read its Workflow without `FOR UPDATE`, then lock the Job; verify tenant ownership, cancellation state, dependencies, and retry eligibility. Do not reverse this order in cancellation, recovery, or admission paths.
2. Lock all enabled CPU CapacityPool rows in ascending `pool_id` order, then lock the tenant quota policy row.
3. Build the policy snapshot from persisted active reservations, not broker counters. Run the explainable scheduler policy and reject/defer if no compatible pool has enough CPU or the tenant would exceed either Attempt or CPU budget.
4. Create the Attempt with a fresh lease token hash and insert exactly one reservation keyed by Attempt ID. Persist the selected pool, CPU units, policy version, and bounded reason codes.
5. Commit Attempt and reservation together. No operation starts until this transaction commits. Capacity deferrals are surfaced distinctly and the durable task requeues with a bounded delay, preserving dispatch intent.

A unique constraint on reservation.attempt_id and the Stage row lock make duplicate plan deliveries idempotent. The reservation and Attempt must never become visible independently.

## Lease fencing and lifecycle

- Only a live Attempt lease whose token hash matches the reservation may heartbeat, extend, or release it. A scope-protected reconciliation may release a quarantined reservation only after an Attempt-bound process-termination evidence reference and operator reason are recorded.
- A stale worker cannot release a reservation attached to a newer Attempt.
- Success, terminal failure, cancellation, timeout, and retryable failure release the matching reservation in the same transaction as the Attempt/Stage transition and workflow event.
- Expired-lease recovery locks the expired Attempt and reservation, clears the Attempt lease, and moves the reservation to RECONCILE_REQUIRED. The quarantined CPU remains charged to pool and tenant budgets until reconciliation moves it to EXPIRED. It must not create a replacement reservation until a new claim passes admission.
- A flag-independent periodic sweep moves expired RESERVED rows to RECONCILE_REQUIRED without changing Attempt state or freeing capacity. When durable dispatch is disabled, cancellation-only Attempt recovery remains separate; the sweep must never enable dispatch.
- A reservation with no valid Attempt/lease, including a lease-identity mismatch, is quarantined and is not counted as free capacity until the repair transaction resolves it.

## Data model

Introduce a CapacityPool record with a stable pool ID, kind, configured CPU capacity, enabled flag, and version. Pool capacity changes and tenant policy changes are scope-protected, versioned and audited; reductions below reserved or quarantined usage are rejected. The initial resource-profile mapping uses relative CPU admission units (control/probe/upload = 1, thumbnail/package = 2, transcode = 4), not physical-core guarantees; its version is persisted in each reservation decision. Introduce a CapacityReservation record with:

- unique reservation ID and unique Attempt ID;
- Job, Workflow, Stage, tenant, and pool identities;
- positive CPU units and policy/contract version;
- lease owner, token hash and expiry;
- lifecycle state (RESERVED, RELEASED, EXPIRED, or RECONCILE_REQUIRED);
- created, updated, released timestamps and bounded reason codes.

Extend the tenant admission policy with maximum active Attempts and maximum reserved CPU units. Keep the existing maximum active Jobs as a separate limit. Policy changes are audited; missing tenant policy when enforcement is enabled fails closed.

## Fairness and observability

Use the merged explainable scheduler policy for compatibility and tenant-head rotation/aging. PostgreSQL persists a per-tenant dispatch cursor. Candidate cursor timestamps are read without row locks, so concurrent relays may select from the same cursor snapshot; each relay locks and refreshes the selected cursor only after locking an Outbox row, then advances that cursor in the same transaction as the outbox lease. Outbox row claims use `SKIP LOCKED` to fence duplicate delivery. The current bounded cursor window is 256 active tenants; tenants outside it become eligible as served cursors rotate, and the starvation guarantee is bounded by that window and batch progression, not by an unbounded global queue scan. Larger tenant populations require separate load evidence. Admission must be performed from a persisted queue snapshot and record the selected pool and reason codes. Reservation and queue metrics are aggregate and bounded-cardinality (pool, workload class, state); tenant IDs, Job IDs, Attempt IDs, and lease tokens must never be metric labels.

## Required acceptance

- PostgreSQL concurrent bursts cannot exceed per-tenant Attempt/CPU budgets or global pool CPU capacity.
- Attempt, reservation, and dispatch/operation-start intent are atomic or none are visible.
- Duplicate outbox delivery and worker retries cannot double-reserve.
- A stale lease owner cannot heartbeat, extend, or release a newer reservation.
- Success, failure, cancellation, worker loss, expiry, and retry recovery leave no leaked or double-released capacity.
- PostgreSQL tests exercise the real repository/lease path; tests must not use SQLite as evidence for row-lock correctness.
- Fairness tests demonstrate bounded starvation under sustained multi-tenant load.
- GPU/Spot remain disabled by default.

## Rollout boundary

This ADR does not enable durable dispatch. Keep `WORKFLOW_DURABLE_DISPATCH_ENABLED=false` until the staging checklist in #212, secret cutover in #214, monitoring/rollback in #215, and umbrella acceptance in #238 are independently completed.
