# Product documentation

> **Authority hierarchy:** [Engineering Decision Document v2](architecture/video-intelligence-infrastructure-v2.md) governs the two-system boundary and makes provider Issue #613 mandatory. [Video Intelligence Infrastructure](architecture/video-intelligence-infrastructure.md) governs the Analysis Engine's technical architecture. [Architecture authority and contradiction audit](architecture/architecture-authority-and-contradiction-audit.md) defines precedence. This repository remains the separate Transcode Provider.

This index separates the authoritative greenfield target, the existing provider's verified implementation, provider-specific delivery work, accepted boundary decisions, and operational acceptance.

## Start here

1. [Local development](local-development.md) — the supported self-contained Docker Compose environment.
2. [Verified current state](architecture/current-state.md) — what is implemented, what remains disabled, and what still requires external acceptance.
3. [Outcome roadmap](roadmap/README.md) — six product outcomes, maturity, and remaining evidence.
4. [Product execution plan](product/EXECUTION_PLAN.md) — sequencing, dependencies, release gates, and go/no-go decisions.
5. [Engineering Decision Document v2](architecture/video-intelligence-infrastructure-v2.md) — mandatory #613 provider work, contract and cross-repository execution order.
6. [Analysis Engine technical architecture](architecture/video-intelligence-infrastructure.md) — binding Engine design and P0–P5 technical sequence.
7. [Transcode Provider vision](architecture/vision.md) — scope of this repository only.
8. [Product release contract](release/product-release-contract.md) — version, image, provenance, and release identity.

## Architecture and decisions

- [Current-state architecture](architecture/current-state.md) is the factual description of the merged implementation.
- [Engineering Decision Document v2](architecture/video-intelligence-infrastructure-v2.md) is authoritative for the provider boundary, mandatory #613 and cross-repository sequencing.
- [Video Intelligence architecture](architecture/video-intelligence-infrastructure.md) is authoritative for the Analysis Engine technical design; v2 supersedes its older boundary wording.
- [Transcode Provider vision](architecture/vision.md) describes this repository's provider role only; it is not the Analysis Engine target architecture.
- [Architecture index](architecture/README.md) explains the distinction between product architecture and repository-engineering policy material.
- Accepted ADRs are indexed in the [decision record index](decisions/README.md). They preserve the reasoning and constraints behind durable state, publication, security, scheduling, cancellation, scratch ownership, and related decisions. [ADR 0023](decisions/0023-greenfield-video-intelligence-analysis-engine.md) records only the repository boundary and defers to the full authoritative architecture document. An ADR may describe a historical decision; check its status and supersession section before treating it as current implementation.

## Operations and acceptance

| Guide | Purpose |
|---|---|
| [Durable VOD release and rollback](operations/durable-vod-release-runbook.md) | Deployment identity, reconciliation, staged activation, rollback |
| [Durable dispatch staging acceptance](operations/durable-dispatch-staging-acceptance.md) | Broker/worker acceptance and feature-flag gates |
| [Durable dispatch observability](operations/durable-dispatch-observability.md) | Outbox metrics, alerts, and evidence boundaries |
| [Provider admission and saturation](operations/provider-admission-capacity.md) | Global active-Job bound, capacity signals, retry and broker-outage behavior |
| [Security and webhook receiver release](operations/security-and-webhook-receiver-release-runbook.md) | OIDC, secret envelopes, receiver-side requirements |
| [Attempt termination receipts](operations/attempt-termination-receipts.md) | Authenticated process-termination evidence |
| [Attempt scratch ownership and recovery](engineering/scratch-ownership-recovery-design.md) | Scratch ownership, cleanup, and quota limitations |
| [Reliability and observability standard](engineering/reliability-observability-standard.md) | Required failure, telemetry, test, and operational-readiness practices |

## Engineering references

- [CI execution matrix](engineering/ci-execution-matrix.md)
- [GitHub governance](engineering/github-governance.md)
- [Codec and cost benchmark](engineering/codec-cost-benchmark.md)
- [Incremental ingestion](engineering/incremental-ingestion.md)
- [Commit message policy](commit-message-policy.md)
- [Branch naming policy](engineering/branch-naming.md)

## Research and historical evidence

Research notes and benchmark reports are retained as dated evidence, not as the product's current architecture. Their claims must be revalidated against the workload, toolchain, and measurement date before reuse.

- [Parallel architecture and benchmark research](research/2026-11-18-parallel-architecture-and-benchmarks.md)
- [JIT CMAF packaging evaluation](research/2026-11-28-jit-cmaf-packaging-evaluation.md)
- [Codec corpus governance](benchmarks/codec-corpus-governance.md)
- [Edge preprocessing pilot](benchmarks/edge-preprocessing-pilot.md)

## Documentation rules

- State whether a claim is **implemented**, **verified by automated evidence**, **disabled pending acceptance**, **target architecture**, or **historical research**.
- Link every active delivery outcome to its canonical GitHub Issue or execution-plan section.
- A successful CI run proves only the jobs that ran. A skipped job is not a pass.
- Do not duplicate the roadmap's status table in README or architecture documents; link to the roadmap instead.
- Keep deployment-only and owner/third-party acceptance separate from repository-owned implementation.
- Preserve accepted ADRs as decision history. Supersede them explicitly rather than silently rewriting historical rationale.
