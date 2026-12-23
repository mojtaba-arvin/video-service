> **Authority and scope (2026-12-23):** This roadmap tracks the existing `video-service` Transcode Provider only. It is not the roadmap for the greenfield Video Intelligence Analysis Engine. [Engineering Decision Document v2](../architecture/video-intelligence-infrastructure-v2.md) governs the mandatory provider contract work in #613 and the cross-repository dependencies. [Video Intelligence Infrastructure](../architecture/video-intelligence-infrastructure.md) governs the Engine's technical design and P0–P5 sequence. Do not use the historical six provider outcomes below to replace, reorder, or reinterpret that sequence. Provider implementation facts remain valid only for this repository.

# Outcome backlog and delivery strategy

## Current published release — 2026-12-23

- **Stable release:** [v0.2.0](https://github.com/mojtaba-arvin/video-service/releases/tag/v0.2.0), published from protected-main source commit `44af097dbdd0f719b5f054c9333557801bfff2e7`.
- **Exact-source CI:** [run #51167680923](https://github.com/mojtaba-arvin/video-service/actions/runs/51167680923) passed Quality gates, including Python 3.9/3.12 gRPC/Celery/FFmpeg/storage, Redis/Celery worker recovery, PostgreSQL durable workflow/outbox, S3/KMS, cgroup-v2, and production container build/identity checks.
- **Release pipeline:** [run #51170532223](https://github.com/mojtaba-arvin/video-service/actions/runs/51170532223) succeeded. The same image passed pre-push smoke testing, registry publication, immutable-digest pull/smoke testing, signed Sigstore provenance generation and independent verification, release-manifest validation, and GitHub Release publication.
- **Published image:** `ghcr.io/mojtaba-arvin/video-service@sha256:963d599e569097eff1b753265009b6179d3e2dc53b5bf8dcc85e948d9e00a307`. The [release manifest](https://github.com/mojtaba-arvin/video-service/releases/download/v0.2.0/release-manifest.json) records the source, digest, and provenance identity.
- **Public availability:** [anonymous GHCR pull run #51172721882](https://github.com/mojtaba-arvin/video-service/actions/runs/51172721882) succeeded after removing GHCR credentials; it pulled the exact digest and verified OCI version `0.2.0` and source revision `44af097dbdd0f719b5f054c9333557801bfff2e7`. Public pull is verified for this digest.
- **Post-release workflow fix:** PR [#609](https://github.com/mojtaba-arvin/video-service/pull/609) added the Gateway request correlation input required by GH-001 and merged successfully. Its exact-head CI [#51171665337](https://github.com/mojtaba-arvin/video-service/actions/runs/51171665337) and Dependency Review [#51171665403](https://github.com/mojtaba-arvin/video-service/actions/runs/51171665403) passed. At the start of this reconciliation, protected `main` was `60a3621b3f8b489acc4db9b6aa48e91ee4d1a2f1`; the branch inventory contained only `main` and no PRs were open.
- **Retention:** no automated expiry/deletion is configured. Issue [#430](https://github.com/mojtaba-arvin/video-service/issues/430) was closed by the repository owner on 2026-12-22 without approving a time-based retention/legal-hold policy; preserve published version tags and digests.
- **Still independent of this release:** staging identity/KMS/monitoring/rollback, authoritative cross-host worker-death evidence, receiver-owned webhook deduplication, disk quotas/reaper activation, representative GPU/codec/corpus and edge hardware acceptance remain separate gates. The release does not enable disabled-by-default durable dispatch/admission/reapers or claim those deployments are accepted.

## Milestone alignment — 2026-12-23

The milestone lifecycle follows [Engineering Decision Document v2](../architecture/video-intelligence-infrastructure-v2.md). M2 remains active for the mandatory provider contract. M5–M7 are active provider production-readiness tracks, independent of the Analysis Engine roadmap. Their native GitHub milestones are #5, #6 and #7 respectively, and their Issue ranges (#622–#626, #627–#632 and #633–#634) were assigned and read back. This administrative work was completed with #637; milestone status does not imply implementation or deployment acceptance.

| Milestone | Status | Scope and current disposition |
|---|---|---|
| M1 — Operational VOD | Closed | Existing provider/VOD operational baseline. Preserve its accepted behavior; no new Analysis Engine responsibilities are added here. |
| M2 — Transcode Provider Adapter Contract | **Active** | Mandatory provider-side versioned gRPC contract and adapter. [Issue #613](https://github.com/mojtaba-arvin/video-service/issues/613) is the implementation task; [Issue #620](https://github.com/mojtaba-arvin/video-service/issues/620) tracks the boundary/documentation correction. |
| M3 — Cost & QoE Evidence | Closed | Historical research/evidence remains preserved; it is not the active provider implementation queue. |
| M4 — Delivery Extensions | Closed | Edge/JIT delivery extensions remain research/optional scope, not active execution work. |
| M5 — Provider Runtime Performance & Cost Baseline | Active — native GitHub milestone #5 | #622–#626; runtime qualification, verified capabilities, resource measurement, representative codec economics and artifact accounting. |
| M6 — Provider Production Reliability | Active — native GitHub milestone #6 | #627–#632; staging dispatch, deployed isolation, hard disk quotas, chaos, tenant load and saturation behavior. |
| M7 — Provider Observability & Alerting | Active — native GitHub milestone #7 | #633–#634; measured SLO/alert acceptance and end-to-end correlation. |

The Analysis Engine P0–P5 sequence is a separate roadmap and does not change these provider milestone states. Do not mark M2 complete until #613 and the explicit T1.7 smoke test #635 pass.

## Current execution status — 2026-12-23

## Active provider production-readiness backlog — 2026-12-23

The v2 boundary decision makes #613 mandatory provider-contract work; it does not mean that #613 is the only remaining provider production-readiness work. The following independent provider-owned work is now tracked:

### M5 — Provider Runtime Performance & Cost Baseline
- [#622](https://github.com/mojtaba-arvin/video-service/issues/622): qualify and pin the FFmpeg/runtime capability baseline.
- [#623](https://github.com/mojtaba-arvin/video-service/issues/623): probe and publish only verified encoder/hardware capabilities; feed #613 discovery.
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

The v0.2.0 release is complete and publicly pull-verified by immutable digest. It does not deliver the separate Engine or the mandatory provider adapter contract in #613. Keep #613 and #635 active in M2 until their acceptance criteria pass. The additional provider production-readiness backlog is #622–#634, grouped under M5–M7. #636 coordinates documentation and milestone administration. These tracks are independent of release publication; do not activate optional runtime paths based on a successful release alone. Issue #430 was closed by the repository owner on 2026-12-22. No time-based retention or legal-hold policy was approved; the conservative default remains no automated expiry/deletion and preservation of published version tags/digests. Any future time-based cleanup policy should be tracked in a new owner-approved issue.


## Historical live reconciliation — 2026-12-22

This is the final verified repository snapshot after PR #593 and its post-merge `main` validation.

- **Repository state:** protected default branch `main` is at `1d1c8523ebab483fee2c660771addd0b6087df53`. The current branch inventory contains only `main`; no open PRs remain. PR [#593](https://github.com/mojtaba-arvin/video-service/pull/593) merged the fairness/multi-worker recovery implementation; PRs [#604](https://github.com/mojtaba-arvin/video-service/pull/604) and [#605](https://github.com/mojtaba-arvin/video-service/pull/605) merged the Roadmap and execution-plan reconciliations. GitHub automatically removed all three merged PR branches, and the fresh branch read-back confirms only protected `main` remains. The open-Issue inventory contains 20 project Issues plus machine-maintained `bootstrap:state` Issue [#599](https://github.com/mojtaba-arvin/video-service/issues/599); #599 is not project backlog and must not be edited manually.
- **PR #593 verification:** exact-head run [#51093506548](https://github.com/mojtaba-arvin/video-service/actions/runs/51093506548) passed Quality gates. This includes PostgreSQL/S3 incremental-ingestion tests, durable workflow repository, transactional outbox, secret envelope, executor/artifact handoff, capacity reservation, Python 3.9/3.12 regression, documentation, commit identity/message and branch policies. All CodeRabbit review threads were resolved after the fixes passed exact-head CI.
- **Post-merge `main` verification:** run [#51094218984](https://github.com/mojtaba-arvin/video-service/actions/runs/51094218984) completed with Quality gates success. Both Python 3.9 and 3.12 gRPC/Celery/FFmpeg/storage lanes passed, including real Redis/Celery durable recovery, OS-process worker kill/restart, durable S3 publication/webhook retry and S3 artifact/KMS envelope contract tests. PostgreSQL durable repository, regression suite, Linux cgroup-v2 kernel acceptance, production container build, OCI source identity and documentation links also passed. AWS-free Docker Compose, Local Docker Compose smoke and synthetic JIT CMAF benchmark lanes were skipped, not passed.
- **Gateway correction:** the earlier statement that the target installation lacked `pull_requests:write` was incorrect and is superseded. Gateway GH-022 qualification [#12133](https://github.com/mojtaba-arvin/github-agent-gateway/issues/12133) verified `contents:write` and `pull_requests:write` for target installation `189590100`. The previous GH-020 attempt was rejected by the old target-base trusted-identity policy because trusted-base Gateway merge support was not yet present; it was not a missing-permission failure. With the current base policy and `allow-automation-commits` label, Gateway GH-020 [#12134](https://github.com/mojtaba-arvin/github-agent-gateway/issues/12134) and [#12146](https://github.com/mojtaba-arvin/github-agent-gateway/issues/12146) returned `status=ok`, `verified=true`, and exact branch read-back confirmed zero base lag. Gateway GH-022 [#12147](https://github.com/mojtaba-arvin/github-agent-gateway/issues/12147) also verified `actions:write` for workflow cancellation; no explicit cancellation was needed because obsolete runs were cancelled by the branch-update workflow.
- **Gateway lifecycle:** consumer lock remains Gateway `0.2.0` at immutable source `3a4c433942f0f35d253efb3114a7ec351d3f075b`; configured public Gateway is `mojtaba-arvin/github-agent-gateway`, App ID `6081322`, target installation `189590100`. GH-005 remains the required route for terminal branch deletion if a merged PR branch is not automatically removed. For this delivery, GitHub's delete-on-merge behavior removed the refs before a Gateway delete request was necessary; do not claim those deletions were performed by Gateway.
- **Codec and corpus evidence:** Issues #75 and #262 record two independently downloaded and validated Sintel pilot artifacts ([#49057303248](https://github.com/mojtaba-arvin/video-service/actions/runs/49057303248), [#50228642560](https://github.com/mojtaba-arvin/video-service/actions/runs/50228642560)); both have 21 observations, all six internal SHA256SUMS entries pass, and their configuration/environment fingerprints match. CC BY 3.0 rights are cleared for this single animation source only. This is not a representative multi-content catalogue, GPU measurement, player/device compatibility result, provider billing proof or ingestion-performance measurement. Issue #301 records Sintel only as a candidate input.
- **Remaining external/owner gates:** #582 needs authoritative owning-host reboot/termination and cross-host fencing evidence; #469/#470/#369 need deployed host, mixed-version or cgroup-v2 acceptance; #212/#214/#215/#238 need a provisioned Staging topology, approved identity/secrets, monitoring, external alert receiver and rollback evidence; #75/#262 need representative approved content classes, player/device compatibility and trustworthy GPU/hardware evidence; #301 needs same-input whole-file versus incremental-ingestion and first-useful-output measurements; #261/#430 need product/legal/retention-owner decisions; #315 needs receiver-owned deduplication evidence; #83/#309 need edge hardware/network acceptance. Repository CI does not substitute for these proofs.
- **Safety:** no production flag, default, branch protection, secret, release-retention setting or deployment resource was changed by this reconciliation. Durable admission/dispatch, reapers, cgroup-v2 enforcement, disk enforcement and codec defaults remain disabled until their independent acceptance gates pass.


> **Live repository governance (2026-12-22; runtime baseline before this documentation-only refresh):** protected `main` is at `ab58154b259852639ae03f4f805a082b1026de74`. The complete pre-refresh branch inventory contains exactly two refs: `main` and `test/issue-580-fairness-worker-death-recovery-mainline` at `24d7699a99e2fe7966db77f50474210e2fb31d43` (7 commits ahead / 5 behind `main`). The only pre-existing project PR is [#593](https://github.com/mojtaba-arvin/video-service/pull/593); this temporary documentation refresh uses `docs/issue-54-reconcile-live-execution-status` and references parent Issue [#54](https://github.com/mojtaba-arvin/video-service/issues/54). GitHub reports 23 open Issues, including the machine-maintained `bootstrap:state` index [#599](https://github.com/mojtaba-arvin/video-service/issues/599), which is not project work; 22 project Issues remain open. PR #593's exact-head workflow [#50817871030](https://github.com/mojtaba-arvin/video-service/actions/runs/50817871030) is on attempt 2: completed checks pass and its PostgreSQL/S3 acceptance step is running after attempt 1 reached the configured 30-minute job timeout. Do not merge until the head is synchronized non-destructively and exact-head required checks pass. The configured public Gateway is qualified for this target at immutable commit `3a4c433942f0f35d253efb3114a7ec351d3f075b` (Skill 0.2.0; App installation `189590100`; qualification [Gateway Issue #11838](https://github.com/mojtaba-arvin/github-agent-gateway/issues/11838)). GH-005 permissions are present (`contents:write`, `administration:read`, `pull_requests:read`, `issues:read`, `actions:read`); use Gateway for terminal branch deletion after content-preservation checks. GH-020 base synchronization requires `pull_requests:write` and the maintainer-only `allow-automation-commits` label; the installation currently has only `pull_requests:read`, and the label is absent on PR #593. Local policy prohibits per-PR Auto-merge.

This document is a **live backlog of product outcomes**, not a mandatory phase sequence. The outcome areas are related but independently valuable; work is selected by current risk, value, dependency, and available evidence.

The delivery sequence, release gates, parallel workstreams, product metrics, and
go/no-go decisions are maintained in the
[Product execution plan](../product/EXECUTION_PLAN.md). This roadmap remains
the issue-level outcome index and current implementation status.

## Historical execution status — 2026-12-22

- **Branch lifecycle and backlog:** The pre-refresh live inventory is protected `main` plus the single non-default project ref `test/issue-580-fairness-worker-death-recovery-mainline` (7 ahead / 5 behind); PR #593 is its only pre-existing project PR. The temporary docs branch `docs/issue-54-reconcile-live-execution-status` is linked to parent #54 and is not product work. The 23 open-Issue search includes the machine-maintained `bootstrap:state` index #599; exclude it from the project backlog (22 open project Issues). Never edit that state index manually.
- **Fair upload admission (#569/#580):** PR #579's runtime foundation and PR #581's bounded-cardinality telemetry/multiprocess burst fairness are merged. PR #588's audited exact-host-boot fencing and PR #589's narrow Gateway commit-identity contract are also merged. PR #593 adds sustained mixed-tenant arrivals, queued-worker death, reserved-worker death/recovery, database-session loss during object-store I/O, and renewal-versus-fence race coverage. Exact-head workflow [#50817871030](https://github.com/mojtaba-arvin/video-service/actions/runs/50817871030) is on attempt 2. Attempt 1 reached the 30-minute PostgreSQL/S3 job timeout after the last visible completed integration test `test_upload_admission_fairness_and_capacity_across_independent_processes`; attempt 2 is currently executing that acceptance step. Other completed checks pass; skipped environment-specific jobs are not passes. Keep upload admission disabled until exact-head CI and the independent #582/#301/#262/owning-host gates pass.
- **Cross-host recovery (#582):** the audited host-epoch fencing implementation is merged, but remote reclaim remains fail-closed until authoritative evidence proves the exact worker boot was terminated or isolated. Lease/heartbeat expiry alone is never proof of remote death.
- **Gateway and merge safety:** Gateway GH-022 returned `GATEWAY_INSTANCE_QUALIFIED` for this exact public target. Installation `189590100` has the GH-005 permission set, so terminal branch deletion can use the configured Gateway after merge and tree/read-back checks. GH-020 base update is not currently executable: the operation requires `pull_requests:write` (the installation has `pull_requests:read`) and PR #593 lacks the maintainer-only `allow-automation-commits` label. Do not bypass either control. Repository policy also prohibits Auto-merge; merge only through the normal protected PR path after exact-head checks and self-review.
- **Remaining product and acceptance gates:** #301/#262 require rights-approved representative ingestion media and interruption/resume, provider-degradation, scratch/queue/egress and billing evidence. #72 requires actual worker mount/filesystem/privilege evidence before choosing a hard-quota backend; #369 requires deployed cgroup-v2 acceptance; #469/#470 require owning-host reaper and mixed-version migration/rollback acceptance. #212/#214/#215/#238 retain staging broker, KMS/STS/IAM, monitoring and rollback gates. #73/#315 retain production identity/JWKS and receiver-side Delivery-ID deduplication. #261 and #430 retain owner/legal retention decisions (the v0.1.0 product release itself is published). #75 still needs representative codec/provider-cost evidence; #83/#309 remain research-only until a real workload demonstrates edge benefit. Keep all dispatch, reaper, cgroup and disk-enforcement flags disabled until their independent gates pass.

## Historical execution status — 2026-12-21

- **Branch lifecycle:** live inventory is protected `main` plus four non-default refs. `feat/issue-580-sustained-fairness-recovery` is identical to main (0 ahead / 0 behind) and has no unique work. `work/issue-580-execution` is the active test head for PR #590; `docs/roadmap-refresh-2026-12-21` is the documentation head for PR #591. Retain both until their exact-head required checks finish and each PR is merged or otherwise resolved. `work/issue-586-execution` is the closed, unmerged PR #587 head (40 ahead / 92 behind); its guarded identity-policy changes were superseded by merged PR #589. The exact branch inventory and open-PR inventory were read from GitHub on 2026-12-21. Issue #527 is reopened because Gateway installation permissions still prevent the authorized GH-005 cleanup route. No non-default ref is deleted until content preservation, linked-PR state, exact-SHA preflight, and Gateway terminal/read-back evidence are satisfied.
- **Durable fair upload admission (#569/#580):** PR #579 runtime and PR #581 telemetry/burst fairness are merged. PR #590 adds PostgreSQL integration coverage for sustained mixed-tenant arrivals across independent worker processes (three continuously backlogged tenants; tested maximum gap of two admissions) and process termination while holding a reservation. The test verifies lease expiry alone does not reclaim a live PID and that same-host/same-boot recovery occurs only after that PID becomes terminal. PR #590's earlier-head checks were superseded when its head advanced; current-head Quality gates and Dependency Review are pending and must pass on the exact head before merge. Remaining #580 gaps include worker death while queued, DB-session loss during in-flight object-store I/O, and lease-renewal races. Keep upload admission disabled by default.
- **Cross-host recovery (#582):** PR #588's audited host-boot fencing implementation is merged. Remote reclaim remains fail-closed until authoritative external evidence proves the exact worker boot was terminated or isolated; lease/heartbeat expiry alone is never proof. Production activation remains gated on owning-host acceptance.
- **Identity and Gateway operations:** PR #589 merged the narrowly scoped GH-020 identity contract. PR #587 is closed and unmerged; its branch is obsolete and contains no work to merge independently. GH-005 deletion cannot run until the Gateway App installation receives `contents:write`, `administration:read`, `pull_requests:read`, and `issues:read`; the current GH-022 attestation confirms these are absent. Issue #527 tracks the dependency and has been reopened.
- **Remaining product evidence:** #301 still requires representative approved ingestion corpus, interruption/resume, provider-specific degradation, scratch/queue/egress and billing evidence; #262 remains the source-specific rights/provenance gate. Keep all admission, reaper, durable-dispatch, and resource-enforcement flags disabled until their independent repository and deployment gates pass.

## Historical execution status — 2026-12-19

- **Branch lifecycle (post-PR #565 base `3304d9e69f45bd8a28f4f47f7a854e6162825f33`, 2026-12-19): GitHub's live branch inventory contains only protected `main`; PRs [#563](https://github.com/mojtaba-arvin/video-service/pull/563) and [#565](https://github.com/mojtaba-arvin/video-service/pull/565) merged through the normal PR path and their `work/issue-301-execution` head was automatically deleted after each merge. The open-PR inventory is empty; no non-default branch remains to merge or delete. Keep `main` protected and use `work/issue-N-execution` plus normal PR/CI for new work. PR #565 exact-head Quality gates [#50477240576](https://github.com/mojtaba-arvin/video-service/actions/runs/50477240576) and Dependency Review [#50477240397](https://github.com/mojtaba-arvin/video-service/actions/runs/50477240397) passed.
- **Legacy task scratch — PR #520, #526, #536, #538, #540, #543, #552, #554, and #558 merged:** initial input executions and private source locators are registered before legacy Celery dispatch; scratch-mode `check_input_key`/`download_input` receive opaque execution IDs rather than raw source keys; worker-local consumer handoff, immutable-content verification, and retryable parent ownership are merged at `70c7dd4`. PR #526 merged at `c7bff4a857b1538f575423deb269c3e93c97353f` and wires the complete output-consumer set and worker-owned handoffs into playlist, thumbnail, and watermark tasks. It persists each task result and exact consumer bindings in a separate PostgreSQL replay table (task-ID SHA-256, result SHA-256, 1 MiB cap, seven-day TTL for terminal bindings; pending consumers retain replay proof with a rolling 24-hour extension). Child executions reach terminal `COMPLETE` through `PROCESSING_COMPLETE`; Celery backend `SUCCESS` is persisted before the success-return hook finalizes the parent consumer. Redelivery uses lease/process-identity fencing, and output tasks use late acknowledgement with reject-on-worker-loss. Exact-head CI run [#50222770303](https://github.com/mojtaba-arvin/video-service/actions/runs/50222770303) and post-merge full validation [#50223331155](https://github.com/mojtaba-arvin/video-service/actions/runs/50223331155) passed. Issues #505 and #506 are closed. PR #536 merged at `9fb2928be95378f75183a9e21860af3c7f7ffe22` and fences legacy input/output cleanup to direct children of configured roots, rejects unexpected prefixes and symlinked paths, and adds regression tests. PR #538 adds path-traversal, symlink-root, and foreign worker/boot quarantine coverage; repository-level source-reference resolution is lease-fenced and digest-bound. PR #540 merged at `07a151d64fec0194d23194c429eabb7b440628c1` and tests the flag-off fallback for input validation, download, and funnel stages; exact-head CI [#50257441146](https://github.com/mojtaba-arvin/video-service/actions/runs/50257441146) passed. PR #552 adds a shared output-consumer mixin regression for the default-off fallback; exact-head CI [#50322546809](https://github.com/mojtaba-arvin/video-service/actions/runs/50322546809) passed Python 3.9/3.12 and PostgreSQL durable-workflow tests. PR #554 keeps already-queued input and output tasks on the scratch-owned path when their opaque execution metadata is present, even after the global flag is disabled; new dispatch remains flag-gated. Exact-head CI [#50325052474](https://github.com/mojtaba-arvin/video-service/actions/runs/50325052474) passed Python 3.9/3.12 and PostgreSQL durable-workflow tests. PR #558 merged at `0e2614bd21156f21771e53a9e8d513f37c6f5eae`; it gates playlist, thumbnail, and watermark legacy consumer keys on `WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED`, so the default-off Celery path cannot enter the scratch handoff with only a consumer key. The E2E fixture explicitly verifies default-off behavior and task-graph tests cover both flag states. Exact-head full CI [#50360435893](https://github.com/mojtaba-arvin/video-service/actions/runs/50360435893) passed all 15 jobs, including Python 3.9/3.12 VOD, real Redis/Celery recovery, PostgreSQL, container, Compose, cgroup-v2, JIT CMAF, and AWS-free dispatch acceptance. The PR branch was automatically deleted; both scratch flags remain default-off. This remains repository-level validation, not a live mixed-version owning-host rehearsal. PR #543 merged at `7bb7288fbeeca985b2642d8b7b6045ff1d2a2f77` and rejects traversal, absolute, drive-qualified, and nested request IDs for both legacy roots; exact-head CI [#50258365482](https://github.com/mojtaba-arvin/video-service/actions/runs/50258365482) passed Python 3.9/3.12 and PostgreSQL durable repository tests. Parent #469 remains open for owning-host reaper acceptance, in-flight task reconciliation during migration/rollback, and final shared-root retirement. `WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED` remains default-off.
- **Remaining scratch gates:** controlled retirement of shared `TMP_DOWNLOADED_DIR`/`TMP_PROCESSED_DIR` roots and Compose mounts after every live call site migrates; owning-host reaper safety; and owning-host reaper acceptance and a live mixed-version in-flight task drain/rollback rehearsal. PR #540 adds input-stage flag-off rollback coverage for `check_input_key`, `download_input`, and `inputs_funnel`; PR #552 adds the default-off legacy output fallback; PR #554 proves queued input/output messages with durable execution IDs continue through the scratch-owned path after flag rollback. Code-level symlink/path traversal/inode-mismatch/foreign-owner quarantine and secure source-reference resolution are covered by PR #536/#538 and PostgreSQL tests; request-ID traversal/absolute/drive/nested-path rejection for both legacy roots is covered by PR #543 under [#469](https://github.com/mojtaba-arvin/video-service/issues/469). Issue #506 is closed after the full output-consumer acceptance matrix passed. The former #527 Gateway-permission dependency is historical: all five terminal refs were retired, and the live inventory now contains only protected `main`. Verify the code-level path-safety/quarantine and secure source-reference behavior on the owning host, complete owning-host reaper validation and mixed-version migration/rollback rehearsal beyond repository-level tests, and then retire legacy roots/mounts as the final gate. Keep both flags disabled until all parent gates, including that final retirement, pass.
- **Resource isolation (#72/#369/#470):** CPU/memory/PID controls and the Attempt/ingestion reaper implementations are merged, but all enforcement flags remain off. Hard per-Attempt filesystem byte quotas require verified worker mount/quota capability; delegated cgroup-v2 and both reapers require actual worker-host acceptance. Legacy Celery shared-root retirement remains under #469. Do not select a quota backend or enable cleanup from CI-only evidence.
- **Durable dispatch:** implementation issue #71 is closed and the post-merge full CI run [#50223331155](https://github.com/mojtaba-arvin/video-service/actions/runs/50223331155) passed real Redis/Celery recovery, process-kill/restart, PostgreSQL, S3/KMS, and full VOD checks. Production/staging KMS/STS/IAM, deployed broker redelivery, monitoring, legacy Job reconciliation, and rollback remain under #212/#214/#215/#238. `WORKFLOW_DURABLE_DISPATCH_ENABLED` remains false.
- **Security (#73):** repository foundations are merged; production issuer/audience/JWKS/key rotation, named operator scope, active-tenant/legacy-Job reconciliation, and receiver-side atomic Delivery-ID deduplication (#315, in the receiving service) remain open. No production identity or tenant policy is inferred.
- **Release engineering (#430):** Product version `0.1.0` is now released as Git tag and published GitHub Release [`v0.1.0`](https://github.com/mojtaba-arvin/video-service/releases/tag/v0.1.0), targeting exact source commit `d72cbc1b63df057fc55497ff0e35daa8bf451ad7`. Main CI run [#50275218721](https://github.com/mojtaba-arvin/video-service/actions/runs/50275218721) and release workflow [#50279024707](https://github.com/mojtaba-arvin/video-service/actions/runs/50279024707) both completed successfully. The release workflow built and smoke-tested the image, pushed `ghcr.io/mojtaba-arvin/video-service:v0.1.0` and `:sha-d72cbc1b63df057fc55497ff0e35daa8bf451ad7`, pulled and smoke-tested the registry digest `sha256:513b52dbe534985fc69408f4cd25b34767ef3b507dc8737c1a7edd731d5c129b`, generated signed Build Provenance, independently verified the attestation, and attached `release-manifest.json` to the published GitHub Release. Package visibility/anonymous pull access and retention policy still require independent read-back; do not infer public visibility from authenticated workflow success. Deployment remains separate and must pin the digest, not a mutable tag.
- **Incremental ingestion and codec evidence (#301/#75/#569):** PR #562 provides the rights-gated whole-file versus incremental benchmark runner; PR #565 adds worker restart/replay, cancellation, transient-store retry, and ownership-checked compensation evidence. PR #574 merged shared PostgreSQL hard ceilings with a dedicated `NullPool` and bounded connection timeout (exact-head run [#50591675446](https://github.com/mojtaba-arvin/video-service/actions/runs/50591675446)); PR #575 merged 50 ms sampled per-trial RSS with p50/p95 summaries (exact-head [#50592428772](https://github.com/mojtaba-arvin/video-service/actions/runs/50592428772), post-merge [#50592915265](https://github.com/mojtaba-arvin/video-service/actions/runs/50592915265)); PR #577 merged schema-only durable queue/cursor/fencing tables (exact-head [#50593704485](https://github.com/mojtaba-arvin/video-service/actions/runs/50593704485)). PR #579 merged the first runtime fair-admission increment at `b7ebc71`: bounded durable queue, one head per tenant, global/per-tenant active counts, pre-upload URI reservation, process/boot/PID fencing, and on-demand host-local reconciliation. It remains disabled by default; it does not yet satisfy sustained multi-process fairness, telemetry, periodic lease renewal, or permanently unreachable host recovery. PR #581 carries telemetry/multiprocess acceptance but is blocked on the narrow commit-identity contract in #586 before its base can be updated. #580 owns the remaining multi-worker acceptance gates; PR #588 implements #582's audited exact-host-boot fencing, with external termination-evidence acceptance still open. #301 still requires approved ingestion corpus (#262), interruption/resume, provider-specific degradation, scratch peak, queue/egress/provider-billing evidence. RSS is sampled, not instantaneous kernel high-water memory. Whole-file VOD remains the correctness baseline; the Sintel codec pilot is not ingestion evidence.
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

The original umbrella [Issue #54](https://github.com/mojtaba-arvin/video-service/issues/54) is closed and is not the active engineering queue. The live repository backlog is intentionally narrow:

- **Provider contract:** [Issue #613](https://github.com/mojtaba-arvin/video-service/issues/613) — implement and test the versioned Transcode Provider adapter contract against the existing gRPC/domain services. This must not pull Analysis Engine internals into this repository.
- **Provider production readiness:** #622–#634 cover the additional M5–M7 runtime performance/cost, production reliability, and observability work listed above; #635 is the M2 T1.7 cross-repository smoke-test gate.
- **v2 boundary documentation:** [Issue #620](https://github.com/mojtaba-arvin/video-service/issues/620) / [PR #621](https://github.com/mojtaba-arvin/video-service/pull/621). This pass makes provider-side #613 mandatory and aligns the cross-repository contract; the earlier repository documentation audit is [Issue #618](https://github.com/mojtaba-arvin/video-service/issues/618) / [PR #619](https://github.com/mojtaba-arvin/video-service/pull/619).
- **Machine-maintained state:** [Issue #617](https://github.com/mojtaba-arvin/video-service/issues/617) carries the `bootstrap:state` label and is automatically maintained. It is not product work and must not be edited manually.
- **Receiver-owned webhook deduplication:** sender-side signing/retry does not establish receiver-side atomic Delivery-ID replay protection. The acceptance contract and evidence checklist remain in [`docs/operations/security-and-webhook-receiver-release-runbook.md`](../operations/security-and-webhook-receiver-release-runbook.md); it is an external receiver gate, not provider implementation work in #613 or a substitute for #622–#635.

All former implementation Issues listed in the historical portfolio below have been closed or superseded during backlog reconciliation. Their closure records the repository execution decision; it does not mean external acceptance passed. The following capabilities and gaps describe current provider state, not open Issues:

| Area | Repository state | External/owner acceptance still absent |
|---|---|---|
| Durable workflow/outbox/cancellation | Implementation and repository integration tests are merged on protected `main`. | Real deployed broker redelivery/worker-loss, workload identity/secrets, alert delivery, monitoring thresholds and rollback. Keep `WORKFLOW_DURABLE_DISPATCH_ENABLED=false`. |
| Fair upload admission | Queue, tenant fairness, fencing, telemetry and PostgreSQL/S3 failure-injection tests are merged. | Authoritative remote-host termination/isolation and production workload/SLO evidence. Keep upload admission and its reaper disabled. |
| Process and scratch isolation | CPU/memory/PID controls, Attempt/Ingestion ownership, and repository reaper implementations are merged. | Owning-host cgroup delegation, reaper acceptance, mixed-version drain/rollback, hard filesystem-boundary byte quota and current/high-water accounting. Keep related flags disabled. |
| Security and tenancy | OIDC verification, ownership/authorization, secret envelopes, quotas and sender-side webhook controls have repository implementations. | Production IdP/JWKS/key rotation, tenant inventory/policy provisioning, workload identity and receiver-side atomic Delivery-ID replay protection in the receiving system. |
| Codec and cost | Tooling and a single-source licensed Sintel pilot exist. | Representative approved corpus, GPU/player compatibility, egress/storage/queue measurements and reconciled provider invoices. No universal savings or cost claim. |
| Edge and QoE | Same-host edge harness and server-side QoE foundations exist. | Real edge hardware/network workload comparison and player/CDN source integration. |
| Retention | Published release tags/digests are preserved. | Product/legal retention and deletion policy approval. No automated expiry/deletion. |

Do not create a repository Issue for deployment, customer, receiver, hardware, corpus-rights, or operator acceptance that this repository cannot execute. Keep those conditions explicit in the relevant runbook and leave feature flags disabled until authorized evidence exists.

## Historical issue-to-goal mapping

> The Issue IDs in this mapping preserve the original product-planning traceability. They are not a declaration that those Issues remain open or form the live backlog; use the live backlog above for current execution status.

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

The repository-owned failure-tested VOD vertical is implemented in merged code and tests, including immutable execution-plan persistence (PR #106), durable dispatch/outbox and per-node claims (PR #151), and the versioned creative-definition contract (PR #153). The sequence below documents the provider's existing supported request-to-artifact path; it is not an outstanding implementation checklist. Remaining release gates are external: live workload identity/secrets, legacy Job/callback disposition, deployed broker redelivery, monitoring and staging rollback acceptance. Former Issues #212/#214/#215/#238 are closed as non-repository acceptance, not passed gates.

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
- Update the relevant active Issue and the current-status sections when the chosen increment, acceptance criteria, or priority changes; do not treat closed umbrella Issue #54 as the live queue.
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
