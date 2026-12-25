# Verified current-state architecture

> **Scope clarification:** This is the factual inventory of the existing Transcode Provider implementation only. It is not the target architecture for the greenfield Analysis Engine. The Engine boundary and mandatory provider integration are governed by [Engineering Decision Document v2](video-intelligence-infrastructure-v2.md); its technical design is governed by [the Video Intelligence architecture](video-intelligence-infrastructure.md). Current Celery/Redis/PostgreSQL/FFmpeg facts must not be interpreted as a mandate or foundation for the Engine's Temporal/three-queue design. Conversely, Engine separation does not remove the required provider-side implementation in #613.

**Snapshot:** 2026-12-26  
**Provider code baseline:** protected `main` at `a23b33bc54b25e8527cf84a68a213791e0d62883`, after PR #676. Stable release `v0.2.0` remains pinned to source `44af097dbdd0f719b5f054c9333557801bfff2e7`; subsequent closeout changes are documentation-only. Use GitHub `main` for the live branch head. The merged closeout leaves only `main` and no open PRs.  
**Authority:** merged source and tests describe implementation; [roadmap](../roadmap/README.md) and [execution plan](../product/EXECUTION_PLAN.md) describe delivery state.

This document is an implementation inventory. It is not the target architecture and does not claim production deployment acceptance.

> **Issue-state interpretation (2026-12-26):** Historical sections below preserve the Issue/PR state at the time they were written; they are not the live backlog. The canonical provider delivery status is in the [roadmap](../roadmap/README.md) and [execution plan](../product/EXECUTION_PLAN.md). #613's provider adapter implementation is merged in PR #647; its parent Issue remains open only for the real T1.7 cross-repository smoke test #635. Repository-level crash/restart, cancellation, timeout and redelivery acceptance for #630 is complete through PR #676 and successful exact-head/post-merge CI. The #617 Bootstrap state record is machine-maintained and must not be edited manually.

## Delivery status and acceptance boundary — 2026-12-26

This architecture inventory intentionally does not duplicate the roadmap's issue-status table.

