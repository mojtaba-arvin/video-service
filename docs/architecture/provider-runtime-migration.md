# Provider Runtime Migration Plan

**Status:** Planning baseline — not a deployment or cutover authorization  
**Date:** 2026-12-26  
**Scope:** This repository's Transcode Provider only

## 1. Purpose and authority

Issue [#679](https://github.com/mojtaba-arvin/video-service/issues/679) defines v0.2.1 as the final Celery-era baseline before this repository's own migration to **Temporal / Go / cgroup v2 / AV1 / PlanOutputs / OTel v2**. The migration is distinct from the greenfield Video Intelligence Analysis Engine.

This document supplies the provider-specific migration plan that was missing from the repository. It must be read with these authority boundaries:

1. [Engineering Decision Document v2](video-intelligence-infrastructure-v2.md) governs the provider's versioned gRPC contract and the boundary with the Analysis Engine. The Analysis Engine must integrate with this provider only through the versioned gRPC contract implemented by #613; this restriction does not prohibit existing VOD callers or other supported provider integrations from using their documented public interfaces.
2. [Video Intelligence Infrastructure](video-intelligence-infrastructure.md) governs the separate Analysis Engine. Its Temporal workflows, analysis queues, ASR/OCR/VLM, embeddings, Qdrant, AnalysisRun/Artifact/Evidence model, and Engine cost/SLO ownership are **not** provider migration requirements.
3. [Current Provider State](current-state.md) records the existing Celery-era implementation and evidence. It is an inventory, not the target architecture.
4. [Provider Roadmap](../roadmap/README.md) and [Execution Plan](../product/EXECUTION_PLAN.md) track delivery and external acceptance. This document governs the provider's post-v0.2.1 runtime migration sequence.

The explicit statement in v2 that #613 does not migrate Celery is retained: #613 delivers the additive provider contract over the existing Celery/FFmpeg path. The separate post-v0.2.1 migration described here is a later provider workstream.

## 2. Migration outcome

Move the provider's internal execution orchestration from the Celery-era runtime to a Temporal-based Go runtime, carry forward attempt-scoped cgroup v2 isolation, make AV1 the preferred target for new provider installations with evidence-gated automatic selection, retain the provider-owned immutable PlanOutputs v2 persistence contract, add a separately versioned NILO-style per-shot Pareto planning/TCO contract, and standardize provider telemetry on OTel v2 with replay-safe trace links.

The migration must preserve:

- Existing public VOD behavior and compatibility for callers not yet migrated.
- The versioned gRPC Transcode Provider contract, including tenant-scoped identity, idempotency, Submit/Status/Cancel semantics, structured errors, and artifact references.
- Stable Job, Workflow, Stage, Attempt, Artifact and correlation identities, or an explicit, reversible mapping where a new identifier is unavoidable.
- Exactly-once *logical effects* through idempotency and fencing; Temporal retries must not duplicate publication, billing/accounting, callbacks, or other externally visible effects.
- PostgreSQL as the provider's durable business-state store unless a reviewed ADR explicitly changes ownership. Temporal persistence and provider business state are separate concerns and must not be conflated.
- Existing artifact integrity, source provenance, tenant isolation, cancellation, process supervision, and rollback guarantees.
- Attempt-scoped cgroup v2 isolation with CPU, memory and PID limits applied at process creation, verified resource accounting, admission sealing, cgroup-wide termination and safe cleanup. Unsupported kernel/controller/launcher behavior remains fail-closed; there is no post-fork migration fallback.

This is an orchestration/runtime migration, not a rewrite of the Analysis Engine and not permission to remove the existing provider contract.

## 3. Target boundaries and frozen contracts

### Temporal / Go

The provider uses three explicit Task Queues: `video-control-queue` for
Workflow Tasks only, `video-transcode-high-queue` for probe, thumbnail,
callback and cleanup Activities, and `video-transcode-standard-queue` for
PlanOutputs, transcode, package and publish Activities. High and standard
Activity queues have independent Worker fleets and reserved concurrency;
unknown Activity kinds fail closed. This avoids depending on the experimental
Go SDK Task Queue Priority API for starvation protection. The queue names and
routing contract are frozen in ADR 0030.
Temporal is the provider's target durable orchestrator; Go owns provider Workflow/Activity execution in the target runtime. The existing Python gRPC server remains a thin public ingress adapter for the first migration increment: it may admit Submit and signal Cancel through the Temporal Python client, read Status from PostgreSQL, and serve GetCapabilities from the provider capability registry, but it must not execute media work or dispatch Temporal-bound Jobs to Celery. Porting the gRPC ingress itself to Go is out of scope unless a separate ADR/Issue approves it. The provider and Analysis Engine remain independently owned systems. Do not assume they share a Temporal cluster, namespace, task queues, database, deployment, credentials, or lifecycle.

[ADR 0026](../decisions/0026-temporal-go-provider-runtime-and-cgroup-v2.md) freezes the provider-owned runtime and state-mapping contract. Implementation must preserve:

- Workflow and Activity boundaries for VOD/transcode jobs, stages, attempts, retries, cancellation and terminal reconciliation.
- Cross-language Python gRPC → Temporal Go handoff: pinned Python client and a versioned bounded JSON envelope containing only provider identifiers and immutable plan digests/references; Go loads plans from PostgreSQL.
- The canonical three-queue topology defined in [ADR 0030](../decisions/0030-provider-temporal-task-queue-topology.md): `video-control-queue` for Workflow Tasks, `video-transcode-high-queue` for probe/thumbnail/callback/cleanup Activities, and `video-transcode-standard-queue` for PlanOutputs/transcode/package/publish Activities. The Activity lanes use independent Worker fleets and reserved capacity; no shared Activity queue or fairness-class substitute is allowed.
- How provider PostgreSQL Job/Workflow/Stage/Attempt/Artifact state relates to Temporal Workflow IDs, Run IDs, histories and visibility.
- How existing Celery messages, queued work, in-flight tasks, retries and terminal states are drained or mapped.
- Idempotency keys, activity retry policy, external-side-effect fencing, heartbeat/checkpoint semantics and worker-loss recovery.
- Temporal server deployment/backup/upgrade ownership, namespace isolation, authentication, retention and operational recovery.

Do not run the same mutating job through Celery and Temporal concurrently. Any shadow comparison must be side-effect-free and use immutable inputs.

### AV1

AV1 is the preferred/default target for new provider installations, but it is not automatically production-enabled. [ADR 0028](../decisions/0028-av1-capability-qualification-and-fallback.md) defines the candidate/verified/qualified/enabled/unsupported states, evidence identity, software/hardware separation and fail-closed fallback. The implementation must maintain an explicit capability/profile matrix for runtime/library versions, bit depth/chroma/profile, rate-control behavior, container/packaging compatibility and decoder/player support. Existing installations retain their explicitly pinned codec until a reviewed configuration migration is applied. Automatic selection may choose only a verified-and-enabled profile; an explicit unsupported AV1 request fails closed. When the implicit AV1 preference is unavailable, the deterministic compatibility matrix may select a verified-and-enabled HEVC/H.264 profile and must record the fallback reason.

Production selection requires repeated, rights-approved representative media, matched quality targets, player/device compatibility, qualified CPU/GPU measurements, and transparent resource/cost accounting. The existing Sintel pilot is single-source CPU/software evidence only; it is not sufficient to select an AV1 production default or claim savings. Keep existing deployed configurations and production flags unchanged. New installations express AV1 as the preferred target, but automatic selection may choose only a verified-and-enabled profile; production qualification and enablement remain blocked on #625 and the relevant staging/host acceptance.

### PlanOutputs v2

The provider-owned `provider.plan_outputs` v2 contract is defined by [ADR 0027](../decisions/0027-provider-plan-outputs-v2.md), its [JSON Schema](../../schemas/provider-plan-outputs-v2.schema.json) and checked-in fixtures. It is not identical to the Analysis Engine's Phase 2 PlanOutputs defined in [the Engine architecture](video-intelligence-infrastructure.md); that Engine output-planning schema remains Engine-owned. Any deliberate cross-system schema sharing requires a separate explicit versioned contract and compatibility tests. The provider contract defines:

- A versioned schema and compatibility/deprecation policy.
- Stable output identity, ordering, required/optional fields and validation/compatibility failure semantics; execution failures remain in Workflow/Stage/Attempt/Artifact state, not in the plan document.
- The separation between planned outputs and produced Artifact records: Artifact URI, digest, byte length, media/container/codec metadata and provenance are stored with produced Artifacts, not duplicated in the planned-output document.
- Idempotent publication, partial output, retry, cancellation and cleanup semantics, as defined jointly by ADRs 0026 and 0027.
- Mapping from current provider outputs and the public gRPC contract without leaking provider-internal database or Celery concepts.
- Advisory lifecycle-hint preservation from the public Submit contract without mutating object-store lifecycle policy; the produced Artifact records the effective hint and source.

The v1 adapter maps existing VOD requests to the v2 document without mutating accepted v1 plans. The schema and fixtures are frozen prerequisites for producer/consumer implementation.

### Per-shot Pareto planning v3

The NILO-style `PlanOutputs` response is a distinct planning contract, not a reinterpretation of provider PlanOutputs v2. [Issue #699](https://github.com/mojtaba-arvin/video-service/issues/699) owns the v3 response with exactly two alternatives (`speed_optimized`, `storage_optimized`), contiguous scene-detected shot intervals, exact verified profile evidence, immutable plan IDs/digests and per-plan TCO. Unknown price-card components remain unknown rather than being represented as zero. The selected v3 plan ID/digest must be persisted and bound to Job admission and the ExecutionPlan. The existing v2 output snapshot and accepted Jobs remain unchanged.

### OTel v2

The provider's OTel v2 semantic contract is defined by [ADR 0029](../decisions/0029-provider-opentelemetry-v2-contract.md). OTel v2 is the provider's telemetry-contract version, not a required SDK major-version upgrade. Implementation must preserve trace/span boundaries, validated traceparent propagation across gRPC and Temporal, replay-safe Activity roots connected by span links, stable resource attributes, bounded-cardinality metrics, structured redacted logs, error/status mapping, sampling and sensitive-data controls. Job IDs, tenant IDs, URLs, filenames, raw bitrate values and user-controlled values must not become metric labels. Preserve correlation across the old/new runtime boundary during migration.

## 4. Phased execution and dependencies

| Phase | Deliverable | Exit evidence | Depends on |
|---|---|---|---|
| P0 — Baseline lock | v0.2.1 release, exact-source full Runtime CI, signed provenance, immutable image digest and anonymous pull verification | Existing release and CI evidence recorded in the Roadmap | Complete |
| P1 — Contracts and ADRs | Provider target architecture; Temporal/Go state mapping; cgroup v2 worker-isolation contract; provider-owned PlanOutputs v2 schema; AV1 capability matrix; OTel v2 contract; compatibility and rollback decisions | [ADRs 0026–0029](../decisions/README.md), [schema](../../schemas/provider-plan-outputs-v2.schema.json), [contract tests](../../video-streaming/tests/test_provider_plan_outputs_v2_schema.py), fixtures and issue decomposition | P0 |
| P2 — Temporal/Go and cgroup v2 foundation | Go Temporal Workflow/Activity worker and PostgreSQL mapping; thin Python gRPC ingress routed to Temporal; deterministic Activities, retries, cancellation, recovery, and attempt-scoped cgroup v2 CPU/memory/PID isolation | Full CI exercises Temporal + PostgreSQL + worker kill/restart + duplicate/retry/cancel cases, cgroup v2 admission/limit/termination/cleanup, and evidence upload/read-back for host operations; no production cutover | P1; [#688](https://github.com/mojtaba-arvin/video-service/issues/688) and [#689](https://github.com/mojtaba-arvin/video-service/issues/689) |
| P3 — PlanOutputs v2 | Versioned output model, producer/consumer adapters, immutable artifact metadata and compatibility tests | Schema compatibility suite, artifact digest/read-back tests, partial/retry/cancel tests | P1; can proceed independently of P2 after schema freeze; [#690](https://github.com/mojtaba-arvin/video-service/issues/690) |
| P3b — Per-shot Pareto planning | Versioned NILO-style speed/storage alternatives, deterministic shot segmentation and per-plan TCO estimates | Schema/optimizer tests, deterministic shot fixtures, plan digest/read-back and v2 compatibility suite | P1; [#699](https://github.com/mojtaba-arvin/video-service/issues/699); #690 remains the v2 persistence baseline |
| P4 — AV1 capability | Reproducible AV1 software/hardware paths, AV1-first new-install preference, capability discovery, deterministic compatibility fallback, quality and compatibility evidence | Exact-image software/hardware profile smoke, rights-approved representative corpus, repeated matched-quality results, player/device matrix and qualified hardware evidence | P1; [#691](https://github.com/mojtaba-arvin/video-service/issues/691); qualified hardware/corpus gate #625 |
| P5 — OTel v2 | Provider-wide trace, metric and log contracts across gRPC, Temporal, workers, FFmpeg and storage | Collector-backed CI assertions, bounded-cardinality checks, context propagation and redaction tests | P1; integrate with P2/P3/P4; [#692](https://github.com/mojtaba-arvin/video-service/issues/692) |
| P6 — Controlled migration and cutover | Versioned state/message mapping, drain procedure, canary, rollback and release procedure | Exact-source full CI; staging fault/recovery/alert/rollback acceptance; deployed-host acceptance; immutable release evidence | P2/P3/P3b/P5; [#693](https://github.com/mojtaba-arvin/video-service/issues/693); staging/host gates #627/#628; AV1 enablement separately depends on P4/#625; Engine interoperability remains separate under #613/#635 |
| P7 — MCP planning adapter | Add the sixth typed `video_plan_outputs` tool over the shared v3 planning service; retain the five existing authenticated tools | MCP client completes probe → plan → create → get; schema, tenant isolation, read-only planning and plan-digest binding tests pass | P2/P3b/P6; [#704](https://github.com/mojtaba-arvin/video-service/issues/704); PlanOutputs v3 contract #699; existing MCP boundary #76 |

P2–P5 and P3b may be developed in parallel only after P1 freezes shared interfaces. P6 depends on the runtime, plan and telemetry acceptance slices; P7 depends on the v3 planning contract and controlled runtime integration. Schema, protobuf, database migration, and shared runtime configuration each have one writer at a time. Schema, protobuf, database migration, and shared runtime configuration each have one writer at a time. Integrate and rerun affected tests in dependency order.

## 5. CI and evidence requirements

CI must fully exercise every operation intended for a dedicated host before that operation is attempted on a host. The rehearsal must include the complete end-to-end operation, evidence upload, artifact integrity verification, and read-back verification. CI rehearsal is classified as CI evidence only; it never substitutes for capacity or deployed-host acceptance.

At minimum, the migration CI matrix must cover:

- Go formatting, static analysis, race detection, unit tests and reproducible builds.
- Temporal integration with PostgreSQL, deterministic workflow tests, replay/compatibility tests and worker kill/restart.
- cgroup v2 tests for atomic process admission, CPU/memory/PID limits, resource-exceeded mapping, cgroup sealing/kill, termination receipts and cleanup; fully rehearse every intended host operation in CI, including evidence upload and read-back, before any deployed-host execution.
- Duplicate submission, activity retry, timeout, cancellation, heartbeat loss, worker loss, partial completion and terminal reconciliation.
- Up/down migration safety and old/new state mapping, including mixed-version fixtures and rollback.
- Existing Python 3.9/3.12 provider compatibility until its retirement is explicitly accepted.
- gRPC contract compatibility, tenant isolation, auth, idempotency and Submit/Status/Cancel behavior.
- PlanOutputs v2 schema fixtures, version negotiation, artifact digest/read-back and publication fencing.
- PlanOutputs v3 deterministic scene segmentation, two-plan Pareto validation, TCO unknown-value semantics, plan ID/digest stability, and v2/v3 compatibility.
- MCP six-tool schema discovery, tenant isolation, read-only planning, and selected-plan digest binding.
- FFmpeg/AV1 real-media tests with pinned toolchain and reproducible manifests; quality/compatibility results must identify corpus rights and provenance.
- OTel collector-backed trace propagation, metric cardinality, error mapping and sensitive-data redaction.
- Container/image provenance, Dependency Review, documentation links and the required Quality gates aggregate.

Skipped or unexecuted lanes are not passes. Keep host-specific and staging acceptance separate from CI results.

## 6. External acceptance gates

These remain independent prerequisites; no document, local test, or CI run may close them:

- **#625 — licensed codec economics:** rights-approved representative media and qualified CPU/GPU hardware, repeated matched-quality results and resource/cost accounting. The existing single-source Sintel pilot is insufficient. This gate blocks AV1 qualification and production enablement, not a Temporal/Go cutover that keeps AV1 disabled.
- **#627 — real staging:** provisioned PostgreSQL/broker/worker topology, workload identity and secret resolution, immutable image/source/config fingerprints, kill/restart/redelivery/reconciliation, alert acknowledgement and rollback/forward-recovery rehearsal.
- **#628 — deployed worker host:** exact worker image, kernel/systemd, delegated cgroup-v2 configuration, CPU/Memory/Tasks isolation, resource-exceeded mapping, cleanup/recovery, hard filesystem-byte quota backend and mixed-version rollback. CI rehearsal is mandatory before host execution but does not replace this host acceptance.
- **#613/#635 — provider contract interoperability:** #613 T1.1–T1.6 provider implementation is complete; #635 still requires a real independently maintained Analysis Engine client and exact provider/Engine CI evidence. The Engine must use only the versioned gRPC contract. This is an independent Engine-integration gate, not a dependency for the provider's internal runtime migration while the public gRPC contract remains compatible.

The staging and deployed-host gates #627/#628 constrain production worker cutover. #625 constrains AV1 qualification/enablement, and #635 constrains real Engine-client integration. Keep those gates distinct; none justifies inventing evidence or implementing Engine responsibilities in this repository.

## 7. Rollout and rollback invariants

- Keep existing deployed configurations and production feature flags unchanged until their independent acceptance gates pass. New-install AV1 preference must remain fail-closed and may select only verified-and-enabled profiles.
- Do not remove Celery workers, queues, schemas or compatibility paths while any accepted, in-flight, retryable or rollback-relevant work can still depend on them.
- Define a durable drain boundary and prove no accepted Job can be lost or executed twice across the boundary.
- Keep publication and callback side effects idempotent and fenced across both runtimes.
- Keep a reversible state mapping and a tested rollback path until the new runtime has passed its full observation window and reconciliation checks.
- Never perform a destructive schema/data migration before a restore/recovery rehearsal and an exact rollback test.
- Deploy by immutable image digest with provenance; never infer production readiness from a merged PR or a successful CI run.
- Retire Celery and legacy resources only in a separate, evidence-backed terminal phase after zero live references and rollback closure are verified.

## 8. Follow-up work decomposition

P1 contract decisions are frozen in [ADR 0026](../decisions/0026-temporal-go-provider-runtime-and-cgroup-v2.md), [ADR 0027](../decisions/0027-provider-plan-outputs-v2.md), [ADR 0028](../decisions/0028-av1-capability-qualification-and-fallback.md), [ADR 0029](../decisions/0029-provider-opentelemetry-v2-contract.md), [ADR 0030](../decisions/0030-provider-temporal-task-queue-topology.md), and the [PlanOutputs v2 schema](../../schemas/provider-plan-outputs-v2.schema.json). Implementation is split into the following issue-linked slices:

1. [#688](https://github.com/mojtaba-arvin/video-service/issues/688) — Go Temporal provider Workflow/Activity runtime and PostgreSQL state adapter.
2. [#689](https://github.com/mojtaba-arvin/video-service/issues/689) — attempt-scoped cgroup v2 process execution in Go.
3. [#690](https://github.com/mojtaba-arvin/video-service/issues/690) — immutable PlanOutputs v2 persistence and Artifact/output association.
4. [#691](https://github.com/mojtaba-arvin/video-service/issues/691) — AV1 capability discovery, reproducible encoder paths and fail-closed fallback.
5. [#692](https://github.com/mojtaba-arvin/video-service/issues/692) — OTel v2 instrumentation and telemetry contract.
6. [#693](https://github.com/mojtaba-arvin/video-service/issues/693) — controlled Celery drain, state reconciliation, canary, rollback and retirement.
7. [#699](https://github.com/mojtaba-arvin/video-service/issues/699) — versioned per-shot Pareto PlanOutputs v3 and TCO.
8. [#704](https://github.com/mojtaba-arvin/video-service/issues/704) — sixth typed MCP planning tool.

Each Issue must name its owned interfaces/files, dependencies, tests, operational evidence, and rollback. Do not combine unrelated schema, runtime and rollout changes into one unreviewable PR.

## 9. Current disposition

This document is a planning baseline only. P0 and the P1 contract/ADR baseline are complete; the provider-owned decisions are recorded in ADRs 0026–0029 and the versioned PlanOutputs v2 schema. [Issue #687](https://github.com/mojtaba-arvin/video-service/issues/687) tracks P1 closeout, while implementation is tracked by [#688](https://github.com/mojtaba-arvin/video-service/issues/688), [#689](https://github.com/mojtaba-arvin/video-service/issues/689), [#690](https://github.com/mojtaba-arvin/video-service/issues/690), [#691](https://github.com/mojtaba-arvin/video-service/issues/691), [#692](https://github.com/mojtaba-arvin/video-service/issues/692) and [#693](https://github.com/mojtaba-arvin/video-service/issues/693), [#699](https://github.com/mojtaba-arvin/video-service/issues/699) and [#704](https://github.com/mojtaba-arvin/video-service/issues/704). P2–P7 are not implemented or production-ready by virtue of this document. The v0.2.1 Celery-era release remains immutable; the gRPC provider contract remains in force; production flags remain unchanged. The external gates in #625, #627, #628 and #635 remain open until their exact acceptance evidence exists.
