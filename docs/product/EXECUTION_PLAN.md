> **Authority and scope (2026-12-26):** This execution plan governs releases, implementation, and operational acceptance of the existing `video-service` Transcode Provider only. It is not the execution plan for the greenfield Video Intelligence Analysis Engine. [Engineering Decision Document v2](../architecture/video-intelligence-infrastructure-v2.md) governs the mandatory provider boundary and #613 dependency; the Engine's technical delivery sequence P0–P5 is in [Video Intelligence Infrastructure](../architecture/video-intelligence-infrastructure.md). The provider's separate post-v0.2.1 migration to Temporal/Go/cgroup v2/AV1/PlanOutputs/OTel v2 is governed by the [Provider Runtime Migration Plan](../architecture/provider-runtime-migration.md); P1 contracts are recorded in ADRs 0026–0029, and implementation is tracked by Issues #688–#693. It is not a migration into the Analysis Engine or a reuse of Engine internals. Existing provider delivery history below is retained as implementation/audit evidence.

# Product execution plan

## Current published release — 2026-12-26

- **Stable release:** [v0.2.1](https://github.com/mojtaba-arvin/video-service/releases/tag/v0.2.1), published from protected-main source commit `3eeeefb0703790647ee5cbd89915fb5896b97df7`.
- **Exact-source full Runtime CI:** [run #51855259389](https://github.com/mojtaba-arvin/video-service/actions/runs/51855259389) passed on the exact source SHA. The manual run executed the full Python 3.9/3.12 regression, gRPC/Celery/FFmpeg/storage, Redis/Celery recovery, PostgreSQL durable workflow, AWS-free dispatch, Local Compose, FFmpeg reproducibility, cgroup-v2 and JIT lanes without skipping runtime lanes.
- **Release pipeline:** [run #51856479642](https://github.com/mojtaba-arvin/video-service/actions/runs/51856479642) succeeded: pre-push and post-push digest smoke tests, OCI publication, signed provenance generation and independent verification, release-manifest validation, and GitHub Release publication.
- **Published image:** `ghcr.io/mojtaba-arvin/video-service@sha256:48d8a22cc55b2ed4c7847a1be312da50476e4664b511ec63f4c8a534b9a5c07d`.
- **Provenance and manifest:** [attestation #86905692](https://github.com/mojtaba-arvin/video-service/attestations/86905692); [release manifest](https://github.com/mojtaba-arvin/video-service/releases/download/v0.2.1/release-manifest.json) with asset digest `sha256:415c5ba15e214ca5ef056155598b99b4983530c3a3d77f0491452e2a581c4357`.
- **Public availability:** [anonymous GHCR pull run #51857096315](https://github.com/mojtaba-arvin/video-service/actions/runs/51857096315) succeeded with credentials removed and verified the exact digest and OCI version/source labels.
- **Migration boundary:** this is the final Celery-era baseline before the migration of this repository itself to Temporal/Go/cgroup v2/AV1/PlanOutputs/OTel v2. It is not a migration to the Analysis Engine; that remains a separate system.
- **Still independent of this release:** T1.7 real Engine-client acceptance (#613/#635), staging/tenant-load/SLO/alert acceptance (#627), deployed worker-host/cgroup-v2/filesystem-quota acceptance (#628), and licensed corpus/qualified CPU-GPU codec economics (#625) remain blocked on external prerequisites. The release does not enable disabled-by-default runtime flags or claim those gates are accepted.

## Current execution status — 2026-12-26

Release publication is complete. The final Celery-era baseline is v0.2.1, published from exact protected-main source `3eeeefb0703790647ee5cbd89915fb5896b97df7` with full Runtime CI, signed provenance and anonymous public pull verified. P1 contract/ADR work is defined in ADRs 0026–0029 and the PlanOutputs v2 schema; [Issue #687](https://github.com/mojtaba-arvin/video-service/issues/687) tracks P1 closeout. The next implementation work is P2 Go Temporal and cgroup v2 execution in [#688](https://github.com/mojtaba-arvin/video-service/issues/688) and [#689](https://github.com/mojtaba-arvin/video-service/issues/689), followed by P3–P6 in #690–#693. The provider's later migration phases remain separate from the greenfield Analysis Engine, which owns its own architecture and execution roadmap. Keep disabled-by-default workflow/admission/reaper/disk-enforcement paths disabled until their separate external acceptance gates pass. Issue #430 remains closed without an approved time-based retention/legal-hold policy; preserve published version tags and digests.

**#622 runtime qualification completed — 2026-12-23:** PR [#646](https://github.com/mojtaba-arvin/video-service/pull/646) merged at `edbec55c1d7a7d9555320511cc404e063ae8aa16`. Exact-main CI [run #51390991519](https://github.com/mojtaba-arvin/video-service/actions/runs/51390991519) completed with Quality Gates success. The production runtime and reproducibility artifacts are [#17688282025](https://github.com/mojtaba-arvin/video-service/actions/runs/51390991519/artifacts/17688282025) and [#17685714812](https://github.com/mojtaba-arvin/video-service/actions/runs/51390991519/artifacts/17685714812); the synthetic JIT CMAF benchmark artifact is [#17687194392](https://github.com/mojtaba-arvin/video-service/actions/runs/51390991519/artifacts/17687194392). The qualified runtime is Python 3.12.11 / Alpine 3.22.2 / FFmpeg and FFprobe 6.1.2 (`ffmpeg-6.1.2-r2`) on x86_64, using base manifest `sha256:efcdfa6a6b2fd2afb9c7dfa9a5b288a6f68338b5cfdebe6b637d986067d85757`. Baseline/current/no-cache-rebuild image sizes are 1,072,837,795 / 1,072,837,804 / 1,072,837,805 bytes (maximum 10-byte / 0.0% delta, within the 1.0% tolerance); baseline and no-cache rebuild durations are 74s and 75s (1s delta). Runtime manifests and base-image digest match. The exact-main run also passed Python 3.9/3.12 gRPC-Celery-FFmpeg-storage, Redis/Celery recovery and worker restart, PostgreSQL durable workflow/outbox, S3/KMS, cgroup-v2, production container build, AWS-free dispatch, Local Compose OIDC/TLS, JIT CMAF, regression and docs links. Hardware encoder runtime validation was not performed and remains a separate provisioned-host gate under #623; no codec default or production flag was changed.

**#623 software capability discovery completed — 2026-12-23:** PR [#647](https://github.com/mojtaba-arvin/video-service/pull/647) merged at `bb3c48240900cf993b87be1dae3f5d84e14bdd6a` after exact-head Quality Gates success in [run #51405558947](https://github.com/mojtaba-arvin/video-service/actions/runs/51405558947). The worker registry now records immutable image/FFmpeg provenance, rejects mismatched configured FFmpeg binaries, and exposes/submits only fresh smoke-verified profiles. Missing or unsupported hardware paths remain explicitly unprobed and are never advertised; this is the intended fail-closed state, not a software-matrix failure. Hardware economics and deployed-host acceptance remain separate gates under #625 and #628.

M5 remains active only for #625's rights-approved corpus and qualified-hardware economics; #624 and #626 are complete in PRs #650 and #651. M2 remains active only until T1.7 #635 passes; #613's provider implementation is merged in PR #647, but the parent Issue remains open for that cross-repository integration gate. Keep hardware-dependent capability claims and production codec-default changes disabled until a provisioned host supplies explicit evidence.

**Live backlog and document-state reconciliation — 2026-12-26:** #630 is complete through PR #676 and successful exact-head/post-merge CI. M5 has only #625 open, blocked on licensed representative corpus and qualified hardware; #624/#626 are complete in PRs #650/#651. M6 has only #627 and #628 open: #627 owns staging, deployed tenant-load, measured SLO and alert-receiver evidence; #628 owns worker-host cgroup-v2 and filesystem-byte-quota acceptance. #629 and #631 are closed as not planned after their external checklists were consolidated into #628 and #627. #630/#632 are complete in PRs #676/#653/#654. M7 repository observability and tracing software is complete (#634 in PR #661); #633 is closed as not planned after its staging acceptance moved into #627. #613 T1.1–T1.6 provider implementation is merged in PR #647; #613 remains open and blocked solely on real cross-repository T1.7 client acceptance #635. The machine-maintained #617 state record is not product work and must not be edited manually. #636/#637 completed the documentation and native milestone administration. The current v2 boundary reconciliation is [Issue #620](https://github.com/mojtaba-arvin/video-service/issues/620) / [PR #621](https://github.com/mojtaba-arvin/video-service/pull/621); the earlier repository documentation audit is [Issue #618](https://github.com/mojtaba-arvin/video-service/issues/618) / [PR #619](https://github.com/mojtaba-arvin/video-service/pull/619). Historical closure does not mean external acceptance passed. Keep associated runtime flags disabled until owner-authorized evidence exists.

All subsequent dated or issue-numbered execution sections are retained as historical implementation/audit records unless explicitly referenced from the current-status blocks above. Their issue counts, branch inventories, PR states, and phrases such as `current develop` describe the snapshot date only; they do not override the live `main` branch or current issue state.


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

- **Status:** Active product plan
- **Baseline:** `60a3621b3f8b489acc4db9b6aa48e91ee4d1a2f1` (live `main` after stable `v0.2.0` publication and Gateway-correlated anonymous GHCR verification; release `v0.2.0` is pinned to source `44af097dbdd0f719b5f054c9333557801bfff2e7`)
- **Last reviewed:** 2026-12-23
- **Parent backlog:** [Issue #54](https://github.com/mojtaba-arvin/video-service/issues/54)
- **Planning rule:** Sequence by dependency and risk; execute independent workstreams in parallel.
- **Architecture boundary (v2):** This plan covers provider work only. Issue #613 is mandatory and remains active in M2; the separate Analysis Engine is a greenfield system that consumes the provider only through the versioned gRPC contract. P0/P1 can proceed on raw inputs; P2 visual preprocessing and P5 integrations depend on #613. See [Engineering Decision Document v2](../architecture/video-intelligence-infrastructure-v2.md).
- **Status precedence:** Sections 1–5 are strategic constraints. The latest dated execution-status section is authoritative; earlier dated checkpoints are retained as history and must not override later verified state. The [verified current-state document](../architecture/current-state.md) is the implementation inventory, and the [roadmap](../roadmap/README.md) is the outcome-status index.



## Active provider production-readiness backlog — 2026-12-26

The v2 boundary decision makes #613 mandatory provider-contract work; it does not mean that #613 is the only remaining provider production-readiness work. The following independent provider-owned work is now tracked:

### M5 — Provider Runtime Performance & Cost Baseline
- [#622](https://github.com/mojtaba-arvin/video-service/issues/622): **Completed 2026-12-23** — exact-main runtime qualification and full CI acceptance passed in [run #51390991519](https://github.com/mojtaba-arvin/video-service/actions/runs/51390991519).
- [#623](https://github.com/mojtaba-arvin/video-service/issues/623): probe and publish only verified encoder/hardware capabilities; feed #613 discovery.
- [#624](https://github.com/mojtaba-arvin/video-service/issues/624): **Completed** — per-output resource measurements merged in [PR #650](https://github.com/mojtaba-arvin/video-service/pull/650).
- [#625](https://github.com/mojtaba-arvin/video-service/issues/625): measure codec economics on a representative, rights-approved corpus and qualified hardware.
- [#626](https://github.com/mojtaba-arvin/video-service/issues/626): **Completed** — verified artifact accounting and lifecycle hints merged in [PR #651](https://github.com/mojtaba-arvin/video-service/pull/651).

### M6 — Provider Production Reliability
- [#627](https://github.com/mojtaba-arvin/video-service/issues/627): staging durable-dispatch, identity, redelivery, reconciliation and rollback acceptance.
- [#628](https://github.com/mojtaba-arvin/video-service/issues/628): deployed worker-host cgroup-v2 delegation acceptance.
- [#629](https://github.com/mojtaba-arvin/video-service/issues/629): **Closed as not planned 2026-12-26** — hard filesystem-byte-quota host acceptance consolidated into #628; no enforcement is claimed.
- [#630](https://github.com/mojtaba-arvin/video-service/issues/630): **Completed 2026-12-26** — final timeout/completion race regression merged in [PR #676](https://github.com/mojtaba-arvin/video-service/pull/676); exact-head [#51842060062](https://github.com/mojtaba-arvin/video-service/actions/runs/51842060062) and post-merge `main` [#51842488168](https://github.com/mojtaba-arvin/video-service/actions/runs/51842488168) passed.
- [#631](https://github.com/mojtaba-arvin/video-service/issues/631): **Closed as not planned 2026-12-26** — deployed tenant-load acceptance consolidated into #627.
- [#632](https://github.com/mojtaba-arvin/video-service/issues/632): **Completed** — retry/backpressure and bounded admission merged in [PR #653](https://github.com/mojtaba-arvin/video-service/pull/653) and [PR #654](https://github.com/mojtaba-arvin/video-service/pull/654).

### M7 — Provider Observability & Alerting
- [#633](https://github.com/mojtaba-arvin/video-service/issues/633): **Closed as not planned 2026-12-26** — measured SLO/alert receiver acceptance consolidated into #627.
- [#634](https://github.com/mojtaba-arvin/video-service/issues/634): **Completed** — end-to-end trace-context propagation merged in [PR #661](https://github.com/mojtaba-arvin/video-service/pull/661).

### M2 contract completion
- [#613](https://github.com/mojtaba-arvin/video-service/issues/613) remains the parent provider adapter contract implementation.
- [#635](https://github.com/mojtaba-arvin/video-service/issues/635) is the explicit T1.7 cross-repository smoke-test gate; M2 cannot close until it passes.

### Evidence and safety rules
- Distinguish repository implementation, CI evidence, and deployed staging/worker-host acceptance. None substitutes for another.
- Historical closed Issues are not reopened merely to represent external acceptance. Their remaining requirements are tracked by the replacement gates above.
- Existing Prometheus, OpenTelemetry, dashboard, runbook, QoE and codec-pilot foundations are extended rather than duplicated.
- Keep durable dispatch, cgroup-v2 enforcement, reapers, disk enforcement and production codec-default changes disabled until their individual acceptance evidence and owner approval exist.
- The Analysis Engine owns orchestration, ASR/OCR/VLM, embeddings, Qdrant, Evidence and Engine cost/SLO decisions. This provider backlog must not absorb those responsibilities.

## Historical execution status — 2026-12-22

- **Branch/PR baseline:** Before this documentation-only refresh, protected `main` was `ab58154b259852639ae03f4f805a082b1026de74`; the only non-default project ref was `test/issue-580-fairness-worker-death-recovery-mainline` (head `24d7699a99e2fe7966db77f50474210e2fb31d43`, 7 ahead / 5 behind). PR #593 is the only pre-existing project PR. The temporary documentation branch `docs/issue-54-reconcile-live-execution-status` references parent #54. The 23 open-Issue inventory includes machine-maintained `bootstrap:state` Issue #599; the actionable project backlog is 22 Issues.
- **#569/#580 fair admission:** PRs #579 and #581 are merged; PR #588 supplies audited exact-host-boot fencing and PR #589 the narrow Gateway identity contract. PR #593 adds the remaining PostgreSQL/S3 integration coverage for sustained mixed-tenant fairness, queued/reserved worker death, session loss during object-store I/O, and renewal/fence serialization. Exact-head run [#50817871030](https://github.com/mojtaba-arvin/video-service/actions/runs/50817871030) is on attempt 2; attempt 1 reached the configured 30-minute PostgreSQL/S3 job timeout, while attempt 2 is currently running that step. Do not treat skipped lanes or the in-progress retry as passes. Keep admission disabled.
- **Gateway/branch synchronization:** GH-022 qualified the configured Gateway at immutable commit `3a4c433942f0f35d253efb3114a7ec351d3f075b`, Skill 0.2.0, App installation `189590100`. GH-005's required permission set is present. GH-020 requires `pull_requests:write` and `contents:write`; the installation currently has only `pull_requests:read`. The required per-PR `allow-automation-commits` label is also absent. The PR head must be updated non-destructively before merge; no force-push, raw API bypass, or Auto-merge is allowed.
- **Independent gates:** #582 needs authoritative exact-host-boot termination/isolation evidence; #301/#262 need approved corpus rights and representative ingestion/cost measurements; #72/#369/#470 need actual worker filesystem/cgroup/reaper acceptance; #469 needs live mixed-version drain/rollback before shared-root retirement; #212/#214/#215/#238 need staging broker, identity/secret, monitoring and rollback evidence; #73/#315 need production identity and receiver deduplication; #261/#430 need owner/legal retention decisions; #75/#83/#309 need representative codec/provider-cost or real edge-workload evidence. Do not enable durable dispatch, reapers, cgroup-v2 or disk enforcement from CI-only evidence.

## Historical execution status — 2026-12-21

- **Branch lifecycle:** live inventory is protected `main` plus four non-default refs. `feat/issue-580-sustained-fairness-recovery` is identical to main (0 ahead / 0 behind) and has no unique work. `work/issue-580-execution` is the active test head for PR #590; `docs/roadmap-refresh-2026-12-21` is the documentation head for PR #591. Retain both until their exact-head required checks finish and each PR is merged or otherwise resolved. `work/issue-586-execution` is the closed, unmerged PR #587 head (40 ahead / 92 behind); its guarded identity-policy changes were superseded by merged PR #589. The exact branch inventory and open-PR inventory were read from GitHub on 2026-12-21. Issue #527 is reopened because Gateway installation permissions still prevent the authorized GH-005 cleanup route. No non-default ref is deleted until content preservation, linked-PR state, exact-SHA preflight, and Gateway terminal/read-back evidence are satisfied.
- **Durable fair upload admission (#569/#580):** PR #579 runtime and PR #581 telemetry/burst fairness are merged. PR #590 adds PostgreSQL integration coverage for sustained mixed-tenant arrivals across independent worker processes (three continuously backlogged tenants; tested maximum gap of two admissions) and process termination while holding a reservation. The test verifies lease expiry alone does not reclaim a live PID and that same-host/same-boot recovery occurs only after that PID becomes terminal. PR #590's earlier-head checks were superseded when its head advanced; current-head Quality gates and Dependency Review are pending and must pass on the exact head before merge. Remaining #580 gaps include worker death while queued, DB-session loss during in-flight object-store I/O, and lease-renewal races. Keep upload admission disabled by default.
- **Cross-host recovery (#582):** PR #588's audited host-boot fencing implementation is merged. Remote reclaim remains fail-closed until authoritative external evidence proves the exact worker boot was terminated or isolated; lease/heartbeat expiry alone is never proof. Production activation remains gated on owning-host acceptance.
- **Identity and Gateway operations:** PR #589 merged the narrowly scoped GH-020 identity contract. PR #587 is closed and unmerged; its branch is obsolete and contains no work to merge independently. GH-005 deletion cannot run until the Gateway App installation receives `contents:write`, `administration:read`, `pull_requests:read`, and `issues:read`; the current GH-022 attestation confirms these are absent. Issue #527 tracks the dependency and has been reopened.
- **Remaining product evidence:** #301 still requires representative approved ingestion corpus, interruption/resume, provider-specific degradation, scratch/queue/egress and billing evidence; #262 remains the source-specific rights/provenance gate. Keep all admission, reaper, durable-dispatch, and resource-enforcement flags disabled until their independent repository and deployment gates pass.

## Historical execution status — 2026-12-19

- **Live baseline after PR #565: `main` is `3304d9e69f45bd8a28f4f47f7a854e6162825f33`; the complete branch listing contains only protected `main`, and the open-PR inventory is empty. PR [#565](https://github.com/mojtaba-arvin/video-service/pull/565) merged through the normal PR path and its source branch was automatically deleted. Exact-head Quality gates [#50477240576](https://github.com/mojtaba-arvin/video-service/actions/runs/50477240576) and Dependency Review [#50477240397](https://github.com/mojtaba-arvin/video-service/actions/runs/50477240397) passed. Python 3.9/3.12 regression and PostgreSQL/S3-compatible ingestion acceptance ran successfully; skipped environment-specific jobs are not represented as passes.
- **Legacy Celery scratch (#469):** repository implementation and regression work through PR #558 is merged. Both `WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED` and `WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_ENABLED` remain disabled. Remaining work is owning-host reaper acceptance, a live mixed-version in-flight drain/rollback rehearsal, and only then retirement of shared TMP roots and Compose mounts. Do not treat CI as host acceptance.
- **Attempt/Ingestion scratch and resource limits (#470/#72):** implementation is present; owning-host reaper validation and filesystem-boundary quota selection, hard byte enforcement, current/high-water accounting, and privileged Linux acceptance remain open. No enforcement or reaper flag is enabled.
- **Release (#430):** `v0.1.0`, digest-pinned GHCR publication, signed provenance, release manifest, and anonymous pull verification are complete. Package retention remains an explicit owner decision, not an engineering default.
- **Codec repeatability (#75):** a second licensed Sintel run [#50228642560](https://github.com/mojtaba-arvin/video-service/actions/runs/50228642560) reproduced the first run with identical configuration/environment fingerprints and a fully checksummed 21-observation artifact. This validates repeatability for one CPU/software-encoder animation source only; representative corpus/player compatibility, GPU, scratch, queue, egress, retention and provider-invoice evidence remain open under #75/#262.
- **Ingestion benchmark and failure/restart evidence (#301/#569/#580):** PR #562 added the rights-gated benchmark runner; PR #565 added independent worker restart/replay, cancellation cleanup, transient S3 retry and ownership-checked compensation. PR #574 merged shared PostgreSQL global/per-tenant ceilings and connection error classification (exact-head [#50591675446](https://github.com/mojtaba-arvin/video-service/actions/runs/50591675446)); PR #575 merged 50 ms sampled per-trial RSS and p50/p95 summaries (exact-head [#50592428772](https://github.com/mojtaba-arvin/video-service/actions/runs/50592428772), post-merge [#50592915265](https://github.com/mojtaba-arvin/video-service/actions/runs/50592915265)); PR #577 merged the durable queue/cursor/fencing schema (exact-head [#50593704485](https://github.com/mojtaba-arvin/video-service/actions/runs/50593704485)). PR #579's runtime increment is merged: bounded durable queue, tenant-head round-robin, durable active counts, fenced owner identity and on-demand host-local reconciliation. It remains disabled by default and does not complete #569 acceptance. PR #581 carries telemetry/multiprocess acceptance but is blocked until issue #586 exposes the narrow Gateway commit-identity contract; #580 owns sustained fairness/starvation, periodic lease renewal, worker-death failure injection and unreachable-host recovery; PR #588 implements #582's audited cross-host host-epoch fencing; external termination-evidence acceptance remains outstanding. #301/#262 still own approved corpus, interruption/resume, scratch/queue/egress/provider-billing evidence. RSS sampling is not a kernel high-water mark; whole-file VOD remains correctness baseline.
- **Measurement and external gates:** licensed representative corpus approval and provider-cost reconciliation (#262/#75/#301), staging dispatch/identity/monitoring (#212/#214/#215/#238), and retention/legal approval (#261) remain distinct dependencies. Receiver-owned atomic Delivery-ID deduplication is a separate external acceptance gate; its contract and evidence checklist remain in [`docs/operations/security-and-webhook-receiver-release-runbook.md`](../operations/security-and-webhook-receiver-release-runbook.md). Former provider-side tracking #315 is not a provider implementation task and its closure does not mean receiver acceptance passed. Continue repository-owned work without inventing external evidence or enabling production flags.

This plan turns the repository's six strategic outcomes into an executable, evidence-led delivery system. It is not a date-based promise: no delivery dates or percentage estimates are invented without throughput, capacity, or representative workload data.

## 1. Product outcome and North Star

Build a portable, secure, AI-native video execution platform that turns a validated request into one or more verified, published assets, while preserving state across retries and failures and making quality, latency, and resource cost explainable.

**North Star:** successful, validated, published outputs per unit of fully attributable resource cost, constrained by playback-quality and delivery-latency objectives.

The first operational baseline must measure at least:
- successful published outputs / accepted Jobs;
- accepted Jobs with no dispatch after database commit;
- duplicate logical Attempts or Artifacts after repeated delivery;
- queue wait, execution duration, and time to first playable manifest;
- p50/p95 latency and failure/retry rate by workload class;
- CPU-seconds, peak RSS, memory-duration, bytes, and later GPU/egress/storage;
- complete cost-estimate coverage and variance against provider billing;
- playback startup, rebuffering, decoder failures, and later CDN delivery signals.

Do not set numeric performance or cost targets until a reproducible baseline exists. Once measured, product targets must specify workload, environment, sample size, percentile, and acceptance window.

## 2. Delivery principles

1. **Protect data and accepted work first.** A committed Job must not vanish; a duplicate message must not duplicate logical side effects.
2. **One durable control plane.** PostgreSQL owns Job, Workflow, Stage, Attempt, Artifact, Event, plan-version and dispatch state. Redis is only a projection/cache.
3. **At-least-once transport, idempotent effects.** Never claim exactly-once broker delivery.
4. **Security before exposure.** MCP, public APIs, callbacks, and tenant-aware scheduling depend on authenticated identity, resource authorization, quotas, and safe outbound requests.
5. **Measurements before optimization.** No codec default, GPU policy, Spot policy, JIT rollout, or Edge architecture based on generic savings claims.
6. **Replaceable adapters, not speculative microservices.** Keep a modular application core; introduce new infrastructure only when measured workload needs it.
7. **Behavior and evidence ship together.** Every implementation PR includes tests, operational implications, docs, and rollback considerations.
8. **Unknown is not zero.** Incomplete metrics, costs, QoE, and provider data remain explicitly incomplete.
9. **Reliability and observability are release gates.** Every change defines failure/recovery behavior, stable correlation, structured telemetry, bounded metric cardinality, redaction, relevant failure tests and operator recovery. Set numeric SLOs only after representative baselines exist; follow the mandatory [engineering standard](../engineering/reliability-observability-standard.md).

## 3. Release sequence and exit gates

### Gate A — Reliable VOD execution (P0)

Issues: [#71](https://github.com/mojtaba-arvin/video-service/issues/71), [#72](https://github.com/mojtaba-arvin/video-service/issues/72), plus the reliability slice of [#54](https://github.com/mojtaba-arvin/video-service/issues/54).

Deliver:
- a complete immutable, schema-versioned execution plan that represents every node and dependency in the existing gRPC-to-Celery graph (preflight, input checks/download/inspection, fan-out/fan-in, output operations, validation, publication, and notification);
- database transactionally persisted Job/Workflow/Stage/plan/outbox intent;
- lease-based relay with bounded exponential retries, poison/dead state, cancellation suppression, and observable history;
- durable consumer claims before side effects, deterministic artifact keys, attempt-scoped scratch, and safe duplicate handling;
- process isolation/limits for FFmpeg, with typed limit failures and cleanup;
- real broker/worker crash tests, including crash after publish but before outbox acknowledgement.

**Exit gate:** a database-committed Job is always eventually dispatched or moves to an explicit terminal/operator-visible state; duplicate broker delivery never creates concurrent logical Attempts or duplicate published Artifacts; a killed or resource-limited process tree cannot exceed its configured envelope or survive cancellation.

**Implementation safety rule:** do not add an outbox row that dispatches the current in-memory legacy graph until the entire graph has a durable versioned representation and every stage has an idempotent claim contract. An outbox table alone would make replay of a partially idempotent graph unsafe.

### Gate B — Secure and supported service (P0, parallel with Gate A)

Issues: [#73](https://github.com/mojtaba-arvin/video-service/issues/73), [#74](https://github.com/mojtaba-arvin/video-service/issues/74), and the repository-governance action.

Deliver:
- caller authentication and request-scoped authorization for create/read/cancel/output/Artifact operations;
- an explicit ownership/tenant model and audit trail before exposing cross-resource operations;
- quotas/admission checks before dispatch;
- outbound webhook policy rejecting loopback, private, link-local, multicast, reserved and metadata destinations; redirect rejection; DNS-rebinding-resistant resolution-to-connect behavior; bounded requests; signed callbacks and replay protection;
- Python 3.12 application/container migration, upgraded dependencies/build tools, generated gRPC modules, and pinned reproducible image;
- migration, broker-backed worker, PostgreSQL, Redis, S3-compatible storage and full VOD smoke tests inside the new image.

**Exit gate:** unauthorized or cross-tenant requests cannot access resources; SSRF and replay tests pass; webhook delivery is bounded and auditable; the production-shaped Python 3.12 image completes the full VOD path and migrations.

**Historical governance note (2026-11-24):** the former `Protect develop` ruleset was superseded by the active `Protect main` ruleset after the default-branch migration. Current PRs must target `main`; the `develop` references in this dated checkpoint are not actionable.

### Gate C — Measurable quality and economics (P1)

Issues: [#75](https://github.com/mojtaba-arvin/video-service/issues/75), [#80](https://github.com/mojtaba-arvin/video-service/issues/80), [#82](https://github.com/mojtaba-arvin/video-service/issues/82).

Deliver:
- run the matched-VMAF H.264/HEVC/AV1 harness against a licensed, representative and versioned media corpus, with repeated runs and player/device compatibility;
- record GPU seconds, network ingress/egress, storage byte-hours/retention, idle/control-plane overhead and actual provider invoice line items;
- report raw measurements, estimated cost, coverage gaps, and reconciled billing as distinct data products;
- add provider-neutral CDN delivery events correlated to the exact published manifest/artifact version and player session;
- add queryable windows/cohorts and privacy-conscious percentiles;
- add deterministic CPU admission and per-tenant concurrency controls after baselines exist; only then evaluate GPU pools and Spot/preemptible capacity.

**Exit gate:** benchmark results are reproducible and licensed; all comparisons share the same input/quality conditions; cost per successful published output is explainable and reconciled; scheduler decisions are measurable and auditable; CDN/player gaps are surfaced as missing data, not zero failures.

**External dependency:** representative codec benchmarking cannot be truthfully completed without legally approved source media. Until that corpus exists, keep the harness and synthetic correctness tests ready and do not claim codec savings.

### Gate D — AI-native workflow and agent interface (P1)

Issues: [#79](https://github.com/mojtaba-arvin/video-service/issues/79), [#84](https://github.com/mojtaba-arvin/video-service/issues/84), [#76](https://github.com/mojtaba-arvin/video-service/issues/76).

Deliver:
- immutable, versioned workflow definitions and explicit in-flight upgrade policy;
- typed project/scene/shot/character/asset references and provenance, with retention and tenant ownership;
- resumable stage boundaries and incremental input/output with chunk identity, checksums, ordering, backpressure, and provisional-vs-final artifact states;
- stable application services and authorization reused by gRPC and MCP;
- secure MCP tools for bounded probe, thumbnail, transcode, status and cancellation; long-running calls return durable Job IDs.

**Exit gate:** workflow-version changes cannot silently mutate in-flight Jobs; retries preserve provenance and completed artifacts; incremental outputs cannot be mistaken for final outputs; MCP contract/client tests prove authorization, quotas, and shared application-service behavior.

**Dependency:** do not expose MCP tools before the service identity/authorization and quota layer from Gate B exists. Do not build a second orchestration engine inside MCP.

### Gate E — Evidence-backed delivery extensions (P1/P2)

Issues: [#81](https://github.com/mojtaba-arvin/video-service/issues/81), [#83](https://github.com/mojtaba-arvin/video-service/issues/83).

- JIT packaging: prototype packaging-only transformation of pre-encoded CMAF assets; compare storage byte-hours, cold/warm latency, cache behavior, player/device and DRM constraints. Preserve pre-packaged fallback.
- Edge-cloud: select one target workload, measure cloud-only baseline, then test bounded edge preprocessing and cloud fallback with identical source/policy. Do not build a generalized edge fleet before a positive measured result.

**Exit gate:** each extension must outperform the baseline on its selected workload after compute, storage, transfer, operational, security and compatibility costs are counted. Otherwise document the no-go decision and keep the simpler architecture.

## 4. Parallel workstream operating model

Work in parallel when contracts are stable and write ownership does not overlap. Coordinate migrations, protobuf schema and shared runtime configuration to prevent merge conflicts.

| Workstream | Primary ownership | Parallel deliverables | Coordination rule |
|---|---|---|---|
| A. Durable plan/outbox | Workflow domain, repository, migrations, dispatch/relay | Plan schema, failure matrix, broker harness | One owner for workflow migrations; never activate partial legacy-plan replay |
| B. Security | AuthN/AuthZ, webhook destination policy, audit/quota | SSRF test harness, tenant threat model | Publish auth context/ownership contract before MCP and scheduler consume it |
| C. Runtime | Dockerfiles, dependency locks, generated-code compatibility | Python 3.12 image and smoke tests | Avoid unrelated architecture changes; keep old lane until image E2E passes |
| D. FFmpeg isolation | Process supervisor, cgroup/container adapter, scratch lifecycle | Resource-limit tests and workload classes | Share typed Attempt resource/error contract with A; don't add a second metering schema |
| E. Cost/QoE | Benchmark harness, metric adapters, report queries | Corpus readiness, provider-neutral CDN schema | No production tuning until measurement coverage and data rights pass |
| F. AI/MCP | Workflow definitions, provenance, shared application services | Creative state schema and MCP contract tests | Implement after A/B contracts; MCP remains a thin adapter |

Every parallel PR must name its owning issue, affected contracts, files/migrations it owns, tests, and rollback path. If two workstreams need the same migration/protobuf file, sequence that change under one branch rather than merging conflicting edits concurrently.

## 5. Product operating cadence

### At the start of an increment
- Pick the smallest deliverable that closes a verified acceptance gap.
- Record user/customer value, risk removed, dependencies, explicit non-goals, owner, and acceptance tests in the Issue.
- Check for an existing implementation or open PR before creating another branch.

### During implementation
- Keep architecture research and test design parallel with coding.
- Use test-first failure cases for data loss, duplicate delivery, cross-tenant access, process escape, and incomplete metrics.
- Prefer real integration boundaries in CI; mock only external services that cannot be run deterministically.
- Avoid unbounded matrix expansion: run narrow contract tests locally/early, then the required runtime and end-to-end lanes before merge.

### Before merge
- Require stable aggregate `Quality gates` plus Dependency Review.
- No merge while required checks are pending, failing, missing, or skipped contrary to the change classifier.
- Verify generated Protobuf and migration outputs from source definitions.
- Update roadmap and Issue status using merged evidence, not branch existence.
- Document security limitations and external prerequisites.

### At each product review
- Report: merged outcomes, CI evidence, operational risk closed, baseline/metric changes, open blockers, decisions needed, and the next smallest high-value increment.
- Reprioritize on new evidence. Do not preserve a roadmap item merely because implementation has started.
- Close an issue only when every acceptance criterion is verified; otherwise split a completed slice and keep remaining work open.

## 6. Current portfolio state and next execution order

**Current provider baseline — 2026-12-23:** protected `main` carries the v0.2.0 provider release and the merged implementation documented in [current state](../architecture/current-state.md). The versioned Transcode Provider adapter implementation is merged in [PR #647](https://github.com/mojtaba-arvin/video-service/pull/647); [Issue #613](https://github.com/mojtaba-arvin/video-service/issues/613) remains open for the required T1.7 cross-repository integration in #635. This v2 boundary reconciliation is [Issue #620](https://github.com/mojtaba-arvin/video-service/issues/620) / [PR #621](https://github.com/mojtaba-arvin/video-service/pull/621); the earlier audit is [Issue #618](https://github.com/mojtaba-arvin/video-service/issues/618) / [PR #619](https://github.com/mojtaba-arvin/video-service/pull/619). [Issue #617](https://github.com/mojtaba-arvin/video-service/issues/617) is an automatically maintained `bootstrap:state` record, not product work.

The former issue-driven workstreams below have been implemented, superseded, or closed during backlog reconciliation. Where the remaining requirement is a deployed-host, customer, receiver, hardware, corpus-rights, legal, or operator action, the issue closure means it is not executable repository work; it does not imply acceptance passed.

### Next execution order

1. **Complete #613:** inspect the actual gRPC/proto/domain/provider implementation, implement only capabilities the provider demonstrably supports, expose a versioned adapter contract, add deterministic fake-consumer and compatibility tests, document errors/status/artifact semantics, and merge only after exact-head required checks pass.
2. **Preserve deployment safety:** keep durable dispatch, fair upload admission, reapers, cgroup delegation, hard disk enforcement, tenant quota enforcement and production secret resolution disabled until their separate owner-authorized deployment gates are evidenced. Former Issues #73, #212, #214, #215, #238, #315, #369, #469, #470, #569, #580 and #582 are closed; do not present them as active implementation tasks or reopen them solely to track external acceptance.
3. **Keep research claims bounded:** the single-source Sintel pilot does not establish representative codec/GPU/provider-cost economics; same-host CI does not establish edge hardware/network benefit; server-side QoE does not establish player/CDN integration. Former research/owner Issues #75, #83, #262, #301, #309 and #261 are closed or superseded; no production savings, quality, legal-retention or deletion claim follows from closure.
4. **Preserve release identity:** v0.2.0 is the current stable release with immutable source/image provenance. Issue #430 was closed without approval for time-based expiry or legal hold; preserve published tags/digests and do not automate deletion.

No new Issue should be created for work that cannot be executed and verified within this repository. Any genuinely new provider-side task must have a concrete code/document change, deterministic acceptance criteria, and repository-owned tests.

## Historical portfolio snapshot — 2026-12-18

Baseline on `main` as verified on 2026-12-18:

- [PR #526](https://github.com/mojtaba-arvin/video-service/pull/526) merged normally at `c7bff4a857b1538f575423deb269c3e93c97353f`, preserving the full issue-505 execution ancestry. It completed worker-owned input/output consumer handoff, durable prepared results, backend-`SUCCESS`-ordered consumer completion, pending-proof retention, and late-ack/reject-on-worker-loss behavior.
- [PR #528](https://github.com/mojtaba-arvin/video-service/pull/528) merged at `05b769344f9f227aafe885bafb2752c08fc93a6a`, reconciling the roadmap/current-state documents.
- Exact-head PR CI [#50222770303](https://github.com/mojtaba-arvin/video-service/actions/runs/50222770303) and post-merge full main validation [#50223331155](https://github.com/mojtaba-arvin/video-service/actions/runs/50223331155) both succeeded. The post-merge run covered Python 3.9/3.12, PostgreSQL, Redis/Celery recovery, real OS-process worker kill/restart, S3/KMS, full VOD runtime, Docker Compose, container build, Linux cgroup v2, and required Quality gates.
- Issues #505 and #506 are closed. The implementation slices #71, #74, #76, #79, #80, #81, #82, and #306 are also closed; their follow-up operational or legal gates are tracked separately below.
- PR #528 merged the previous current-state reconciliation. This roadmap refresh is documentation-only and does not leave product implementation in an open PR. Five terminal refs remain only because the Gateway App installation lacks the permissions required by GH-005: three superseded issue-505 refs plus the closed PR #535 and #542 source branches, whose content was transferred to merged PRs #536 and #543. PR #540, #541, and #543 source branches were automatically deleted after merge. Issue #527 records exact refs, SHAs, verified permissions, and owner action; no PAT, force-push, or protection bypass is used.
## 7. Explicit no-go decisions for now

- No "exactly once" delivery claim.
- No production codec change or savings percentage from synthetic media.
- No GPU/Spot scheduler without measured cost per successful output and retry/interruption economics.
- No general-purpose Edge fleet without a same-workload cloud baseline.
- No JIT packaging rollout without cold/warm latency and device/DRM compatibility evidence.
- No public MCP exposure before authentication, authorization, quotas, audit, and durable dispatch.
- No hard resource-limit claim from process-group sampling alone; cgroup/container enforcement must be tested.
- No claim of fully validated Python 3.12 runtime migration until migrations and the complete broker-backed VOD path pass inside the production image.

This plan is intentionally outcome- and gate-based. The roadmap is adjusted when new evidence changes risk, product value, or implementation dependencies.

## 7. Creative project continuity increment (Issue #79)

**Merged:** PR #176, squash commit `f9d7f9959cb4baaa8ec30bb451787f67d547cac6` (2026-11-25). The full required CI matrix passed on head `878a76bf657e584950a038e7918d457e763d239e`, including PostgreSQL repository integration, migration downgrade safety, both Python 3.9/3.12 VOD paths, cgroup v2 acceptance, regression, documentation links and Dependency Review.

Delivered:
- Tenant-owned Project roots derive tenant and creator identity from the verified principal.
- ProjectRevision snapshots use canonical JSON, recursive string-key validation, SHA-256 identity and monotonic per-project revision numbers.
- Composite `(project_id, tenant_id)` constraints prevent cross-tenant revision attachment; PostgreSQL triggers reject revision UPDATE and DELETE.
- Reads/writes require explicit `video.projects:*` scopes and foreign-tenant access is denied without revealing resource existence.
- Migration `0013_creative_project_revisions` follows `0012_tenant_quota_audit`; downgrade refuses to discard project/revision history.

**Implemented:** PR #181, squash commit `f219f95937d799f9858fd98c1622a6b865e8813c` (2026-11-25), migration `0014_project_refs`. The typed Scene/Shot/Character/Asset tables are tenant/project scoped; Shot→Scene and Asset→same-tenant Job→Artifact relationships use composite foreign keys. ProjectRevision typed membership is stored in an immutable reference table with one-of typed IDs and composite project/tenant/revision FKs. Entity IDs, ownership, Shot parent and Asset source/content identity are DB-protected; names/order remain mutable presentation fields. Tests cover cross-project/tenant rejection, revision reference immutability, identity triggers and downgrade safety.

**Delivered by PR #184:** append-only provenance for derived Assets, including source Asset IDs/content hashes, operation and contract version, workflow/plan snapshot identity, prompt/config revision ID, validation evidence and source Attempt; exact ProjectRevision pins on Jobs; pin checks on all idempotency replay paths; and database-enforced immutable/sealed parent lineage. The provenance header and all parent rows must be committed as one sealed transaction. Direct SQL cannot append parents after commit; recursive lineage checks reject cycles. Worker contract-version mismatch records a non-retryable failed Attempt before handler execution, while completed Stages remain idempotently readable.

**Delivered by PR #187:** authenticated gRPC create/read/list operations for tenant-owned Projects and immutable ProjectRevisions, typed Scene/Shot/Character/Asset creation and listing, and presentation-only name/order updates. The boundary requires `video.projects:create`, `video.projects:read` or `video.projects:write`; foreign resources are non-enumerating, revision JSON rejects duplicate object keys, and list responses are bounded. Asset creation still requires an existing AVAILABLE content-addressed Artifact from the same tenant.

Remaining #79 increment:
1. Define and approve customer/legal retention/deletion policy, including legal hold, audit retention and deletion scope, before implementing automation. Until then, keep retention/deletion disabled and keep #79 open.

Asset registration still requires an existing AVAILABLE content-addressed Artifact; source ingestion remains #84. Do not add model-provider payloads to the domain schema, mutable revision identity/relationships, guessed retention periods, or duplicate the existing versioned workflow-definition/execution-plan contracts.


## 8. Webhook delivery history increment (Issue #73)

**Merged:** PR #178, squash commit `9790f80eed8a4f8be8e62f146fb468ef65f7be13` (2026-11-25). The required Quality gates and Dependency Review passed after synchronizing the branch with the latest `develop` head. The full matrix passed, including Python 3.9/3.12 VOD integration, PostgreSQL, Redis/Celery recovery, OS-process worker kill/restart, S3 publication and KMS envelope contracts.

The implementation reuses append-only `WorkflowEventRecord` rather than introducing a duplicate table. Sender attempts emit STARTED and terminal SUCCEEDED/FAILED events tied to the persisted Job, Stage and Attempt. The payload allowlist stores only stable Delivery ID, bounded HTTP status and a fixed failure code; it never stores destination URLs, headers, request/response bodies, signatures or secrets. History reads require `video.jobs:read`, exact Job-owner identity and a limit of 1–100 events.

A STARTED event without a terminal event means the external outcome is unknown after a crash; do not infer success/failure or claim exactly-once delivery. Retry preserves the stable Delivery ID. Receiver-side atomic deduplication remains an external integration requirement. No automatic retention/deletion policy is introduced until customer/legal policy is explicit.


## 9. Operator security operations increment (Issue #73)

**Merged:** PR #180, squash commit `c986bae25651d14021e2d34b95af154587a0401b` (2026-11-25). The service now exposes authenticated gRPC operations for quota provisioning, bounded current-policy inventory, bounded quota audit-history inspection, and bounded Job-owner-scoped webhook delivery history.

Quota administration derives operator issuer/subject from the verified OIDC RequestPrincipal and requires `video.tenant.quota.admin`; callers supply only target tenant, cap and mandatory reason. Audit history is visible only to that scope. Webhook history uses `video.jobs:read` and exact Job-owner identity. The feature flag remains disabled: this code does not configure the external IdP, prove production issuer/audience/JWKS, provision every active tenant or implement receiver-side replay suppression.


## 10. Typed creative project references increment (Issue #79)

**Merged:** PR #181, squash commit `f219f95937d799f9858fd98c1622a6b865e8813c` (2026-11-25). Migration `0014_project_refs` adds tenant/project-scoped Scene, Shot, Character and Asset identities. Shot→Scene, Asset→same-tenant Job→Artifact and ProjectRevision→typed-entity membership are enforced with composite foreign keys. The revision membership table is immutable and stores exactly one typed entity reference per row. PostgreSQL triggers preserve entity identity and Asset source/content identity while allowing name/order presentation edits.

Asset registration requires an existing AVAILABLE Artifact with a valid SHA-256 checksum owned by a Job in the same tenant. It does not implement source ingestion, public gRPC project APIs, artifact provenance or Job revision pinning. The PostgreSQL migration chain, downgrade safety, repository tests, Python 3.9/3.12 VOD lanes, Regression, Container, cgroup v2, Documentation links, Quality gates and Dependency Review all passed.


## 11. Attempt-bound creative Asset provenance and exact Job revision pins (Issue #79)

**Merged:** PR #184, squash commit `fe75d066fe24cf70ede05e94f70c477a75e6fe03` (2026-11-25). The final synchronized head passed the complete required CI matrix and Dependency Review. Quality gates passed, including PostgreSQL migration/repository tests, Python 3.9 and 3.12 regression, both gRPC/Celery/FFmpeg integration lanes, real Redis/Celery recovery, OS-process worker kill/restart, S3 publication/webhook retry, KMS envelope contracts, production container build and Linux cgroup v2 acceptance.

Delivered:
- Provenance is bound to the exact output Asset, source Job/Workflow/Stage/Attempt, exact ProjectRevision, operation contract version, workflow version, execution-plan schema/fingerprint, opaque prompt/config revision ID and canonical validation evidence/hash.
- Job ProjectRevision pins are immutable at the database boundary and require a non-null tenant owner when populated. Both-null legacy Jobs remain supported.
- Initial, concurrent and integrity-fallback idempotency replay paths compare both Project and ProjectRevision pins before returning an existing Job.
- Provenance requires a persisted execution-plan snapshot that is re-verified before its fingerprint is recorded.
- Provenance parent rows are sealed in the same transaction as the header. PostgreSQL permits only the one-way unsealed-to-sealed transition, requires a sealed row at commit, rejects post-commit parent INSERT/UPDATE/DELETE and checks recursive lineage for cycles.
- Parent Asset IDs follow the same bounded opaque-ID contract as typed ProjectRevision references, including explicit IDs such as `source-frame`.
- Worker operation-contract mismatch fails the claimed Attempt before handler execution; it is non-retryable and auditable. A completed Stage remains idempotently readable after worker upgrades.
- Migration downgrade acquires locks before safety counts; CHECK constraints reject NULL/unknown validation status and populated Job pins without tenant ownership.

The nine actionable CodeRabbit threads were addressed and resolved; the stale review was dismissed after the final head passed CI. No retention/deletion automation or feature flag activation was added. This is a historical Issue #79 record, not a current merge gate; the active external-review and fast-review fallback policy is documented in [repository agent customizations](../../agent-customizations/README.md).

Remaining #79 work is the authenticated public Project/Revision/typed-entity gRPC surface, then a customer/legal-approved retention policy. Keep #79 open until both acceptance areas are resolved.

## 12. Security operations and receiver replay release runbook (Issue #73)

**Merged:** PR #185, squash commit `d55e139b94269f9d29d78b73152e1b97a587d9de` (2026-11-25). The docs-only PR passed Documentation links, Quality gates and Dependency Review.

The runbook `docs/operations/security-and-webhook-receiver-release-runbook.md` records exact OIDC trust settings and negative token tests, least-privilege `video.tenant.quota.admin` provisioning, full active-tenant quota/legacy ownership reconciliation, and the receiving system's atomic Delivery-ID deduplication contract with concurrency/crash acceptance criteria.

This is an operational contract, not proof of external deployment. Production IdP values, operator scope grants, tenant inventory/policies and receiver-side implementation evidence remain external release gates. Keep `TENANT_JOB_QUOTA_ENFORCEMENT_ENABLED=false` until they are verified; sender-side webhook history does not prevent receiver replay.


## 13. Authenticated public Creative Project API (Issue #79)

**Merged:** PR #187, squash commit `e4b3b0bd7bcc51a1c09e55f2b62e628ef73d4879` (2026-11-25). The synchronized head passed the full required CI matrix and Dependency Review.

Delivered:
- Authenticated tenant-scoped gRPC create/read/list operations for Projects and immutable ProjectRevisions.
- Typed Scene, Shot, Character and Artifact-backed Asset creation; bounded per-type entity listing; presentation-only name/order updates.
- Explicit scope checks: `video.projects:create`, `video.projects:read`, `video.projects:write`.
- Foreign/missing Project resources return non-enumerating NOT_FOUND; missing scopes return PERMISSION_DENIED.
- Revision JSON rejects duplicate object keys and is canonicalized by the repository. Revision-history lists return bounded metadata summaries rather than large snapshots.
- List limits are bounded; caller-supplied Project/Asset/entity IDs are validated.

#79 is not closed: customer/legal retention policy is still required before any retention/deletion automation. No delete RPC was added, and no retention flag was enabled.


## 14. Current portfolio checkpoint — 2026-11-26 (supersedes earlier next-order notes)

This checkpoint incorporates the merges completed after the earlier baseline above. Where an earlier paragraph describes one of these slices as pending, this section is authoritative.

### Newly verified merged increments

- **PR #175 — audited tenant quota policy changes:** append-only policy audit records, monotonically versioned policy updates, and atomic policy-plus-audit writes.
- **PR #178 — sender-side webhook attempt history:** bounded, redacted STARTED/SUCCEEDED/FAILED events tied to the exact Job/Stage/Attempt. A STARTED event without a terminal event remains an unknown external outcome; retries reuse the stable Delivery ID.
- **PR #180 — authenticated operator RPCs:** quota policy provisioning/inventory/audit history and Job-owner-scoped webhook delivery history. Operator identity comes from the verified principal and requires `video.tenant.quota.admin`.
- **PR #184 — creative Asset provenance:** immutable source lineage, exact Job ProjectRevision pins and sealed database-enforced parent relationships.
- **PR #187 — public creative Project API:** authenticated tenant-scoped Project/Revision and typed Scene/Shot/Character/Asset gRPC operations. No deletion API or retention automation.
- **PR #189 — runtime configuration boundary:** OIDC issuer/audience/JWKS are supplied by the deployed identity provider; the repository has no deployment workflow or declared GitHub Environment. Do not use `gh variable set` as a substitute for configuring the running service.
- **PR #190 — Keycloak reference IdP decision:** ADR 0018 selects Keycloak 26.6+ Organizations for the reference deployment profile. This is a provider selection only, not a provisioned IdP or production-ready trust configuration. Never use `organization:*` for tenant-scoped API tokens.
- **PR #192 — native Keycloak organization tenant claims:** the OIDC verifier accepts `OIDC_TENANT_CLAIM=organization`, derives the principal's tenant ID from the immutable `id` in exactly one selected organization, and rejects missing, malformed, ID-less or multi-organization claims. Configure the Organization Membership mapper's Add organization id option; no custom mapper/SPI is required. Quota-admin authorization uses the exact `video.tenant.quota.admin` scope, not the informational `roles` claim. PR #192 merged as `31795c5e3b8b584b093bc689d16890e7a1d4f5a3`; CI and Dependency Review passed.
- **PR #194 — provider-neutral CDN delivery event contract:** adds a validated, UTC-normalized event model bound to an immutable manifest Artifact, optional opaque playback session, coarse edge region, normalized cache outcome and bounded HTTP/response/byte metrics. Canonical SHA-256 fingerprints define replay/conflict identity. No raw viewer/request data is accepted, and no persistence/provider integration is enabled pending an approved retention policy and concrete CDN source. PR #194 merged as `137a3d9dccc2b71a77af82c0de3633dc715f01d1`; full CI and Dependency Review passed.

Issue #74 is closed after the supported Python 3.12 runtime and compatibility work. Its remaining production-shaped staging verification is tracked under #71.

### Current provider status and hard boundaries

1. **Provider identity:** this repository remains the independently operated Transcode Provider. The separate greenfield Video Intelligence Analysis Engine is governed only by [the canonical architecture](../architecture/video-intelligence-infrastructure.md); none of its Temporal, model/GPU, EmbeddingGemma 2, Qdrant or AnalysisRun/Evidence internals belong in this repository.
2. **Published release:** v0.2.0 is the current stable release, pinned to source `44af097dbdd0f719b5f054c9333557801bfff2e7` and immutable image digest recorded at the top of this plan. The v0.1.0 release notes and pre-v0.2.0 publishing checkpoints below are historical only.
3. **Executable provider work:** [Issue #613](https://github.com/mojtaba-arvin/video-service/issues/613) is the remaining provider implementation task: implement and test a versioned Transcode Provider adapter contract against the existing gRPC/domain services. [Issue #620](https://github.com/mojtaba-arvin/video-service/issues/620) / [PR #621](https://github.com/mojtaba-arvin/video-service/pull/621) tracks this v2 boundary reconciliation; #618 / PR #619 is the earlier documentation audit. The machine-maintained [#617 Bootstrap state record](https://github.com/mojtaba-arvin/video-service/issues/617) is not product work and must not be edited manually.
4. **Durable dispatch and admission:** repository implementation and integration tests are merged, but `WORKFLOW_DURABLE_DISPATCH_ENABLED=false`, `WORKFLOW_UPLOAD_ADMISSION_ENABLED=false`, and `WORKFLOW_UPLOAD_ADMISSION_REAPER_ENABLED=false` remain required. Former Issues #212/#214/#215/#238 and #569/#580/#582 are closed; their closure is not evidence of deployed broker, identity, cross-host termination, monitoring, rollback or workload acceptance.
5. **Security and tenant operations:** OIDC/JWKS, ownership, authorization, encrypted secret envelopes and sender-side webhook controls have repository implementations. Former Issues #73 and #315 are closed because remaining receiver/tenant/deployment work is outside this repository's executable scope. Do not enable production tenant quotas or secret resolution without independently provisioned owner-approved evidence.
6. **Resource isolation and scratch:** CPU/memory/PID controls, scratch ownership, legacy task handoff and repository reaper implementations exist. Former Issues #369/#469/#470 are closed because the remaining requirements need deployed-host/operator evidence. Hard filesystem byte quotas and current/high-water accounting are not implemented or accepted. Keep cgroup, scratch, reaper and disk-enforcement flags disabled.
7. **Research and product-owner decisions:** the single-source Sintel pilot is not representative codec/GPU/provider-cost acceptance; edge harness tests are not real edge/network economics; QoE foundations are not player/CDN integration. Former Issues #75/#83/#262/#301/#309 and #261 are closed as non-repository or owner-dependent work. No cost, performance, compatibility, retention or deletion claim may be inferred from those closures.
8. **Retention:** Issue #430 was closed without approval for time-based expiry or legal-hold policy. Preserve published version tags/digests; no automated package expiry/deletion is configured.

This section is the current provider status. The dated implementation checkpoints and issue/branch inventories below are historical evidence only and must not be used as the current backlog or current GitHub state.

### Revised provider execution order

1. Complete [Issue #613](https://github.com/mojtaba-arvin/video-service/issues/613) end-to-end: inspect actual provider gRPC/domain behavior, implement only supported adapter capabilities, add deterministic fake-consumer/compatibility tests, document the contract, and merge only after exact-head required checks pass.
2. Keep optional durable dispatch, upload admission, reapers, cgroup enforcement, tenant quota enforcement and disk enforcement disabled until their independent owner-authorized deployment gates are evidenced. Closed historical Issues are not to be reopened merely to represent external operator work.
3. Do not add Analysis Engine internals or another issue for work that cannot be completed within this repository. Any genuinely new provider-side implementation must have a concrete source-level acceptance contract and repository-owned tests.

### Non-negotiable release switches

- `WORKFLOW_DURABLE_DISPATCH_ENABLED=false` until staging broker/worker, workload identity/secrets, monitoring and rollback are independently accepted.
- `WORKFLOW_UPLOAD_ADMISSION_ENABLED=false` and `WORKFLOW_UPLOAD_ADMISSION_REAPER_ENABLED=false` until owning-host and workload acceptance is independently accepted.
- `ATTEMPT_CGROUP_V2_ENABLED=false` until production worker delegation and termination-receipt acceptance are verified.
- `WORKFLOW_SCRATCH_REAPER_ENABLED=false`, `WORKFLOW_INGESTION_SCRATCH_REAPER_ENABLED=false`, `WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED=false`, and `WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_ENABLED=false` until their respective owning-host, migration and rollback gates pass.
- `TENANT_JOB_QUOTA_ENFORCEMENT_ENABLED=false` and production secret resolution stays disabled until owner-approved tenant/identity/secret provisioning is evidenced.
- No hard disk-quota claim or activation until a filesystem-boundary backend, hard limit and current/high-water accounting are implemented and privileged host acceptance passes.
- No retention/deletion automation until product/legal policy is approved.
- The current published release is v0.2.0. Any future OCI publication must use the current release contract, exact protected-main source, immutable digest and verified provenance; the old v0.1.0 checklist below is historical.

## 15. Job submission application service increment (Issue #76)

**Merged:** PR #196, squash commit `fbbc63877489b975e5c68bed5bb48955bcbe7ede` (2026-11-26). The PR passed Quality gates, Dependency Review, Python 3.9/3.12 regression, PostgreSQL durable repository integration, gRPC/Celery/FFmpeg/storage integration, container build and Linux cgroup v2 acceptance. Documentation links was skipped by the change classifier; it was not a failed check.

Delivered:
- `SubmitJobService` is transport-neutral and owns create-scope authorization, Project/ProjectRevision scope and pair validation, idempotency lookup and workflow repository creation.
- gRPC performs authorization before expensive request expansion/encryption, then maps protobuf input into the application command.
- Legacy Celery dispatch and feature-gated durable outbox configuration remain adapter/repository concerns; no feature flag was enabled.
- Isolated tests cover idempotent replay, repository option passthrough, project authorization, invalid project pairs and denied access.

**Historical next step superseded:** the shared Job status application service was delivered by PR #276 at `d26b71c4451df8fd1ad804c6661d6a4c888c847b`. Durable Job cancellation, MCP adapter behavior, lease fencing and output-only revoke were delivered by PR #316, #335 and #334 (see Sections 16 and 18). PR #198 was closed without merge and is not a dependency.


## 16. Job status application service increment (Issue #76)

**Merged:** PR #276 at `d26b71c4451df8fd1ad804c6661d6a4c888c847b` (2026-11-30). `GetJobStatusService` owns shared Job-status authorization and durable snapshot retrieval; the gRPC adapter retains protobuf response mapping and Redis projection compatibility. Authorization is evaluated for the full requested Job batch before durable snapshots are loaded.

PR #198 was closed without merge. Its old instruction to synchronize the branch and rerun CI before merging is superseded; do not revive or merge that branch.

Durable Job cancellation and the MCP adapter are separate completed increments: PR #316 adds the shared cancellation service and MCP adapter, PR #335 adds the post-lock lease recheck, and PR #334 isolates output-only revoke. See Section 18 and `docs/operations/durable-job-cancellation-and-mcp.md`. Production exposure remains gated by staging, OIDC/JWKS and tenant-policy acceptance.

## 17. Codec benchmark output bitrate correction (Issue #75)

**Merged:** PR #199, squash commit `9ebf8b495b5759e78cf5144651c756688a702136` (2026-11-26). FFprobe now returns container `format.bit_rate` when available; regression coverage includes bitrate and duration.

### Licensed matched-VMAF pilot — 2026-12-13

The controlled CC BY 3.0 Sintel pilot is merged through PR #420; the immutable FFmpeg n7.1.6 pin (PR #424), SVT-AV1 development package/preflight (PR #425), and libdav1d decoder path for AV1 VMAF scoring (PR #429) are also merged. PR #427 was superseded and closed unmerged; the current decoder fix was recreated on current `develop` with maintainer-authored commits.

Post-merge run [#49057303248](https://github.com/mojtaba-arvin/video-service/actions/runs/49057303248) passed on `068e2563e03cd284c4f3475b954c5208d0b999db`. Artifact `sintel-codec-pilot-49057303248-1` (ID `16654177276`) has digest `sha256:264dcd16634a317ab42bf5e2ce02a7de0edffbc931a2611614295c33ffb3ede8`; the downloaded archive digest was independently verified. Corpus manifest SHA-256: `ab45908edf7c6f5b7db5096e4baea65a34131724e13a2b495a7d7f8610fd8a61`.

| Codec | Median VMAF | Median wall time | Median CPU time | Median output bytes |
|---|---:|---:|---:|---:|
| H.264 / libx264 | 93.013418 | 23.71 s | 86.65 s | 9,764,666 |
| HEVC / libx265 | 93.740070 | 52.52 s | 198.27 s | 5,782,525 |
| AV1 / libsvtav1 | 93.207840 | 150.37 s | 533.10 s | 3,285,226 |

Each codec has three repetitions at matched target VMAF 93.0. All 21 observations fully measure encode wall time, CPU time, peak memory, output bitrate and output storage. The source is one 52.25-second 1080p animated trailer, authorized under CC BY 3.0 for this defined CI benchmark.

This is a successful single-source CPU/software-encoder pilot, not representative corpus acceptance or a provider-cost result. GPU compute/utilization, scratch-disk peak, queue wait, network egress, provider storage/transcoding billing, idle/control-plane cost and invoice reconciliation remain unmeasured. No production codec default or general savings claim is selected. Keep #75 and #262 open for representative multi-source, compatibility and hardware/cost evidence.

## 18. Durable cancellation completion (Issues #76, #311 and #333)

**Repository implementation is complete on `develop`.**

- PR #316 merged at `9a6a53e9733d822a4416b77b279a6cfaa926b18c`. It adds the authenticated, idempotent Job-level cancellation request, shared application service, pending/in-flight Outbox suppression, claim/cancel fencing, lease-fenced active-Attempt acknowledgement, terminal event semantics, expired-Attempt recovery and legacy Celery compatibility. Issue #311 is closed as completed.
- PR #335 merged at `a5a13c517f97f5c503576a2c9d8ad7204421b47f`; it rechecks the Attempt lease after waiting for the Job row lock, preventing a stale owner from persisting validation after lease expiry.
- PR #334 merged at `90d41d1cff83030a9610511de7e224e08b9d9d72`; output-only revoke now cancels only the selected output and preserves sibling Stages/Job state. Issue #333 is closed as completed.

The durable request remains distinct from process termination: a valid lease owner must terminate its process tree and acknowledge through the existing fenced Attempt path. Redis force-stop and Celery revoke are compatibility/acceleration signals, not authoritative state.

The prior note that external Job-level cancellation was unimplemented is superseded by these merged changes. The implementation and protocol contract are documented in `docs/operations/durable-job-cancellation-and-mcp.md`. This does not authorize production activation: keep durable dispatch and MCP production exposure behind the separate staging, identity, quota and monitoring gates (#212, #214, #215 and #238).

## 19. Execution status refresh (2026-12-13)

### Verified repository implementation

- **Durable dispatch and Attempt recovery:** the transactional Outbox, PostgreSQL leases, recovery, artifact handoff and capacity reservations are merged. PR #422 merged at `c7b880dbef9e18188d65e119b289f4ffc5666abc`, adding durable Attempt-scope ownership, authenticated termination receipts, supervisor reconciliation and capacity-deferred wake-up recovery; #338, #375 and #426 are closed.
- **Durable cancellation:** PR #316, #335 and #334 complete Job-level cancellation, post-lock lease fencing and output-only revoke semantics (see Section 18).
- **Codec/VMAF:** PR #429 merged at `068e2563e03cd284c4f3475b954c5208d0b999db`; licensed Sintel matched-VMAF run #49057303248 passed and its artifact is recorded in Section 17 and Issues #75/#262.
- **Exact develop CI:** run [#49057303244](https://github.com/mojtaba-arvin/video-service/actions/runs/49057303244) passed Quality gates, Python 3.9/3.12 regression, gRPC-to-Celery-to-FFmpeg-to-storage integration on both Python versions, PostgreSQL durable-workflow tests, Linux cgroup-v2 kernel acceptance, and the Python 3.12 container runtime build. The AWS-free durable-dispatch acceptance and synthetic JIT CMAF benchmark were skipped by change detection in this run; they are not counted as passes here.

### Remaining product and release gates

- **Staging/dispatch:** #212, #214, #215 and #238 still require a real staging broker/worker topology, KMS/STS/IAM/S3 workload identity, legacy Job/callback reconciliation, deployed broker redelivery, alert delivery, measured baselines and rollback evidence. Keep `WORKFLOW_DURABLE_DISPATCH_ENABLED=false`.
- **Process isolation:** Linux CI proves CPU, memory/OOM, PID admission, descendant termination and cgroup cleanup on its runner. PR #435/#442 provide private Attempt scratch for durable media/publication and input/artifact staging; PR #440 provides a read-only mount/capability diagnostic; PR #443 provides a separate private, pre-provisioned session-owned scratch directory for incremental-ingestion assembly with normal/failure cleanup. #369 still requires the actual deployed worker's delegated cgroup-v2 and signing-key acceptance. Issue #72 still needs hard filesystem-boundary quotas/current-high-water accounting, persisted Attempt/session scratch identity and orphan recovery, and migration of remaining legacy Celery shared scratch paths. cgroup v2 does not supply a disk-capacity quota. Keep `ATTEMPT_CGROUP_V2_ENABLED=false` and disk enforcement disabled.
- **Security:** #73 remains open for production OIDC issuer/audience/JWKS and tenant quota-policy provisioning/reconciliation. #315 is receiver-owned atomic Delivery-ID deduplication evidence; sender-side signatures/history do not prove receiver-side replay suppression.
- **Retention:** #261 requires product/legal/data-owner approval. No retention period or destructive deletion behavior is invented.
- **Codec and ingestion measurement:** #262 remains open for a representative multi-source corpus and GPU/hardware telemetry. #301 remains open for fixed-corpus progressive-availability, multi-worker backpressure and p50/p95 evidence. The single-source Sintel pilot does not close either.
- **Edge/cloud:** #83/#309 remain evidence work. The existing same-host pilot does not prove separately provisioned edge hardware or real-network economics.
- **Release artifacts:** PR #434 implements the canonical unreleased `VERSION` sentinel, SemVer validation, release-manifest schema/semantic checks, OCI image labels, and required pull-request candidate-image build/label/runtime smoke checks. Registry/package owner and visibility, cryptographically verified provenance, publication, immutable digest read-back, GitHub Release and release tag remain open. No image or product release is published.

### Historical branch snapshot

The 2026-12-13 branch inventory is superseded by the verified 2026-12-14 merge and branch inventory in section 20. It is retained only as historical context, not as a current branch disposition.

## 20. Attempt-scoped scratch and live branch lifecycle (2026-12-14; verified snapshot 09:55 UTC)

**Merged:** PR #435 at `9435eb66c24fb2532cbeb5240a09909fbf532e84`. Durable workflow media/publication handlers use private Attempt-scoped scratch roots; configured roots are validated for canonical ancestry, trusted ownership and safe permissions. FFmpeg argv preserves literal path characters. Cleanup is deferred when process-tree termination cannot be verified. Its source branch was automatically deleted.

**Merged:** PR #440 at `0896918abe5069faa6b14fe83d3ddc4241ba855c`. It adds a read-only worker mount diagnostic for visible mount identity, filesystem/options, statvfs capacity, effective worker write/search access and process capabilities. It does not select or enforce a quota backend. Exact-head Quality gates and Dependency Review passed; post-merge `develop` validation and separate AWS-free Compose acceptance passed. Its source branch was automatically deleted.

**Merged:** PR #442 at `6f67efa2ead2708e387c5511d7f5ee7f0f708f66`. Durable input reference/source/probe files and artifact-store upload snapshots/byte staging now use Attempt-scoped scratch. The FFprobe unverified-termination path preserves its directory; the process-tree exception type is dependency-light so importing storage does not require optional `psutil`. The CI path classifier now runs runtime regression/PostgreSQL and AWS-free Compose acceptance for these paths. Exact-head Quality gates [#49256950143](https://github.com/mojtaba-arvin/video-service/actions/runs/49256950143) and Dependency Review [#49256432389](https://github.com/mojtaba-arvin/video-service/actions/runs/49256432389) passed. The sealed AWS-free acceptance artifact [#16735234187](https://github.com/mojtaba-arvin/video-service/actions/runs/49256950143) records 10 passing suites on Python 3.9 and 10 on Python 3.12, with zero failed suites/commands. It is explicitly ephemeral integration evidence, not staging/production acceptance. Its source branch was automatically deleted.

**Post-merge validation:** `develop` run [#49258431348](https://github.com/mojtaba-arvin/video-service/actions/runs/49258431348) passed Python 3.9/3.12 regression, PostgreSQL durable-workflow tests, Linux cgroup-v2 kernel acceptance, gRPC/Celery/FFmpeg/storage on Python 3.12, and container build. Its Python 3.9 gRPC/Celery/FFmpeg/storage lane was still in progress at this snapshot; do not claim full post-merge integration until it completes.

**Roadmap PR:** PR #441 is the sole remaining open PR and carries this roadmap refresh. Its synchronized head at this snapshot was `8dfd30ba60864fc8c05bc3a736725a0ba0baeef1`; exact-head Quality gates [#49258738966](https://github.com/mojtaba-arvin/video-service/actions/runs/49258738966) and Dependency Review [#49258738969](https://github.com/mojtaba-arvin/video-service/actions/runs/49258738969) passed. This final documentation-only refresh commit is revalidated separately; pre-refresh checks are not substituted.

**Remaining Issue #72 work:** obtain redacted output from the actual worker/container; select and verify the filesystem-boundary backend from real mount/privilege evidence; implement hard byte enforcement, typed quota-exceeded behavior and current/high-water allocation accounting; persist Attempt scratch-root identity and recover/reap orphan roots after worker loss; migrate remaining legacy Celery task scratch/download/processed paths; persist the already session-owned scratch root/child identity and implement safe ingestion orphan recovery for `IncrementalIngestionService` (it has no Attempt identity); and run privileged Linux acceptance against the selected backend. Keep disk enforcement and `ATTEMPT_CGROUP_V2_ENABLED` disabled until deployed-host acceptance passes.

**Live branch inventory at snapshot time:** exactly two refs — protected `develop` at `6f67efa2ead2708e387c5511d7f5ee7f0f708f66` and the sole remaining PR #441 documentation branch. PR #435, #440 and #442 refs are verified absent after automatic deletion. Branch and open-PR inventories were fully paginated (page 1 returned 2 refs / 1 open PR; page 2 returned zero). No unrelated refs were deleted or rewritten.


## 21. Incremental-ingestion scratch lifecycle correction (2026-12-14)

PR [#443](https://github.com/mojtaba-arvin/video-service/pull/443) is merged on `develop`. `IncrementalIngestionService.finalize` already has private session-owned assembly scratch: it validates the configured pre-provisioned root, creates a unique directory with a hashed session prefix, verifies containment/private permissions, and cleans on normal and exception exits. The remaining Issue #72 work is persistence of the session scratch identity and safe orphan recovery after abrupt worker loss; do not describe the basic session-owned lifecycle as unimplemented. This does not establish a filesystem quota or high-water accounting.


## 22. Documentation and local development refresh (2026-12-15)

The repository documentation and developer entry point are being reconciled against the merged `develop` implementation and the six-outcome roadmap under Issue [#464](https://github.com/mojtaba-arvin/video-service/issues/464) and PR [#465](https://github.com/mojtaba-arvin/video-service/pull/465).

- The root README is the product landing page; it no longer describes the original external-network Compose overlays or separate service repositories.
- The [documentation index](../README.md) separates product architecture, operations, accepted ADRs, engineering references, and historical research.
- The [verified current-state document](../architecture/current-state.md) replaces the 2021-era static architecture review and distinguishes merged code from disabled rollout paths and external acceptance.
- The supported local environment is the root [`compose.yaml`](../../compose.yaml), with PostgreSQL migrations, Redis, RabbitMQ, S3Mock, local HTTPS Keycloak Organizations-based OIDC, and TLS-protected gRPC. The local profile uses development-only credentials and keeps `WORKFLOW_DURABLE_DISPATCH_ENABLED=false` and `ATTEMPT_CGROUP_V2_ENABLED=false`.
- Local Compose startup and smoke acceptance are repository-owned CI work. They do not prove staging/production KMS/STS/IAM, deployed broker redelivery, cgroup delegation, hard disk quotas, backups, or production readiness.
- Repository-bootstrap policy documents remain under their declared Bootstrap ownership and are indexed separately from product architecture; they are not deployment or product-roadmap requirements.

This section supersedes earlier README setup instructions and older documentation snapshots where they conflict with the current local Compose entry point or the verified implementation inventory. The PR is not considered accepted until its exact-head required CI checks pass.


## 23. Issue #72 host-local scratch reaper repair — 2026-12-16

PR [#467](https://github.com/mojtaba-arvin/video-service/pull/467) merged normally into protected `develop` at `d0e22dbcb5d5500673f5c550d7d8532e795f1e2e`. It adds a generalized scratch ownership ledger, legacy Attempt-table compatibility view/trigger, descriptor-relative no-follow path operations, and a host-local reaper. Deletion remains gated by terminal Attempt state, released lease fields, a matching cleaned process-scope record, and authenticated termination receipt. The reaper flag remains disabled by default.

All 12 findings from the initial CodeRabbit review have maintainer replies and resolved inline threads. Repairs include multiple same-purpose child directories, partial-allocation rollback, lease-loss-safe missing-child handling, bounded cleanup quarantine, per-claim I/O classification, canonicalized ingestion-root aliases, worker-scoped candidate selection, stale root-path/device/inode quarantine, and eligible-row filtering before batch limits. Migration 0027 preserves the old Attempt table contract through an updatable compatibility view and trigger, and downgrade retains Attempt-owned history while refusing only future ingestion-owned rows.

The previous exact-head run on `b72e8357dbd3f6c32c5607562a84d80e02291dca` exposed a PostgreSQL `FOR UPDATE`/outer-join error and a missing `first()` method in the migration-test result stub. The code repair commit `f2f7927392010e1a4b685c08ed5265ff4fa465a3` replaced the outer join with a `NOT EXISTS` scope predicate and completed the test stub; later code commits added stale-root-path quarantine and its regression. Code-bearing head `5b16acd173de5b371e35fb75f921d6198688b47c` and documentation-only head `c9621cac8046f4c14840951d3188b9b5e555e0c9` passed required Quality gates and Dependency Review, including both 1,000-test Python suites, local Compose smoke, PostgreSQL migration/full-chain, incremental-ingestion, durable repository, outbox, secret-envelope, and executor/artifact handoff. The follow-up repair code and tests are now on `a834a3711354cc76086fae23b5c7dce7ff057df6`: PostgreSQL legacy-view/downgrade integration tests, Stage-first lock-order assertion, root-open race regression, isolated worker fixtures, and ALLOCATING retry regression. The first repair-head run exposed three test-harness issues; they were corrected before merge. The final PR head `984194edd76a7fa7efa560d8d767fa42211807d6` passed required Quality gates and Dependency Review and merged as `d0e22dbcb5d5500673f5c550d7d8532e795f1e2e`. Optional benchmark, VOD E2E, container build, AWS-free dispatch, and privileged cgroup jobs were skipped by change classification.

The follow-up CodeRabbit implementation findings are addressed and all inline threads are resolved: PostgreSQL legacy-view DML and MISSING downgrade integration tests, child-identity-aware legacy state mapping with retained audit reason, Stage → Attempt → scratch lock order, root identity recheck before MISSING, isolated worker IDs for shared-PostgreSQL fixtures, and retryable ALLOCATING state/counting. The latest CodeRabbit check on repair code head `cbdb70a3a19f24a024184aeafb95768eb8d2d7ee` is neutral (`Review rate limited`), not a passing review. The follow-up formal `CHANGES_REQUESTED` decision was dismissed after all findings were fixed and all inline threads were resolved; this does not bypass required Quality gates on the exact current PR head. The active ruleset requires Quality gates and no approval count.

Implementation update — 2026-12-16: The ingestion sequence now includes PR #473 (`50d722d06400ab2e21be60ad2392ef5a866af0c8`, finalization lease/migration 0028), PR #475 (`712a91db1d51f408ef49f8ead8f9e1308e1a5419`, legacy path validation), PR #479 (`8011aedebc8fe643ee828c69020779f2006b2f64`, worker/boot identity/migration 0029), and PR #482 (`013ddab5a40042e037a21d0a06d833302240991a`, conditional durable scratch registration, root/child device+inode, owner-fenced cleanup). Scratch registration requires an explicit root, known worker/boot identity, and readable finalizer PID/start-ticks/PID-namespace identity; otherwise scratch may exist without an ownership row. Process-aware finalizer recovery arrived in PR #487, merged at `c608fa49c404e0b1173b5ebbaa9054cc5877a13f`; it requires prior-process terminality before expired-lease takeover, fences cancellation arbitration, and reconciles immutable published source objects. Issue #483 is closed. The separate host-local Ingestion reaper in PR #488 for #485 merged at `e1a70323a5029856d3d4ca5294ea2cabcae25367` from exact head `42ca7216f7ca5b1a011dbb3282ef850f5b4258e9`. Quality gates run [#49722528087](https://github.com/mojtaba-arvin/video-service/actions/runs/49722528087) and Dependency Review [#49722528141](https://github.com/mojtaba-arvin/video-service/actions/runs/49722528141) passed. It adds generic host identity independent of cgroup v2, bounded claims/retries/quarantine, root/child/process identity checks, PostgreSQL and filesystem/process tests, a dedicated CLI, and an operator runbook. The flag remains disabled pending actual owning-host acceptance; no deployment enables it.

Branch lifecycle: PR #487 and #488 source branches were automatically deleted after merge. The superseded `work/issue-483-process-recovery` ref returns 404 on exact Git ref lookup and is absent from the complete branch inventory. PR #489 merged the replacement ingestion documentation and its source ref was automatically deleted; PR #484 was closed as superseded, and `docs/issue-470-state-after-482` was deleted through Gateway GH-005 request #7113 under batch authorization #7110 with exact-SHA/default-SHA verification and 404 read-back. PR #491 merged ADR 0022 and its source ref was automatically deleted; PR #490 was closed as superseded, and `docs/issue-469-legacy-task-scratch-contract` was deleted through Gateway GH-005 request #7112 under the same batch authorization after both changed files matched `develop` byte-for-byte. PR #492 merged at `aa7b038e7d6976aed21b5ff7358487763217704e`; its `work/issue-469-execution` source branch was automatically deleted. PR #495 merged at `679852f3cbb7cff978da8cbe4aa07e086cfb862f`; its source branch was automatically deleted. Gateway GH-005 request [#7210](https://github.com/mojtaba-arvin/github-agent-gateway/issues/7210) deleted the superseded duplicate ref; exact-ref read-back returned 404 and the merge-base comparison showed ahead_by=0, behind_by=6, changed_path_count=0. The complete branch inventory now contains only protected `develop`. Gateway GH-022 target-App qualification is recorded in issue #6909. No archive tags, force-pushes, or protection bypasses were used.

### Remaining Issue #72 gates

1. Obtain redacted diagnostic output from the actual worker/container.
2. Select the filesystem-boundary quota backend from actual mount, filesystem, and privilege evidence.
3. Implement hard byte enforcement, typed quota-exceeded behavior, and current/high-water allocated-byte accounting.
4. Verify Attempt-owned orphan recovery on the actual deployed worker; do not enable the reaper flag from CI evidence alone.
5. PRs #497–#502 establish the durable execution ledger, `LEGACY_TASK` scratch-owner linkage, safe scratch/session primitives, S3 file-object streaming and lease heartbeats. PR #503 wires `download_input`, `analyze_input` and `inputs_funnel` behind the default-off `WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED` switch; PR #518 adds bounded consumer lookup and lease-fenced cooperative release. PR #526 merged at `c7bff4a857b1538f575423deb269c3e93c97353f`, completing immutable output-consumer registration, worker-owned handoff/re-fetch for playlist, thumbnail and watermark tasks, task-ID-bound prepared results, backend-`SUCCESS`-ordered consumer completion, pending-proof retention, and late acknowledgement/reject-on-worker-loss. Exact-head CI run [#50222770303](https://github.com/mojtaba-arvin/video-service/actions/runs/50222770303) and post-merge full validation [#50223331155](https://github.com/mojtaba-arvin/video-service/actions/runs/50223331155) passed. Issue #505 is complete and #506 is closed after its full acceptance matrix passed. Remaining #469 scope is shared-root retirement, owning-host reaper acceptance, path safety, secure source-reference resolution, and compatibility/migration rollback. Keep both scratch flags disabled and retain legacy roots/mounts.
6. Complete #470 through child #485. PRs #473/#477/#479/#482 provide the finalization lease, session-owned chunk/final-source staging, worker/boot identity, durable `INGESTION` scratch registration, root/child device-and-inode persistence, and owner-fenced normal cleanup. Scratch registration has a separate prerequisite: an explicit scratch root, worker/boot identity, and readable finalizer PID/start-ticks/PID-namespace identity; if any are unavailable, scratch may still be created without an ownership row. Finalization-lease recovery has its own identity prerequisite: in the current implementation, `ATTEMPT_CGROUP_V2_WORKER_ID` defaults empty, so a finalizer can acquire a lease without host/process identity; if it crashes, retry and cancellation cannot verify the prior process and must reject takeover. Configuring an ID later does not repair the stored lease identity. PR #488 introduces `WORKFLOW_HOST_WORKER_ID` as the cgroup-independent identity, but it must be configured before new finalizers start and kept stable (use the old cgroup worker ID value during migration). PR #487 completed process-aware finalizer recovery, safe expired-lease takeover/cancellation arbitration, and immutable object/checksum reconciliation; Issue #483 is closed. PR #488 merged at `e1a70323a5029856d3d4ca5294ea2cabcae25367` after exact-head Quality gates and Dependency Review passed. Remaining acceptance is actual host-local validation before enabling its independent flag.
7. Complete privileged Linux acceptance against the selected backend.

Keep `ATTEMPT_CGROUP_V2_ENABLED=false` and disk enforcement disabled until deployed-host acceptance passes. The reaper increment does not close #72 or imply filesystem quota enforcement.

### Other active roadmap gates

- #73: production OIDC/JWKS and tenant-policy provisioning/reconciliation, legacy unowned-Job reconciliation, approved secret migration, staging evidence, and receiver-owned replay suppression (#315).
- #369: deployed cgroup-v2 delegation and signed termination-receipt acceptance.
- #430: product `0.1.0` is published as GitHub Release/tag [`v0.1.0`](https://github.com/mojtaba-arvin/video-service/releases/tag/v0.1.0) at source `d72cbc1b63df057fc55497ff0e35daa8bf451ad7`. Main CI [#50275218721](https://github.com/mojtaba-arvin/video-service/actions/runs/50275218721) and release workflow [#50279024707](https://github.com/mojtaba-arvin/video-service/actions/runs/50279024707) passed. GHCR image `ghcr.io/mojtaba-arvin/video-service` was published and smoke-tested by immutable digest `sha256:513b52dbe534985fc69408f4cd25b34767ef3b507dc8737c1a7edd731d5c129b`; signed provenance was independently verified and `release-manifest.json` attached to the Release. Package visibility/anonymous pull and retention still need independent verification.
- #261, #262, #301, #309, #315: data-retention approval, licensed multi-source codec/GPU corpus, ingestion/backpressure measurement, real edge/network economics, and receiver-side webhook deduplication remain evidence/owner-dependent gates.


## 24. Ingestion scratch recovery and remaining host acceptance (2026-12-16)

**Merged implementation:** PR #487 completed process-aware ingestion finalizer recovery at `c608fa49c404e0b1173b5ebbaa9054cc5877a13f`; Issue #483 is closed. PR #488 completed the separate host-local Ingestion scratch reaper for Issue #485 at `e1a70323a5029856d3d4ca5294ea2cabcae25367`; its exact-head Quality gates run [#49722528087](https://github.com/mojtaba-arvin/video-service/actions/runs/49722528087) and Dependency Review [#49722528141](https://github.com/mojtaba-arvin/video-service/actions/runs/49722528141) passed. Issue #485 is closed. The implementation uses generic `WORKFLOW_HOST_WORKER_ID`, terminal-session and lease-gated claims, process/root/child identity verification, quarantine, bounded retries, descriptor-relative no-follow deletion, a dedicated CLI, and an operator runbook.

**Registration and activation boundary:** durable `INGESTION` ownership registration requires a non-empty explicit `WORKFLOW_INGESTION_SCRATCH_ROOT`, known worker/boot identity, and readable finalizer PID, process start ticks, and PID-namespace identity. If any prerequisite is unavailable, finalization may create scratch without an ownership row; such scratch is not recoverable through the ledger. The Ingestion reaper has its own `WORKFLOW_INGESTION_SCRATCH_REAPER_ENABLED` flag, which remains false by default. No deployment or Compose profile enables it. Merged implementation and CI do not establish owning-host acceptance.

**Remaining Issue #72 work:** verify Attempt and Ingestion reaper behavior on the actual owning worker host; obtain redacted worker/container mount and privilege diagnostics; select a filesystem-boundary quota backend from that evidence; implement hard byte enforcement and current/high-water allocated-byte accounting; complete privileged Linux acceptance; and retain both reaper and disk-enforcement flags disabled until those gates pass. Issue #469 remains open for migration of the live legacy Celery download/process scratch paths to durable per-execution ownership, including cross-task handoff, retry, revoke, duplicate-delivery, and worker-loss behavior. Do not remove legacy roots or mounts before migration and rollback acceptance.


## 25. Legacy Celery scratch execution implementation (2026-12-16)

ADR 0022 was accepted in merged PR #491. The first runtime/schema implementation slice merged in PR #492 at `aa7b038e7d6976aed21b5ff7358487763217704e`: durable `workflow_legacy_task_executions` ledger, `LEGACY_TASK` scratch-owner linkage, idempotent Job/stage binding, worker/boot/process-bound leases, hashed tokens, immutable handoff digest/size, and register-before-create/activate-after-inode repository operations. PostgreSQL migration/repository tests, Python 3.9/3.12 regression, documentation links and Local Docker Compose smoke all passed.

The host-local `LegacyTaskScratchReaper` merged in PR #495 at `679852f3cbb7cff978da8cbe4aa07e086cfb862f`. It adds terminal-execution-gated cleanup claims, host-scoped claims, bounded retry/quarantine, descriptor-relative no-follow deletion and exact PID/start-ticks checks. Its configuration is disabled by default; the operator instructions are in [the Legacy Task scratch reaper runbook](../runbooks/legacy-task-scratch-reaper.md). Its exact-head PostgreSQL repository/filesystem tests, Python 3.9/3.12 regression, docs links and Local Docker Compose smoke passed.

This is not a production cutover: PR #526 completed repository-owned output-consumer fan-out and worker-owned handoff integration, and #506 is closed after its full CI acceptance matrix passed. PR #536 merged direct-child/prefix/symlink guards for the legacy cleanup path, but parent #469 remains open for owning-host reaper validation, shared-root/Compose-mount retirement after every live call site migrates, secure source-reference resolution, path-safety/quarantine, and compatibility/rollback. No legacy scratch root or Compose mount is removed, and neither runtime flag is enabled.


## 26. Opaque legacy input dispatch and worker-owned consumer handoff — 2026-12-17

PR [#520](https://github.com/mojtaba-arvin/video-service/pull/520) merged at `70c7dd4eee1fd12dc3b6bffb7356a91f5045e946` and advances #506 with the opaque input-dispatch and worker-owned handoff foundation.

- Initial input execution rows and immutable private source locators are registered atomically before legacy Celery dispatch. In scratch mode, `check_input_key` and `download_input` receive opaque execution IDs only; they resolve source bucket/key/name inside the worker and reject raw source-key task arguments.
- Retryable input-download failures retain the internal source locator and create deterministic retry executions. Successful retry handoff clears the failed predecessor locator. Celery task results and cache metadata carry opaque execution IDs, not source keys, local paths, or lease tokens.
- `analyze_input` resolves source references in the worker and verifies immutable content SHA-256 and size on cross-worker re-fetch. The process-local `LegacyTaskConsumerHandoff` creates deterministic `PROCESS_OUTPUT` child executions, verifies/re-fetches the handoff, and keeps local paths and lease capabilities out of serialization.
- Consumer completion is atomic across the child execution and parent consumer ledger. Retryable failures leave the parent consumer pending; active child attempts fence later generations. Private source locators are erased after terminal ownership is complete.

**Merged PR #526 — output-consumer integration:** `c7bff4a857b1538f575423deb269c3e93c97353f` wires the complete immutable output-consumer set before fan-out and worker-owned handoffs into `create_playlist`, `generate_thumbnail`, and `add_watermark`. It persists each JSON task result and exact consumer bindings in PostgreSQL `workflow_legacy_task_consumer_results` (full task-ID SHA-256, result SHA-256, 1 MiB cap, seven-day TTL for terminal bindings; pending consumers retain replay proof with a rolling 24-hour extension). Child executions transition to terminal `COMPLETE` with `PROCESSING_COMPLETE` while parent consumers stay `PENDING`; Celery then persists backend `SUCCESS`, after which the success-return hook finalizes the exact consumer and deletes the prepared result. Redelivery reclaims active children only through lease/process-identity fencing; output tasks use late acknowledgement and reject-on-worker-loss. Exact-head CI run [#50222770303](https://github.com/mojtaba-arvin/video-service/actions/runs/50222770303) passed.

**Rollout remains disabled:** `WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED=false` and `WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_ENABLED=false`. Do not remove legacy roots or mounts.

**Remaining acceptance under #469:** PR #536 fences the legacy compatibility cleanup path; PR #538 covers reaper path-traversal, symlink-root, and foreign worker/boot quarantine; PR #543 rejects traversal, absolute, drive-qualified, and nested request IDs for both legacy roots. Repository-level source-reference resolution is lease-fenced and digest-bound. PR #540 covers input-stage flag-off rollback; merged PR #552 adds a default-off output-consumer fallback regression; PR #554 preserves already-queued input/output execution messages after flag rollback based on opaque execution metadata while new dispatch remains gated. Exact-head PR #554 CI [#50325052474](https://github.com/mojtaba-arvin/video-service/actions/runs/50325052474) passed Python 3.9/3.12 and PostgreSQL durable-workflow tests. PR #558 merged at `0e2614bd21156f21771e53a9e8d513f37c6f5eae` and gates playlist, thumbnail, and watermark consumer metadata on `WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED`; the default-off path now stays outside the scratch handoff wrapper. Enabled/disabled task-graph tests and the explicit default-off VOD E2E fixture are included. Exact-head full CI [#50360435893](https://github.com/mojtaba-arvin/video-service/actions/runs/50360435893) passed all 15 jobs on Python 3.9/3.12, Redis/Celery recovery, process-kill/restart, PostgreSQL, container, Compose, cgroup-v2, JIT CMAF, and AWS-free dispatch. The task branch auto-deleted; both scratch flags remain disabled. This does not close owning-host acceptance or the mixed-version migration/rollback rehearsal. Exact-head PR #543 CI [#50258365482](https://github.com/mojtaba-arvin/video-service/actions/runs/50258365482) passed Python 3.9/3.12 and PostgreSQL durable repository tests. Still prove owning-host reaper safety and worker/boot behavior on the actual host; rehearse a live mixed-version owning-host drain/rollback and verify the reaper/worker identity gates; retire shared TMP roots and Compose mounts only after all live call sites migrate. Issue #506 is closed after the output-consumer acceptance matrix passed. Do not enable either flag until all parent gates pass.

**Branch governance:** Gateway GH-005 request [#7884](https://github.com/mojtaba-arvin/github-agent-gateway/issues/7884) deleted the frozen `develop` ref after a live preflight verified no unique commits or remaining dependencies. `main` at `0e2614bd21156f21771e53a9e8d513f37c6f5eae` is the sole long-lived integration branch; active ruleset [#27483712](https://github.com/mojtaba-arvin/video-service/rules/27483712) is `Protect main`.


## 27. Licensed codec pilot evidence refresh (2026-12-18)

The fixed decoder issue is resolved and the full licensed Sintel H.264/HEVC/AV1 pilot passed on merged commit `068e2563e03cd284c4f3475b954c5208d0b999db` ([run #49057303248](https://github.com/mojtaba-arvin/video-service/actions/runs/49057303248), artifact ID `16654177276`). The artifact is SHA-256 pinned and includes the CC BY 3.0 source manifest, toolchain fingerprints, raw JSONL and report. Three selected-CRF repetitions per codec reached the VMAF 93 target. Median H.264, HEVC and AV1 encode times were 23.711 s, 52.524 s and 150.372 s respectively; median output sizes were 9,764,666, 5,782,525 and 3,285,226 bytes. A derived normalized resource index using `relative-resource-index-v1` is 90.3926, 205.6467 and 588.4351 RUNIT respectively. Memory GiB-seconds are computed per repetition as peak RSS × that repetition's encode wall time, then the median of those products is used. RUNIT is explicitly not USD/EUR or provider billing.

This closes the earlier AV1 decoder failure and supplies the first licensed-source comparison, but not the P1 evidence gate: #262 still requires a representative multi-source corpus and GPU/device/driver telemetry; #75 still requires broader content and player/device compatibility plus GPU, scratch, egress, retention, idle and provider-invoice measurements. #301 still requires a separate fixed-corpus progressive-ingestion comparison with first-useful-prefix/final-artifact p50/p95 and multi-worker backpressure. No codec default is changed, no cost-saving claim is made, and no provider-billing total is inferred.


## 28. Product release and live branch inventory reconciliation (2026-12-18)

**Product release:** `VERSION=0.1.0` is published as Git tag and GitHub Release [`v0.1.0`](https://github.com/mojtaba-arvin/video-service/releases/tag/v0.1.0), targeting exact source commit `d72cbc1b63df057fc55497ff0e35daa8bf451ad7`. Protected-main CI [run #50275218721](https://github.com/mojtaba-arvin/video-service/actions/runs/50275218721) and the tag-triggered Product OCI release [run #50279024707](https://github.com/mojtaba-arvin/video-service/actions/runs/50279024707) both succeeded. The release built and smoke-tested the image before publication, pushed version and source-SHA tags, pulled and smoke-tested the registry digest `sha256:513b52dbe534985fc69408f4cd25b34767ef3b507dc8737c1a7edd731d5c129b`, generated signed Build Provenance, independently verified the attestation, and attached the machine-readable `release-manifest.json` to the GitHub Release. Deployment must pin the digest. Package visibility/anonymous pull access and retention remain unverified; no public-visibility claim is made.

**Branch lifecycle:** live GitHub branch inventory at baseline `d72cbc1b63df057fc55497ff0e35daa8bf451ad7` returned only protected `main`; the open-PR inventory was empty. All five cleanup refs listed in the historical closed Issue #527 were individually checked and returned 404: `work/issue-505-execution`, `fix/issue-505-clean-pr-history`, `fix/issue-505-merge-history`, `fix/issue-469-fence-legacy-removal-paths`, and `test/issue-469-legacy-request-path-traversal`. They are no longer live cleanup work. Any new task branch must have a current Issue/PR dependency and follow the canonical [human branch-naming policy](../engineering/branch-naming.md); the reserved `work/issue-N-execution` ref is used only for the atomic Issue-claim procedure. Merge through protected `main` and verify auto-deletion.

**Remaining external/repository acceptance:** #430 is limited to package visibility/anonymous pull and retention policy read-back. #469 still requires owning-host reaper acceptance, a live mixed-version drain/rollback rehearsal, and final shared-root/Compose-mount retirement. PR #554 provides repository-level in-flight message continuity only; it does not establish deployed-host acceptance. #72/#470 still require actual worker-host filesystem/cgroup evidence, quota backend selection, hard byte enforcement, and privileged Linux acceptance. Keep scratch, reaper, durable-dispatch, cgroup and disk-enforcement flags disabled until their individual acceptance gates pass.
