# ADR 0023: Fair admission for incremental uploads

- Status: Proposed
- Parent: #301
- Implementation: #569
- Dependency: PR #567 (shared PostgreSQL upload ceilings)
- Date: 2026-12-19

## Context

Incremental ingestion currently has a process-local upload semaphore. PR #567 adds PostgreSQL session-advisory-lock ceilings for global and per-tenant simultaneous uploads. A hard ceiling is not a queueing policy: concurrent callers race for available lock slots, so a busy tenant can repeatedly win while another tenant waits.

The repository already has a durable tenant-fair outbox dispatcher. `WorkflowTenantDispatchCursorRecord` tracks least-recently-served tenants, `fair_queue_order` implements deterministic tenant round-robin ordering, and the outbox claimant uses bounded tenant-head discovery plus stable cursor-first lock ordering. That implementation is specific to workflow dispatch and has its own lifecycle and lock graph.

## Proposed decision

Build upload admission as a separate PostgreSQL-backed queue, reusing the existing pure ordering policy where its input contract matches, but keeping upload queue state and cursors separate from workflow outbox state.

Do not reuse `workflow_tenant_dispatch_cursors` as the upload cursor table. Outbox dispatch and upload admission have independent service rates, reservations, cancellation, and recovery lifecycles; sharing one mutable cursor would let unrelated dispatch activity perturb upload fairness.

## Proposed model

Introduce upload-admission request and cursor records in a dedicated migration:

- **Request identity:** stable request ID, ingestion ID, job ID, tenant ID, and a scoped idempotency identity for one actual object-upload attempt. Duplicate chunk replays that do not need an object upload must not enter the queue.
- **Queue state:** `QUEUED`, `RESERVED`, `RELEASED`, `CANCELLED`, or `EXPIRED`, with timestamps and bounded attempt/retry metadata.
- **Reservation fencing:** owner identity, one-time token hash, lease expiry, and monotonically increasing generation/fencing value. Only the current owner/token may renew or release a reservation.
- **Tenant cursor:** last successful admission time and update time, stored independently from the outbox cursor.
- **Indexes:** bounded discovery of active tenant cursors, one or a small fixed number of oldest queued requests per tenant, expired reservations, and scoped active idempotency. Denormalize tenant ID only with a composite ownership constraint back to the authoritative Job tenant.

Do not persist raw lease tokens, customer media, object payloads, or high-cardinality identifiers in metrics.

## Claim and release protocol (proposal)

1. Validate the chunk and detect completed/idempotent replays before enqueueing an upload request.
2. Insert or find the scoped queue request transactionally. Enforce global and per-tenant queue-depth limits and a finite admission deadline; reject with explicit backpressure when either bound is exhausted.
3. In a short PostgreSQL transaction, serialize the scheduling decision, discover a bounded set of active tenant cursors in least-recently-served order, and read bounded queue heads per tenant.
4. Apply `fair_queue_order` to those heads. Skip tenants already at their per-tenant active limit; do not advance a cursor for a request that did not obtain a reservation.
5. Acquire the existing global and tenant concurrency slots on the dedicated admission connection, then persist the fenced reservation and advance that tenant's cursor in the same short transaction. The connection must remain isolated from the ledger pool.
6. Perform object storage I/O outside the scheduling transaction. Renew the durable lease while the upload is active; if renewal/fencing fails, abort the upload where the storage client permits and do not commit a chunk ledger row.
7. Release the reservation and its concurrency slots on every terminal path. Cancellation, upload failure, ledger failure, and success must be idempotent.
8. Recover expired reservations with fencing. A stale worker must be unable to renew, commit, or release a newer reservation. Expiry alone must not be treated as proof that an external upload stopped; recovery must reconcile the upload/object outcome before reusing capacity if the old operation may still be running.

The precise interaction between the durable lease, PostgreSQL session lock, and in-flight object-store cancellation remains an implementation design gate. Do not ship a design that can release a global slot while an old worker continues an upload.

## Locking and query constraints

- Define one global lock order before implementation; document which transactions acquire scheduler, cursor, queue, and reservation locks.
- Never hold scheduler/cursor row locks during object-store I/O.
- Keep tenant discovery and per-tenant head materialization bounded; do not scan the global queue prefix where one noisy tenant can hide quiet tenants.
- Use `SKIP LOCKED` only with an explicit fairness policy and a proven lock order. A skipped row must not silently lose its tenant's place in the rotation.
- Keep the scheduling transaction short and measure lock waits and query plans under PostgreSQL contention.

## Fairness contract

The initial policy is equal-weight tenant round-robin, with oldest request first within a tenant. A configured priority/weight policy is out of scope until a real product requirement exists.

Any starvation statement must be conditional on stated assumptions: bounded active-tenant discovery window, bounded per-tenant head count, finite scheduler poll interval, finite upload lease, and successful progress by admitted uploads. CI correctness tests can prove ordering and bounded query work; only sustained multi-worker tests can establish operational p95/p99 wait behavior.

## Failure and observability requirements

- Test duplicate enqueue/retry, cancellation while queued, worker death after reservation, lease renewal loss, stale-owner release, object-store timeout, database failure after upload, and recovery racing with a live worker.
- Use independent PostgreSQL engines and processes. SQLite remains a local logic-test backend and is not evidence for row-lock correctness.
- Emit bounded-cardinality metrics for queue depth, queue wait, reservation wait/rejection, active reservations, lease expiry/recovery, and upload outcome. Tenant, Job, ingestion, request, and token identifiers belong in structured logs/traces, never metric labels.
- Missing telemetry remains unknown, not zero. Do not claim a starvation-time bound or performance improvement without representative measurements.

## Rollout and dependency

- Keep the feature disabled by default until the PostgreSQL failure matrix and multi-worker acceptance pass.
- PR #567 must merge first because this proposal composes with its shared global/per-tenant hard ceilings.
- #301 remains responsible for the approved fixed corpus, burst/resource measurements, and provider-specific operational evidence. Synthetic tests do not satisfy that evidence gate.
- No new broker, Redis dependency, microservice, or worker provider is introduced.
