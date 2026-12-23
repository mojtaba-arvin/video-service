# ADR 0023: Greenfield Video Intelligence Analysis Engine and Transcode Provider boundary

- **Status:** Accepted boundary decision
- **Date:** 2026-12-23
- **Decision owner:** Project maintainer
- **Scope:** Separation between the greenfield Video Intelligence Analysis Engine and this repository's existing VOD/Transcode Provider
- **Boundary authority:** [Engineering Decision Document v2 — Boundary Contract with `video-service`](../architecture/video-intelligence-infrastructure-v2.md)
- **Analysis Engine technical authority:** [Video Intelligence Infrastructure — Build-from-Scratch Architecture](../architecture/video-intelligence-infrastructure.md)
- **Authority:** v2 is the source of truth for system boundaries, mandatory #613 work, provider contract and cross-repository sequencing. The technical architecture remains authoritative for the Engine's technical commitments, consumers, data/evidence model, SLOs and P0–P5 design. This ADR records the boundary only.

## 1. Decision

Build the Video Intelligence Analysis Engine as a **greenfield, independently deployable system**. It is not a migration, extension, or rewrite of this repository.

This repository, `mojtaba-arvin/video-service`, remains an independently operated **VOD and Transcode Provider** and must implement Issue #613. The separate Analysis Engine integrates through the versioned public gRPC Transcode Provider contract implemented by #613. This provider integration is mandatory for transcode/preprocessing steps; separation does not remove provider work.

The Analysis Engine must not depend on this repository's Celery tasks, PostgreSQL schema, Redis keys, internal Python packages, FFmpeg command construction, or deployment topology. Conversely, this repository must not absorb Analysis Engine orchestration, model execution, evidence storage, retrieval, or GPU scheduling.

The Analysis Engine's core responsibility is analysis. P0/P1 raw-input analysis does not require transcoding, but the provider contract is a required integration for P2 visual preprocessing and P5 product integrations. Every provider call must use the versioned contract; only explicitly advertised and verified capabilities may be selected.

## 2. Authority and interpretation

[Engineering Decision Document v2](../architecture/video-intelligence-infrastructure-v2.md) governs the system boundary, mandatory #613 provider implementation, contract operations and cross-repository dependency order. The technical architecture document owns the Analysis Engine's technical design detail. In particular, this ADR does not restate or create a second specification for:

- the seven accepted architectural commitments;
- the 13-consumer target and five consumption patterns;
- Temporal topology, queues, workers, GPU/model placement, or resource profiles;
- the Analysis Engine's polymorphic Artifact/Evidence data model;
- embedding, vector retrieval, tenancy, observability, SLO, or cost-record design; or
- the P0–P5 technical delivery sequence and its exit evidence.

Read those details from the technical architecture source. If a summary, roadmap, issue, runbook or this ADR differs on the boundary, v2 governs; if it differs on Engine technical design, the technical architecture governs, unless an explicit maintainer-approved superseding decision changes it.

The acceptance of the target architecture is not evidence that the Analysis Engine, its infrastructure, or its performance targets have been implemented or production-qualified in this repository.

## 3. Provider boundary

The Analysis Engine interacts with this repository only through the versioned, provider-neutral public gRPC adapter delivered by mandatory Issue #613. The adapter exposes explicitly declared provider capabilities and the stable job lifecycle/artifact references needed by a consumer; it does not expose internal implementation details.

Provider-specific authentication, tenant isolation, idempotency, retry/error mapping, cancellation, artifact validation/publication, provenance, and usage attribution remain governed by this repository's existing ADRs and the implementation contract in [Issue #613](https://github.com/mojtaba-arvin/video-service/issues/613). The canonical architecture document's provider-boundary section is authoritative for the consumer/provider obligations.

## 4. Explicit non-goals for this repository

This repository must not absorb the Analysis Engine's orchestration, model/analysis execution, evidence/retrieval data model, or GPU scheduling, and must not migrate its existing Celery runtime to become that Engine. The detailed Engine responsibilities and target components are defined only in the [canonical architecture](../architecture/video-intelligence-infrastructure.md).

Existing provider work—VOD execution, gRPC, FFmpeg, Celery, provider-side Job/Artifact state, security, tenant isolation, packaging, and publication—remains governed by its own implementation and operational records.

## 5. Evidence and qualification boundary

This ADR accepts the system separation; it does not validate numerical performance, GPU throughput/pricing, model memory, codec efficiency, embedding quality, storage savings, or cost estimates.

Those claims are owned by the canonical architecture and must be qualified there using pinned versions, exact hardware/runtime details, a licensed representative corpus, fixed settings, repeated runs, raw results, and current provider-billing evidence before capacity purchasing, production SLO commitment, or cost/quality claims.

Provider adapter acceptance is separate from Analysis Engine acceptance. Passing repository contract tests does not establish a deployed Analysis Engine, production provider integration, customer acceptance, or performance qualification.

## Related decisions and work

- [Engineering Decision Document v2 — Boundary Contract](../architecture/video-intelligence-infrastructure-v2.md)
- [Video Intelligence Infrastructure technical architecture](../architecture/video-intelligence-infrastructure.md)
- [ADR 0005 — Modular core and replaceable infrastructure adapters](0005-modular-core-and-replaceable-adapters.md)
- [ADR 0006 — Reliability and observability constraints](0006-reliability-and-observability-as-cross-cutting-constraints.md)
- [ADR 0002 — Durable workflow state and typed operations](0002-durable-workflow-state-and-typed-operations.md)
- [Issue #612 — Record this architecture decision](https://github.com/mojtaba-arvin/video-service/issues/612)
- [Issue #613 — Transcode Provider adapter contract and qualification](https://github.com/mojtaba-arvin/video-service/issues/613)
