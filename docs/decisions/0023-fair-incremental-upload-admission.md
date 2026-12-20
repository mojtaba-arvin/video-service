# ADR 0023: Fair admission for incremental uploads

- Status: Accepted for staged implementation; production rollout remains disabled
- Parent: #301
- Implementation: #569
- Dependencies: PR #574 (shared PostgreSQL upload ceilings), PR #577 (durable queue schema)
- Runtime increment: PR #579 (merged at `b7ebc71deea2f2d8513f3c6f580d6308200126e7`)
- Follow-up acceptance: #580 (telemetry/multiprocess recovery) and #582 (audited cross-host host fencing)
- Date: 2026-12-20

## Context

Incremental ingestion currently has a process-local upload semaphore. PR #567 adds PostgreSQL session-advisory-lock ceilings for global and per-tenant simultaneous uploads. A hard ceiling is not a queueing policy: concurrent callers race for available lock slots, so a busy tenant can repeatedly win while another tenant waits.

The repository already has a durable tenant-fair outbox dispatcher. `WorkflowTenantDispatchCursorRecord` tracks least-recently-served tenants, `fair_queue_order` implements deterministic tenant round-robin ordering, and the outbox claimant uses bounded tenant-head discovery plus stable cursor-first lock ordering. That implementation is specific to workflow dispatch and has its own lifecycle and lock graph.

## Decision

Build upload admission as a separate PostgreSQL-backed queue, reusing the existing pure ordering policy where its input contract matches, but keeping upload queue state and cursors separate from workflow outbox state.

Do not reuse `workflow_tenant_dispatch_cursors` as the upload cursor table. Outbox dispatch and upload admission have independent service rates, reservations, cancellation, and recovery lifecycles; sharing one mutable cursor would let unrelated dispatch activity perturb upload fairness.

## Proposed model

Introduce upload-admission request and cursor records in a dedicated migration:

- **Request identity:** stable request ID, ingestion ID, job ID, tenant ID, and a scoped idempotency identity for one actual object-upload attempt. Duplicate chunk replays that do not need an object upload must not enter the queue.
- **Queue state:** `QUEUED`, `RESERVED`, `RECONCILE_REQUIRED`, `RELEASED`, `CANCELLED`, or `EXPIRED`, with timestamps and bounded attempt/retry metadata.
- **Reservation fencing:** owner identity, one-time token hash, lease expiry, and monotonically increasing generation/fencing value. Only the current owner/token may renew or release a reservation.
- **Tenant cursor:** last successful admission time and update time, stored independently from the outbox cursor.
- **Indexes:** bounded discovery of active tenant cursors, one or a small fixed number of oldest queued requests per tenant, expired reservations, and scoped active idempotency. Denormalize tenant ID only with a composite ownership constraint back to the authoritative Job tenant.

Do not persist raw lease tokens, customer media, object payloads, or high-cardinality identifiers in metrics.

## Claim and release protocol

1. Validate the chunk and detect completed/idempotent replays before enqueueing an upload request.
2. Insert or find the scoped queue request transactionally. Enforce global and per-tenant queue-depth limits and a finite admission deadline; reject with explicit backpressure when either bound is exhausted.
3. In a short PostgreSQL transaction, serialize the scheduling decision, discover a bounded set of active tenant cursors in least-recently-served order, and read bounded queue heads per tenant.
4. Apply `fair_queue_order` to those heads. Skip tenants already at their per-tenant active limit; do not advance a cursor for a request that did not obtain a reservation.
5. Acquire the existing global and tenant concurrency slots on the dedicated admission connection, then persist the fenced reservation and advance that tenant's cursor in the same short transaction. The connection must remain isolated from the ledger pool.
6. Perform object storage I/O outside the scheduling transaction. The first runtime increment persists a fixed-TTL lease and exposes a fenced renewal operation, but periodic renewal is not yet wired into long uploads; this is tracked for follow-up. Lease expiry is only a trigger to inspect the owner, never permission to reuse capacity.
7. Release the reservation and its concurrency slots on every terminal path. If object cleanup or ledger outcome is uncertain, retain the active reservation as `RECONCILE_REQUIRED`; cancellation, upload failure, ledger failure, and success must be idempotent.
8. Recover only after the synchronous upload is known finished or the owning process/boot is proven terminal in the matching PID namespace. A stale worker must be unable to renew, commit, or release a newer reservation. If the owner host is unreachable, retain the reservation rather than infer terminality from time alone.

The precise interaction between the durable lease, PostgreSQL session lock, and in-flight object-store cancellation remains an implementation design gate. Do not ship a design that can release a global slot while an old worker continues an upload.

## Locking and query constraints

