# Architecture documentation map

This directory contains two different kinds of material. They must not be confused.

## Authoritative Analysis Engine architecture and boundary

- [Engineering Decision Document v2 — Boundary Contract with `video-service`](video-intelligence-infrastructure-v2.md) is authoritative for the two-system boundary, mandatory #613 provider work, gRPC integration contract, cross-repository responsibilities and Track 1/Track 2 dependencies.
- [Video Intelligence Infrastructure — Build-from-Scratch Architecture](video-intelligence-infrastructure.md) remains authoritative for the Analysis Engine's technical design: seven commitments, 13-consumer target, five consumption patterns, data/evidence/cost model and P0–P5 technical sequence. Where the older document's boundary wording conflicts with v2, v2 wins.
- [Architecture authority and contradiction audit](architecture-authority-and-contradiction-audit.md) records the precedence rules and reconciles older documentation.
- [ADR 0023](../decisions/0023-greenfield-video-intelligence-analysis-engine.md) records the boundary between the separate Analysis Engine and this repository; it is subordinate to the full source document.

## Supplied runtime decision source (non-normative)

- [2026-12-29 supplied engineering decision source](2026-12-29-extreme-speed-low-cost-stability-observability-source.md) preserves the complete submitted document. It is a source record, not a replacement for accepted provider contracts. Where it conflicts with ADRs 0026–0029 or the [Provider Runtime Migration Plan](provider-runtime-migration.md), those accepted provider decisions remain authoritative. In particular, do not enable AV1 as the provider default, replace provider PlanOutputs v2 with the source's NILO-style schema, or weaken Attempt-scoped cgroup and OTel v2 requirements based on this source alone.

## This repository: external Transcode Provider

- [Transcode Provider vision](vision.md) describes this repository's provider responsibilities only.
- [Verified current state](current-state.md) inventories what is actually implemented in this repository. It is not the Analysis Engine target architecture.
- [Roadmap](../roadmap/README.md) and [execution plan](../product/EXECUTION_PLAN.md) track this provider's existing implementation and operational work only. They do not replace or redefine the Analysis Engine's P0–P5 build sequence.

The existing provider's Celery, Redis, PostgreSQL, FFmpeg and gRPC implementation is not to be silently migrated into the Analysis Engine. The provider's own post-v0.2.1 Temporal/Go/cgroup v2/AV1/PlanOutputs/OTel v2 migration is separately governed by [Provider Runtime Migration Plan](provider-runtime-migration.md), with P1 contracts in Issue #687 and implementation phases in Issues #688–#693. The provider must also implement #613: the Engine depends on its versioned gRPC contract for the transcode/preprocessing steps defined by v2. Conversely, the Analysis Engine's Temporal, three-queue, GPU, EmbeddingGemma 2 and Qdrant decisions must not be misrepresented as already implemented by this repository or as the provider's internal runtime design.

## Repository-engineering and Bootstrap policy material

Some files in this directory describe reusable repository governance, template adoption, Skill customization, or component ownership rather than the video-processing product. Examples include:

- `adoption-execution-contract.md`
- `bootstrap-adoption-architecture.md`
- `component-ownership.md`
- `data-enablement.md`
- `skill-customization.md`
- `template-maintenance.md`
- `repository-engineering-lifecycle.md`
- `agent-skill-host-compatibility.md`

These files are retained because they are part of the repository's Bootstrap-managed engineering baseline and are referenced by shared agent Skills or provenance records. They are **not** service runtime architecture, deployment instructions, or product roadmap requirements. Do not use them to infer how the video service is deployed.

The historical Repository Engineering Lifecycle proposal is explicitly superseded; its file is only a compatibility pointer. Product documentation should link to the product architecture documents above, not to unrelated repository-governance material.

