# Provider PlanOutputs v3 — per-shot Pareto planning

Status: implementation contract under Issue #699. This document describes the first deterministic software slice; it is not a hardware benchmark or production qualification record.

## Contract boundary

- `provider.plan_outputs.v2` remains the immutable execution-output snapshot described by ADR 0027.
- `provider.plan_outputs.v3` is the separately versioned planning response.
- A v3 response contains exactly two named alternatives: `speed_optimized` and `storage_optimized`.
- Each plan contains ordered shot intervals, profile/encoder identity, immutable plan ID, exact image identity, profile evidence ID, estimated output size, estimated compute duration and TCO.
- The selected plan ID and digest must be persisted and bound to the accepted Job and ExecutionPlan before admission. A plan is advisory until this binding is committed.

## Shot invariants

The planner accepts scene-detection output only when intervals:
1. start at zero;
2. are strictly increasing and contiguous;
3. have positive duration;
4. contain a finite complexity score in [0, 1]; and
5. end exactly at the source duration.

The first slice validates these invariants and creates deterministic per-shot assignments. The FFmpeg scene detector, its threshold/version, source-media sampling, and scene-score calibration remain explicit implementation work in #699; the planner must not invent shot boundaries or infer a complexity score when analysis is absent.

## Profile selection

Only an exact-image profile marked both verified and enabled can be selected. The smoke manifest digest and test ID, exact FFmpeg/encoder versions, pixel format and packaging path are mandatory; smoke evidence must be no more than one hour old and cannot be future-dated. Hardware profiles additionally require exact device, driver and runtime identity; software profiles cannot carry hardware identity. The speed alternative prefers `av1_nvenc` and may use `hevc_nvenc` as a deterministic compatibility fallback. The storage alternative requires `libsvtav1`. Explicit unsupported AV1 requests must fail closed; an automatic fallback must record the selected profile and evidence identity.

The current profile evidence is synthetic/test-fixture evidence. It does not qualify a GPU, licensed media corpus, player compatibility, production enablement, or a hardware savings claim.

## Deterministic estimate model

For each shot, the first model version uses:

`bitrate_factor = 0.70 + 0.60 × complexity_score`

`target_kbps = round(profile_base_kbps × bitrate_factor)`

`estimated_output_bytes = target_kbps × 1000 × duration_ms ÷ 8000`

`estimated_compute_seconds = profile_compute_seconds_per_minute × duration_ms ÷ 60000 × bitrate_factor`

These are model estimates, not measured output sizes or benchmark results. The model version is recorded in every response and plan digest. Future calibration must increment the model version.

## TCO

Each plan exposes separate:
- `encode_compute_cost`: software profiles use estimated CPU duration multiplied by the versioned CPU price. Hardware profiles leave this value null and list `accelerator_cost_not_modeled` until an explicit GPU price-card rate and measured accelerator duration are available; CPU seconds are never presented as GPU cost;
- `storage_cost_per_month`: estimated output GiB/GB multiplied by the monthly storage price;
- `cdn_cost_per_1k_views`: estimated output size multiplied by 1000 complete views and the egress price.

Hardware profiles additionally carry an exact hardware class, a measured GPU-seconds-per-minute rate, an immutable accelerator evidence ID, and the price-card version used for that measurement. The provider-owned accelerator price card supplies currency, hardware class, version, and GPU cost per second. Planning rejects hardware-class or price-card-version mismatches. CPU and GPU compute costs are reported separately; hardware encode cost is the sum only when both the CPU rate and the measured accelerator rate/evidence are available. Missing rates or measurements remain null and appear in `unknown_components`. The hardware class, price-card version, and evidence ID are part of the canonical PlanOutputs digest. Synthetic values are contract fixtures only; real measurements remain gated by #625.

The first-month/1000-view total is emitted only when every component is priced. For hardware profiles, accelerator pricing is currently unknown, so the encode cost and total remain null even when CPU, storage and CDN rates are supplied. Missing price-card rates remain null and are listed in `unknown_components`; zero is a real price and must not be used to mean unknown. Currency, price-card version and assumptions are mandatory. The provider does not query customer invoices or silently substitute public cloud list prices.

## Immutable persistence

The repository-owned persistence slice stores a validated v3 document in `workflow_plan_outputs_v3`. Its idempotency identity is the tuple `(tenant_id, source_ref_sha256, request_key)`; the raw object reference is not persisted. A normalized request hash distinguishes a safe replay from reuse of the same key with changed preferences or source identity.

The stored record retains the canonical document, model version, plan digest, complete per-plan smoke/toolchain/device evidence, and referenced price-card versions. Read-back revalidates the v3 schema, each immutable plan ID, the canonical document digest, and the evidence snapshot. Job admission additionally rechecks `created_at_unix <= now < expires_at_unix` and the one-hour maximum evidence lifetime, so an expired or future-dated plan cannot be selected. ORM and PostgreSQL mutation guards make accepted records immutable. This persistence slice does not yet admit a Job: selected-plan ID/digest binding to the accepted ExecutionPlan and artifact lineage remains a separate required step.

## Job admission and lineage binding

A PlanOutputs v3 record is selected only through authenticated tenant-owned Job admission. The repository locks and reads the immutable record in the same transaction that creates the Job, Workflow, stages and dispatch outbox; it verifies the tenant, global document digest and membership of the selected `plan_id`. The accepted ExecutionPlan carries an exact `plan_selection` object containing `plan_outputs_v3_id`, `plan_id` and `plan_digest`; that object participates in the ExecutionPlan fingerprint and is mirrored in Job metadata.

Idempotent Job replay must present the same selected record, plan ID and digest. A different selection, cross-tenant record, stale digest or plan ID absent from the persisted document is rejected before Job admission. Attempt metrics and Artifact metadata inherit the same immutable selection identity, so later execution and published outputs retain the planning lineage.

## Completion gates

Software completion still requires FFmpeg scene-detection integration, gRPC PlanOutputs, immutable persistence/read-back, Job/ExecutionPlan binding, MCP integration (#704), deterministic fixtures and regression tests. Representative licensed media, qualified hardware, measured cost economics and any production enablement remain separately evidenced gates (#625, #627, #628).
