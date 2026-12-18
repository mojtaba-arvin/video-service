# Product execution plan

> **Current branch policy (2026-12-17):** `main` is the only supported PR/CI integration branch. References to `develop` in the dated checkpoints and merged-PR history below describe the branch state at those historical points; they are not current instructions to target `develop`.

- **Status:** Active product plan
- **Baseline:** `dc93324abc8f8ee6e70489764c06f1ab1ddbc20a` (merged PR #173)
- **Last reviewed:** 2026-12-16
- **Parent backlog:** [Issue #54](https://github.com/mojtaba-arvin/video-service/issues/54)
- **Planning rule:** Sequence by dependency and risk; execute independent workstreams in parallel.
- **Status precedence:** Sections 1–5 are strategic constraints. The latest dated execution-status section is authoritative; earlier dated checkpoints are retained as history and must not override later verified state. The [verified current-state document](../architecture/current-state.md) is the implementation inventory, and the [roadmap](../roadmap/README.md) is the outcome-status index.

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

**Governance state (2026-11-24):** the active `Protect develop` ruleset now requires pull requests and the stable aggregate `Quality gates` check, preserves deletion/non-fast-forward protection, and has no bypass actors. Verify the required check on a PR targeting `develop`; keep this gate green.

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

Baseline on `develop` as verified on 2026-11-25 (post-merge state):

- **PR #151 merged** as `ead3c17de2f74223f25908f05f2600574b515b41`: transactional dispatch outbox, PostgreSQL Attempt leases/recovery, artifact handoff, KMS envelope secret storage and opt-in durable gRPC CreateJob path. CI and Dependency Review passed on the merged head. Durable dispatch remains disabled by default; live KMS/STS/IAM, legacy callback Job reconciliation and deployed broker redelivery remain release gates.
- **PR #152 merged** as `0ec1a13a4e7a9c1ca2dfcfe1399761ea758a1c1b`: provider-neutral workload classification for typed operations, including `NETWORK_IO` webhook delivery.
- **PR #153 merged** as `a2ce4d8afe4d82241025c9bc77e5eb9d08c80803`: reusable versioned creative workflow definitions, canonical fingerprints, DAG validation and Job-specific instantiation.
- **PR #154 merged** as `4062b6998b5fd6b1e0bd7b01de900f01f4137663`: Python 3.12.11 Alpine 3.22 production image, refreshed pins, same-base FFmpeg/FFprobe and startup Protobuf generation. Image/import/media-tool smoke and CI passed; full broker-backed VOD and migrations inside this image remain operational acceptance work.
- **PR #156/#168 merged** as `d546607e20ea6fcec4859688ebed9286bcf0b3da` / `06a53f51b1fad0ea1dd0a1eaac6ffeb2c69097ba`: Attempt-scoped cgroup v2 CPU/memory limits are wired through durable playlist, thumbnail and watermark processing; kernel counters persist on success and failure.
- **PR #171 merged** as `c54f60a3c43acfecae4c68bc047a7e74fa417443`: native `clone3(CLONE_INTO_CGROUP)` admission enforces per-Attempt `pids.max` from process creation. The Linux acceptance job verifies CPU, memory/OOM, PID rejection, descendant termination and cleanup. Disk quotas and production delegated-root verification remain open.
- **PR #173 merged** as `dc93324abc8f8ee6e70489764c06f1ab1ddbc20a`: ADR 0011 defines hard per-Attempt scratch-disk isolation constraints. This is a design decision only; no disk quota backend or runtime flag is enabled.
- **PR #157 merged** as `f75a332ef6a06d2230ef147f593b9e535e7b9f01`: full VOD + Redis/Celery recovery matrix on Python 3.9 and 3.12.
- **PR #170 merged** as `6c375c52dc28d181c9d5ea69c291ceecd640044b`: atomic per-tenant active-Job admission uses the authenticated tenant for both legacy and durable CreateJob paths. The flag remains off until every tenant has an explicit policy; operator provisioning and policy-change audit history are not yet delivered.
- **Governance #148:** ruleset `Protect develop` now requires PRs and `Quality gates`, with no bypass actors. Issue #148 is closed; PR #171 demonstrated the required `Quality gates` check on a PR targeting `develop`.
- **Security #73 remains partial**: OIDC gRPC authentication, request principals, scope checks, durable Job ownership, DNS-pinned SSRF-resistant webhook transport, bounded timeouts, redirect rejection, sensitive-log redaction, HMAC callback signing and atomic tenant quotas are merged. PR #175 added audited quota-policy provisioning/inventory repository primitives; PR #178 added redacted sender-side webhook attempt history; PR #180 exposes quota provisioning, policy inventory, quota audit inspection and Job-owner-scoped webhook history over authenticated gRPC; PR #185 adds the production OIDC/operator/tenant reconciliation and receiver-side atomic replay runbook. Still open: production issuer/audience/JWKS and admin-scope issuance, receiver-side implementation and replay evidence, provisioning every active tenant and legacy-resource reconciliation.
- **Durable dispatch rollout remains disabled**: CI does not establish production KMS/STS/IAM policy, live S3 behavior, legacy callback migration or automatic broker redelivery in the deployed topology.

Next execution order:

1. **#72 — close the remaining resource-isolation gap.** PID admission is now atomic and tested with `clone3(CLONE_INTO_CGROUP)`. ADR 0011 records the disk-isolation constraints. Implement a real per-Attempt filesystem quota backend only after worker mount/quota capability evidence; verify delegated CPU/memory/PID controllers and limits on the actual worker host. Keep the feature flag off until this evidence exists.
2. **#73 — complete security operations.** Configure the production OIDC issuer/audience/JWKS and ensure only the operator identity receives `video.tenant.quota.admin`; provision and reconcile an explicit policy for every active tenant through the new RPCs. Keep `TENANT_JOB_QUOTA_ENFORCEMENT_ENABLED=false` until that inventory is complete and legacy ownership is reconciled. Document and test the receiver's atomic Delivery-ID dedup transaction in the receiving system; sender-side history is already merged in PR #178.
3. **#71 — complete operational acceptance.** Keep `WORKFLOW_DURABLE_DISPATCH_ENABLED=false`; rehearse migrations and the complete broker-backed VOD path inside the exact Python 3.12 production image, then verify live KMS/STS/IAM, legacy callback inventory/drain, deployed broker redelivery, worker-loss recovery, observability and rollback in staging before activation.
4. **#79 — complete the remaining P0 long-running workflow surface.** PR #176/#181 provide tenant-owned Projects/Revisions and typed references; PR #184 adds attempt-bound immutable Asset provenance and exact Job ProjectRevision pinning; PR #187 now exposes those operations through authenticated tenant-scoped gRPC. The remaining gate is customer/legal-approved retention/deletion policy; do not invent a retention period or automate deletion.
5. **#80 — implement deterministic CPU admission and tenant fairness** after quota provisioning/audit and resource metrics are operational; defer GPU/Spot policies.
6. **#75/#82 — prepare licensed benchmark corpus and CDN telemetry correlation in parallel**, with privacy/retention controls.
7. **#76 — implement MCP only after shared authorization, quota and audit contracts are complete.**
8. **#301 — measure the merged incremental-ingestion path on an approved fixed corpus and across multiple workers.** The foundation (#84, PR #300) and downstream Stage activation (#302, PR #344) are merged; performance benefit and production rollout remain unproven.
Issue #74 is closed: the required Python 3.12 migration CI, migration-chain checks and full VOD compatibility lanes passed. The remaining exact production-image/staging rehearsal is tracked under #71, not as an open runtime-migration implementation issue.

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

### Current P0 status and hard boundaries

1. **#71 — durable dispatch operational acceptance remains open.** The transactional outbox, relay, plan/Attempt claims and integration coverage are merged. Keep `WORKFLOW_DURABLE_DISPATCH_ENABLED=false`. Production/staging proof is still required for actual KMS/STS/IAM and S3 policies, legacy Job/callback inventory and drain, deployed broker redelivery after acknowledgement loss, worker-loss recovery, alerts and rollback. CI's explicit re-dispatch after SIGKILL is not proof of automatic broker redelivery in the deployed topology.
2. **#72 — resource isolation remains partial.** CPU/memory/PID enforcement is implemented and real-kernel CI tested. Disk capacity is not enforced. Do not use cgroup `io.max`, periodic `du`, or shared-directory cleanup as a hard quota. Select a filesystem project-quota or per-Attempt volume backend only after inspecting the actual worker filesystem, mount options, container privileges and quota support. Verify delegated cgroup controllers on the real worker host. Keep `ATTEMPT_CGROUP_V2_ENABLED=false` until host evidence exists.
3. **#73 — service security code is substantially delivered; production security operations remain open.** OIDC verification, tenant ownership, SSRF-resistant outbound transport, HMAC signing, sender history, audited quota administration and the receiver replay runbook are present. Still required: provision a real IdP and verify issuer/audience/JWKS/key rotation; grant the operator scope to named identities only; reconcile every active tenant and legacy-unowned Job before enabling `TENANT_JOB_QUOTA_ENFORCEMENT_ENABLED`; implement and test receiver-side atomic Delivery-ID deduplication in the receiving application. No production values or tenant policies may be guessed.
4. **#79 — the Project API and provenance are delivered.** The only remaining acceptance area is customer/legal-approved retention, deletion scope, legal hold and audit-retention policy. Keep retention/deletion disabled and do not invent a retention period or add delete automation.

### Revised product execution order

- **Parallel engineering lane 1 — #76 application-service extraction before MCP:** PR #196 has now extracted authenticated Job submission, scope checks, ProjectRevision authorization, idempotency and durable repository creation into `SubmitJobService`; gRPC retains protobuf mapping, Redis response metadata and the legacy Celery adapter. This is the first slice only. Status still combines durable snapshots with Redis projections in `GetResultsMixin`; cancellation currently authorizes through the durable repository but performs legacy Redis/Celery signaling without a durable Job cancellation transition. Extract status read/authorization next. Before extracting cancellation or exposing MCP, define a durable cancellation state transition and worker/relay cancellation semantics so a durable Job cannot remain RUNNING after a successful-looking revoke response. Keep MCP deferred until submit/status/cancel share tested application contracts and production OIDC/runtime acceptance is proven.
- **Parallel engineering lane 2 — #82 CDN/QoE correlation:** PR #194's normalized `DeliveryEvent` contract now has a provider-neutral ingestion adapter, PostgreSQL persistence, source-ID/fingerprint idempotency, exact Artifact/Stage/Attempt and optional session correlation, 30-day default bounded retention (1–90 day deployment range), and an owner-authorized gRPC query with filters, aggregation windows and explicit coverage. The adapter accepts normalized events only; no provider-specific parser or raw access-log ingestion exists. Select a concrete CDN export and approve deployment retention/privacy before connecting live logs. Do not claim real CDN coverage or production QoE until an end-to-end provider event is verified.
- **Parallel engineering lane 3 — #75 benchmark harness:** prepare deterministic corpus manifests, pinned tool/config metadata, matched-quality execution and raw-result reporting. Synthetic fixtures validate the harness only. Codec conclusions require legally approved representative source media; no codec-default change or savings claim before then.
- **Operational lane — #71/#72/#73/#79:** prepare evidence checklists and keep the feature flags off. These cannot be completed by repository code or GitHub settings alone; they require the actual worker host, staging broker/cloud identity/storage, a provisioned IdP, active-tenant inventory, receiving application and customer/legal policy.
- **After baseline evidence — #80:** add deterministic CPU scheduling/fairness only when queue/resource metrics and tenant quota policies are operational. Defer GPU/Spot selection until interruption economics are measured.
- **Then — #84:** implement incremental ingestion and provisional artifact publication only after source chunk identity, checksums, ordering, replay, backpressure and final-publication contracts are agreed and tested.
- **Defer — #81/#83:** JIT packaging and Edge–Cloud are experiments, not prerequisites for a reliable first operational release. Do not build them ahead of a measured target workload.

### Non-negotiable release switches

- `WORKFLOW_DURABLE_DISPATCH_ENABLED=false`
- `ATTEMPT_CGROUP_V2_ENABLED=false` until production worker delegation is verified
- `TENANT_JOB_QUOTA_ENFORCEMENT_ENABLED=false` until all active tenants and legacy ownership are reconciled
- No production OIDC activation until the selected IdP supplies exact trust metadata and real tokens verify the configured `organization` claim, immutable organization ID, issuer, audience and JWKS behavior
- No retention/deletion automation until customer/legal policy is approved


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
5. PRs #497–#502 establish the durable execution ledger, `LEGACY_TASK` scratch-owner linkage, safe scratch/session primitives, S3 file-object streaming and lease heartbeats. PR #503 wires `download_input`, `analyze_input` and `inputs_funnel` behind the default-off `WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED` switch, including same-host handoff verification, cross-host input re-fetch, immutable SHA-256/size checks and opaque metadata propagation. PR #518 merged at `0d770161678805f1cf027c972781c5500e7cf859` and adds bounded consumer lookup and a lease-fenced cooperative release for verified `PROCESS_OUTPUT` handoffs. Remaining work is split between #505 (derive/register/complete the immutable output-consumer set before/after its final input read) and #506 (worker-owned scratch acquisition, verified re-fetch, retry and release). Secure source-reference resolution without raw Celery payloads, output-task wiring, terminal failure/cancellation accounting, host-local reaper activation after owning-host proof, worker-loss recovery, end-to-end tests and compatibility/rollback acceptance remain open. Keep both `WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED=false` and `WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_ENABLED=false.
6. Complete #470 through child #485. PRs #473/#477/#479/#482 provide the finalization lease, session-owned chunk/final-source staging, worker/boot identity, durable `INGESTION` scratch registration, root/child device-and-inode persistence, and owner-fenced normal cleanup. Scratch registration has a separate prerequisite: an explicit scratch root, worker/boot identity, and readable finalizer PID/start-ticks/PID-namespace identity; if any are unavailable, scratch may still be created without an ownership row. Finalization-lease recovery has its own identity prerequisite: in the current implementation, `ATTEMPT_CGROUP_V2_WORKER_ID` defaults empty, so a finalizer can acquire a lease without host/process identity; if it crashes, retry and cancellation cannot verify the prior process and must reject takeover. Configuring an ID later does not repair the stored lease identity. PR #488 introduces `WORKFLOW_HOST_WORKER_ID` as the cgroup-independent identity, but it must be configured before new finalizers start and kept stable (use the old cgroup worker ID value during migration). PR #487 completed process-aware finalizer recovery, safe expired-lease takeover/cancellation arbitration, and immutable object/checksum reconciliation; Issue #483 is closed. PR #488 merged at `e1a70323a5029856d3d4ca5294ea2cabcae25367` after exact-head Quality gates and Dependency Review passed. Remaining acceptance is actual host-local validation before enabling its independent flag.
7. Complete privileged Linux acceptance against the selected backend.

Keep `ATTEMPT_CGROUP_V2_ENABLED=false` and disk enforcement disabled until deployed-host acceptance passes. The reaper increment does not close #72 or imply filesystem quota enforcement.

### Other active roadmap gates

- #73: production OIDC/JWKS and tenant-policy provisioning/reconciliation, legacy unowned-Job reconciliation, approved secret migration, staging evidence, and receiver-owned replay suppression (#315).
- #369: deployed cgroup-v2 delegation and signed termination-receipt acceptance.
- #430: explicit registry/package ownership and visibility, publish workflow, immutable digest read-back, verifiable provenance, and matching GitHub Release/tag. No release is published.
- #261, #262, #301, #309, #315: data-retention approval, licensed multi-source codec/GPU corpus, ingestion/backpressure measurement, real edge/network economics, and receiver-side webhook deduplication remain evidence/owner-dependent gates.


## 24. Ingestion scratch recovery and remaining host acceptance (2026-12-16)

**Merged implementation:** PR #487 completed process-aware ingestion finalizer recovery at `c608fa49c404e0b1173b5ebbaa9054cc5877a13f`; Issue #483 is closed. PR #488 completed the separate host-local Ingestion scratch reaper for Issue #485 at `e1a70323a5029856d3d4ca5294ea2cabcae25367`; its exact-head Quality gates run [#49722528087](https://github.com/mojtaba-arvin/video-service/actions/runs/49722528087) and Dependency Review [#49722528141](https://github.com/mojtaba-arvin/video-service/actions/runs/49722528141) passed. Issue #485 is closed. The implementation uses generic `WORKFLOW_HOST_WORKER_ID`, terminal-session and lease-gated claims, process/root/child identity verification, quarantine, bounded retries, descriptor-relative no-follow deletion, a dedicated CLI, and an operator runbook.

**Registration and activation boundary:** durable `INGESTION` ownership registration requires a non-empty explicit `WORKFLOW_INGESTION_SCRATCH_ROOT`, known worker/boot identity, and readable finalizer PID, process start ticks, and PID-namespace identity. If any prerequisite is unavailable, finalization may create scratch without an ownership row; such scratch is not recoverable through the ledger. The Ingestion reaper has its own `WORKFLOW_INGESTION_SCRATCH_REAPER_ENABLED` flag, which remains false by default. No deployment or Compose profile enables it. Merged implementation and CI do not establish owning-host acceptance.

**Remaining Issue #72 work:** verify Attempt and Ingestion reaper behavior on the actual owning worker host; obtain redacted worker/container mount and privilege diagnostics; select a filesystem-boundary quota backend from that evidence; implement hard byte enforcement and current/high-water allocated-byte accounting; complete privileged Linux acceptance; and retain both reaper and disk-enforcement flags disabled until those gates pass. Issue #469 remains open for migration of the live legacy Celery download/process scratch paths to durable per-execution ownership, including cross-task handoff, retry, revoke, duplicate-delivery, and worker-loss behavior. Do not remove legacy roots or mounts before migration and rollback acceptance.


## 25. Legacy Celery scratch execution implementation (2026-12-16)

ADR 0022 was accepted in merged PR #491. The first runtime/schema implementation slice merged in PR #492 at `aa7b038e7d6976aed21b5ff7358487763217704e`: durable `workflow_legacy_task_executions` ledger, `LEGACY_TASK` scratch-owner linkage, idempotent Job/stage binding, worker/boot/process-bound leases, hashed tokens, immutable handoff digest/size, and register-before-create/activate-after-inode repository operations. PostgreSQL migration/repository tests, Python 3.9/3.12 regression, documentation links and Local Docker Compose smoke all passed.

The host-local `LegacyTaskScratchReaper` merged in PR #495 at `679852f3cbb7cff978da8cbe4aa07e086cfb862f`. It adds terminal-execution-gated cleanup claims, host-scoped claims, bounded retry/quarantine, descriptor-relative no-follow deletion and exact PID/start-ticks checks. Its configuration is disabled by default; the operator instructions are in [the Legacy Task scratch reaper runbook](../runbooks/legacy-task-scratch-reaper.md). Its exact-head PostgreSQL repository/filesystem tests, Python 3.9/3.12 regression, docs links and Local Docker Compose smoke passed.

This is not a production cutover: the legacy input download/analysis/funnel stages are wired behind the default-off task flag, but output-consumer fan-out and worker-owned input handoff remain open under #505/#506. Cross-host output re-fetch, per-consumer terminal accounting, worker-loss recovery, end-to-end retry/revoke/duplicate tests and migration rollback/owning-host acceptance remain required under #469. No legacy scratch root or Compose mount is removed, and no runtime flag is enabled.


## 26. Opaque legacy input dispatch and worker-owned consumer handoff — 2026-12-17

PR [#520](https://github.com/mojtaba-arvin/video-service/pull/520) merged at `70c7dd4eee1fd12dc3b6bffb7356a91f5045e946` and advances #506 with the opaque input-dispatch and worker-owned handoff foundation.

- Initial input execution rows and immutable private source locators are registered atomically before legacy Celery dispatch. In scratch mode, `check_input_key` and `download_input` receive opaque execution IDs only; they resolve source bucket/key/name inside the worker and reject raw source-key task arguments.
- Retryable input-download failures retain the internal source locator and create deterministic retry executions. Successful retry handoff clears the failed predecessor locator. Celery task results and cache metadata carry opaque execution IDs, not source keys, local paths, or lease tokens.
- `analyze_input` resolves source references in the worker and verifies immutable content SHA-256 and size on cross-worker re-fetch. The process-local `LegacyTaskConsumerHandoff` creates deterministic `PROCESS_OUTPUT` child executions, verifies/re-fetches the handoff, and keeps local paths and lease capabilities out of serialization.
- Consumer completion is atomic across the child execution and parent consumer ledger. Retryable failures leave the parent consumer pending; active child attempts fence later generations. Private source locators are erased after terminal ownership is complete.

**Active PR #526:** branch `fix/issue-505-history-preserving` wires the complete immutable output-consumer set before fan-out and worker-owned handoffs into `create_playlist`, `generate_thumbnail`, and `add_watermark`. It persists each JSON task result and exact consumer bindings in the separate PostgreSQL `workflow_legacy_task_consumer_results` table before the task body returns (full task-ID SHA-256, result SHA-256, 1 MiB cap, seven-day TTL for terminal bindings; pending consumers retain replay proof with a rolling 24-hour extension). Consumer rows remain free of result payloads and output paths. The child execution transitions to terminal `COMPLETE` with the `PROCESSING_COMPLETE` outcome while the parent consumer stays `PENDING`; Celery then persists backend `SUCCESS`. The success-return hook confirms that backend state, completes the exact child/consumer binding, and deletes the prepared result. Redelivery reclaims an `ACTIVE` child only through the lease/process-identity claim path; terminal `FAILED`/`COMPLETE` children can be reconciled without rerunning media work. The output tasks use late acknowledgement and reject-on-worker-loss. Exact-head CI and fresh review are pending; the work is not merged yet.

**Rollout remains disabled:** `WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED=false` and `WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_ENABLED=false`. Do not remove legacy roots or mounts.

**Remaining acceptance under #506:** prove process-death detection and recovery on the owning host without reclaiming live work; complete end-to-end duplicate/retry/revoke/cleanup/quarantine and rollback tests; verify the full legacy VOD path on the exact merged head. Do not enable either flag until all gates pass.

**Branch governance:** Gateway GH-005 request [#7884](https://github.com/mojtaba-arvin/github-agent-gateway/issues/7884) deleted the frozen `develop` ref after a live preflight verified no unique commits or remaining dependencies. `main` at `70c7dd4eee1fd12dc3b6bffb7356a91f5045e946` is the sole long-lived integration branch; active ruleset [#27483712](https://github.com/mojtaba-arvin/video-service/rules/27483712) is `Protect main`.
