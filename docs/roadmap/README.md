# Outcome backlog and delivery strategy

> **Current repository governance (2026-12-20):** `main` is the GitHub default and the only supported PR/CI integration branch, currently at `748aed3170b1e77ef850c0cfb6d6f6aeb1f84a85`. PR [#579](https://github.com/mojtaba-arvin/video-service/pull/579) merged normally at `b7ebc71deea2f2d8513f3c6f580d6308200126e7`; PR [#584](https://github.com/mojtaba-arvin/video-service/pull/584) merged normally at the current `main` SHA and aligned GH-005 routing with the pinned Gateway contract. Both merged source refs were automatically deleted. The complete live branch inventory contains protected `main` plus three non-default refs (`feat/issue-569-upload-admission-runtime-v2`, the PR #581 telemetry branch, and `work/issue-580-execution`); the complete open-PR inventory contains [#581](https://github.com/mojtaba-arvin/video-service/pull/581) and [#585](https://github.com/mojtaba-arvin/video-service/pull/585), this status-reconciliation PR. The old `feat/issue-569-upload-admission-runtime-v2` ref is superseded; its used implementation/test work is preserved in merged PR #579 and its guarded GH-005 retirement is pending Gateway request [#10297](https://github.com/mojtaba-arvin/github-agent-gateway/issues/10297), not yet claimed as deleted. PR #581 remains at head `45cfe83b28e535b3eee82197b17af15a29b4a5c7`; its exact-head Quality gates [#50628484253](https://github.com/mojtaba-arvin/video-service/actions/runs/50628484253) and Dependency Review [#50628484231](https://github.com/mojtaba-arvin/video-service/actions/runs/50628484231) passed, but the branch must be updated against the new base and revalidated. Gateway GH-020 request [#10294](https://github.com/mojtaba-arvin/github-agent-gateway/issues/10294) is queued; no merge is claimed. Keep upload-admission and reaper flags disabled until #580, #582, #301, and owning-host acceptance are complete.

This document is a **live backlog of product outcomes**, not a mandatory phase sequence. The outcome areas are related but independently valuable; work is selected by current risk, value, dependency, and available evidence.

The delivery sequence, release gates, parallel workstreams, product metrics, and
go/no-go decisions are maintained in the
[Product execution plan](../product/EXECUTION_PLAN.md). This roadmap remains
the issue-level outcome index and current implementation status.

## Current execution status — 2026-12-20

- **Branch lifecycle:** live inventory is complete (four refs: protected `main`, the telemetry branch for PR #581, the superseded runtime-v2 branch, and `work/issue-580-execution`); open-PR inventory is complete (PRs #581 and #585, with #585 carrying this reconciliation). PR #579 merged at `b7ebc71` and PR #584 merged at `748aed3`; both source refs auto-deleted. The runtime-v2 branch's unique safety test and implementation were ported into #579; GH-005 deletion request #10297 is pending terminal result and ref read-back. PR #581 is not mergeable until its branch is updated from the merged main baseline; GH-020 request #10294 is queued.
- **Durable fair upload admission (#569):** PR #579's bounded PostgreSQL queue, tenant-head round-robin, durable active counts, fencing identity, and owner-local reconciliation are merged. The feature remains disabled by default. PR #581 owns bounded-cardinality telemetry and sustained independent-process/multi-replica fairness; exact-head CI passed before the required base update, so all checks must be rerun after update. #580 still owns multi-worker recovery and acceptance; #582 owns audited cross-host host-epoch fencing. #301 still owns representative corpus and operational measurement evidence.
- **Cross-host recovery (#582):** no authoritative host-termination provider is identified in repository configuration. A read-only connected Railway workspace check found no service/project mapped to this repository; this does not establish that Railway is unused elsewhere. Continue repository-owned fencing work, but never reclaim a remote reservation from lease or heartbeat expiry alone. Production reclaim remains gated on a deployment control plane that can prove the exact host boot epoch was terminated or isolated.
- **GH-005 routing (#583):** PR #584 merged the corrected pinned-Gateway request contract. The exact-head Quality gates passed in [run #50638391321](https://github.com/mojtaba-arvin/video-service/actions/runs/50638391321).


## Historical execution status — 2026-12-19

- **Branch lifecycle (post-PR #565 base `3304d9e69f45bd8a28f4f47f7a854e6162825f33`, 2026-12-19): GitHub's live branch inventory contains only protected `main`; PRs [#563](https://github.com/mojtaba-arvin/video-service/pull/563) and [#565](https://github.com/mojtaba-arvin/video-service/pull/565) merged through the normal PR path and their `work/issue-301-execution` head was automatically deleted after each merge. The open-PR inventory is empty; no non-default branch remains to merge or delete. Keep `main` protected and use `work/issue-N-execution` plus normal PR/CI for new work. PR #565 exact-head Quality gates [#50477240576](https://github.com/mojtaba-arvin/video-service/actions/runs/50477240576) and Dependency Review [#50477240397](https://github.com/mojtaba-arvin/video-service/actions/runs/50477240397) passed.
- **Legacy task scratch — PR #520, #526, #536, #538, #540, #543, #552, #554, and #558 merged:** initial input executions and private source locators are registered before legacy Celery dispatch; scratch-mode `check_input_key`/`download_input` receive opaque execution IDs rather than raw source keys; worker-local consumer handoff, immutable-content verification, and retryable parent ownership are merged at `70c7dd4`. PR #526 merged at `c7bff4a857b1538f575423deb269c3e93c97353f` and wires the complete output-consumer set and worker-owned handoffs into playlist, thumbnail, and watermark tasks. It persists each task result and exact consumer bindings in a separate PostgreSQL replay table (task-ID SHA-256, result SHA-256, 1 MiB cap, seven-day TTL for terminal bindings; pending consumers retain replay proof with a rolling 24-hour extension). Child executions reach terminal `COMPLETE` through `PROCESSING_COMPLETE`; Celery backend `SUCCESS` is persisted before the success-return hook finalizes the parent consumer. Redelivery uses lease/process-identity fencing, and output tasks use late acknowledgement with reject-on-worker-loss. Exact-head CI run [#50222770303](https://github.com/mojtaba-arvin/video-service/actions/runs/50222770303) and post-merge full validation [#50223331155](https://github.com/mojtaba-arvin/video-service/actions/runs/50223331155) passed. Issues #505 and #506 are closed. PR #536 merged at `9fb2928be95378f75183a9e21860af3c7f7ffe22` and fences legacy input/output cleanup to direct children of configured roots, rejects unexpected prefixes and symlinked paths, and adds regression tests. PR #538 adds path-traversal, symlink-root, and foreign worker/boot quarantine coverage; repository-level source-reference resolution is lease-fenced and digest-bound. PR #540 merged at `07a151d64fec0194d23194c429eabb7b440628c1` and tests the flag-off fallback for input validation, download, and funnel stages; exact-head CI [#50257441146](https://github.com/mojtaba-arvin/video-service/actions/runs/50257441146) passed. PR #552 adds a shared output-consumer mixin regression for the default-off fallback; exact-head CI [#50322546809](https://github.com/mojtaba-arvin/video-service/actions/runs/50322546809) passed Python 3.9/3.12 and PostgreSQL durable-workflow tests. PR #554 keeps already-queued input and output tasks on the scratch-owned path when their opaque execution metadata is present, even after the global flag is disabled; new dispatch remains flag-gated. Exact-head CI [#50325052474](https://github.com/mojtaba-arvin/video-service/actions/runs/50325052474) passed Python 3.9/3.12 and PostgreSQL durable-workflow tests. PR #558 merged at `0e2614bd21156f21771e53a9e8d513f37c6f5eae`; it gates playlist, thumbnail, and watermark legacy consumer keys on `WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED`, so the default-off Celery path cannot enter the scratch handoff with only a consumer key. The E2E fixture explicitly verifies default-off behavior and task-graph tests cover both flag states. Exact-head full CI [#50360435893](https://github.com/mojtaba-arvin/video-service/actions/runs/50360435893) passed all 15 jobs, including Python 3.9/3.12 VOD, real Redis/Celery recovery, PostgreSQL, container, Compose, cgroup-v2, JIT CMAF, and AWS-free dispatch acceptance. The PR branch was automatically deleted; both scratch flags remain default-off. This remains repository-level validation, not a live mixed-version owning-host rehearsal. PR #543 merged at `7bb7288fbeeca985b2642d8b7b6045ff1d2a2f77` and rejects traversal, absolute, drive-qualified, and nested request IDs for both legacy roots; exact-head CI [#50258365482](https://github.com/mojtaba-arvin/video-service/actions/runs/50258365482) passed Python 3.9/3.12 and PostgreSQL durable repository tests. Parent #469 remains open for owning-host reaper acceptance, in-flight task reconciliation during migration/rollback, and final shared-root retirement. `WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED` remains default-off.
- **Remaining scratch gates:** controlled retirement of shared `TMP_DOWNLOADED_DIR`/`TMP_PROCESSED_DIR` roots and Compose mounts after every live call site migrates; owning-host reaper safety; and owning-host reaper acceptance and a live mixed-version in-flight task drain/rollback rehearsal. PR #540 adds input-stage flag-off rollback coverage for `check_input_key`, `download_input`, and `inputs_funnel`; PR #552 adds the default-off legacy output fallback; PR #554 proves queued input/output messages with durable execution IDs continue through the scratch-owned path after flag rollback. Code-level symlink/path traversal/inode-mismatch/foreign-owner quarantine and secure source-reference resolution are covered by PR #536/#538 and PostgreSQL tests; request-ID traversal/absolute/drive/nested-path rejection for both legacy roots is covered by PR #543 under [#469](https://github.com/mojtaba-arvin/video-service/issues/469). Issue #506 is closed after the full output-consumer acceptance matrix passed. The former #527 Gateway-permission dependency is historical: all five terminal refs were retired, and the live inventory now contains only protected `main`. Verify the code-level path-safety/quarantine and secure source-reference behavior on the owning host, complete owning-host reaper validation and mixed-version migration/rollback rehearsal beyond repository-level tests, and then retire legacy roots/mounts as the final gate. Keep both flags disabled until all parent gates, including that final retirement, pass.
- **Resource isolation (#72/#369/#470):** CPU/memory/PID controls and the Attempt/ingestion reaper implementations are merged, but all enforcement flags remain off. Hard per-Attempt filesystem byte quotas require verified worker mount/quota capability; delegated cgroup-v2 and both reapers require actual worker-host acceptance. Legacy Celery shared-root retirement remains under #469. Do not select a quota backend or enable cleanup from CI-only evidence.
- **Durable dispatch:** implementation issue #71 is closed and the post-merge full CI run [#50223331155](https://github.com/mojtaba-arvin/video-service/actions/runs/50223331155) passed real Redis/Celery recovery, process-kill/restart, PostgreSQL, S3/KMS, and full VOD checks. Production/staging KMS/STS/IAM, deployed broker redelivery, monitoring, legacy Job reconciliation, and rollback remain under #212/#214/#215/#238. `WORKFLOW_DURABLE_DISPATCH_ENABLED` remains false.
- **Security (#73):** repository foundations are merged; production issuer/audience/JWKS/key rotation, named operator scope, active-tenant/legacy-Job reconciliation, and receiver-side atomic Delivery-ID deduplication (#315, in the receiving service) remain open. No production identity or tenant policy is inferred.
- **Release engineering (#430):** Product version `0.1.0` is now released as Git tag and published GitHub Release [`v0.1.0`](https://github.com/mojtaba-arvin/video-service/releases/tag/v0.1.0), targeting exact source commit `d72cbc1b63df057fc55497ff0e35daa8bf451ad7`. Main CI run [#50275218721](https://github.com/mojtaba-arvin/video-service/actions/runs/50275218721) and release workflow [#50279024707](https://github.com/mojtaba-arvin/video-service/actions/runs/50279024707) both completed successfully. The release workflow built and smoke-tested the image, pushed `ghcr.io/mojtaba-arvin/video-service:v0.1.0` and `:sha-d72cbc1b63df057fc55497ff0e35daa8bf451ad7`, pulled and smoke-tested the registry digest `sha256:513b52dbe534985fc69408f4cd25b34767ef3b507dc8737c1a7edd731d5c129b`, generated signed Build Provenance, independently verified the attestation, and attached `release-manifest.json` to the published GitHub Release. Package visibility/anonymous pull access and retention policy still require independent read-back; do not infer public visibility from authenticated workflow success. Deployment remains separate and must pin the digest, not a mutable tag.
- **Incremental ingestion and codec evidence (#301/#75/#569):** PR #562 provides the rights-gated whole-file versus incremental benchmark runner; PR #565 adds worker restart/replay, cancellation, transient-store retry, and ownership-checked compensation evidence. PR #574 merged shared PostgreSQL hard ceilings with a dedicated `NullPool` and bounded connection timeout (exact-head run [#50591675446](https://github.com/mojtaba-arvin/video-service/actions/runs/50591675446)); PR #575 merged 50 ms sampled per-trial RSS with p50/p95 summaries (exact-head [#50592428772](https://github.com/mojtaba-arvin/video-service/actions/runs/50592428772), post-merge [#50592915265](https://github.com/mojtaba-arvin/video-service/actions/runs/50592915265)); PR #577 merged schema-only durable queue/cursor/fencing tables (exact-head [#50593704485](https://github.com/mojtaba-arvin/video-service/actions/runs/50593704485)). PR #579 is the first runtime fair-admission increment, currently open for review: bounded durable queue, one head per tenant, global/per-tenant active counts, pre-upload URI reservation, process/boot/PID fencing, and on-demand host-local reconciliation. It remains disabled by default; it does not yet satisfy sustained multi-process fairness, telemetry, periodic lease renewal, or permanently unreachable host recovery. Follow-up #580 owns those acceptance gates. #301 still requires approved ingestion corpus (#262), interruption/resume, provider-specific degradation, scratch peak, queue/egress/provider-billing evidence. RSS is sampled, not instantaneous kernel high-water memory. Whole-file VOD remains the correctness baseline; the Sintel codec pilot is not ingestion evidence.
- **Retention and edge/cloud (#261/#83):** customer/legal retention, deletion, and legal-hold policy remains unapproved; no deletion automation is enabled. Edge/cloud remains research-only until a real workload demonstrates measurable benefit.
- **Completed portfolio slices:** #505/#506, #71, #74, #76, #79, #80, #81, #82, and #306 are closed. Their merged outcomes remain in the historical tables below; do not re-list them as open execution items.

The dated implementation tables and branch inventories below are historical snapshots; this section is the current execution readout.

## Strategic-goal alignment (2026-12-16)

The six ratings are engineering estimates on a 0–5 maturity scale based on
merged code and verified CI evidence. They are not delivery percentages or
production-readiness claims.

| Goal | Maturity | Verified implementation | Remaining distance |
|---|---:|---|---|
| 1. AI-native long-running orchestration | 2.5/5 | PostgreSQL Job/Workflow/Stage/Attempt/Artifact/Event state; typed internal operations; async VOD and durable publication; reusable versioned creative-definition contract (PR #153); provider-neutral workload classification (PR #152) | Durable dispatch outbox, Attempt leases/recovery, cancellation suppression, capacity reservations and tenant-head fairness, artifact handoff, and authenticated termination receipts are merged (PRs #151, #316, #334, #335, #339, #422); the feature flag remains off pending staging acceptance, legacy Job reconciliation, live KMS/STS/IAM verification, and monitoring/rollback evidence. Persisted definition registry, project/scene/character continuity, incremental input/output and resumable creative runs remain open |
| 2. Cost intelligence | 2/5 | Merged: per-attempt CPU/time/memory/bytes, immutable price-card ID/version/rate snapshots, component coverage, partial spend for failed/retryable/cancelled attempts, explicit worker-loss gaps, RUNIT fallback and matched-VMAF H.264/HEVC/AV1 benchmark harness (PR #93); direct process-group CPU/RSS/duration samples for Watermark (PR #95); public gRPC report coverage fields (PR #96). The licensed Sintel pilot has two artifact-verified runs (#49057303248 and #50228642560) with identical configuration and environment fingerprints and 21 checksummed raw observations per run. This confirms repeatability for one 52.25-second 1080p animation source only; it is not a representative corpus or provider-cost reconciliation. No production codec default or cost-saving claim is derived from the harness alone | Run the harness on licensed representative media; meter GPU/egress/retention/idle resources; reconcile to provider invoices; then implement cost-aware admission/scheduling and Spot economics |
| 3. Edge–cloud collaboration | 0.5/5 | Research and target architecture only | Real workload baseline, edge preprocessing prototype, secure leases, cloud fallback and measured benefit |
| 4. Portable MCP server | 3/5 | Typed MCP server and operations are implemented; shared submit/status/cancel services, scoped authorization and bounded tool schemas are merged (PR #276/#316/#335/#334) | Real MCP client contract tests, production OIDC/JWKS and tenant-policy provisioning, then staging exposure through #212/#214/#215/#238 |
| 5. Observability and QoE | 2.5/5 | Merged manifest-bound playback sessions, idempotent player events, queryable QoE report and public gRPC cost-coverage fields (PR #96), plus the provider-neutral CDN delivery event contract and normalized persistence/query path (ADR 0021); provider source integration remains deferred | Player client/SDK, CDN adapter, delivery correlation, query/aggregation APIs, cohorts and percentiles |
| 6. FFmpeg scale and isolation | 2/5 | Package validation/publication safety; bounded process-tree cancellation/deadlines, direct process-group metering, Attempt-scoped cgroup v2 CPU/memory integration, private Attempt scratch roots for durable input/media/publication paths and artifact-store staging, read-only worker mount diagnostics, and private session-owned incremental-ingestion assembly scratch, generic scratch ownership ledger and first host-local Attempt reaper (PR #467 merged; reaper remains disabled by default); PR #479 persists the ingestion finalizer's worker and boot identity; PR #482 registers `INGESTION` scratch ownership before child creation only when a non-empty explicit root and known worker/boot identity are configured, and persists root/child device+inode plus owner-fenced cleanup outcomes; otherwise no ownership row is registered. PR #487 merged process-aware finalizer recovery and object reconciliation, closing #483; PR #488 merged the separate ingestion-aware reaper for #485 at `e1a70323a5029856d3d4ca5294ea2cabcae25367`; exact-head Quality gates and Dependency Review passed | Hard filesystem-boundary byte quota and current/high-water accounting, actual owning-host acceptance for the separate host-local ingestion reaper, with explicit registration prerequisites for scratch-using deployments, remaining legacy Celery scratch migration, deployed worker filesystem/cgroup acceptance, and production activation remain open |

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
below reflects evidence on `develop` as of 2026-12-14, including PR #300
(incremental-ingestion foundation), PR #160 (migration downgrade data-loss
guards), and the Attempt scratch isolation increments in PR #435, #440 and
#442. Open PR work is not counted as merged.

| Priority | Outcome lane | Verified state | Next acceptance evidence |
|---|---|---|---|
| P0 | Engineering foundation | **Partial** — pinned CI actions, Python 3.9/3.12 regression lanes, synthetic VOD fixtures, Dependency Review, Dependabot, agent guidance and stable aggregate `Quality gates` check (PR #88). Active `Protect main and develop` requires PRs, strict `Quality gates`, review-thread resolution, deletion/non-fast-forward protection and no bypass actors | Verify the exact required check on a PR targeting `main`; keep it green |
| P0 | Configuration and repository hygiene | **Done** — settings regressions and safe environment template/ignore checks (PR #55/#56) | Confirm historic development broker credentials are no longer accepted by any shared service |
| P0 | Thumbnail correctness | **Done** — actual FFmpeg render plus FFprobe checks before completion (PR #57/#59) | Add failure/cancellation coverage to the complete workflow |
| P0 | HLS/DASH correctness and publication | **Done** — package graph validation, expected rendition checks, bounded metadata probing, storage readback and manifest-last publication (PR #62/#64) | Add adversarial tests for cleanup/partial failure as the package contract evolves |
| P0 | Durable orchestration | **Foundation merged (PR #100/#104/#106/#151/#153)** — Job/Workflow/immutable plan/version/fingerprint/Stage projections/events, transactional outbox, durable node claims/leases, recovery and artifact handoff are in `develop`. Capacity-deferred wake-up reconciliation and per-host termination-receipt supervision merged in PR #422 (`c7b880d`); #338, #375, and #426 are closed. `WORKFLOW_DURABLE_DISPATCH_ENABLED` remains false | Verify deployed broker redelivery/worker-loss recovery, reconcile legacy Jobs and validate live KMS/STS/IAM; keep the feature flag false until #212/#214/#215/#238 staging gates pass |
| P0 | End-to-end VOD reliability | **Partial** — deterministic gRPC → Celery → FFmpeg → storage integration and Redis/Celery recovery tests are merged (PR #151/#157); deployed broker redelivery, live worker-loss topology and staging cutover acceptance remain unverified | Verify deployed broker redelivery and worker-loss recovery, including non-zero FFmpeg exit, retry, cancellation and watermark output |
| P0 | FFmpeg execution isolation | **Partial — PR #87/#92/#95/#156/#159/#168/#171/#435/#440/#442/#467/#479/#487 merged** — Attempt-scoped CPU/memory limits and atomic PID admission via `clone3(CLONE_INTO_CGROUP)`; private Attempt scratch for durable input/media/publication and artifact-store staging; read-only worker mount diagnostics; generic scratch ownership ledger and host-local Attempt reaper behind a disabled flag; PR #479 persists finalizer worker/boot identity; PR #487 adds process PID/start-ticks/PID-namespace proof, safe expired-lease takeover, cancellation arbitration, and immutable source-object reconciliation. PR #488 merged the separate host-local Ingestion reaper for #485 at `e1a70323a5029856d3d4ca5294ea2cabcae25367`; exact-head Quality gates and Dependency Review passed. Both reapers and cgroup policy remain disabled pending owning-host acceptance | Finish deployed delegated-cgroup-v2 acceptance in #369, hard filesystem-boundary byte quotas/current/high-water accounting, actual owning-host acceptance for Attempt and Ingestion reapers, with explicit registration prerequisites for scratch-using deployments, remaining legacy Celery scratch paths, and rollback evidence; keep `ATTEMPT_CGROUP_V2_ENABLED=false` and disk enforcement disabled until operational acceptance |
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
| P1 | Incremental ingestion/output | **Foundation and downstream Stage activation merged (PR #300/#344); shared PostgreSQL hard ceilings (PR #574), sampled per-trial RSS (PR #575), and durable admission schema (PR #577) merged.** PR #579 is the first runtime fair-admission increment in review; the feature remains disabled by default. | Complete #580 telemetry, sustained independent-process fairness/starvation tests, periodic lease renewal and remote-host recovery; then complete #301/#262 approved-corpus, interruption/resume, scratch/queue/egress/provider-cost evidence. Keep whole-file VOD as correctness baseline and make no rollout or fairness-performance claim until these gates pass |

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
- PRs must target `main` and require green CI; do not target the deleted legacy `develop` ref or merge while checks are pending, failing, or absent.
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


## Execution refresh — 2026-12-14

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
- #369 requires actual deployed worker cgroup-v2 delegation and signed termination-receipt acceptance. #72 remains open: PR #467 adds the Attempt-only host-local scratch reaper behind a disabled flag; PR #487 completes process-aware Ingestion finalizer recovery and object reconciliation; PR #488 merged the separate Ingestion scratch reaper at `e1a70323a5029856d3d4ca5294ea2cabcae25367`; exact-head Quality gates and Dependency Review passed, and Issue #485 is closed. Hard filesystem-boundary quota enforcement, current/high-water accounting, legacy Celery scratch migration, and deployed-host acceptance remain incomplete. Keep `ATTEMPT_CGROUP_V2_ENABLED=false` and the Ingestion reaper flag disabled.
- #73 remains open for production OIDC/JWKS and tenant-policy provisioning/reconciliation; #315 requires receiver-side atomic Delivery-ID deduplication evidence.
- #261 requires product/legal/data-owner retention approval. #83/#309 do not yet prove separate edge hardware or real-network economics.
- PR #434 merged the canonical product-version sentinel, OCI labels, release-manifest schema/validation, and pull-request candidate-image checks at `12105620e17307e082edf0170f91099bac54f368`. Merged PR #531 (`0cdb72f71f78dfbc76bbbabf7dc1efe3ea6c5677`) selects GHCR and adds protected-source publish-once, digest-bound provenance and GitHub Release automation. This PR selects the first SemVer version (`0.1.0`) and awaits merge; first package publication, public-visibility read-back, digest/provenance verification and matching `v0.1.0` GitHub Release/tag remain open under #430.
- PR #437 merged the consumer Gateway pin/lock repair at `b415b6f4e1a58dbecacace67fa3915e1e5459f0c`; the repository now pins the reviewed Gateway GH-005 contract at `19c20055587afee0e006904f4a136afd73aba090` (`0.1.0-rc.2`).

### Historical branch snapshot

The 2026-12-13 branch inventory below is superseded by the verified 2026-12-14 merge and branch inventory in the final section of this document. It is not a current branch disposition.

## Live branch lifecycle and Issue #72 update — 2026-12-14 (verified snapshot 09:55 UTC)

- Protected default branch: `develop` at `6f67efa2ead2708e387c5511d7f5ee7f0f708f66`.
- [PR #435](https://github.com/mojtaba-arvin/video-service/pull/435) merged Attempt-scoped scratch ownership for durable workflow media/publication paths at `9435eb66c24fb2532cbeb5240a09909fbf532e84`; its source branch was automatically deleted.
- [PR #440](https://github.com/mojtaba-arvin/video-service/pull/440) merged the read-only worker mount diagnostic at `0896918abe5069faa6b14fe83d3ddc4241ba855c`; its source branch was automatically deleted. Exact-head Quality gates and Dependency Review passed, as did post-merge `develop` validation and AWS-free Compose acceptance.
- [PR #442](https://github.com/mojtaba-arvin/video-service/pull/442) merged at `6f67efa2ead2708e387c5511d7f5ee7f0f708f66`. It extends Attempt-scoped scratch to durable input reference/source/probe files and artifact-store upload staging; preserves scratch if FFprobe process-tree termination is unverified; and moves `ProcessTreeTerminationError` into a dependency-light module so storage imports do not require optional `psutil`. The CI path classifier now schedules both full runtime regression/PostgreSQL checks and AWS-free Compose acceptance for these paths. Its exact-head Quality gates [#49256950143](https://github.com/mojtaba-arvin/video-service/actions/runs/49256950143) and Dependency Review [#49256432389](https://github.com/mojtaba-arvin/video-service/actions/runs/49256432389) passed.
- PR #442's sealed AWS-free acceptance artifact [#16735234187](https://github.com/mojtaba-arvin/video-service/actions/runs/49256950143) reports `result=passed`, zero failed suites/commands, and 10 suites passed on each of Python 3.9 and 3.12. Its classification is explicitly `AWS_FREE_EPHEMERAL_INTEGRATION_NOT_STAGING`; it does not prove deployed staging/production topology, AWS IAM/STS/KMS/S3 identity, exactly-once delivery, or production readiness.
- Post-merge `develop` validation [#49258431348](https://github.com/mojtaba-arvin/video-service/actions/runs/49258431348): Python 3.9/3.12 regression, PostgreSQL durable-workflow, Linux cgroup-v2 kernel acceptance, gRPC/Celery/FFmpeg/storage on Python 3.12, and container build passed. The Python 3.9 gRPC/Celery/FFmpeg/storage lane was still in progress at this snapshot; do not claim full post-merge integration until it completes.
- [PR #441](https://github.com/mojtaba-arvin/video-service/pull/441) is the sole remaining open PR and carries this roadmap refresh. Its synchronized head at this snapshot was `8dfd30ba60864fc8c05bc3a736725a0ba0baeef1`; exact-head Quality gates [#49258738966](https://github.com/mojtaba-arvin/video-service/actions/runs/49258738966) and Dependency Review [#49258738969](https://github.com/mojtaba-arvin/video-service/actions/runs/49258738969) passed. This final documentation-only refresh commit is revalidated separately; no pre-refresh check is substituted for its exact head.
- Complete branch and open-PR inventory: page 1 returned 2 branches / 1 open PR; page 2 returned 0 for both. Exactly two refs exist: protected `develop` and the PR #441 documentation branch. The #435, #440, #442 and #443 implementation refs are verified absent after merge. No unrelated branch was deleted or rewritten.

### Issue #72 remaining work

- Collect redacted diagnostic output from the actual worker/container.
- Select and verify a filesystem-boundary quota backend from actual mount/filesystem/privilege evidence.
- Implement hard byte enforcement, typed quota-exceeded behavior, and current/high-water allocated-byte accounting.
- PR #467 adds Attempt scratch-root identity and safe host-local reaping behind a disabled flag; verify deployed worker acceptance before enabling it.
- Migrate remaining legacy Celery task scratch/download/processed paths where required.
- Complete process-aware recovery/reaping for interrupted `IncrementalIngestionService` finalization. PR #443 places assembly, chunk downloads and publication readback in private session scratch; PR #479 adds finalizer worker/boot identity; PR #482 persists root/child device+inode and owner-fenced cleanup when a non-empty explicit root and known worker/boot identity are configured. Without those prerequisites, no `INGESTION` ownership row is registered. PR #487 now requires process-terminal proof before expired-lease takeover, fences cancellation arbitration, and reconciles immutable published objects; Issue #483 is closed. PR #488 merged the separate host-local reaper for #485 at `e1a70323a5029856d3d4ca5294ea2cabcae25367`; exact-head Quality gates and Dependency Review passed. Actual owning-host acceptance remains before its independent flag may be enabled.
- Complete privileged Linux acceptance against the selected backend.

Keep `ATTEMPT_CGROUP_V2_ENABLED=false` and disk enforcement disabled until deployed-host acceptance passes. The diagnostic only narrows the backend candidate; it does not prove hard quota enforcement.


## 21. Session-owned ingestion scratch and current branch lifecycle (2026-12-14; live read-back)

**Merged:** PR [#443](https://github.com/mojtaba-arvin/video-service/pull/443) at `acf3d8e3e813949143689453aead541ec5017790`. Incremental-ingestion finalization now uses a separate session-owned scratch directory because ingestion sessions do not have a Workflow Attempt identity. The optional `WORKFLOW_INGESTION_SCRATCH_ROOT` must be absolute and pre-provisioned; root ancestry, ownership and permissions are validated; the generated directory is private and contained beneath the root; normal and publication-failure exits clean it. The directory prefix uses a short hash of the session identifier, not the caller-supplied ID.

This closes the missing *normal-lifecycle placement and cleanup* slice only. The scratch path is not persisted in PostgreSQL, and abrupt worker loss can still leave an orphan directory. No hard filesystem quota, current/high-water accounting, or deployed-host acceptance is implied.

**Historical branch snapshot:** an earlier post-PR-#443 read-back found only protected `develop` at `41b30f06ca6f716621dbe97c26bf0c2ce4451e4d`, with no open PRs. That snapshot is superseded by the current 2026-12-16 branch inventory and guarded-cleanup evidence in Section 22 below; it is not the present branch count.


## Local developer environment

The supported repository-local developer environment is the self-contained [Docker Compose profile](../local-development.md) defined in the root [compose.yaml](../../compose.yaml). It provisions PostgreSQL, Redis, RabbitMQ, S3Mock, and a local HTTPS OIDC issuer alongside the application. This improves reproducibility for development and repository-owned tests; it does not change production readiness, staging acceptance, or any of the six strategic-goal maturity ratings.

The local profile intentionally keeps durable dispatch and cgroup-v2 enforcement disabled. It is not evidence for production KMS/STS/IAM, deployed broker redelivery, deployed cgroup delegation, filesystem quotas, or real-world edge/codec economics.

## 22. Attempt scratch reaper and remaining Issue #72 scope — 2026-12-16

**Merged implementation:** PR [#467](https://github.com/mojtaba-arvin/video-service/pull/467) merged normally into protected `develop` at `d0e22dbcb5d5500673f5c550d7d8532e795f1e2e`. It adds the generalized scratch ownership ledger, legacy Attempt-table compatibility view/trigger, descriptor-relative no-follow path operations, and a host-local Attempt reaper. Cleanup requires terminal Attempt state, released lease fields, a matching cleaned process-scope record, and an authenticated termination receipt. Migration downgrade preserves Attempt-owned history and blocks only future ingestion-owned rows.

The reaper remains disabled by default. This merge does not enable cgroup policy, filesystem disk enforcement, or production activation. Exact-head Quality gates and Dependency Review passed for the merged PR head `984194edd76a7fa7efa560d8d767fa42211807d6`; optional benchmark, VOD E2E, container build, AWS-free dispatch, and privileged cgroup jobs were skipped by change classification and are not represented as passes.

**Implementation update — 2026-12-16:** The ingestion sequence includes PR #473 (`50d722d06400ab2e21be60ad2392ef5a866af0c8`, lease/migration 0028), PR #475 (`712a91db1d51f408ef49f8ead8f9e1308e1a5419`, legacy path validation), PR #479 (`8011aedebc8fe643ee828c69020779f2006b2f64`, worker/boot identity/migration 0029), and PR #482 (`013ddab5a40042e037a21d0a06d833302240991a`, conditional `INGESTION` scratch registration and root/child identity). Registration requires an explicit root, worker/boot identity, and readable finalizer PID/start-ticks/PID-namespace identity; otherwise scratch may exist without an ownership row. PR #487 merged at `c608fa49c404e0b1173b5ebbaa9054cc5877a13f`, completing process-terminal finalizer recovery, cancellation fencing, and immutable source-object reconciliation; Issue #483 is closed. PR #488 merged #485 at `e1a70323a5029856d3d4ca5294ea2cabcae25367`, adding the separate host-local Ingestion reaper, generic host identity independent of cgroup v2, bounded claims/retries/quarantine, process/root/child identity checks, tests, CLI, and runbook. Exact-head Quality gates [#49722528087](https://github.com/mojtaba-arvin/video-service/actions/runs/49722528087) and Dependency Review [#49722528141](https://github.com/mojtaba-arvin/video-service/actions/runs/49722528141) passed; Issue #485 is closed. No feature flag is enabled.

**Branch lifecycle:** PR #487 and #488 source branches were automatically deleted after merge. The superseded `work/issue-483-process-recovery` ref now returns 404 on exact Git ref lookup and is absent from the complete branch inventory. PR #489 merged the replacement ingestion documentation; its source ref was automatically deleted. PR #484 was closed as superseded, and `docs/issue-470-state-after-482` was deleted by Gateway GH-005 request [#7113](https://github.com/mojtaba-arvin/github-agent-gateway/issues/7113) under batch authorization [#7110](https://github.com/mojtaba-arvin/github-agent-gateway/issues/7110); Gateway verified the expected SHA/default SHA and exact ref read-back returned 404. PR #491 merged ADR 0022 and its source ref was automatically deleted. PR #490 was closed as superseded, and `docs/issue-469-legacy-task-scratch-contract` was deleted by Gateway GH-005 request [#7112](https://github.com/mojtaba-arvin/github-agent-gateway/issues/7112) under the same batch authorization; both changed files were byte-identical to merged `develop` before deletion, and exact ref read-back returned 404. PR #492 merged at `aa7b038e7d6976aed21b5ff7358487763217704e`; its `work/issue-469-execution` source branch was automatically deleted. PR #495 merged at `679852f3cbb7cff978da8cbe4aa07e086cfb862f`; its source branch was automatically deleted. Gateway GH-005 request [#7210](https://github.com/mojtaba-arvin/github-agent-gateway/issues/7210) deleted the superseded duplicate ref; exact-ref read-back returned 404 and the merge-base comparison showed ahead_by=0, behind_by=6, changed_path_count=0. The complete branch inventory now contains only protected `develop`. Gateway GH-022 target-App qualification is recorded in [issue #6909](https://github.com/mojtaba-arvin/github-agent-gateway/issues/6909). No archive tags, force-pushes, or protection bypasses were used.

### Issue #72 remaining work

Repository-owned implementation is split into:
- [#469](https://github.com/mojtaba-arvin/video-service/issues/469): PR #475 provides path-component fencing; PR #492 adds the durable legacy execution ledger and `LEGACY_TASK` scratch ownership; PRs #497–#502 add safe scratch/session primitives, S3 file-object streaming and lease heartbeats. PR #503 wires `download_input`, `analyze_input` and `inputs_funnel` behind the default-off `WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED` switch, including same-host handoff verification, cross-host input re-fetch, immutable SHA-256/size checks and opaque metadata propagation. PR #518 adds bounded consumer lookup and lease-fenced cooperative release. PR #520 merged the opaque input-dispatch and worker-owned handoff foundation at `70c7dd4eee1fd12dc3b6bffb7356a91f5045e946`. PR #526 merged the complete output-consumer fan-out and worker-owned handoff integration at `c7bff4a857b1538f575423deb269c3e93c97353f`; issues #505 and #506 are closed after full CI acceptance. Parent #469 remains open for owning-host reaper acceptance, path safety, secure source-reference resolution, and compatibility/rollback, followed by shared-root retirement as the final gate. Keep both scratch flags disabled until all parent gates pass; retire legacy roots/mounts only after the non-retirement prerequisites pass.
- [#470](https://github.com/mojtaba-arvin/video-service/issues/470): PR #473 provides the expiring token-hash-backed finalization lease; PR #477 provides ingestion-owned chunk/final-source S3 staging; PR #479 persists finalizer worker/boot identity; PR #482 registers `INGESTION` scratch ownership before child creation only when a non-empty explicit root, known worker/boot identity, and readable finalizer PID/start-ticks/PID-namespace identity are available; otherwise scratch may be created without an ownership row. Finalization-lease recovery has a separate prerequisite: on current `develop`, `ATTEMPT_CGROUP_V2_WORKER_ID` defaults empty, so a finalizer can acquire a lease without host/process identity; if it crashes, retry and cancellation cannot verify the prior process and must reject takeover. Configuring an ID later does not repair the stored lease identity. PR #488 introduces `WORKFLOW_HOST_WORKER_ID` independent of cgroup v2, but it must be set before new finalizers start and kept stable (use the old cgroup worker ID value during migration). PR #487 completed process-aware finalizer recovery, safe expired-lease takeover/cancellation arbitration, and immutable object/checksum reconciliation; Issue #483 is closed. PR #488 merged at `e1a70323a5029856d3d4ca5294ea2cabcae25367` from exact head `42ca7216f7ca5b1a011dbb3282ef850f5b4258e9`; exact-head Quality gates and Dependency Review passed. Remaining #470 acceptance is to verify the reaper on the actual owning worker host before enabling its independent flag. PR #443 provides private session-owned scratch placement and normal/failure cleanup.

External/deployed-host gates remain:
- Obtain redacted diagnostic output from the actual worker/container.
- Select and verify a filesystem-boundary quota backend from actual mount/filesystem/privilege evidence.
- Implement hard byte enforcement, typed quota-exceeded behavior, and current/high-water allocated-byte accounting only against the selected backend.
- Validate Attempt-owned orphan reaping on the actual deployed worker; CI evidence alone does not authorize enabling it.
- Complete privileged Linux acceptance against the selected backend and deployed cgroup-v2 supervisor boundary (#369).

Keep `ATTEMPT_CGROUP_V2_ENABLED=false`, `WORKFLOW_SCRATCH_REAPER_ENABLED=false`, durable dispatch disabled, and disk enforcement disabled until their independent staging/host acceptance gates pass. Read-only mount diagnostics and CI tests do not prove hard quota enforcement.


## 24. Ingestion scratch recovery implementation status (2026-12-16)

PR #487 completed process-aware finalizer recovery and closed Issue #483. PR #488 completed the separate Ingestion scratch reaper for #485 and merged at `e1a70323a5029856d3d4ca5294ea2cabcae25367`; exact-head Quality gates [#49722528087](https://github.com/mojtaba-arvin/video-service/actions/runs/49722528087) and Dependency Review [#49722528141](https://github.com/mojtaba-arvin/video-service/actions/runs/49722528141) passed. Issue #485 is closed. The reaper implementation is no longer an open code-delivery item.

Durable Ingestion scratch registration remains conditional on an explicit non-empty scratch root, known worker/boot identity, and readable finalizer process identity (PID, start ticks, and PID namespace). The separate Ingestion reaper flag remains disabled by default until actual owning-host acceptance. The remaining Issue #72 work is deployed-host validation for both reapers, filesystem-boundary quota selection/enforcement, current/high-water byte accounting, and privileged Linux acceptance. Issue #469 remains open for the live legacy Celery scratch migration. No production reaper or disk-enforcement flag is enabled.


## 25. Legacy Celery scratch execution implementation status (2026-12-16)

ADR 0022 is merged in PR #491. The first #469 runtime/schema foundation merged in PR #492 at `aa7b038e7d6976aed21b5ff7358487763217704e`. It adds the PostgreSQL execution ledger and `LEGACY_TASK` owner kind in the shared scratch ledger, idempotent Job/stage identity, process/host-bound lease transitions, immutable handoff metadata, scratch registration before child creation, inode activation, and PostgreSQL repository tests. PR #503 subsequently wired the legacy input download/analysis/funnel stages behind the default-off task flag. PR #518 merged at `0d770161678805f1cf027c972781c5500e7cf859` and adds the consumer-state lookup and cooperative retry-release primitive; this does not yet constitute output fan-out or consumer-owned task integration.

The host-local `LegacyTaskScratchReaper` merged in PR #495 at `679852f3cbb7cff978da8cbe4aa07e086cfb862f`. It adds terminal-execution-gated cleanup claims for `LEGACY_TASK` owners, host-scoped claims, bounded retry/quarantine, disabled-by-default settings, descriptor-relative no-follow deletion, exact PID/start-ticks checks, PostgreSQL/filesystem tests, and an operator runbook. Exact-head Quality gates, Dependency Review, PostgreSQL repository tests, Python 3.9/3.12 regression, documentation links and Local Docker Compose smoke passed.

Remaining #469 work is controlled shared-root/Compose-mount retirement after all live call sites migrate, owning-host reaper validation, path-safety/quarantine, secure source-reference resolution, and compatibility/migration rollback. The reaper remains disabled by default; no legacy roots or mounts are removed.


## 26. Licensed codec pilot evidence refresh (2026-12-18)

The post-AV1-decoder-fix licensed Sintel pilot completed successfully on merged source commit `068e2563e03cd284c4f3475b954c5208d0b999db`: [workflow #49057303248](https://github.com/mojtaba-arvin/video-service/actions/runs/49057303248). Immutable artifact `sintel-codec-pilot-49057303248-1` (ID `16654177276`, SHA-256 `264dcd16634a317ab42bf5e2ce02a7de0edffbc931a2611614295c33ffb3ede8`) contains raw JSONL, matched-VMAF report, toolchain fingerprints and checksums. The source is the Blender Foundation Sintel 1080p trailer under CC BY 3.0; source SHA-256 `771882048f062ab5668d34a2f1383a9d59b3bd87ee9247e5da6dd2d68f1f3236`; manifest SHA-256 `ab45908edf7c6f5b7db5096e4baea65a34131724e13a2b495a7d7f8610fd8a61`.

At target VMAF 93.0 with three selected-CRF repetitions, medians were:
- H.264/libx264: VMAF 93.013418, 23.711 s encode wall time, 86.65 CPU seconds, 9,764,666 output bytes.
- HEVC/libx265: VMAF 93.740070, 52.524 s, 198.27 CPU seconds, 5,782,525 bytes.
- AV1/libsvtav1: VMAF 93.207840, 150.372 s, 533.10 CPU seconds, 3,285,226 bytes.

For transparent normalized comparison only, the repository's `relative-resource-index-v1` rates (1.0/CPU-second, 0.25/GiB-second peak RSS, 0.01/output GiB) yield approximately 90.3926 RUNIT (H.264), 205.6467 RUNIT (HEVC), and 588.4351 RUNIT (AV1). Memory GiB-seconds are computed per repetition as peak RSS × that repetition's encode wall time, then the median of those products is used. RUNIT is not currency or provider billing. The run did not measure GPU, scratch peak, queue wait, network egress, storage retention billing, idle/control-plane resources, or invoice reconciliation. It is a single licensed animation source, not a representative multi-source catalogue or player/device compatibility matrix. Keep #75 and #262 open for those remaining dimensions; do not change production codec defaults or claim savings from this pilot.

**Repeatability rerun (2026-12-18):** the same source, configuration and environment were rerun on `main` at `2bcdba745c34b400cab76a0c8b1951fbb34328a8`: [workflow #50228642560](https://github.com/mojtaba-arvin/video-service/actions/runs/50228642560), artifact `sintel-codec-pilot-50228642560-1` (ID `17199735155`, ZIP SHA-256 `5120575fad20069f3556e5c5a6e18eadf93adfbd52af7ea78cacc817c63be91d`). All six internal SHA256SUMS entries match; all 21 raw observations are present; all three codecs reached VMAF 93.0. The configuration fingerprint is `3e98639bc975f364dabb838f87591ab52f4a67dff89389787686726d87b96c75` and the environment fingerprint is `a567e7cdc9a83a2fa033dfa213275b2e6b62a3018bdc0b1e85b40dd6a44aca9c`, identical to run #49057303248. Repeat-run medians:

| Codec | Median VMAF | Wall seconds | CPU seconds | Peak RSS bytes | Output bytes | RUNIT |
|---|---:|---:|---:|---:|---:|---:|
| H.264/libx264 | 93.017061 | 22.885 | 83.86 | 677,462,016 | 9,765,640 | 87.4710 |
| HEVC/libx265 | 93.740070 | 49.814 | 188.45 | 605,757,440 | 5,782,525 | 195.4792 |
| AV1/libsvtav1 | 93.207840 | 145.174 | 514.81 | 1,665,064,960 | 3,285,226 | 571.0908 |

RUNIT is recomputed from per-repetition CPU seconds, peak-RSS GiB-seconds and output GiB using the documented relative rates; it is not currency or provider billing. The repeated measurements support repeatability for this one CPU/software environment, not general codec rankings, player compatibility, production defaults, or savings.
