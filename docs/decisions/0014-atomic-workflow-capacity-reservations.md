# ADR 0014: Atomic workflow capacity reservations

- Status: Implemented in main; production activation and external capacity-pool provisioning remain gated
- Date: 2026-12-01
- Scope: PostgreSQL-authoritative durable workflow dispatch
- Non-goals: enabling GPU/Spot adapters, changing production worker providers, or treating Redis/Celery counters as authoritative

## Implementation status (2026-12-15)

Parent Issue [#306](https://github.com/mojtaba-arvin/video-service/issues/306) is closed. The PostgreSQL-authoritative reservation and fair-dispatch implementation was merged in [PR #339](https://github.com/mojtaba-arvin/video-service/pull/339); subsequent race and recovery hardening was delivered through related scheduler/workflow follow-ups. Repository tests cover atomic reservation, fencing, lease recovery, tenant admission, and bounded tenant-head discovery.

This does not authorize production activation. Durable dispatch remains disabled pending staging, identity/observability, and rollback acceptance. Former Issues #212, #214, #215, and #238 were closed because those remaining gates require external operators; closure is not acceptance evidence. GPU/Spot provider adapters remain disabled until their independent recovery and idempotency contracts are accepted.

## Context

The scheduler policy in [ADR 0019](0019-explainable-workload-scheduling.md) is deterministic and explainable, but it does not reserve capacity. PR #339 adds the atomic PostgreSQL capacity-reservation, per-tenant policy, and fair-dispatch implementation; that is not an Attempt-level CPU reservation and does not prevent global CPU overcommit. A durable reservation must be created before an Attempt begins work, survive duplicate delivery, and be released only by the lease owner or a fenced recovery transaction.

## Decision

Use PostgreSQL as the only source of truth for pool capacity, tenant Attempt/CPU budgets, and reservation lifecycle. A reservation is unique to one Attempt and stores the Job, Workflow, Stage, tenant, pool, CPU units, lease owner/token hash, expiry, state, and the scheduling decision/reason codes.

The first production-capable pool is a single CPU pool. GPU and Spot remain unavailable unless their adapter, idempotency, checkpoint, and recovery contracts are independently verified. With no enabled CPU pool, reservation enforcement remains inactive and legacy unreserved Attempts are permitted; this is not evidence of capacity admission and must not be used to claim CPU isolation. CPU-pool activation takes an exclusive PostgreSQL transaction advisory lock and rejects activation while any unreserved Attempt is still running or any non-terminal unowned Job remains. Job creation and every Attempt-claim entry point take the matching shared lock: an unowned Job either commits before activation and is observed by the drain guard, or starts after activation and is rejected. Once a CPU pool is enabled, new Jobs require tenant ownership; legacy processing and publication claim paths that do not create CPU reservations fail closed. Durable workflow-node claims alone proceed through the CPU admission and reservation transaction. When no pool is enabled, legacy unreserved execution remains compatible. Once enabled, tenant ownership and a tenant capacity policy are mandatory. Temporary global/pool exhaustion is durably counted and retried with a fixed maximum; policy refusals are terminally recorded and require resubmission after an operator changes the policy. Pool capacity is configured explicitly; missing capacity data fails closed rather than being treated as zero-cost or unlimited.

## Transaction boundary

The Attempt claim transaction is the admission boundary because the workflow executor claims an Attempt before invoking the operation. In one PostgreSQL transaction:

1. Take a shared transaction advisory lock for CPU-pool activation before locking the target Stage; verify tenant ownership, cancellation state, dependencies, and retry eligibility under the repository's established Stage/Job order.
2. Lock the selected CapacityPool row and the tenant quota policy row in deterministic order.
3. Build the policy snapshot from persisted active reservations, not broker counters. Run the explainable scheduler policy and reject/defer if no compatible pool has enough CPU or the tenant would exceed either Attempt or CPU budget.
4. Create the Attempt with a fresh lease token hash and insert exactly one reservation keyed by Attempt ID. Persist the selected pool, CPU units, policy version, and bounded reason codes.
5. Commit Attempt and reservation together. No operation starts until this transaction commits. Temporary global/pool exhaustion is recorded as a durable Stage event and retried with a maximum of 20 deferrals; tenant-policy refusals are terminally recorded on the Job/Stage with an explicit resubmission path. No unbounded Celery retry loop is permitted.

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

Use the merged explainable scheduler policy for compatibility and tenant-head rotation/aging. PostgreSQL persists a per-tenant dispatch cursor. Each Outbox row stores a denormalized `tenant_id` derived from its authoritative Job owner and is indexed by `(tenant_id, state, available_at, created_at, id)`. Each relay first discovers at most 256 active tenant cursors, then uses an indexed PostgreSQL LATERAL query with `ORDER BY ... LIMIT 4` per tenant; a single tenant's backlog therefore cannot fill a global Outbox candidate window or force a window-function ranking of its entire backlog. Candidate ordering is fair by least-recently-served cursor rank. The current relay path does not consult configured tenant priorities. It locks the relevant tenant cursors in stable ascending tenant-ID order before selecting and locking Outbox rows with `SKIP LOCKED`, then advances each cursor with the Outbox lease. Relay transactions use cursor rows before Outbox rows. Cancellation and capacity-refusal transactions do not acquire tenant cursors; they lock pending Outbox rows before Stage and Job rows. These are separate lock paths, not one shared lock order. Inspect the locks for the transaction path actually contending. The relay lease clock starts after any cursor-lock wait. A tenant outside the 256-cursor active window is discovered on a subsequent poll after the current bounded set is serviced. This is a bounded repository-level fairness property, not a production starvation-time guarantee: load, lock contention, tenant count, and query cost must be measured before publishing an operational bound. Admission must be performed from a persisted queue snapshot and record the selected pool and reason codes. Reservation and queue metrics are aggregate and bounded-cardinality (pool, workload class, state); tenant IDs, Job IDs, Attempt IDs, and lease tokens must never be metric labels.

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
