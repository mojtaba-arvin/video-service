# ADR 0030 — Provider Temporal Task Queue isolation and reserved capacity

- **Status:** Accepted provider queue-topology contract; worker integration and saturation acceptance remain pending
- **Date:** 2026-12-30
- **Scope:** This repository's Transcode Provider only
- **Related:** ADRs [0002](0002-durable-workflow-state-and-typed-operations.md), [0017](0017-celery-attempt-lease-worker-integration.md), [0026](0026-temporal-go-provider-runtime-and-cgroup-v2.md), Issue [#688](https://github.com/mojtaba-arvin/video-service/issues/688), Issue [#723](https://github.com/mojtaba-arvin/video-service/issues/723), Issue [#724](https://github.com/mojtaba-arvin/video-service/issues/724)
- **Implementation sequence:** [Provider Runtime Migration Plan](../architecture/provider-runtime-migration.md)

## Context

The 2026-12-29 engineering source contains a two-queue diagram and a single Activity-queue worker example, while its priority-isolation section calls for separate high- and standard-priority Activity lanes. The source is preserved as supplied; its quantitative and architectural claims are not automatically accepted provider policy. ADR 0026 defines the provider-owned Temporal/Go runtime, business-state authority, attempt identity and cgroup-v2 boundary, but does not freeze the final queue names and Activity routing table.

Temporal native Task Queue Priority is experimental in the pinned Go SDK line and is not accepted as the production-critical starvation boundary. A saturated media-processing lane must not starve short probe, thumbnail, callback or cleanup work, and Workflow control must remain independently pollable.

## Decision

### 1. Three physical Task Queues

The provider uses exactly three independently named Temporal Task Queues:

| Queue | Registered task types | Non-goals |
|---|---|---|
| `video-control-queue` | Workflow Tasks only | No media-processing Activities |
| `video-transcode-high-queue` | Probe, thumbnail, callback and cleanup Activities | No long-running transcode/package work |
| `video-transcode-standard-queue` | PlanOutputs, transcode, package and publish Activities | No Workflow Tasks |

The two Activity queues are separate Worker fleets with independent pollers and bounded concurrency. They are not merely labels or priority classes on one shared Activity queue. The Workflow control queue is a third physical queue and a separate Worker fleet.

### 2. Deterministic Activity routing

- Probe and thumbnail Activities route to `video-transcode-high-queue`.
- Callback and cleanup Activities route to `video-transcode-high-queue`.
- PlanOutputs, transcode, package and publish Activities route to `video-transcode-standard-queue`.
- Workflow Tasks route only to `video-control-queue`.
- An unknown or unclassified Activity kind fails closed; it must never fall back to a default queue.
- Each Worker registers only the Workflow or Activity types assigned to its queue. A shared Worker that polls both Activity lanes is not the isolation mechanism.

### 3. Bounded capacity

The initial 16-core reference profile is:

| Resource | Reference concurrency | Constraint |
|---|---:|---|
| Workflow Tasks | 50 | Separate control Worker; not counted as media-process slots |
| High-priority Activities | 2 | Reserved for short latency-sensitive work |
| Standard Activities | 10 | Long-running/process-bearing lane |
| Process-bearing Activity budget | 12 | High + standard must not exceed the configured process budget |

These values are a reference configuration, not a production capacity claim. Deployment configuration may lower them to fit the host. It must reject zero/negative values, duplicate queue names, and a high-plus-standard Activity budget above the configured process limit. A host-specific increase requires separate capacity evidence and is not implied by this ADR.

### 4. Starvation and failure isolation

The acceptance suite must demonstrate both directions of isolation:

1. Saturate the standard Activity lane with long-running work; high-priority Activities and Workflow Tasks continue to make progress.
2. Saturate the high-priority Activity lane; standard Activities and Workflow Tasks continue to make progress.
3. Restart a Worker in each lane; the other queues continue polling and the durable PostgreSQL/Temporal state remains authoritative.
4. Unknown Activity types are rejected before scheduling.
5. The configured concurrency budget remains bounded under restart, duplicate delivery and retry.

Unit tests for deterministic routing and concurrency validation are necessary but are not the saturation integration acceptance. Issue #723 remains open until the real Temporal/PostgreSQL test harness proves these conditions.

### 5. Relationship to other accepted decisions

This ADR refines only the provider Task Queue topology. It does not change ADR 0026's ownership, Workflow identity, PostgreSQL business-state, retry, cancellation, cgroup-v2 or migration/rollback contracts. It does not authorize Temporal production dispatch, Celery retirement, AV1 enablement, dedicated-host execution or any Analysis Engine changes. The supplied 2026-12-29 source document remains unchanged except for its repository reconciliation note, which records this conflict and points to this ADR.

## Consequences

The provider has explicit control, high-priority Activity and standard Activity isolation. Queue routing is deterministic and unknown work fails closed. Capacity remains bounded and testable. Production activation remains gated on Issue #688's Go Worker integration, Issue #723's saturation/restart acceptance and the staging/host gates in Issues #627/#628.
