# Reliability workstreams: repository evidence and external acceptance

**Status date:** 2026-12-09  
**Baseline:** `develop` at `acf0a524b1423f9f4d14f1c19700f67678d6e176`

This document separates behavior that can be implemented and proven in the repository from acceptance that requires a separately deployed environment, provider authorization, licensed media, or physical hardware. A green CI job is not deployed-staging evidence.

## 1. Scheduler, capacity, and recovery

### Verified on the baseline
- Tenant-aware bounded queue-head discovery and persistent tenant dispatch cursors are merged (PR #379).
- Capacity admission and refusal use Stage-generation fencing, bounded retry deferrals, terminal refusal for permanently oversized demand, and cancellation-compatible Outbox/Stage/Job/Workflow lock ordering (PR #391 and the #379 integration line).
- Expired worker Attempts are recovered by a periodic database-backed task. Expired capacity reservations are quarantined as `RECONCILE_REQUIRED`; lease expiry alone is not termination evidence.
- Durable dispatch remains disabled by default.

### Repository gap: accepted-but-lost capacity wake-ups
The current capacity-refusal path first publishes a Celery countdown message and then records an `ATTEMPT_CAPACITY_DEFERRED` event. The Stage does not persist a next-eligible retry timestamp or a durable retry-intent identity, and there is no bounded reconciler for a due deferred Stage whose wake-up was accepted by the broker and subsequently lost. The event history alone cannot recreate the wake-up.

Required repository implementation for #375:
1. Persist the deferral generation, normalized reason codes, deferral ordinal, next eligible timestamp, and deterministic wake-up dedupe identity in the same PostgreSQL transaction as the deferral event.
2. Enqueue a delayed `WORKFLOW_PLAN_DISPATCH` Outbox wake-up using the persisted eligibility timestamp; do not make a broker countdown the source of truth.
3. Add a bounded, concurrency-safe periodic reconciler for due claimable Stages with no live Attempt and no pending or recently published matching wake-up.
4. Use the existing lock order (Outbox rows before Stage, Job, Workflow) and recheck Stage generation, dependencies, terminal state, and Attempt ownership under lock.
5. Make duplicate wake-ups idempotent and ensure one committed deferral consumes exactly one budget unit.
6. Enforce the persisted eligibility timestamp in both `get_ready_node_ids` and the locked Attempt-claim path, so sibling-triggered or directly delivered dispatches cannot bypass the delay.
7. Add PostgreSQL concurrency, publish-failure, publish-then-loss, process-restart, stale-generation, terminal-stage, and budget-accounting tests.

Do not mark #375 complete until those behaviors exist and pass against PostgreSQL and real Redis/Celery acceptance.

## 2. PostgreSQL, migrations, and worker acceptance

The current #338 CI run is `47277746888`, on PR #373 head `711abc7e8eafcb88168dad423278934a6661ac48`. At the latest inspection:
- Python 3.9 regression: passed.
- Python 3.12 regression: passed.
- AWS-free Docker Compose PostgreSQL + Redis/Celery acceptance: passed.
- Migration-chain rehearsal, destructive downgrade guards, incremental-ingestion PostgreSQL acceptance, durable workflow repository, transactional Outbox, and atomic secret-envelope repository suites: passed.
- Durable executor and artifact-handoff PostgreSQL suite: still running.
- Linux cgroup-v2 kernel acceptance: skipped; this is not a pass.

PR #346/#373 must not be merged as a stale stack. The termination-receipt branch compares as 11 commits ahead / 294 behind and its migration `0021_attempt_termination_receipts` collides with the tenant fairness migration already merged as `0021_tenant_expired_lease_index`. Port the implementation onto current `develop`, assign non-conflicting migration revisions and correct `down_revision` links, then run the full exact-head matrix. Do not copy stale full repository files or force-push the stacked branch.

## 3. Secrets, monitoring, and rollback

Repository-owned foundations already present on `develop` include encrypted job-scoped secret envelopes, opaque references, fail-closed behavior, bounded-cardinality Prometheus metrics, database-backed health checks, redacted relay errors, operator inspection/replay, alert templates, a Grafana dashboard template, and opt-in tracing.

Repository completion still requires a single exact-current-base audit of all secret-bearing sinks and failure paths. The audit must include plan payloads, Outbox rows, Celery messages, Redis projections/result backend, application/worker/broker logs, metric labels, and OpenTelemetry spans/events/exceptions. Use synthetic canary secrets and assert absence at every observable boundary. KMS same-key rotation and old-key retention are documented; do not imply cross-key rewrap unless separately implemented and tested.

The repository must retain:
- dispatch and cgroup feature flags default-off;
- no plaintext/local secret fallback;
- no fabricated alert thresholds (derive from measured staging baselines);
- rollback procedures that preserve PostgreSQL history, immutable plan identities, Attempts, Artifacts, and Outbox rows;
- explicit distinction between application rollback and schema downgrade.

## 4. CDN/QoE and Codec/GPU benchmark evidence

### Repository-completable
- Keep the provider-neutral DeliveryEvent schema, privacy allow-list, artifact/session correlation, idempotency, bounded query/retention, and synthetic contract fixtures provider-independent.
- For any future provider adapter, test synthetic pagination, delayed/duplicate/out-of-order events, rate limiting, malformed records, provider outage, correlation, and privacy filtering without storing raw provider payloads.
- Keep the codec benchmark harness deterministic and record source hashes, FFmpeg/encoder/tool versions, settings, repetitions, environment fingerprint, raw measurements, variance, and explicit coverage for unavailable metrics.
- Keep synthetic CMAF tests classified as correctness/packaging experiments, not codec-quality or production-economics evidence.
- GPU fields must be absent or explicitly unavailable when trustworthy device/driver/utilization/memory telemetry is not present; never substitute zero.

### External gates
- #312: provider-specific CDN adapter requires explicit provider/source approval, credentials, retention/privacy review, and a real staging sample. No provider is selected by this document.
- #262: representative codec-quality testing requires a source-specific rights/license grant and approved acquisition. Real GPU claims require actual supported GPU hardware, driver/toolchain identity, and repeated runs.
- Provider billing, storage retention, and egress reconciliation require provider account access and billable usage records. Resource-only measurements are not invoices.

## 5. External acceptance register

| Gate | What is missing | What can be done without it |
|---|---|---|
| #212 deployed worker/broker topology | Existing staging target or explicitly approved provider and spend cap; operator access; immutable deployment/image evidence | PostgreSQL + Redis/Celery Docker acceptance, fault tests, runbooks |
| #214 live secret cutover | Workload identity, KMS/STS/IAM/S3 permissions, legacy Job inventory/drain, key rotation/revocation evidence | Synthetic secret-canary boundary tests, fail-closed tests, key lifecycle documentation |
| #215 deployed monitoring/rollback | Staging scrape/collector, real alert receiver, measured baseline, operator rollback rehearsal | Exporter, dashboards/rules templates, promtool tests, rollback/forward procedures |
| #369 cgroup-v2 supervisor | Delegated Linux cgroup-v2 host/container runtime, real process tree, signing-key provisioning and rotation | Mock/unit tests and feature-gated Linux tests; no deployed-kernel claim |
| #312 provider CDN | Approved provider/source, credentials, export semantics, retention/privacy authorization | Provider-neutral schema and synthetic adapter contract suite |
| #262 codec/GPU corpus | Rights-cleared corpus and real GPU host/driver | Synthetic reproducibility harness, provenance validator, metadata-only fixtures |

No paid infrastructure, CDN provider, KMS account, licensed corpus, or GPU instance is provisioned or assumed here.

## 6. Release invariants

- `WORKFLOW_DURABLE_DISPATCH_ENABLED=false` until #212, #214, #215, and umbrella acceptance #238 have accepted evidence.
- `ATTEMPT_CGROUP_V2_ENABLED=false` until #369 has real delegated-kernel evidence.
- Conventional packaging remains the production default until representative codec/player evidence supports a change.
- Delivery is at-least-once; exactly-once is not claimed.
- Repository CI, local Docker acceptance, provider-neutral synthetic tests, staging acceptance, and production evidence must be labeled separately.


**Maintenance note:** Update this register when a cited exact-head run finishes or when an approved external evidence bundle changes a state. Historical green runs are never carried forward to a later source SHA.
