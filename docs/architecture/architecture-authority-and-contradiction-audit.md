# Architecture authority and contradiction audit

- **Decision owner:** Repository maintainer
- **Effective date:** 2026-12-23
- **Status:** Governing documentation policy
- **Boundary authority:** [Engineering Decision Document v2 — Boundary Contract with `video-service`](video-intelligence-infrastructure-v2.md)
- **Analysis Engine technical authority:** [Video Intelligence Infrastructure — Build-from-Scratch Architecture](video-intelligence-infrastructure.md)
- **Boundary record:** [ADR 0023](../decisions/0023-greenfield-video-intelligence-analysis-engine.md)
- **Original architecture baseline:** [Issue #615](https://github.com/mojtaba-arvin/video-service/issues/615)
- **v2 boundary reconciliation:** [Issue #620](https://github.com/mojtaba-arvin/video-service/issues/620)

## 1. Authority hierarchy

When documents appear to disagree, apply this order:

1. **Boundary contract v2:** `video-intelligence-infrastructure-v2.md` is authoritative for system separation, mandatory provider-side #613, the versioned gRPC contract, repository assignments and cross-repository execution dependencies.
2. **Analysis Engine technical architecture:** `video-intelligence-infrastructure.md` remains authoritative for the seven technical commitments, 13-consumer target, five consumption patterns, data/evidence/cost model and P0–P5 technical sequence. Any older boundary wording in that document is superseded by v2.
3. **Explicit maintainer-approved superseding ADR:** may change a decision only when it explicitly identifies the source section and downstream impact. A roadmap, issue, implementation detail or assistant-authored summary cannot silently supersede either authority.
4. **ADR 0023:** records the boundary and defers to v2; it does not weaken or replace the mandatory #613 requirement.
5. **Current-state inventory and merged source/tests:** authoritative only for what this repository currently implements, not for what the Analysis Engine should become.
6. **This repository's roadmap and execution plan:** govern the existing Transcode Provider's own maintenance, releases, and operational acceptance. They do not replace the Analysis Engine's P0–P5 sequence.
7. **Historical research, old vision text, issue descriptions, and prior assistant summaries:** evidence/history only. They must be corrected or clearly scoped when they conflict with the canonical target.

## 2. System boundary — the most important distinction

There are two separate systems:

- **Video Intelligence Analysis Engine:** a greenfield system defined by the canonical document. It accepts raw video and produces evidence-backed, schema-validated structured data. It owns Temporal, the three analysis queues, model/GPU workers, EmbeddingGemma 2, Qdrant, the polymorphic AnalysisRun/Artifact/Evidence model, and its cost/SLO model.
- **Existing `video-service` repository:** an external VOD/transcoding provider. The Analysis Engine is a separate greenfield system and does not inherit the provider's runtime or internals. It must nevertheless use the provider's versioned gRPC contract for the transcode/preprocessing steps defined by v2. P0/P1 raw-input analysis can proceed independently; P2 visual preprocessing and P5 product integration depend on #613. The provider contract is the only integration path.

The phrase “greenfield” means the Analysis Engine starts without a migration path from this provider. It does not mean rewriting this provider into the Engine.

## 3. Contradiction register and resolution

| Topic | Misleading / conflicting interpretation | Binding interpretation |
|---|---|---|
| Product identity | This repository evolves into the complete AI/video intelligence platform. | The Analysis Engine is a separate greenfield system; this repository remains an external Transcode Provider. |
| Provider obligation | The Engine is separate, so `video-service` requires no changes. | False. Issue #613 is mandatory: `video-service` must publish and implement the versioned gRPC Transcode Provider contract in active M2. |
| Integration path | The Engine may call provider internals or use a direct FFmpeg fallback. | False. All Engine-to-provider calls use only the versioned gRPC contract; no shared DB, queue, codebase or internal Celery/FFmpeg access. |
| Repository identity | The Analysis Engine already exists as the proposed Vision Intelligence Engine. | Not established. The Engine is a separate greenfield repository to be created; do not conflate it with the portfolio's separately proposed Vision Intelligence Engine specification. |
| Execution engine | Existing Celery workflows should be migrated into the Analysis Engine, or Celery is the Engine's durable orchestrator. | Temporal is mandatory for the new Analysis Engine. Existing provider Celery is not migrated into the Engine by this decision; the provider's separate post-v0.2.1 Temporal/Go/cgroup v2 migration is governed by [Provider Runtime Migration Plan](provider-runtime-migration.md), with P1 contracts in #687 and implementation phases in #688–#693. |
| Task topology | One generic worker pool is sufficient for all analysis work. | Engine uses three queues: Go control, CPU analysis, and GPU analysis; GPU concurrency is VRAM-probed. |
| Process isolation | Existing provider cgroup controls or `nice`/`cpulimit` are equivalent to the Engine's isolation design. | Engine process groups use cgroup v2 via scoped systemd units with the source document's resource and exit-code contract. Existing provider controls remain separately scoped. |
| GPU economics | Existing provider hardware/benchmark status proves Engine capacity or cost. | Engine's initial target is one RTX 4090 plus one RTX 3060 with mandatory Spot recovery. Supplied throughput/pricing figures remain source estimates until reproduced. |
| Codec policy | H.264-first provider defaults define the Engine target, or every provider operation is already AV1-capable. | Engine target is AV1-first with the source's explicit hardware/software and HEVC/H.264 fallback matrix. Provider advertises only qualified capabilities. |
| Embeddings | CLIP plus separate modality indexes or provider metadata is the target. | EmbeddingGemma 2 is the selected unified multimodal embedding design; MRL dimensions are supported as specified by the source. |
| Retrieval | PostgreSQL alone or provider storage is the vector retrieval architecture. | Qdrant with tiered multitenancy and on-disk scalar INT8 is the Engine retrieval layer; PostgreSQL remains the authoritative relational system of record. |
| Data model | One flat extraction/output record is enough. | Engine data model is polymorphic from day one: TranscriptSegment, VisualEntity, TemporalEvent, AudioEvent, ClassificationLabel, SpatialCue, and Evidence. |
| Evidence semantics | Missing evidence may be filled by model inference or a guessed value. | Every extraction field has evidence references or is explicitly `unknown`/`not_observable`; guessing is prohibited. |
| Cost attribution | Cost is a dashboard-only or optional aggregate. | Every completed Engine Artifact carries its own cost record; missing measurements are not reported as zero. |
| Observability | Logs/metrics can be added after initial integrations. | OTel, server-computable quality proxies, the three source-defined SLOs and active alert handling are part of the day-one architecture. |
| Delivery order | The provider's six strategic outcomes or historical execution-plan order is the Engine roadmap. | Engine delivery is P0–P5 over the source's 12-week sequence. Provider roadmap remains a separate provider-only plan. |
| Consumer scope | Only Learning Mentor, Catalog Builder and Persian Short Video define the architecture. | These are first P5 integrations; the architecture structurally supports all 13 Selected Repository consumption patterns across five patterns. |

## 4. Document reconciliation performed

- [Engineering Decision Document v2](video-intelligence-infrastructure-v2.md) now closes the provider boundary and makes #613 mandatory.
- [README](../../README.md) identifies the mandatory provider contract and separate Engine.
- [Documentation index](../README.md) establishes the authority hierarchy.
- [Architecture map](README.md) separates target architecture from provider documentation.
- [Transcode Provider vision](vision.md) replaces the conflicting vision that described this repository itself as the full AI-native orchestration/analysis platform.
- [Verified current state](current-state.md) is explicitly an implementation inventory for the provider, not an Engine target.
- [Provider roadmap](../roadmap/README.md) and [provider execution plan](../product/EXECUTION_PLAN.md) are explicitly scoped to this repository; they cannot redefine Engine P0–P5.
- [ADR 0023](../decisions/0023-greenfield-video-intelligence-analysis-engine.md) now defers to v2 for the boundary and to the technical architecture for Engine internals.

## 5. Evidence and status discipline

The canonical document fixes architectural choices and sequencing. It does not make the Engine implemented. Keep these statements separate:

- **Target decision:** the architecture and build sequence selected by the maintainer.
- **Implemented:** code exists in the relevant Engine or provider repository.
- **Verified:** a named reproducible test or benchmark passed.
- **Production accepted:** deployment, identity, security, cost, SLO, and operational gates have evidence.

The source document's GPU throughput, rental prices, model memory, codec BD-Rate/stream-density, embedding-quality, and storage-saving figures are preserved as supplied planning evidence. Do not silently rewrite the chosen architecture because an estimate is unverified; equally, do not report those estimates as locally reproduced measurements or verified provider invoices.

## 6. Change control

Any proposal to alter one of the seven commitments, the required Engine data model, the five consumption patterns, or P0–P5 sequencing must:

1. identify the exact source section being changed;
2. explain the technical reason and downstream impact;
3. provide reproducible evidence where the change depends on performance, quality, or cost;
4. be recorded in a new, explicit superseding ADR approved by the maintainer;
5. update the canonical document and all dependent plans/indexes in the same controlled change.

A PR, issue, implementation shortcut, or generated summary is not authority to change the architecture.

## 7. Remaining work and audit records

- [Issue #615](https://github.com/mojtaba-arvin/video-service/issues/615) was completed by merged [PR #616](https://github.com/mojtaba-arvin/video-service/pull/616); the canonical source baseline is established.
- [Issue #613](https://github.com/mojtaba-arvin/video-service/issues/613): qualify the existing provider's versioned gRPC Transcode Provider adapter contract. This is provider-side interoperability work, not Analysis Engine implementation.
- [Issue #618](https://github.com/mojtaba-arvin/video-service/issues/618) / [PR #619](https://github.com/mojtaba-arvin/video-service/pull/619) records the earlier repository-wide documentation consistency audit. The current v2 boundary reconciliation is [Issue #620](https://github.com/mojtaba-arvin/video-service/issues/620) / [PR #621](https://github.com/mojtaba-arvin/video-service/pull/621); it makes #613 mandatory and supersedes the older ambiguous provider-boundary wording.