- Define one global lock order before implementation; document which transactions acquire scheduler, cursor, queue, and reservation locks.
- Never hold scheduler/cursor row locks during object-store I/O.
- Keep tenant discovery and per-tenant head materialization bounded; do not scan the global queue prefix where one noisy tenant can hide quiet tenants.
- Use `SKIP LOCKED` only with an explicit fairness policy and a proven lock order. A skipped row must not silently lose its tenant's place in the rotation.
- Keep the scheduling transaction short and measure lock waits and query plans under PostgreSQL contention.


## Implementation status — 2026-12-20

- **PR #574** merged shared PostgreSQL global/per-tenant hard ceilings, a dedicated `NullPool` admission connection, bounded connection timeout, and precise backpressure error mapping. It does not provide durable queue fairness or recovery after admission-session loss.
- **PR #577** merged `UploadAdmissionRequestRecord` and independent `UploadAdmissionTenantCursorRecord`, bounded indexes, lease/process identity fields, and PostgreSQL tenant-owner validation. This was schema only.
- **PR #579** merged to `main` at `b7ebc71deea2f2d8513f3c6f580d6308200126e7`. It provides bounded/idempotent enqueue, one head per tenant, equal-weight cursor rotation using `fair_queue_order`, active global/per-tenant counts, advisory-lock reinforcement, pre-upload deterministic object URI, token/generation/host/boot/PID/start-ticks/PID-namespace fencing, and owner-local object/ledger reconciliation. The admission connection is released before the ledger transaction. The feature remains disabled by default.
- **PR #581** is the telemetry/multiprocess acceptance increment. Its exact head `45cfe83b28e535b3eee82197b17af15a29b4a5c7` passed Quality gates and Dependency Review, but its base update was rejected before mutation by Gateway GH-020 request [#10294](https://github.com/mojtaba-arvin/github-agent-gateway/issues/10294): the target commit-identity policy lacks the machine-readable Gateway bot allowlist and per-PR authorization label. Issue [#586](https://github.com/mojtaba-arvin/video-service/issues/586) tracks the narrow validator-enforced alignment. PR #581's head is unchanged; submit a fresh GH-020 request only after #586 merges and the label is applied, then rerun all required checks.
- **#580** owns bounded-cardinality metrics, sustained independent-process/multi-replica fairness and starvation tests, worker-death failure injection, and safe handling of a permanently unreachable owner host. Remote-host reservations remain active when local process-terminal proof is unavailable.
- **#582** owns durable host-fence records, monotonically increasing fence epochs, stale-generation rejection, and the audited operator reconciliation command. No deployment control plane or authoritative host-termination evidence source is identified yet. Lease/heartbeat expiry remains only a retry/backoff signal; it must never be treated as proof of owner death.
- Configuration defaults remain: `WORKFLOW_UPLOAD_ADMISSION_ENABLED=false`, `WORKFLOW_UPLOAD_ADMISSION_REAPER_ENABLED=false`, global queued bound 256, per-tenant queued bound 64, lease TTL 300 seconds, bounded tenant discovery 128, and reaper batch size 25. No deployment enables these flags.
- No starvation-time, throughput, production-readiness, or cost-improvement claim is made. Whole-file VOD remains the correctness baseline.

## Fairness contract

The initial policy is equal-weight tenant round-robin, with oldest request first within a tenant. A configured priority/weight policy is out of scope until a real product requirement exists.

Any starvation statement must be conditional on stated assumptions: bounded active-tenant discovery window, bounded per-tenant head count, finite scheduler poll interval, finite upload lease, and successful progress by admitted uploads. CI correctness tests can prove ordering and bounded query work; only sustained multi-worker tests can establish operational p95/p99 wait behavior.

## Failure and observability requirements

- Test duplicate enqueue/retry, cancellation while queued, worker death after reservation, lease renewal loss, stale-owner release, object-store timeout, database failure after upload, and recovery racing with a live worker.
- Use independent PostgreSQL engines and processes. SQLite remains a local logic-test backend and is not evidence for row-lock correctness.
- Emit bounded-cardinality metrics for queue depth, queue wait, reservation wait/rejection, active reservations, lease expiry/recovery, and upload outcome. Tenant, Job, ingestion, request, and token identifiers belong in structured logs/traces, never metric labels.
- Missing telemetry remains unknown, not zero. Do not claim a starvation-time bound or performance improvement without representative measurements.

## Rollout and dependency

- Keep the feature disabled by default until the PostgreSQL failure matrix, telemetry, multi-worker acceptance, and owning-host staging checks pass.
- PR #574 provides shared global/per-tenant hard ceilings; PR #577 provides durable request/cursor/fencing schema; PR #579 merged the first runtime increment at `b7ebc71`.
- #301 remains responsible for the approved fixed corpus, burst/resource measurements, and provider-specific operational evidence. Synthetic tests do not satisfy that evidence gate.
- No new broker, Redis dependency, microservice, or worker provider is introduced.
