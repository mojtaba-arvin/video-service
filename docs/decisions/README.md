# Architecture Decision Records

This is the canonical index of accepted and proposed architecture decisions for the video-service product. ADR identifiers are unique; do not reuse an identifier. Status describes the repository decision/implementation boundary, not production readiness. [Engineering Decision Document v2](../architecture/video-intelligence-infrastructure-v2.md) is authoritative for the two-system boundary and mandatory provider-side Issue #613. The [Video Intelligence Infrastructure architecture](../architecture/video-intelligence-infrastructure.md) remains authoritative for the separate greenfield Analysis Engine's technical design; ADR 0023 records the boundary and defers to v2. The provider's separate post-v0.2.1 Temporal/Go/cgroup v2/AV1/PlanOutputs/OTel v2 migration is governed by [Provider Runtime Migration Plan](../architecture/provider-runtime-migration.md); P1 contracts are tracked by Issue #687 and implementation phases by Issues #688–#693. It is not an extension of the Analysis Engine.

## Product and runtime decisions

| ADR | Decision | Current status |
|---|---|---|
| [0001](0001-vod-package-validation-and-publication.md) | VOD package validation and publication invariants | Accepted |
| [0002](0002-durable-workflow-state-and-typed-operations.md) | Durable workflow state and typed operations | Accepted |
| [0003](0003-session-scoped-playback-qoe-telemetry.md) | Session-scoped playback QoE telemetry | Accepted; provider/player integration remains roadmap work |
| [0004](0004-transactional-dispatch-outbox-and-idempotent-execution.md) | Transactional dispatch outbox and idempotent execution | Accepted; repository implementation merged; production dispatch disabled pending acceptance |
| [0005](0005-modular-core-and-replaceable-adapters.md) | Modular core and replaceable adapters | Accepted architectural direction; implementation incremental |
| [0006](0006-reliability-and-observability-as-cross-cutting-constraints.md) | Reliability and observability constraints | Accepted |
| [0007](0007-immutable-execution-plan-persistence.md) | Immutable execution-plan persistence | Accepted |
| [0008](0008-job-scoped-encrypted-secret-references.md) | Job-scoped encrypted secret references | Accepted; core implementation present; production activation gated |
| [0009](0009-provider-neutral-grpc-identity-and-resource-authorization.md) | Provider-neutral gRPC identity and resource authorization | Implemented in repository; production rollout and receiver-side acceptance pending |
| [0010](0010-atomic-tenant-admission-and-quota-reservations.md) | Atomic tenant admission and Job quota reservations | Implemented; enforcement default-off pending tenant provisioning and rollout evidence |
| [0011](0011-attempt-scratch-disk-isolation.md) | Attempt-scoped scratch disk isolation | Accepted constraints; deployed cgroup and hard disk-quota acceptance pending |
| [0012](0012-creative-project-continuity-and-provenance.md) | Tenant-owned creative project continuity and provenance | Accepted and implemented; customer/legal retention policy remains unapproved; no automated deletion |
| [0014](0014-atomic-workflow-capacity-reservations.md) | Atomic workflow capacity reservations | Implemented on main; production activation gated |
| [0015](0015-provisional-input-contract-dispatch.md) | Versioned provisional-input gates for durable Stage dispatch | Implemented on main; no production performance acceptance is claimed |
| [0016](0016-tenant-head-fair-dispatch.md) | Tenant-head discovery for bounded outbox fairness | Implemented on main; repository fairness tests are merged; production durable dispatch remains disabled pending deployment acceptance |
| [0024](0024-fair-incremental-upload-admission.md) | Fair admission for incremental uploads | Implemented on main; rollout remains disabled pending external host/deployment acceptance |
| [0025](0025-per-tenant-submission-rate-limits.md) | Per-tenant rolling submission rate limits | Accepted; implementation in progress under Issue #613 |
| [0027](0027-provider-plan-outputs-v2.md) | Provider-owned PlanOutputs v2 output contract | Accepted schema and compatibility contract; runtime persistence/use pending |
| [0028](0028-av1-capability-qualification-and-fallback.md) | AV1 capability states, qualification and fallback | Accepted policy; provider profile integration and external qualification pending #625 |
| [0029](0029-provider-opentelemetry-v2-contract.md) | Provider OpenTelemetry v2 semantic contract | Accepted contract; Go instrumentation and collector-backed rollout pending |
| [0030](0030-provider-temporal-task-queue-topology.md) | Provider Temporal Task Queue isolation and reserved capacity | Accepted topology; worker integration and saturation acceptance pending #723 |

## Identity, execution, and integration decisions

| ADR | Decision | Current status |
|---|---|---|
| [0013](0013-transparent-commit-identity-and-attribution.md) | Transparent commit identity and attribution | Accepted engineering governance |
| [0017](0017-celery-attempt-lease-worker-integration.md) | Celery worker integration for durable Attempt leases | Implemented and CI-verified; deployment/rollout pending |
| [0018](0018-keycloak-reference-oidc-provider.md) | Keycloak as the reference OIDC provider | Accepted reference profile; production deployment not authorized |
| [0019](0019-explainable-workload-scheduling.md) | Explainable workload admission and capacity selection | Accepted policy contract; runtime activation pending durable reservation and operational evidence |
| [0020](0020-durable-job-cancellation-and-mcp-boundary.md) | Durable Job cancellation and MCP operation boundary | Implemented on main; production rollout gates remain open |
| [0021](0021-provider-neutral-cdn-delivery-event-contract.md) | Provider-neutral CDN delivery event contract | Normalized persistence/query path implemented; provider source integration deferred |
| [0022](0022-legacy-celery-execution-scratch-ownership.md) | Durable ownership and portable handoff for legacy Celery scratch | Repository code migration merged on main; owning-host/mixed-version acceptance remains external; legacy roots remain active pending acceptance |
| [0023](0023-greenfield-video-intelligence-analysis-engine.md) | Greenfield Video Intelligence Analysis Engine and Transcode Provider boundary | Accepted boundary decision only; the canonical architecture document owns all Engine design detail; provider adapter tracked by #613 |
| [0026](0026-temporal-go-provider-runtime-and-cgroup-v2.md) | Temporal/Go provider runtime and attempt-scoped cgroup v2 | Accepted target contract; implementation and production cutover pending #627/#628 |

## Status rules

- **Accepted** means the decision is authoritative; it does not mean every adapter or deployment is complete.
- **Implemented in repository** means merged code and tests exist. It does not imply production activation.
- **Pending acceptance** means the exact environment/workload/owner evidence is still required.
- **Superseded** decisions remain linked for history but must point to the replacing ADR.
- Use [verified current state](../architecture/current-state.md) for implementation facts, [roadmap](../roadmap/README.md) for outcome maturity, and [execution plan](../product/EXECUTION_PLAN.md) for sequencing and release gates.

