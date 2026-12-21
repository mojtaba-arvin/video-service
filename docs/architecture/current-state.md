# Verified current-state architecture

**Snapshot:** 2026-12-21  
**Repository baseline reviewed:** `main` at `52284a7ab1ae7ace6a73fd6fe3802425dcf17ea0` (post-PR #581/#588/#589)  
**Authority:** merged source and tests describe implementation; [roadmap](../roadmap/README.md) and [execution plan](../product/EXECUTION_PLAN.md) describe delivery state.

This document is an implementation inventory. It is not the target architecture and does not claim production deployment acceptance.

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
- Incremental ingestion provides chunk identity/checksum/replay semantics, provisional/final artifact states, bounded reorder/upload behavior, and session-owned assembly scratch. Durable `INGESTION` scratch registration (PR #482) remains conditional on explicit scratch root, known worker/boot identity, and readable finalizer PID/start ticks/PID namespace. Process-aware finalizer recovery (PR #487) and the separate host-local Ingestion reaper implementation (PR #488) are merged but remain disabled pending owning-host acceptance. PR #565 adds worker restart/replay, cancellation, transient S3 retry and ownership-checked compensation evidence. PR #574 adds shared PostgreSQL hard ceilings with a dedicated `NullPool`; it does not close the DB-session-loss window. PR #575 adds 50 ms sampled per-trial RSS with p50/p95 summaries; this is not instantaneous high-water memory. PR #577 adds schema-only durable upload requests/cursors/fencing. PR #579 merged the first runtime fair-admission increment at `b7ebc71`: bounded durable queue, one head per tenant, global/per-tenant active counts, pre-upload object URI, token/generation/host/boot/PID/start-ticks/PID-namespace fencing, and on-demand host-local reconciliation. It remains disabled by default. PR #581's bounded-cardinality telemetry and independent-process burst fairness are merged. PR #588's audited host-epoch fencing is merged, but no authoritative deployment host-termination source is identified; remote reclaim still requires independently verified exact-boot termination/isolation evidence, and heartbeat/lease expiry alone never proves remote death. PR #590 at exact head `9aa2701676b46f0ccd10e493f328ffa0a1247263` adds sustained three-tenant mixed-arrival fairness and worker-process death/recovery acceptance; current-head Quality gates [#50717767258](https://github.com/mojtaba-arvin/video-service/actions/runs/50717767258) and Dependency Review [#50717767249](https://github.com/mojtaba-arvin/video-service/actions/runs/50717767249) are pending, and earlier-head results are not carried forward. Remaining #580 failure-injection gaps include worker death while queued, DB-session loss during an in-flight object-store call, and lease-renewal races. Keep upload admission disabled until all repository tests, #582 external evidence, #301/#262 corpus evidence, and owning-host acceptance pass. #301/#262 remain open for approved corpus, interruption/resume, provider-specific degradation, scratch/queue/egress/provider-billing evidence. Whole-file VOD remains the correctness baseline.
- Resource usage and cost-coverage fields, codec benchmark tooling, QoE event/report foundations, and typed MCP operations.
- Regression tests on Python 3.9 compatibility and Python 3.12, real FFmpeg integration, PostgreSQL workflow tests, container smoke checks, and Linux cgroup-v2 kernel acceptance in CI.

The existence of a component or passing test does not imply that every deployment has configured it or that a representative production workload has been accepted.

## 3. Explicitly disabled or incomplete rollout paths

### Durable dispatch

The transactional outbox, relay, leases, recovery, cancellation suppression, and worker-side idempotency foundations are merged. **Keep `WORKFLOW_DURABLE_DISPATCH_ENABLED=false`.** The production-shaped staging acceptance is not complete.

Remaining gates are tracked by:

- [#212 — staging topology and broker/worker recovery](https://github.com/mojtaba-arvin/video-service/issues/212)
- [#214 — KMS/STS/IAM identity and secret cutover](https://github.com/mojtaba-arvin/video-service/issues/214)
- [#215 — measured monitoring thresholds and rollback](https://github.com/mojtaba-arvin/video-service/issues/215)
- [#238 — AWS-free durable-dispatch readiness and evidence consolidation](https://github.com/mojtaba-arvin/video-service/issues/238)

A successful repository test does not prove live broker redelivery, real workload identity, KMS permissions, alert delivery, or a rehearsed production rollback.

### FFmpeg isolation and scratch storage

Repository-side process supervision and CI cgroup-v2 CPU/memory/PID tests are implemented. Private Attempt and session scratch roots provide ownership boundaries for the migrated paths. PR #479 also persists the incremental-ingestion finalizer's host worker ID and Linux boot ID under its fenced lease, clearing both on release/completion; PR #482 persists scratch root/child device+inode and owner-fenced cleanup outcomes only when a non-empty explicit `WORKFLOW_INGESTION_SCRATCH_ROOT`, known worker/boot identity, and readable finalizer PID/start-ticks/PID-namespace identity are all available; otherwise scratch may be created without an `INGESTION` ownership row. Current `finalize()` now proves the prior process terminal before expired-lease takeover and reconciles already-published source objects before Artifact completion (PR #487, merged). PR #488 for #485 is merged at `e1a70323a5029856d3d4ca5294ea2cabcae25367`; exact-head Quality gates and Dependency Review passed. Actual owning-host acceptance remains outstanding, and the ingestion reaper remains disabled by default.

The following remain incomplete:

- deployed worker delegated-cgroup acceptance ([#369](https://github.com/mojtaba-arvin/video-service/issues/369));
- filesystem-boundary byte quota enforcement and current/high-water allocated-byte accounting ([#72](https://github.com/mojtaba-arvin/video-service/issues/72)); actual owning-host acceptance for Attempt and Ingestion reapers ([#470](https://github.com/mojtaba-arvin/video-service/issues/470), [#72](https://github.com/mojtaba-arvin/video-service/issues/72)); and the live mixed-version legacy Celery drain/rollback rehearsal plus shared-root/Compose-mount retirement ([#469](https://github.com/mojtaba-arvin/video-service/issues/469)). Repository-owned legacy task-path migration is merged; it is not an outstanding implementation item.

**cgroup v2 is not a disk quota.** Point-in-time allocated-byte observation is not continuous accounting or enforcement. Do not enable a hard disk limit or claim disk isolation from these primitives.

### Security and external integration

- Production OIDC issuer/audience/JWKS and tenant quota-policy provisioning remain part of [#73](https://github.com/mojtaba-arvin/video-service/issues/73).
- Sender-side webhook signing/retry does not prove receiver-side replay suppression; atomic Delivery-ID deduplication remains tracked in [#315](https://github.com/mojtaba-arvin/video-service/issues/315).
- Product/legal retention and deletion approval remains separate from code implementation ([#261](https://github.com/mojtaba-arvin/video-service/issues/261)).

### Cost, edge, and QoE

- Codec tooling and a licensed Sintel pilot exist, but a single-source pilot is not representative codec/GPU/provider-cost acceptance ([#75](https://github.com/mojtaba-arvin/video-service/issues/75), [#262](https://github.com/mojtaba-arvin/video-service/issues/262)).
- The ingestion benchmark runner merged in PR [#562](https://github.com/mojtaba-arvin/video-service/pull/562) at `978ee3c0192e584c20b0aebd30b8e031505253c7`. Exact-head regression (Python 3.12 and Python 3.9), PostgreSQL/S3-compatible ingestion acceptance, full migration chain, durable repository tests, documentation links, Quality gates and Dependency Review passed in [#50468734559](https://github.com/mojtaba-arvin/video-service/actions/runs/50468734559) and [#50468734555](https://github.com/mojtaba-arvin/video-service/actions/runs/50468734555). PR #575 adds 50 ms per-trial sampled process RSS and p50/p95 peak summaries; exact-head regression passed in [#50592428772](https://github.com/mojtaba-arvin/video-service/actions/runs/50592428772). PR #574 adds shared PostgreSQL admission ceilings; PR #577 adds the durable queue/cursor/fencing schema. PR #579 is merged; PR #581 is the telemetry/multiprocess increment awaiting a safe base update and fresh exact-head checks. #580 owns sustained independent-process/multi-replica fairness, lease renewal, worker-death and unreachable-host recovery; PR #588 implements #582's audited cross-host fencing, but CI/merge and independent exact-host-termination evidence acceptance remain open. No runtime rollout is enabled. The benchmark remains a single-process/threaded harness; sampled RSS is not a kernel high-water mark, and approved ingestion corpus, multi-process fairness, scratch peak, queue wait, network egress and provider billing remain open.
- The edge preprocessing pilot demonstrates harness behavior on a same-host CI runner, not dedicated edge hardware or real-network economics ([#83](https://github.com/mojtaba-arvin/video-service/issues/83), [#309](https://github.com/mojtaba-arvin/video-service/issues/309)).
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
- **Attempt/Ingestion scratch (#470/#72):** Attempt scratch ownership/reaper and Ingestion scratch ownership/reaper implementations are merged (including PRs #467, #482, #487 and #488). Both reapers remain disabled pending owning-host acceptance. The hard filesystem-boundary quota backend and persisted current/high-water allocated-byte accounting remain unimplemented until actual worker mount, filesystem, quota and service-account privilege evidence is available.
- **Ingestion benchmark (#301):** PR [#562](https://github.com/mojtaba-arvin/video-service/pull/562) merged at `978ee3c0192e584c20b0aebd30b8e031505253c7`. The rights-gated operator runner compares whole-file upload with incremental ingestion; verifies source length/hash and ffprobe container/duration; rejects sources above the single-PutObject ceiling; checks PostgreSQL mapped columns including migration-0030 process identity; and measures byte-contract prefix time, final Artifact validation, CPU, explicit backpressure retry accounting, logical object bytes and p50/p95. Exact-head Python 3.12/Python 3.9 regression, PostgreSQL/S3-compatible ingestion acceptance, full migration chain, durable repository tests, documentation links, Quality gates and Dependency Review passed in [#50468734559](https://github.com/mojtaba-arvin/video-service/actions/runs/50468734559) and [#50468734555](https://github.com/mojtaba-arvin/video-service/actions/runs/50468734555). It is one process with bounded threads; it does not measure multi-process fairness, per-trial peak RSS, scratch peak, queue wait, network egress or provider billing. The separately approved ingestion corpus under #262 is still required; do not use the codec Sintel manifest as ingestion evidence.
- **Codec evidence (#75/#262):** two licensed Sintel matched-VMAF runs have identical configuration/environment fingerprints and verified artifacts. They establish repeatability for one CPU/software-encoder animation source only, not representative codec/player/GPU/provider-cost acceptance.

No CI result is treated as owning-host or deployed-staging acceptance. Keep durable dispatch, cgroup-v2 enforcement, both scratch reapers, disk enforcement and production codec-default changes disabled until their independent gates pass.