- **Repository-level resilience:** #630 is complete. PR [#676](https://github.com/mojtaba-arvin/video-service/pull/676) merged at `a23b33bc54b25e8527cf84a68a213791e0d62883`; exact-head CI [#51842060062](https://github.com/mojtaba-arvin/video-service/actions/runs/51842060062) and post-merge `main` CI [#51842488168](https://github.com/mojtaba-arvin/video-service/actions/runs/51842488168) passed. Full fault-injection acceptance also passed in [Gateway run #51835209557](https://github.com/mojtaba-arvin/video-service/actions/runs/51835209557) and exact-main run [#51835514778](https://github.com/mojtaba-arvin/video-service/actions/runs/51835514778).
- **Provider contract boundary:** #613 implementation is merged in PR #647; M2 remains open until the real T1.7 Analysis Engine smoke test #635 passes. The uninitialized `visualintelligencemesh` template is not an Analysis Engine and must not be used as a substitute.
- **External acceptance:** representative licensed corpus/hardware (#625), staging durable-dispatch rollout (#627), deployed worker-host cgroup delegation (#628), hard filesystem quotas (#629), deployed tenant load evidence (#631), measured staging SLO/alert delivery (#633), and T1.7 cross-repository integration (#635) remain open. Repository CI does not satisfy those external gates.
- **Safety:** keep `WORKFLOW_DURABLE_DISPATCH_ENABLED=false` and all host-enforcement/production rollout flags disabled until their individual staging and owner acceptance evidence exists. The AWS-free lane was not rerun by PR #676 because its diff was test/documentation-only; the prior full fault-injection and exact-main acceptance runs above passed it.

The v2 boundary decision makes #613 mandatory provider-contract work; it does not mean that #613 is the only remaining provider production-readiness work. The following independent provider-owned work is now tracked:

### M5 — Provider Runtime Performance & Cost Baseline
- [#622](https://github.com/mojtaba-arvin/video-service/issues/622): **Completed 2026-12-23** — exact-main runtime qualification and reproducibility evidence merged through PRs #646 and #648.
- [#623](https://github.com/mojtaba-arvin/video-service/issues/623): **Completed 2026-12-23** — verified software capability discovery and provider integration merged in PR #647; hardware paths remain unprobed and are not advertised.
- [#624](https://github.com/mojtaba-arvin/video-service/issues/624): expose measured per-output CPU/GPU/resource usage.
- [#625](https://github.com/mojtaba-arvin/video-service/issues/625): measure codec economics on a representative, rights-approved corpus and qualified hardware.
- [#626](https://github.com/mojtaba-arvin/video-service/issues/626): publish verified artifact byte accounting and advisory lifecycle metadata.

### M6 — Provider Production Reliability
- [#627](https://github.com/mojtaba-arvin/video-service/issues/627): staging durable-dispatch, identity, redelivery, reconciliation and rollback acceptance.
- [#628](https://github.com/mojtaba-arvin/video-service/issues/628): deployed worker-host cgroup-v2 delegation acceptance.
- [#629](https://github.com/mojtaba-arvin/video-service/issues/629): select and enforce a hard per-Attempt filesystem byte quota after host inspection.
- [#630](https://github.com/mojtaba-arvin/video-service/issues/630): deterministic crash/restart, cancellation, timeout and redelivery chaos coverage.
- [#631](https://github.com/mojtaba-arvin/video-service/issues/631): tenant-isolation, quota and rate-limit load evidence.
- [#632](https://github.com/mojtaba-arvin/video-service/issues/632): bounded backpressure and graceful degradation under saturation.

### M7 — Provider Observability & Alerting
- [#633](https://github.com/mojtaba-arvin/video-service/issues/633): measured provider SLOs and an exercised staging alert receiver.
- [#634](https://github.com/mojtaba-arvin/video-service/issues/634): verify correlation propagation across gRPC, durable events, Celery, FFmpeg, S3 and callbacks.

### M2 contract completion
- [#613](https://github.com/mojtaba-arvin/video-service/issues/613) remains the parent provider adapter contract implementation.
- [#635](https://github.com/mojtaba-arvin/video-service/issues/635) is the explicit T1.7 cross-repository smoke-test gate; M2 cannot close until it passes.

### Evidence and safety rules
- Distinguish repository implementation, CI evidence, and deployed staging/worker-host acceptance. None substitutes for another.
- Historical closed Issues are not reopened merely to represent external acceptance. Their remaining requirements are tracked by the replacement gates above.
- Existing Prometheus, OpenTelemetry, dashboard, runbook, QoE and codec-pilot foundations are extended rather than duplicated.
- Keep durable dispatch, cgroup-v2 enforcement, reapers, disk enforcement and production codec-default changes disabled until their individual acceptance evidence and owner approval exist.
- The Analysis Engine owns orchestration, ASR/OCR/VLM, embeddings, Qdrant, Evidence and Engine cost/SLO decisions. This provider backlog must not absorb those responsibilities.

## 1. Runtime composition

The repository currently combines a Python service and a set of replaceable infrastructure adapters:

| Concern | Current implementation | Boundary |
|---|---|---|
| Request interface | gRPC server and typed request/response contracts | OIDC bearer authentication protects application RPCs; the registered `Health/Check` and `Health/Watch` RPCs bypass the OIDC interceptor and remain unauthenticated, so expose them only over required TLS and account for their public status surface |
| Asynchronous execution | Celery worker and Beat processes managed by Circus | RabbitMQ is the broker; Redis is used for result/cache behavior |
| Media processing | FFmpeg and FFprobe subprocesses | Process supervision, deadlines, cancellation, and resource controls are implemented in repository code |
| Durable workflow state | PostgreSQL Job/Workflow/Stage/Attempt/Artifact/Event records and transactional outbox | PostgreSQL is authoritative workflow state; broker delivery is not authoritative. PR #588 merged the audited host-epoch fencing implementation, including Alembic revisions `0037_upload_admission_recon` and `0038_upload_admission_host_fence`, append-only operator evidence, downgrade guards, and stale-owner fencing. PR #565 merged after exact-head Quality gates [#50477240576](https://github.com/mojtaba-arvin/video-service/actions/runs/50477240576) and Dependency Review [#50477240397](https://github.com/mojtaba-arvin/video-service/actions/runs/50477240397) passed. |
| Artifact storage | S3-compatible adapter | Bucket/prefix authorization is tenant-scoped and fails closed when policy is absent |
| Agent integration | Typed MCP adapter | Uses the same application/domain contracts; production OIDC and tenant-policy provisioning remain deployment gates |
| Runtime image | Python 3.12.11 on Alpine 3.22 with FFmpeg/FFprobe from the same Alpine userspace | Container build/smoke checks are not a production deployment |

## 2. Implemented and tested foundations

The merged repository includes:

- HLS and MPEG-DASH packaging, including fMP4/CMAF paths, with metadata validation, rendition/segment checks, storage readback, and manifest-last publication.
- gRPC request adapters and OIDC/JWKS bearer-token verification.
- Celery task execution, retry/cancellation behavior, process-tree supervision, and bounded FFmpeg command deadlines.
- Durable PostgreSQL workflow records, immutable execution plans, transactional outbox, Attempt leases/recovery, capacity reservations, termination receipts, and artifact handoff.
- Incremental ingestion provides chunk identity/checksum/replay semantics, provisional/final artifact states, bounded reorder/upload behavior, and session-owned assembly scratch. Durable `INGESTION` scratch registration (PR #482) remains conditional on explicit scratch root, known worker/boot identity, and readable finalizer PID/start ticks/PID namespace. Process-aware finalizer recovery (PR #487) and the separate host-local Ingestion reaper implementation (PR #488) are merged but remain disabled pending owning-host acceptance. PR #565 adds worker restart/replay, cancellation, transient S3 retry and ownership-checked compensation evidence. PR #574 adds shared PostgreSQL hard ceilings with a dedicated `NullPool`; it does not close the DB-session-loss window. PR #575 adds 50 ms sampled per-trial RSS with p50/p95 summaries; this is not instantaneous high-water memory. PR #577 adds schema-only durable upload requests/cursors/fencing. PR #579 merged the first runtime fair-admission increment at `b7ebc71`: bounded durable queue, one head per tenant, global/per-tenant active counts, pre-upload object URI, token/generation/host/boot/PID/start-ticks/PID-namespace fencing, and on-demand host-local reconciliation. It remains disabled by default. PR #581's bounded-cardinality telemetry and independent-process burst fairness are merged. PR #588's audited host-epoch fencing is merged, but no authoritative deployment host-termination source is identified; remote reclaim still requires independently verified exact-boot termination/isolation evidence, and heartbeat/lease expiry alone never proves remote death. PR #593 merged and the exact release-source `main` CI run [#51167680923](https://github.com/mojtaba-arvin/video-service/actions/runs/51167680923) passed Quality gates. The run covered sustained mixed-tenant arrivals, queued/reserved worker death, database-session loss during object-store I/O, renewal/fence serialization, Python 3.9/3.12 regressions, and PostgreSQL/S3 durable acceptance. The v0.2.0 release is published from source `44af097dbdd0f719b5f054c9333557801bfff2e7`; release run [#51170532223](https://github.com/mojtaba-arvin/video-service/actions/runs/51170532223) verified the production image, signed provenance and manifest. Anonymous GHCR pull [#51172721882](https://github.com/mojtaba-arvin/video-service/actions/runs/51172721882) verified public access to the exact digest without credentials. PR #609 subsequently fixed Gateway request correlation for this verification workflow and merged; its exact-head checks passed. Upload admission and durable dispatch remain disabled by default pending independent owning-host, staging and representative-workload acceptance. 
- Resource usage and cost-coverage fields, codec benchmark tooling, QoE event/report foundations, and typed MCP operations.
- Regression tests on Python 3.9 compatibility and Python 3.12, real FFmpeg integration, PostgreSQL workflow tests, container smoke checks, and Linux cgroup-v2 kernel acceptance in CI.

The existence of a component or passing test does not imply that every deployment has configured it or that a representative production workload has been accepted.

## 3. Explicitly disabled or incomplete rollout paths

### Durable dispatch

The transactional outbox, relay, leases, recovery, cancellation suppression, and worker-side idempotency foundations are merged. **Keep `WORKFLOW_DURABLE_DISPATCH_ENABLED=false`.** The production-shaped staging acceptance is not complete.

The former repository Issues [#212](https://github.com/mojtaba-arvin/video-service/issues/212), [#214](https://github.com/mojtaba-arvin/video-service/issues/214), [#215](https://github.com/mojtaba-arvin/video-service/issues/215), and [#238](https://github.com/mojtaba-arvin/video-service/issues/238) were closed during backlog reconciliation because their remaining criteria require external deployment/operator evidence rather than repository code changes. Their closure does not mean staging acceptance passed. The durable-dispatch staging record remains NOT RUN for a real deployed environment; identity/secrets, broker/worker recovery, measured monitoring and rollback are still prerequisites.

A successful repository test does not prove live broker redelivery, real workload identity, KMS permissions, alert delivery, or a rehearsed production rollback.

### FFmpeg isolation and scratch storage

Repository-side process supervision and CI cgroup-v2 CPU/memory/PID tests are implemented. Private Attempt and session scratch roots provide ownership boundaries for the migrated paths. PR #479 also persists the incremental-ingestion finalizer's host worker ID and Linux boot ID under its fenced lease, clearing both on release/completion; PR #482 persists scratch root/child device+inode and owner-fenced cleanup outcomes only when a non-empty explicit `WORKFLOW_INGESTION_SCRATCH_ROOT`, known worker/boot identity, and readable finalizer PID/start-ticks/PID-namespace identity are all available; otherwise scratch may be created without an `INGESTION` ownership row. Current `finalize()` now proves the prior process terminal before expired-lease takeover and reconciles already-published source objects before Artifact completion (PR #487, merged). PR #488 for #485 is merged at `e1a70323a5029856d3d4ca5294ea2cabcae25367`; exact-head Quality gates and Dependency Review passed. Actual owning-host acceptance remains outstanding, and the ingestion reaper remains disabled by default.

The following operational limitations remain, but are not open repository implementation Issues:

- deployed worker delegated-cgroup acceptance (the former [#369](https://github.com/mojtaba-arvin/video-service/issues/369) was closed as non-repository acceptance);
- filesystem-boundary byte quota enforcement and current/high-water allocated-byte accounting. Former Issue [#72](https://github.com/mojtaba-arvin/video-service/issues/72) is closed as completed in GitHub, but this inventory does not claim hard quota enforcement; its closure is not evidence that the filesystem quota gap was implemented or accepted;
- actual owning-host acceptance for Attempt and Ingestion reapers and a live mixed-version legacy Celery drain/rollback rehearsal, followed by shared-root/Compose-mount retirement (the former [#469](https://github.com/mojtaba-arvin/video-service/issues/469) and [#470](https://github.com/mojtaba-arvin/video-service/issues/470) were closed because those remaining gates require deployed hosts/operators).

Repository-owned legacy task-path migration, source-reference resolution, path-safety and queue-drain compatibility are merged; they are not outstanding code-delivery items.

**cgroup v2 is not a disk quota.** Point-in-time allocated-byte observation is not continuous accounting or enforcement. Do not enable a hard disk limit or claim disk isolation from these primitives.

### Security and external integration

- Production OIDC issuer/audience/JWKS and tenant quota-policy provisioning remain external deployment prerequisites. Former Issue [#73](https://github.com/mojtaba-arvin/video-service/issues/73) was closed as non-repository acceptance; closure is not deployment evidence.
- Sender-side webhook signing/retry does not prove receiver-side replay suppression. Atomic Delivery-ID deduplication belongs to the external receiver; former Issue [#315](https://github.com/mojtaba-arvin/video-service/issues/315) was closed as not planned for this provider repository. The separate receiver-owned acceptance contract and evidence checklist remain in [`docs/operations/security-and-webhook-receiver-release-runbook.md`](../operations/security-and-webhook-receiver-release-runbook.md); this gate is still external and is not represented as passed.
- Product/legal retention and deletion approval remains separate from code implementation. Former Issue [#261](https://github.com/mojtaba-arvin/video-service/issues/261) was closed as an owner decision, with no automated retention/deletion policy approved.

### Cost, edge, and QoE

- Codec tooling and a licensed Sintel pilot exist, but a single-source pilot is not representative codec/GPU/provider-cost acceptance. Former Issues [#75](https://github.com/mojtaba-arvin/video-service/issues/75) and [#262](https://github.com/mojtaba-arvin/video-service/issues/262) were closed during backlog reconciliation; closure does not establish representative corpus, GPU or provider-cost acceptance.
- The ingestion benchmark runner merged in PR [#562](https://github.com/mojtaba-arvin/video-service/pull/562) at `978ee3c0192e584c20b0aebd30b8e031505253c7`. Exact-head regression (Python 3.12 and Python 3.9), PostgreSQL/S3-compatible ingestion acceptance, full migration chain, durable repository tests, documentation links, Quality gates and Dependency Review passed in [#50468734559](https://github.com/mojtaba-arvin/video-service/actions/runs/50468734559) and [#50468734555](https://github.com/mojtaba-arvin/video-service/actions/runs/50468734555). PR #575 adds 50 ms per-trial sampled process RSS and p50/p95 peak summaries; exact-head regression passed in [#50592428772](https://github.com/mojtaba-arvin/video-service/actions/runs/50592428772). PR #574 adds shared PostgreSQL admission ceilings; PR #577 adds the durable queue/cursor/fencing schema. PR #581's bounded-cardinality telemetry and independent-process burst fairness are merged. PR #593 subsequently merged sustained mixed arrivals, queued/reserved worker death, database-session loss during object-store I/O, and renewal/fence race coverage; exact-head and post-merge `main` checks passed. Former Issues #569/#580/#582 were closed during backlog reconciliation. No runtime rollout is enabled, and repository tests do not establish an authoritative remote-host termination source. The benchmark remains a single-process/threaded harness; sampled RSS is not a kernel high-water mark, and approved ingestion corpus, scratch peak, queue wait, network egress and provider billing remain open.
- The edge preprocessing pilot demonstrates harness behavior on a same-host CI runner, not dedicated edge hardware or real-network economics. Former Issues [#83](https://github.com/mojtaba-arvin/video-service/issues/83) and [#309](https://github.com/mojtaba-arvin/video-service/issues/309) were closed as non-repository acceptance; no real-edge benefit is claimed.
- QoE event/report foundations exist; player SDK integration, CDN delivery correlation, cohorts, and percentiles remain future implementation work.

## 4. Local development architecture

The supported local environment is defined by the root [`compose.yaml`](../../compose.yaml) and [local development guide](../local-development.md). It provisions:

- the gRPC/Celery/Beat application container;
- PostgreSQL and automatic schema migration;
- Redis and RabbitMQ;
- S3Mock with initialized input/output buckets;
- a local HTTPS Keycloak Organizations realm for development-only OIDC tokens, with the immutable Organization ID mapped to the verifier's tenant claim.

The local profile uses development-only credentials, keeps durable dispatch and cgroup-v2 enforcement disabled, and does not simulate KMS/STS/IAM or production acceptance. It is a developer environment, not a production deployment blueprint.

## 5. Evidence interpretation

| Evidence | What it proves | What it does not prove |
|---|---|---|
| Unit/regression tests | The exercised repository contracts pass for the tested inputs | Full runtime, external provider, or production behavior |
| FFmpeg integration tests | Real media commands and selected package paths work in CI | Representative throughput or broad device compatibility |
| Container build/smoke test | The image builds and selected imports/native tools execute | A complete production deployment |
| PostgreSQL/Redis/Celery acceptance | The tested local workflow persistence and recovery paths behave as asserted | Deployed broker topology or external workload identity |
| Linux cgroup-v2 CI acceptance | Kernel-level controls work in the CI host configuration | Delegation and permissions on a deployed worker |
| Local Docker Compose | The developer stack can be run with local dependencies | Production hardening, availability, backup, or cloud security |

## 6. Source of truth

- **Current implementation:** this document, verified against merged source and tests.
- **Outcome maturity and issue mapping:** [roadmap](../roadmap/README.md).
- **Sequencing and release gates:** [execution plan](../product/EXECUTION_PLAN.md).
- **Target direction:** [product vision](vision.md).
- **Accepted design rationale:** [ADRs](../decisions/).

## 25. Legacy Celery task scratch migration update (2026-12-16)

Issue [#469](https://github.com/mojtaba-arvin/video-service/issues/469) has the PostgreSQL execution ledger and LEGACY_TASK scratch ownership foundation (PR #492), host-local reaper implementation (PR #495), safe descriptor-relative scratch/S3 file-object primitives (PRs #497–#501), process-local execution lease heartbeat (PR #502), default-off input-task integration (PR #503), and bounded consumer lookup with lease-fenced cooperative release (PR #518). The output fan-out and worker-owned handoff previously tracked by #505 were completed by merged PR #526; #506's repository-owned acceptance matrix is complete; #469 retains owning-host reaper acceptance. PR #536 adds direct-child, prefix, and symlink guards to the remaining legacy `BaseStreamingTask` cleanup path. PR #538 adds reaper quarantine coverage for path traversal, symlinked roots, and foreign worker/boot identities. Repository-level source-reference resolution is lease-fenced, digest-bound, private to execution rows, and covered by PostgreSQL tests. PR #540 adds flag-off rollback tests for legacy input validation, download, and funnel stages. PR #552 adds a shared output-consumer handoff-mixin regression for the default-off legacy fallback. PR #554 keeps already-queued input checks, downloads, analysis, funnel processing, output handoffs, and after-return finalization on the scratch-owned path when opaque execution metadata is present, even after the global task-path flag is disabled; new job dispatch remains flag-gated. Exact-head CI [#50325052474](https://github.com/mojtaba-arvin/video-service/actions/runs/50325052474) passed Python 3.9/3.12 and PostgreSQL durable-workflow tests. PR #543 adds request-ID traversal/absolute-path/drive/nested-component rejection for both legacy input and output roots.

**Status update (2026-12-18, PR #558):** PR #558 merged at `0e2614bd21156f21771e53a9e8d513f37c6f5eae`. Playlist, thumbnail, and watermark consumer metadata is now gated by `WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED`, so default-off legacy Celery tasks cannot enter the scratch handoff with a consumer key but no execution ID. The default-off E2E fixture and enabled/disabled task-graph regression tests passed in exact-head full CI [#50360435893](https://github.com/mojtaba-arvin/video-service/actions/runs/50360435893), all 15 jobs successful across Python 3.9/3.12, Redis/Celery recovery, process-kill/restart, PostgreSQL, container, Compose, cgroup-v2, JIT CMAF, and AWS-free dispatch. The task branch was auto-deleted. Neither scratch flag was enabled; owning-host migration/rollback acceptance remains outstanding.

PR #503 wires the legacy download_input and analyze_input stages through durable execution ownership behind the default-off WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED switch. It verifies same-host handoffs, re-fetches the immutable S3 source on another host/boot, checks re-fetched SHA-256 and size against the original handoff, renews leases during transfers, and carries opaque execution/source metadata through inputs_funnel. No raw lease token enters Celery kwargs, results or Redis.

**Status update (2026-12-18):** The output-side cross-host re-fetch, immutable output-consumer registration, post-publication terminal accounting, and retry/duplicate/revoke/worker-loss regression coverage listed as incomplete in this 2026-12-16 snapshot were completed by PR #526. Issue #506 is now closed after its complete acceptance matrix passed in the post-merge run [#50223331155](https://github.com/mojtaba-arvin/video-service/actions/runs/50223331155). PR #536 merged at `9fb2928be95378f75183a9e21860af3c7f7ffe22`; exact-head CI [#50254955456](https://github.com/mojtaba-arvin/video-service/actions/runs/50254955456) passed Python 3.9/3.12 regression and PostgreSQL durable-workflow repository tests. PR #538 merged at `c41bcd16df6bea8aa00e9b29ca378f371f7438be`; exact-head CI [#50256122265](https://github.com/mojtaba-arvin/video-service/actions/runs/50256122265) passed Python 3.9/3.12 and the PostgreSQL durable workflow repository suite. Code-level path-safety/quarantine and secure source-reference resolution are now covered. PR #540 merged at `07a151d64fec0194d23194c429eabb7b440628c1`; exact-head CI [#50257441146](https://github.com/mojtaba-arvin/video-service/actions/runs/50257441146) passed Python 3.9/3.12 and PostgreSQL durable repository tests. It verifies the feature-flag-off legacy fallback for `check_input_key`, `download_input`, and `inputs_funnel`; PR #552 adds output-consumer fallback coverage at the shared handoff-mixin boundary. PR #554 proves repository-level queued-message drain behavior, but no repository test substitutes for a live mixed-version owning-host migration/rollback rehearsal. PR #543 merged at `7bb7288fbeeca985b2642d8b7b6045ff1d2a2f77`; exact-head CI [#50258365482](https://github.com/mojtaba-arvin/video-service/actions/runs/50258365482) passed Python 3.9/3.12 and PostgreSQL durable repository tests. It verifies caller-controlled request IDs cannot escape either legacy root. Remaining #469 work is owning-host reaper acceptance, a live mixed-version in-flight drain/rollback rehearsal, followed by controlled retirement of shared TMP roots/mounts as the final gate.

Keep both WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED=false and WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_ENABLED=false. PR #536 merged at `9fb2928be95378f75183a9e21860af3c7f7ffe22` and adds direct-child/prefix/symlink guards to the compatibility cleanup path; exact-head CI [#50254955456](https://github.com/mojtaba-arvin/video-service/actions/runs/50254955456) passed. PR #538 merged at `c41bcd16df6bea8aa00e9b29ca378f371f7438be` and adds path-traversal, symlink-root, and foreign worker/boot quarantine tests; exact-head CI [#50256122265](https://github.com/mojtaba-arvin/video-service/actions/runs/50256122265) passed. PR #540 merged at `07a151d64fec0194d23194c429eabb7b440628c1` and verifies flag-off fallback for input validation, download, and funnel; exact-head CI [#50257441146](https://github.com/mojtaba-arvin/video-service/actions/runs/50257441146) passed. PR #543 merged at `7bb7288fbeeca985b2642d8b7b6045ff1d2a2f77` and verifies traversal/absolute/drive/nested request IDs are rejected for both legacy roots; exact-head CI [#50258365482](https://github.com/mojtaba-arvin/video-service/actions/runs/50258365482) passed. PR #526 merged at `c7bff4a857b1538f575423deb269c3e93c97353f`; exact-head CI run [#50222770303](https://github.com/mojtaba-arvin/video-service/actions/runs/50222770303) passed Python 3.12/3.9 regression, PostgreSQL migration/repository tests, Local Docker Compose smoke, documentation links, commit message/identity, and branch-name policy. Output-consumer integration under #505 is complete. Issue #506 is closed after its full repository acceptance matrix, including retry, duplicate delivery, worker-loss recovery, and cleanup fencing. Owning-host reaper acceptance and end-to-end compatibility/migration rollback remain open under #469; PR #540 covers only the input-stage flag-off fallback. Code-level path-safety/quarantine and secure source-reference resolution are covered by PR #536/#538 and the PostgreSQL repository tests. Once the remaining host and rollback gates pass and no live call site depends on the legacy roots, retire the roots and Compose mounts as the final gate. Keep both flags disabled until that final gate and every other parent gate are complete; do not enable task-path integration or cleanup earlier.


## 26. Opaque legacy input dispatch and worker-owned consumer handoff — 2026-12-17

PR [#520](https://github.com/mojtaba-arvin/video-service/pull/520) merged at `70c7dd4eee1fd12dc3b6bffb7356a91f5045e946`. It atomically pre-registers input execution rows and private source locators before legacy Celery dispatch. In scratch mode, `check_input_key` and `download_input` receive opaque execution IDs and resolve source locators inside the worker; raw source-key task arguments are rejected. Retryable download failures retain the internal locator for a new deterministic attempt, while successful retry handoff clears the failed predecessor locator.

The merged foundation also provides process-local `LegacyTaskConsumerHandoff` for deterministic `PROCESS_OUTPUT` child executions, immutable SHA-256/size verification, cross-worker re-fetch, atomic consumer completion, retryable parent ownership, and source-locator cleanup after terminal completion. Local paths and lease capabilities are not serialized into task results or cache metadata.

**Merged PR #526 — output-consumer integration:** `c7bff4a857b1538f575423deb269c3e93c97353f` wires the complete immutable output-consumer set before fan-out and worker-owned handoffs into `create_playlist`, `generate_thumbnail`, and `add_watermark`. Each task persists its JSON result and exact consumer bindings in PostgreSQL `workflow_legacy_task_consumer_results` (full task-ID SHA-256, result SHA-256, 1 MiB cap, seven-day TTL for terminal bindings; pending consumers retain replay proof with a rolling 24-hour extension). Child executions reach terminal `COMPLETE` through the `PROCESSING_COMPLETE` outcome while parent consumers remain `PENDING`; Celery backend `SUCCESS` is persisted before the success-return hook finalizes the exact parent consumer and deletes the prepared result. Redelivery uses lease/process-identity fencing; the output tasks use late acknowledgement and reject-on-worker-loss. Exact-head CI run [#50222770303](https://github.com/mojtaba-arvin/video-service/actions/runs/50222770303) passed. Issue #505 is complete; #506 is closed after repository-owned acceptance. PR #536, PR #538, PR #540, and PR #543 source branches were automatically deleted after merge.

**Remaining acceptance under #469:** code-level legacy removal guards, reaper quarantine cases, secure source-reference resolution, and request-root path validation are implemented and covered by PRs #526, #536, #538, and #543. Still complete owning-host reaper acceptance, end-to-end migration/rollback across output consumers and in-flight task reconciliation; then retire `TMP_DOWNLOADED_DIR`/`TMP_PROCESSED_DIR` and Compose mounts only after every live call site migrates. Issue #506 is closed after all output-consumer acceptance tests passed. Both scratch flags remain false.


## 26. Current scratch, quota, and ingestion benchmark status (2026-12-19)

- **Legacy Celery scratch (#469):** repository-owned execution-ledger, input/output handoff, re-fetch, retry/duplicate/worker-loss, path-safety/quarantine, flag-off fallback and queued-message continuity are merged through PRs #492, #495, #503, #520, #526, #536, #538, #540, #543, #552, #554 and #558. Both legacy scratch flags remain disabled. Only actual owning-host reaper acceptance, a live mixed-version in-flight drain/rollback rehearsal, and controlled shared TMP-root/Compose-mount retirement remain.
- **Attempt/Ingestion scratch (#72):** Attempt scratch ownership/reaper and Ingestion scratch ownership/reaper implementations are merged (including PRs #467, #482, #487 and #488). Both reapers remain disabled pending owning-host acceptance. The hard filesystem-boundary quota backend and persisted current/high-water allocated-byte accounting remain unimplemented until actual worker mount, filesystem, quota and service-account privilege evidence is available.
- **Ingestion benchmark (#301):** PR [#562](https://github.com/mojtaba-arvin/video-service/pull/562) merged at `978ee3c0192e584c20b0aebd30b8e031505253c7`. The rights-gated operator runner compares whole-file upload with incremental ingestion; verifies source length/hash and ffprobe container/duration; rejects sources above the single-PutObject ceiling; checks PostgreSQL mapped columns including migration-0030 process identity; and measures byte-contract prefix time, final Artifact validation, CPU, explicit backpressure retry accounting, logical object bytes and p50/p95. Exact-head Python 3.12/Python 3.9 regression, PostgreSQL/S3-compatible ingestion acceptance, full migration chain, durable repository tests, documentation links, Quality gates and Dependency Review passed in [#50468734559](https://github.com/mojtaba-arvin/video-service/actions/runs/50468734559) and [#50468734555](https://github.com/mojtaba-arvin/video-service/actions/runs/50468734555). It is one process with bounded threads; it does not measure multi-process fairness, per-trial peak RSS, scratch peak, queue wait, network egress or provider billing. The separately approved ingestion corpus under #262 is still required; do not use the codec Sintel manifest as ingestion evidence.
- **Codec evidence (#75/#262):** two licensed Sintel matched-VMAF runs have identical configuration/environment fingerprints and verified artifacts. They establish repeatability for one CPU/software-encoder animation source only, not representative codec/player/GPU/provider-cost acceptance.

No CI result is treated as owning-host or deployed-staging acceptance. Keep durable dispatch, cgroup-v2 enforcement, both scratch reapers, disk enforcement and production codec-default changes disabled until their independent gates pass.