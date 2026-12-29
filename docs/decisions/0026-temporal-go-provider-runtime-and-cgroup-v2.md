# ADR 0026 — Temporal/Go provider runtime and attempt-scoped cgroup v2

- **Status:** Accepted target contract; implementation not started; production activation remains gated
- **Date:** 2026-12-26
- **Scope:** This repository's Transcode Provider only
- **Related:** ADRs [0002](0002-durable-workflow-state-and-typed-operations.md), [0004](0004-transactional-dispatch-outbox-and-idempotent-execution.md), [0005](0005-modular-core-and-replaceable-adapters.md), [0007](0007-immutable-execution-plan-persistence.md), [0011](0011-attempt-scratch-disk-isolation.md), [0017](0017-celery-attempt-lease-worker-integration.md), [0022](0022-legacy-celery-execution-scratch-ownership.md), [0023](0023-greenfield-video-intelligence-analysis-engine.md), Issue [#679](https://github.com/mojtaba-arvin/video-service/issues/679), Issue [#687](https://github.com/mojtaba-arvin/video-service/issues/687)
- **Implementation sequence:** [Provider Runtime Migration Plan](../architecture/provider-runtime-migration.md)

## Context

The v0.2.1 provider baseline uses PostgreSQL business state, immutable ExecutionPlan schema v1, a typed operation registry, a Python `WorkflowNodeExecutor`, a transactional dispatch outbox, Celery workers, durable Attempt leases/fencing, FFmpeg processes and attempt-scoped scratch/cgroup controls. The durable domain and repository interfaces are intentionally separated from the Celery adapter by ADRs 0002, 0005, 0007 and 0017.

Issue #679 defines the next provider-owned runtime as Temporal/Go with cgroup v2, AV1, PlanOutputs v2 and OTel v2. This is not the Analysis Engine migration. The Engine has its own architecture and Temporal workflows; its boundary and provider integration are defined by [Engineering Decision Document v2](../architecture/video-intelligence-infrastructure-v2.md) and [the Engine architecture](../architecture/video-intelligence-infrastructure.md). #613 remains the additive gRPC provider adapter over the Celery-era implementation; it does not implement this runtime migration.

The migration must not introduce two competing authorities for Job state, retries, cancellation, artifact publication or process ownership.

## Decision

### 1. Provider-owned Temporal/Go runtime

- Temporal is the provider's durable workflow orchestrator. Go owns the provider Workflow and Activity workers and the target provider execution runtime.
- The provider owns its Temporal namespace, task queues, worker identities, credentials, retention and operational lifecycle. Do not reuse the Analysis Engine's namespace, queues, database, credentials, worker pool or deployment lifecycle.
- The existing Python gRPC server remains the public ingress adapter for the first migration increment. It may validate/admit Submit and signal Cancel through a pinned Temporal Python client, read Status from PostgreSQL, and serve GetCapabilities from the provider capability registry; it must commit business state/dispatch intent in PostgreSQL and must not execute media operations or dispatch Temporal-bound Jobs to Celery. Its cross-language Workflow input is a small, versioned JSON envelope containing provider identifiers and immutable plan digests/references only; it must not carry media bytes, credentials, signed URLs or unbounded request payloads. Go registers the matching versioned Workflow type and reads the immutable plans from PostgreSQL. Porting the gRPC ingress itself to Go is out of scope unless a separate ADR/Issue explicitly approves it.
- The target Go Activity implementation executes the provider's typed operation contracts and invokes pinned FFmpeg/media tools through the provider process runner. The target production path does not depend on a Python/Celery worker to perform a new Job.
- Existing Python/Celery execution workers remain available only to drain Jobs accepted before the migration boundary. The Python gRPC adapter is not an execution worker. Do not add a production bridge that dispatches the same mutating operation through both Celery and Temporal.
- Preserve the existing versioned public gRPC Transcode Provider contract. The Analysis Engine and other supported clients must not depend on Temporal IDs, histories, task queues or provider-internal database tables.

### 1A. Provider Task Queue topology and weighted Activity classes

Issue #723 resolves the conflicting queue descriptions in the 2026-12-29
engineering source. The provider owns exactly two Temporal Task Queues:

- `video-control-queue` carries Workflow Tasks only. It never runs media
  Activities, so a saturated Activity backlog cannot consume Workflow Worker
  capacity.
- `video-transcode-queue` carries all provider Activity Tasks. It uses
  Temporal-native Task Queue priority/fairness metadata for two bounded
  service classes; `transcode-high` and `transcode-standard` are fairness
  keys, not separate Task Queue names.

Both Activity classes use the same middle priority key (3). The high class
uses fairness key `transcode-high` with weight 2.0; the standard class uses
`transcode-standard` with weight 1.0. This is weighted sharing, not strict
preemption: while both classes are backlogged, high receives a larger
best-effort dispatch share and standard retains a positive share. Do not assign
different priority keys to the two classes, because strict priority could
starve standard work under a continuously replenished high backlog.

Route probe, thumbnail, callback and cleanup Activities to the high class.
Route PlanOutputs, transcode, package and publish Activities to the standard
class. The mapping is a closed enum; unknown Activity kinds fail closed.
Fairness keys are fixed provider-owned strings, never tenant IDs, Job IDs or
caller-controlled values. Do not use these values as metric labels.

The 16-core reference profile keeps 50 bounded Workflow Task concurrency on
the control worker and 12 process-bearing Activity slots on the transcode
worker (2 high, 10 standard). At the source's 80% CPU quota per process-bearing
Activity, the aggregate budget is 9.6 cores, leaving at least the documented
4-core reserve. Host overrides must remain bounded and must not increase the
combined process-bearing Activity limit beyond the host's configured budget.
Do not mix `MaxConcurrentXXX` options with Worker tuners.

Temporal priority/fairness is a dispatch policy, not a capacity guarantee.
The service-level acceptance test must saturate standard work while proving
Workflow Tasks progress and high-class Activities continue to receive service;
it must also verify standard work continues to receive a non-zero share. The
fairness algorithm is best-effort and partition-local, so do not claim a hard
global dispatch ratio or production SLO from a unit test. The pinned server and
Go SDK versions must support the selected fields before the worker uses them.

The existing Celery path and production dispatch remain unchanged until #693
passes its independent migration and rollback gates.

### 2. PostgreSQL and Temporal have distinct ownership

PostgreSQL remains the provider's business-state system of record:

- Job, Workflow, Stage, Attempt and Artifact records.
- Accepted immutable execution plan and provider-owned PlanOutputs document.
- Attempt leases, fencing generations, terminal outcomes, cancellation state, artifact publication and audit/event records.
- Durable dispatch/admission state and public Status responses.

Temporal owns orchestration control flow and replay history:

- Workflow scheduling, durable timers, Signals, Activity dispatch, retry scheduling and workflow-level recovery.
- Temporal Visibility is operational discovery only; it is not the source of truth for public Job/Workflow/Stage/Attempt status.
- A successful Activity must persist its business outcome and Artifact references in PostgreSQL before it returns success to Temporal.
- Temporal persistence and provider PostgreSQL business state are separately backed up, retained and recovered. Neither is a substitute for the other.

The Go repository adapter must implement the same state-transition and fencing invariants as the current provider repository. Do not create a second mutable Job/Attempt state machine in Temporal payloads.

### 3. Stable identity mapping

| Provider identity | Temporal mapping | Authority and rule |
|---|---|---|
| Job UUID | Workflow input and Search Attributes only where operationally required | PostgreSQL Job ID remains caller-visible and authoritative |
| Workflow UUID | Stable Temporal Workflow ID: `provider-workflow:{workflow_id}` | PostgreSQL Workflow row owns identity; Temporal Run ID is an execution generation, not a business ID |
| Plan node ID | Stable Activity ID: `node:{node_id}` | Node IDs are unique within the immutable plan; do not use stage_key alone because multiple nodes may share a logical stage key |
| Stage key | Bounded Activity attribute and Stage correlation | PostgreSQL Stage identity remains authoritative |
| Attempt UUID | Generated by PostgreSQL when the Activity claims its fenced Attempt | Temporal Activity attempt number is not an Attempt UUID |
| Artifact UUID | PostgreSQL Artifact identity linked to output_id and Attempt UUID | Artifact publication is immutable and fenced |

For each Activity execution, persist an opaque `execution_ref` derived from the provider Workflow ID, Temporal Run ID, Activity ID and Temporal Activity attempt number. Enforce uniqueness in PostgreSQL. The Activity must claim/renew/complete its own durable Attempt; retries must not reuse a completed Attempt or publish over another Attempt's object namespace.

Temporal Run IDs and Activity attempt numbers are adapter metadata. They must never be exposed as the provider's public Job, Stage, Attempt or Artifact identity.

### 4. Retry, cancellation and side-effect ownership

- Temporal is the sole retry/timer scheduler for a Job admitted to the Temporal path. The immutable plan's retry policy is translated into a versioned Temporal RetryPolicy; the policy version and each actual Attempt outcome remain persisted in PostgreSQL.
- The Celery adapter is the sole retry scheduler for a legacy Job admitted before the migration boundary. A Job cannot be admitted to both adapters.
- Every Activity uses PostgreSQL idempotency and fencing before side effects. External publication, callbacks and quota/accounting effects are idempotent and tied to the durable Attempt/Artifact identity.
- Activity retries must be safe after worker crash, timeout, lost heartbeat, duplicate delivery or Temporal replay. A stale Activity must not renew, complete, publish or release a newer Attempt.
- Cancellation is a Temporal Signal mapped to the existing provider cancellation state machine. Activities terminate the entire process tree, verify the Attempt cgroup is empty, reconcile partial artifacts, and only then release leases/capacity. If process or publication terminality is uncertain, persist a reconciliation-required state; elapsed lease time alone is not proof that the old worker is dead.
- Do not retry an entire workflow in a way that duplicates already committed external effects. Prefer deterministic Workflow control flow and individually fenced Activities.

### 5. Attempt-scoped cgroup v2

Every media/process Activity runs inside one dedicated Attempt cgroup v2 subtree. The Go runtime must preserve the existing fail-closed isolation contract:

- Verify delegated `cpu`, `memory` and `pids` controllers before accepting work.
- Apply `cpu.max`, `memory.max` and `pids.max` before the child process can execute. Use atomic process admission into the cgroup (for example, a kernel-supported `clone3(CLONE_INTO_CGROUP)` path or an equivalently proven primitive).
- Do not fork first and move the child afterward. Do not fall back to an uncontained process if cgroup admission is unavailable.
- Record resource-exceeded events and map them to stable structured provider errors; distinguish CPU throttling, memory/OOM and PID-limit exhaustion.
- On completion/cancellation, terminate the complete process tree, verify the cgroup is empty, persist a termination receipt, and remove the cgroup safely. A cleanup failure remains visible and must not silently release capacity.
- Hard filesystem-byte quota remains a separate storage control; memory/cpu/pids isolation is not evidence of a hard disk quota.

Every operation intended for a dedicated host must first be exercised end-to-end in CI, including evidence upload, digest/integrity verification and read-back. CI rehearsal is classified as CI evidence only and does not authorize or replace the deployed-host acceptance in #628.

### 6. Admission, migration and rollback

- Add a default-off `WORKFLOW_TEMPORAL_DISPATCH_ENABLED=false` gate. The dispatcher must fail closed if the Temporal and legacy Celery adapters are both eligible to claim the same Job.
- A Job is bound to one execution adapter at admission. Existing in-flight Celery Jobs continue on Celery until terminal reconciliation; do not move a live Job between adapters.
- Do not fall back from a started Temporal Workflow to Celery after a timeout or worker failure. That would permit duplicate side effects.
- Rollback stops new Temporal admissions and allows already accepted Temporal Workflows to finish or be explicitly cancelled/reconciled. New admissions may return to Celery only after the adapter binding is atomically set before dispatch; no existing Temporal Job is silently replayed by Celery.
- Remove Celery workers, queues, schemas or Python runtime only in a separate retirement increment after zero live references, queue drain, artifact reconciliation, restore/rollback rehearsal and exact acceptance evidence are verified.

## Required CI evidence

- Temporal integration with PostgreSQL and the provider Go worker; deterministic Workflow tests and replay compatibility.
- Duplicate submission, Activity retry, timeout, lost heartbeat, cancellation, worker kill/restart, stale lease, outbox redelivery and terminal reconciliation.
- State mapping for Job/Workflow/Stage/Attempt/Artifact and old/new version compatibility.
- cgroup v2 admission, limit enforcement, resource-exceeded mapping, process-tree termination, empty-cgroup verification and cleanup.
- End-to-end host-operation rehearsal with evidence upload and read-back before any host execution.
- Existing provider gRPC contract compatibility, tenant isolation, idempotency, Submit/Status/Cancel and structured error tests.

## External acceptance boundaries

- #627 is the real staging topology, workload identity, secrets, fault/recovery, alert and rollback gate.
- #628 is deployed worker-host acceptance for exact kernel/systemd/delegated cgroup v2 and hard filesystem quota behavior.
- #625 gates AV1 quality/economics and any AV1 production enablement; it does not block a Temporal/Go cutover that keeps AV1 disabled.
- #613/#635 remain the independent Engine/provider interoperability boundary. The provider migration must preserve the gRPC contract; #635 is not permission to move Engine responsibilities into this repository.

## Consequences

The provider has one durable orchestration authority per admitted Job, one business-state authority, and explicit adapter identity across the migration. Temporal history can be replayed without becoming a second business ledger. Celery remains available only for legacy drain until a separately evidenced retirement. The target Go runtime must pass the same repository state-machine, process-isolation and artifact-integrity tests before production cutover.


## Implementation status — 2026-12-26

- The Python persistence prerequisite from ADR-0027 is merged in PR #695.
- A Go module now packages the shared PlanOutputs v2 schema/fixtures, validates Python-compatible canonical hashes, binds output declarations to upload nodes, and verifies immutable PostgreSQL snapshots in PR #696.
- The Temporal worker, PostgreSQL attempt/lease state transitions, Python Temporal client/outbox routing, cgroup-v2 process runner, typed operation handlers, restart/kill acceptance, and staging gate are not yet complete.
- `WORKFLOW_TEMPORAL_DISPATCH_ENABLED` remains false. Do not enable it until the full #688/#689 acceptance and staging evidence pass.
- The separate T1.7 interoperability gate remains external in #635; it is recorded separately from provider-side code completion.
