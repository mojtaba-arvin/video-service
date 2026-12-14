# Outcome backlog and delivery strategy

This document is a **live backlog of product outcomes**, not a mandatory phase sequence. The outcome areas are related but independently valuable; work is selected by current risk, value, dependency, and available evidence.

The delivery sequence, release gates, parallel workstreams, product metrics, and
go/no-go decisions are maintained in the
[Product execution plan](../product/EXECUTION_PLAN.md). This roadmap remains
the issue-level outcome index and current implementation status.

## Strategic-goal alignment (2026-12-14)

The six ratings are engineering estimates on a 0–5 maturity scale based on
merged code and verified CI evidence. They are not delivery percentages or
production-readiness claims.

| Goal | Maturity | Verified implementation | Remaining distance |
|---|---:|---|---|
| 1. AI-native long-running orchestration | 2.5/5 | PostgreSQL Job/Workflow/Stage/Attempt/Artifact/Event state; typed internal operations; async VOD and durable publication; reusable versioned creative-definition contract (PR #153); provider-neutral workload classification (PR #152) | Durable dispatch outbox, Attempt leases/recovery and artifact handoff are merged (PR #151); the feature flag remains off pending staging acceptance, legacy Job reconciliation and live KMS/STS/IAM verification. Persisted definition registry, project/scene/character continuity, incremental input/output and resumable creative runs remain open |
| 2. Cost intelligence | 2/5 | Merged: per-attempt CPU/time/memory/bytes, immutable price-card ID/version/rate snapshots, component coverage, partial spend for failed/retryable/cancelled attempts, explicit worker-loss gaps, RUNIT fallback and matched-VMAF H.264/HEVC/AV1 benchmark harness (PR #93); direct process-group CPU/RSS/duration samples for Watermark (PR #95); public gRPC report coverage fields (PR #96). No production codec default or cost-saving claim is derived from the harness alone | Run the harness on licensed representative media; meter GPU/egress/retention/idle resources; reconcile to provider invoices; then implement cost-aware admission/scheduling and Spot economics |
| 3. Edge–cloud collaboration | 0.5/5 | Research and target architecture only | Real workload baseline, edge preprocessing prototype, secure leases, cloud fallback and measured benefit |
| 4. Portable MCP server | 3/5 | Typed MCP server and operations are implemented; shared submit/status/cancel services, scoped authorization and bounded tool schemas are merged (PR #276/#316/#335/#334) | Real MCP client contract tests, production OIDC/JWKS and tenant-policy provisioning, then staging exposure through #212/#214/#215/#238 |
| 5. Observability and QoE | 2.5/5 | Merged manifest-bound playback sessions, idempotent player events, queryable QoE report and public gRPC cost-coverage fields (PR #96) | Player client/SDK, CDN adapter, delivery correlation, query/aggregation APIs, cohorts and percentiles |
| 6. FFmpeg scale and isolation | 2/5 | Package validation/publication safety; bounded process-tree cancellation/deadlines, direct process-group metering, Attempt-scoped cgroup v2 CPU/memory integration, and private Attempt scratch roots for durable workflow media/publication paths with process-tree-safe cleanup (PR #156/#159/#435; #435 merged 2026-12-14) | Filesystem-boundary disk quota and current/high-water accounting, persisted scratch identity and orphan recovery, remaining legacy Celery scratch-path migration, deployed worker filesystem/cgroup acceptance, and production activation remain open |

The simple mean is approximately 1.7/5. It is a planning signal only; the six
outcomes have different dependencies and should not be treated as one linear
project percentage.

## Cross-cutting reliability and observability standard

Reliability and observability are mandatory release constraints across every outcome lane, not a separate phase. Each PR must define failure/recovery behavior, stable correlation, sanitized structured logs, bounded-cardinality metrics, trace propagation, failure-oriented tests and operator recovery. Numeric SLOs are set only after representative baselines exist. See the [engineering standard](../engineering/reliability-observability-standard.md) and [ADR 0006](../decisions/0006-reliability-and-observability-as-cross-cutting-constraints.md).

## Product outcome areas

| Outcome | What must become true | Evidence required |
|---|---|---|
| Durable orchestration | Jobs, workflows, stages, attempts, and artifacts survive process/broker/cache loss; retries, idempotency, and cancellation are deterministic | State-transition tests, crash/recovery tests, duplicate-submission and artifact-publication tests |
| Isolated, reproducible execution | FFmpeg/FFprobe run in bounded, supervised environments; outputs are verified before publication | Real media fixtures, exit-code/probe tests, process-tree and resource-limit tests, reproducible image builds |
| Cost intelligence | Each stage has attributable usage; scheduling and profile choices expose the cost/latency/quality trade-offs | Reproducible workload corpus, measured CPU/GPU/wall-time/bytes, transparent estimate versus reconciled billing |
| Codec and packaging | Profiles are versioned and selected against compatibility and quality constraints; packaging avoids unjustified duplication | Decoder/device compatibility, decode/manifest validation, quality and cost benchmarks |
| Agent interface | Human, application, and AI-agent callers use stable typed operations; MCP is an adapter to the same application services | Contract tests, schema compatibility, bounded operation tests, authorization and audit tests |
| Hybrid cloud/edge | Work is routed by explicit privacy, latency, bandwidth, cost, and capacity policy; incremental processing is safe | Edge lease/security tests and same-workload comparison against cloud-only processing |
| QoE and delivery intelligence | Processing outputs and delivery telemetry can be correlated to explain playback experience | Session-level event contract, privacy review, ingestion tests, CDN/player correlation |
| Engineering foundation | Every behavior change has tests; CI, security, observability, and reproducible development improve with each increment | Green required checks, isolated external adapters, ADRs for material choices, reproducible evidence |

## Selection policy

Choose the next increment using these questions, in order:

1. Does it remove a correctness, security, or data-loss risk in the current implementation?
2. Does it unlock a tested end-to-end capability or remove a known bottleneck?
3. Does it reduce uncertainty in a high-impact architectural choice?
4. Can it be shipped as a small, independently reviewable change with observable acceptance evidence?

Do not delay an independently useful capability just because another outcome lane has not been "completed". Do not build infrastructure for hypothetical scale. Prefer a modular monolith and replaceable adapters until workload evidence justifies additional services or providers.

## Live implementation backlog

The canonical engineering work queue is tracked in
[Issue #54](https://github.com/mojtaba-arvin/video-service/issues/54). Status
below reflects evidence on `develop` as of 2026-12-12, including PR #300
(incremental-ingestion foundation) and PR #160 (migration downgrade
data-loss guards); open PR work is not counted as merged.

| Priority | Outcome lane | Verified state | Next acceptance evidence |
|---|---|---|---|
| P0 | Engineering foundation | **Partial** — pinned CI actions, Python 3.9/3.12 regression lanes, synthetic VOD fixtures, Dependency Review, Dependabot, agent guidance and stable aggregate `Quality gates` check (PR #88). Active `Protect develop` now requires PRs and `Quality gates`, while retaining deletion/non-fast-forward protection and no bypass actors | Verify the exact required check on a PR targeting `develop`; keep it green |
| P0 | Configuration and repository hygiene | **Done** — settings regressions and safe environment template/ignore checks (PR #55/#56) | Confirm historic development broker credentials are no longer accepted by any shared service |
| P0 | Thumbnail correctness | **Done** — actual FFmpeg render plus FFprobe checks before completion (PR #57/#59) | Add failure/cancellation coverage to the complete workflow |
| P0 | HLS/DASH correctness and publication | **Done** — package graph validation, expected rendition checks, bounded metadata probing, storage readback and manifest-last publication (PR #62/#64) | Add adversarial tests for cleanup/partial failure as the package contract evolves |
| P0 | Durable orchestration | **Foundation merged (PR #100/#104/#106/#151/#153)** — Job/Workflow/immutable plan/version/fingerprint/Stage projections/events, transactional outbox, durable node claims/leases, recovery and artifact handoff are in `develop`. Capacity-deferred wake-up reconciliation and per-host termination-receipt supervision merged in PR #422 (`c7b880d`); #338, #375, and #426 are closed. `WORKFLOW_DURABLE_DISPATCH_ENABLED` remains false | Verify deployed broker redelivery/worker-loss recovery, reconcile legacy Jobs and validate live KMS/STS/IAM; keep the feature flag false until #212/#214/#215/#238 staging gates pass |
| P0 | End-to-end VOD reliability | **Partial** — deterministic gRPC → Celery → FFmpeg → storage integration and Redis/Celery recovery tests are merged (PR #151/#157); deployed broker redelivery, live worker-loss topology and staging cutover acceptance remain unverified | Verify deployed broker redelivery and worker-loss recovery, including non-zero FFmpeg exit, retry, cancellation and watermark output |
| P0 | FFmpeg execution isolation | **Partial — PR #87/#92/#95/#156/#159/#168/#171 merged** — Attempt-scoped CPU/memory limits and atomic PID admission via `clone3(CLONE_INTO_CGROUP)` are wired into durable media processing; real Linux CI verifies CPU, memory/OOM, PID rejection, descendants and cleanup. Supervisor termination receipts merged in PR #422; cgroup policy remains disabled by default until #369 deployed Linux cgroup-v2 acceptance | Finish deployed delegated-cgroup-v2 acceptance in #369, disk quota/high-water controls and rollback evidence; keep `ATTEMPT_CGROUP_V2_ENABLED=false` until operational acceptance |
| P0 | Security boundary | **Code-level foundations merged** — OIDC gRPC authentication and Job/Project ownership/scope checks; DNS-pinned SSRF-resistant webhook transport; redacted sensitive logging; separate encrypted callback/signing secrets; HMAC-SHA256 signatures with stable Delivery IDs; bounded sender delivery history; atomic tenant quotas with audited operator provisioning and history (PR #85/#117/#122/#166/#170/#175/#178/#180); native Keycloak organization-claim parsing (PR #192) | Production Keycloak issuer/audience/JWKS, TLS and key-rotation evidence; least-privilege operator grant; active-tenant policy and legacy-Job ownership reconciliation before enabling quota enforcement; receiver-side atomic Delivery-ID deduplication and crash/concurrency proof in the receiving system; live KMS/STS/IAM and staging recovery evidence. Sender signatures and timestamp checks alone do not prevent replay. |
| P0 | Runtime and image maintenance | **PR #154/#157/#160 merged** — Python 3.12.11 production image, full VOD + Redis/Celery recovery matrix on Python 3.9 and 3.12, and fail-closed downgrade guards for migrations 0006–0010. PR #160's complete required CI matrix passed | Run migration upgrade/downgrade rehearsal and full broker-backed VOD path inside the exact production image; define Python 3.9 retirement date and verify deployment rollback before retiring the compatibility lane |
| P1 | QoE and delivery intelligence | **Foundation merged — PR #69/#96** — manifest-bound sessions, idempotent events, active-buffering reports and public gRPC cost-coverage fields; Issue #82 adds normalized CDN ingestion, durable correlation, authorized query/aggregation and bounded retention; provider-specific source export remains unselected | Connect a concrete CDN export only after deployment privacy/retention approval; verify live source coverage and measured end-to-end QoE |
| P1 | Cost intelligence | **Merged — PR #68/#93** — stage duration, CPU, peak memory, bytes, immutable price snapshots, component coverage, failure/cancel/retry/worker-loss accounting and explicit RUNIT semantics. No provider-bill claim | PR #420, the FFmpeg n7.1.6 pin in #424 and the `libsvtav1enc-dev` fix in #425 are merged. Run #48991445959 was inspected: H.264/HEVC rows exist, but AV1 VMAF failed because the FFmpeg build lacked `libdav1d`. PR #427 adds the decoder dependency and explicit AV1 VMAF decoding; its quality gates passed. This is one animated trailer, not a representative corpus. Next: broaden approved content classes, instrument GPU/egress/retention/idle resources and reconcile estimates to provider invoices |
| P1 | Codec and packaging efficiency | **First licensed matched-VMAF pilot passed — run #49057303248; decoder fix merged — PR #429.** Three repetitions per codec on one CC BY 3.0 Sintel trailer reached target VMAF 93; artifact digest `sha256:264dcd16634a317ab42bf5e2ce02a7de0edffbc931a2611614295c33ffb3ede8`. PR #427 closed unmerged and was superseded by #429. This is a single-source CPU/software-encoder pilot, not representative corpus, GPU or provider-cost acceptance; no production default or savings claim follows | Add representative licensed content classes; measure repeat-run variance, GPU/hardware behavior, decoder/player compatibility, scratch/queue/network and provider billing before deciding profiles/defaults (#262/#301) |
| P1 | Agent interface | **MCP server and typed operations implemented** — shared status service PR #276; durable cancellation/MCP adapter PR #316; lease fence PR #335; output-only revoke PR #334. Production dispatch remains disabled pending staging and live identity/policy acceptance | Contract-test with real MCP clients, verify production OIDC/JWKS and per-tenant quotas, then expose only after #212/#214/#215/#238 acceptance |
| P0 | AI/creative workflow state | **Contract foundation merged — PR #153** — reusable versioned DAG definitions, canonical fingerprints, validation and Job-specific instantiation; no persisted registry or project/scene/character continuity | Add persisted definitions, provenance, model adapters, in-flight version policy and resumable creative stages (Issue #79) |
| P1 | Cost-aware scheduler | **Policy core merged — PR #80; classification foundation merged — PR #152** — deterministic explainable workload admission/capacity selection evaluates CPU/GPU/Spot eligibility, tenant budget snapshots, deadlines, locality/privacy, and measured cost per successful output with p50/p95 latency. It does not activate production dispatch or reserve capacity | Add PostgreSQL-atomic per-Attempt reservations, bounded-starvation fairness and dispatcher integration (#306); retain GPU/Spot disabled until idempotency/checkpoint/recovery and measured economics are proven (#262) |
| P1 | JIT packaging | **Synthetic benchmark merged — PR #80** — generated CMAF inputs and a JIT packaging benchmark harness exist; this is not request-time production packaging and is not evidence from licensed representative media | Benchmark pre-encoded assets with cache/storage/cold-start and player/DRM constraints, then prototype request-time packaging only if measured savings justify it (Issue #81) |
| P1 | Playback/CDN correlation | **QoE base merged; CDN link open** | Add delivery telemetry adapter and query API with privacy constraints (Issue #82) |
| P2 | Edge–cloud | **Research only** — no edge agent or scheduler exists | Prove benefit on one real workload before secure leases/routing (Issue #83) |
| P1 | Incremental ingestion/output | **Foundation and downstream Stage activation merged (PR #300/#344)** — durable chunk identity/checksum/replay, provisional/final artifact states, bounded reorder/upload limits, cancellation cleanup, and transactional Stage activation gated by provisional InputContracts are implemented. No performance gain or production S3 semantics are claimed | Complete fixed-corpus time-to-first-useful-output/full-completion and multi-worker backpressure evidence in #301; retain whole-file VOD as the correctness baseline until measured results justify rollout |

Priority is execution guidance, not a requirement to finish one lane before
starting another. Independent research, test design and implementation can
proceed concurrently when they have stable contracts and do not contend for
the same files or migration/protobuf ownership.

## Strategic goal to issue mapping

| Product objective | Implementation/research track |
|---|---|
| AI-native orchestration | #71 transactional outbox; #79 versioned creative state; #84 incremental workflows |
| Cost intelligence | #75 cost/codec benchmark; #80 dynamic capacity scheduling; #81 JIT packaging |
| Edge–cloud | #83 one-workload proof |
| MCP | #76 secure MCP server |
| QoE and observability | #69 merged session telemetry; #82 CDN/player correlation |
| FFmpeg scale | #72 process supervision and limits |
| Cross-cutting foundations | #73 security; #74 supported runtime |

## First end-to-end target

The next milestone is a **failure-tested, cost-observable VOD vertical**. Immutable execution-plan persistence (PR #106), durable dispatch/outbox and per-node claims (PR #151), and the versioned creative-definition contract (PR #153) are merged. Remaining release gates include live KMS/STS/IAM configuration, legacy Job/callback reconciliation, deployed broker redelivery and staging acceptance. The target vertical is:

1. A caller submits a typed request with a stable idempotency key.
2. PostgreSQL persists the Job, Workflow, immutable plan/version/fingerprint,
   Stage projections and creation event in one transaction (merged in PR #106).
3. A secret reference resolves only inside an authorized delivery adapter;
   plaintext credentials never enter plan snapshots or broker payloads.
4. PostgreSQL persists dispatch intent atomically; a lease-based relay
   publishes at least once only after durable per-node claims and idempotent
   side-effect contracts exist.
5. A bounded worker owns a supervised FFmpeg process tree and records an
   Attempt with measurements.
6. The output is probed, package-validated and read back from object storage
   before the root manifest is published and the Artifact is marked available.
7. Job status, progress, cancellation and failure reason are queryable from
   durable state after cache loss and worker restart.
8. Resource usage, cost-estimate coverage and output quality are available
   through a stable application contract.

The current in-process E2E test is a strong deterministic regression harness,
but it is not a substitute for broker-backed worker-loss tests or live
provider billing. The merged QoE test exercises server ingestion, not a real
player or CDN. MCP, GPU, Edge, DRM and JIT packaging are not prerequisites
for this first reliability milestone, but remain independent product outcomes.

## Delivery and governance rules

- Work on a focused branch; every PR represents one independently reviewable behavior or vertical increment.
- No behavioral change without regression or integration tests.
- PRs targeting `develop` require green CI; do not merge while checks are pending, failing, or absent.
- External systems used in tests must be mocked, containerized, or isolated behind replaceable adapters.
- Record architecture choices that constrain future work in a short ADR under `docs/decisions/`.
- Keep the implementation and tests in the same PR; don't defer test coverage to a later "testing phase".
- Preserve the working VOD path; avoid broad dependency upgrades combined with architecture rewrites.
- Any claimed performance, cost, quality, or latency improvement needs a reproducible benchmark with source media, tool/runtime versions, hardware, parameters, repetitions, and raw results.
- Track actual usage separately from provider-price estimates and reconciled billing.
- Update [Issue #54](https://github.com/mojtaba-arvin/video-service/issues/54) when the chosen increment, acceptance criteria, or priority changes.
- Keep docs aligned with the repository: proposed, experimental, and merged capabilities must be clearly distinguished.

## Explicitly deferred unless evidence changes

Advanced spot/preemptible scheduling, live migration, distributed inference, mandatory Kubernetes, live video, DRM/multi-DRM, just-in-time packaging, and player SDK integration are not prerequisites for the initial reliable VOD platform. Revisit them only when their dependencies, a target workload, and a measurable success criterion are established.


## Additional P0 — runtime security baseline

The legacy service container targets Python 3.9. Python 3.9 reached end of
life on 2025-10-31 and Python 3.10 reached end of life on 2026-10-01; neither
receives upstream security updates. Python 3.12 remains in security support
through 2028-10 ([Python version status](https://devguide.python.org/versions/)).
CI retains Python 3.9 regression coverage for backward compatibility and
runs a separate Python 3.12 suite, but neither proves that the application
image/runtime has migrated.

The Python 3.12.11 production image and dependency refresh are merged (PR #154).
See [Issue #74](https://github.com/mojtaba-arvin/video-service/issues/74)
for compatibility evidence. Remaining acceptance: run migrations, broker-backed
worker smoke tests, and the complete VOD path inside that exact Python 3.12
image before retiring the legacy lane.


## Execution refresh — 2026-12-13

### Merged repository implementation

- Durable Job cancellation, shared typed MCP submit/status/cancel, transactional Outbox suppression and claim/cancel fencing are implemented by PR #316; PR #335 closes the post-Job-lock stale-lease validation race. Per-output revoke no longer cancels sibling outputs (PR #334). See [the cancellation runbook](../operations/durable-job-cancellation-and-mcp.md). Production activation remains separately gated.
- Attempt termination receipts, cgroup-v2 supervisor recovery and capacity-deferred wake-up reconciliation are merged in PR #422 (`c7b880d`); #338, #375 and #426 are closed.
- The AV1 VMAF decoder path is fixed in PR #429 (`068e256`). Licensed Sintel run [#49057303248](https://github.com/mojtaba-arvin/video-service/actions/runs/49057303248) passed. The verified artifact digest is `sha256:264dcd16634a317ab42bf5e2ce02a7de0edffbc931a2611614295c33ffb3ede8`.

### Measurement boundary

The first licensed pilot used one 52.25-second 1080p Sintel trailer and three repetitions per codec at matched VMAF target 93:

| Codec | Median VMAF | Median wall time | Median output bytes |
|---|---:|---:|---:|
| H.264 / libx264 | 93.013418 | 23.71 s | 9,764,666 |
| HEVC / libx265 | 93.740070 | 52.52 s | 5,782,525 |
| AV1 / libsvtav1 | 93.207840 | 150.37 s | 3,285,226 |

This is a single-source CPU/software-encoder pilot, not representative corpus or provider-cost acceptance. GPU telemetry, scratch-disk peak, queue wait, network egress, provider billing and invoice reconciliation remain unmeasured. Keep #75/#262 open for broader corpus, compatibility and hardware evidence; keep #301 open for progressive-ingestion p50/p95 and multi-worker backpressure measurements.

### Remaining release and operational gates

- #212/#214/#215/#238 still require deployed staging broker/worker acceptance, live KMS/STS/IAM/S3 identity and secret cutover, alert delivery, measured baselines and rollback. Keep `WORKFLOW_DURABLE_DISPATCH_ENABLED=false`.
- #369 requires actual deployed worker cgroup-v2 delegation and signed termination-receipt acceptance. #72 has been reopened because Attempt-owned scratch-disk accounting and filesystem-boundary quota enforcement are not implemented. Keep `ATTEMPT_CGROUP_V2_ENABLED=false`.
- #73 remains open for production OIDC/JWKS and tenant-policy provisioning/reconciliation; #315 requires receiver-side atomic Delivery-ID deduplication evidence.
- #261 requires product/legal/data-owner retention approval. #83/#309 do not yet prove separate edge hardware or real-network economics.
- PR #434 merged the canonical product-version sentinel, OCI labels, release-manifest schema/validation, and pull-request candidate-image checks at `12105620e17307e082edf0170f91099bac54f368`. Registry/visibility selection, signed provenance verification, publication, immutable digest read-back and GitHub Release/tag remain open. [#430](https://github.com/mojtaba-arvin/video-service/issues/430) remains open until those gates are satisfied.
- PR #437 merged the consumer Gateway pin/lock repair at `b415b6f4e1a58dbecacace67fa3915e1e5459f0c`; the repository now pins the reviewed Gateway GH-005 contract at `19c20055587afee0e006904f4a136afd73aba090` (`0.1.0-rc.2`).

### Branch lifecycle — verified live inventory (2026-12-13)

The live GitHub read-back at this snapshot contains exactly **2 refs** (branch search returned both refs and no continuation cursor; the open-PR search returned one result):

This is the pre-correction-PR baseline captured immediately before opening PR #439. Opening PR #439 adds the temporary branch `docs/issue-54-correct-branch-lifecycle-snapshot` at `b54680dfba82ab3a27b36dc18169a22ecf6b4a4f` and a second open PR; repository `delete_branch_on_merge` is enabled, so the documentation branch is expected to retire automatically after a verified merge.

- Protected default `develop`: `3d8ed55c556f00714c9153ec55a3fc47419fe7b6`.
- Active PR #435 head `fix/issue-72-attempt-scoped-scratch-roots`: `afd58fd423dec74b152600ff122bd0f9fa8e2e41`.

The earlier SHA values `b415b6f4e1a58dbecacace67fa3915e1e5459f0c` (develop) and `6c0cc07e648d0ccfd50d8f0175448f98c8cd87c8` (PR head) in this section were stale and are superseded by the exact ref read-backs above. The PR head directly resolves in the target repository and is **25 commits ahead / 0 behind** the current `develop` base. Do not delete or recreate it: it contains the unique implementation for Issue #72 and is the head of the only open PR.

All five explicitly authorized historical refs were deleted through GH-005 and preserved by annotated archive tags under `archive/branch-cleanup/2026-12-13/`. The terminal operation records are Gateway Issues #5087, #5089, #5091, #5093 and #5095; each returned `status: ok`, `unique_content_discarded: false`, and independent read-back confirmed ref absence and exact tag-to-commit binding. The initial unarchived deletion attempt was correctly rejected by the tree-content guard; no bypass or destructive discard was used.

Gateway qualification for the current pin and full GH-005 permission set is recorded in [Gateway Issue #5080](https://github.com/mojtaba-arvin/github-agent-gateway/issues/5080). PR #437 merged the pin/lock update; PR #434 is already merged and is not an active branch.

PR #435 remains the only open PR. Its current exact-head check inventory on `afd58fd423dec74b152600ff122bd0f9fa8e2e41` reports 30 checks: `Quality gates`, Python 3.9/3.12 regression, PostgreSQL acceptance, container build/smoke, AWS-free Docker Compose acceptance, Dependency Review, documentation links, branch-name, commit identity and commit-message checks succeeded. The gRPC→Celery→FFmpeg→storage matrix, Linux cgroup-v2 kernel acceptance and synthetic JIT CMAF benchmark were skipped, not passed. The only outstanding PR gate is the formal pre-fix CodeRabbit `CHANGES_REQUESTED` review at `a005749367c64730bcab13839aa876a0f636186e`; later CodeRabbit reviews on the current head are `COMMENTED`, which does not itself supersede that formal review. No review was dismissed and no bypass was used. Branch disposition: **REPAIR_THEN_REVIEW / PRESERVE_ACTIVE** until a legitimate fresh review clears the formal gate; repository auto-delete-after-merge handles the head after a verified merge.

The latest merged `develop` CI run [#49057303244](https://github.com/mojtaba-arvin/video-service/actions/runs/49057303244) passed Quality gates, Python 3.9/3.12 regression, both gRPC-to-storage VOD integration lanes, PostgreSQL durable-workflow tests, Linux cgroup-v2 kernel acceptance and the Python 3.12 container build. The AWS-free dispatch and synthetic JIT CMAF jobs were skipped by change detection in that run and are not represented as passes.

## Live branch lifecycle and Issue #72 update — 2026-12-14 (verified snapshot 09:34 UTC)

- Protected default branch: `develop` at `0896918abe5069faa6b14fe83d3ddc4241ba855c`.
- [PR #435](https://github.com/mojtaba-arvin/video-service/pull/435) merged the Attempt-scoped scratch implementation at `9435eb66c24fb2532cbeb5240a09909fbf532e84`. Its source branch was automatically deleted.
- [PR #440](https://github.com/mojtaba-arvin/video-service/pull/440) merged the read-only worker mount diagnostic at `0896918abe5069faa6b14fe83d3ddc4241ba855c`. Its source branch was automatically deleted. The three historical CodeRabbit findings were fixed, all inline threads were resolved, and the obsolete CHANGES_REQUESTED review was dismissed as superseded; no required check was bypassed.
- PR #440 exact-head Quality gates [#49253656454](https://github.com/mojtaba-arvin/video-service/actions/runs/49253656454) and Dependency Review [#49253656526](https://github.com/mojtaba-arvin/video-service/actions/runs/49253656526) passed. Post-merge `develop` validation [#49253556953](https://github.com/mojtaba-arvin/video-service/actions/runs/49253556953) passed, including Python 3.9/3.12 regression, PostgreSQL durable-workflow tests, container build, Linux cgroup-v2 kernel acceptance, and gRPC/Celery/FFmpeg/storage integration on both Python versions. The separate AWS-free Docker Compose acceptance [#49253556916](https://github.com/mojtaba-arvin/video-service/actions/runs/49253556916) also passed.
- [PR #442](https://github.com/mojtaba-arvin/video-service/pull/442) is the sole active implementation PR. Snapshot head: `d574af003585a530ed3b3f9c0f8357f25fb265b3`, 3 commits ahead / 0 behind `develop`, with five changed files: CI path classifier, durable input handlers, artifact store, and two regression test modules. It scopes reference/source/probe temporary files and artifact upload staging to the owning Attempt. Its CI classifier now sets both `runtime=true` and `durable_dispatch=true` for these specific paths, ensuring the full Python regression and PostgreSQL gates run in addition to Compose acceptance. Exact-head Quality gates [#49255706944](https://github.com/mojtaba-arvin/video-service/actions/runs/49255706944) were pending and Dependency Review [#49255706881](https://github.com/mojtaba-arvin/video-service/actions/runs/49255706881) queued at this snapshot; checks on older heads are not substituted.
- [PR #441](https://github.com/mojtaba-arvin/video-service/pull/441) carries this roadmap refresh. It is synchronized with `develop`; exact-head Quality gates [#49255685397](https://github.com/mojtaba-arvin/video-service/actions/runs/49255685397) were queued and Dependency Review [#49255685443](https://github.com/mojtaba-arvin/video-service/actions/runs/49255685443) passed at this snapshot.
- Complete branch and open-PR inventory: page 1 returned 3 branches / 2 open PRs; page 2 returned 0 for both. Exactly three refs exist: protected `develop`, the PR #441 documentation branch, and the PR #442 implementation branch. Direct lookups resolve both active PR heads; PR #440's exact ref returns NOT_FOUND after merge. No unrelated branch was deleted or rewritten.

### Issue #72 remaining work

- Collect redacted diagnostic output from the actual worker/container.
- Select and verify a filesystem-boundary quota backend from actual mount/filesystem/privilege evidence.
- Implement hard byte enforcement, typed quota-exceeded behavior, and current/high-water allocated-byte accounting.
- Persist Attempt scratch-root identity and implement safe orphan recovery/reaping after abrupt worker loss.
- Migrate remaining legacy Celery task scratch/download/processed paths where required.
- Define a separate session-owned scratch-root lifecycle for `IncrementalIngestionService`, which has no workflow Attempt identity, then migrate its assembly scratch paths.
- Complete privileged Linux acceptance against the selected backend.

Keep `ATTEMPT_CGROUP_V2_ENABLED=false` and disk enforcement disabled until deployed-host acceptance passes. The diagnostic only narrows the backend candidate; it does not prove hard quota enforcement.
