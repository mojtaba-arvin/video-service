---
name: ci-optimization
description: Diagnose, redesign, measure, and continuously improve GitHub Actions validation routing, workflow scheduling, runner use, test sharding, cache correctness, and language-specific build performance without weakening required checks, security, or release integrity.
---

# CI Optimization

## Trigger and non-trigger

**Trigger:** CI is slow, duplicated, over-broad, unreliable, expensive, or does not select validation according to changed behavior; a build/test/cache bottleneck needs diagnosis; or the user requests CI performance engineering.

**Do not invoke:** To fix an isolated test failure without a CI design question, bypass a failing required check, or make a workflow green by reducing coverage without an evidence-backed risk decision.

## Mission and authority

Reduce developer feedback latency and unnecessary compute while preserving or improving validation confidence. Treat CI as a risk-based validation and performance system, not a collection of jobs to delete.

The exact target repository, its live governance, build graph, language/toolchain versions, supported platforms, security boundaries, and user-authorized scope are authoritative. Preserve stronger local controls. Do not prescribe a new build system, hosted runner, paid service, remote cache, or language tool merely because it is available.

## Required inputs and outputs

Inspect the live default branch, target-local instructions/customization, workflow graph, required checks/rulesets, recent runs and job/step evidence, changed-path semantics, language/build tools, dependency graph, cache boundaries, and representative diffs.

Produce:
- a repository-specific change-to-validation matrix and smallest safe plan;
- a measured baseline and identified bottlenecks, separating queue time from execution;
- selected layer-1 and applicable layer-2 improvements with cache/security rationale;
- exact validation evidence tied to the candidate SHA;
- comparable before/after metrics, or an explicit statement that impact remains unmeasured.

## Workflow

### 1. Establish the baseline

1. Resolve the exact repository and default branch; read local governance and `agent-customizations/skills/ci-optimization.md` when present.
2. Inventory workflow entry points and triggers: `push`, `pull_request`, `merge_group`, `workflow_call`, `workflow_dispatch`, schedules, tags, releases, and deployments.
3. Trace workflows through reusable workflows, scripts, Make targets, package scripts, Dockerfiles, and external services. Build the job/step dependency graph and critical path.
4. Inspect path filters, job conditions, matrix expansion, permissions, concurrency, caches, artifacts, service containers, runner architecture, and publication side effects.
5. Inspect required status-check contexts and rulesets before changing names, conditions, triggers, or aggregation.
6. Sample recent successful and failed runs on exact SHAs. Capture queue time, job/step durations, runner type, cache state, retries, and duplicate work.
7. Classify observed waste separately from necessary cost. Do not infer a cause from total duration alone.

### 2. Define change classes and risk

Create a repository-specific change-to-validation matrix before writing workflow conditions. Consider documentation/metadata, unit-test-only, source/package, dependency/lockfile/toolchain, integration/contract/schema/migration, container/infrastructure, workflow/policy/classifier, release/publish/deploy, mixed changes, rename/delete/generated/submodule, unknown paths, empty diffs, and unavailable diff data.

Use [the scenario matrix](references/scenario-matrix.md). A path class is an impact hint, not proof that tests are unnecessary.

### 3. Optimize layer 1 — GitHub Actions

Load [layer-1 performance engineering](references/layer-1-performance-engineering.md) when analyzing scheduling, runners, sharding, duplicated work, or end-to-end feedback latency.

Keep the following invariants:
- Unknown paths, malformed/unavailable diffs, missing base SHA, and uncertain impact must fail closed to a conservative full-validation plan.
- Mixed changes select the union of every applicable validation dimension.
- Keep stable required check names through a reliable aggregate gate. It must reject failed, cancelled, unexpectedly skipped, and missing required jobs.
- Keep fast policy checks and the required aggregate gate on every relevant PR; do not let workflow-level path filters suppress required PR checks.
- Avoid duplicate push/PR validation of the same feature-branch SHA when one authoritative PR path is safe.
- Parallelize independent jobs; do not remove real prerequisites or required platform coverage.
- Cancel superseded idempotent PR validation only. Do not cancel non-idempotent release, deploy, migration, or publication operations without an explicit safety design.
- Build expensive artifacts once where practical and hand off immutable artifact IDs/digests across jobs/workflows.

#### Artifact producer/consumer boundaries

Treat each expensive build output as a distinct lifecycle: identify its complete transitive byte-affecting input closure, build once, publish only through the protected path, and pass immutable artifact identity (digest/SHA) to downstream validation. Separate baked inputs from runtime-fetched inputs; do not rebuild an image for a runtime-only change when a bounded preflight against the correct immutable image proves the needed behavior. Keep unrelated/docs/workflow-only changes out of publication unless they affect artifact bytes or the producer contract. Never consume a mutable tag as the identity under test.

### Event-driven merge gates (avoid runner-holding waits)

When CI completion should trigger PR merge evaluation, use a completion-driven design rather than starting a runner that polls for other workflows.

1. Trigger the evaluator with `workflow_run` for the exact required workflow names and `types: [completed]`; match workflow `name:` values, not filenames.
2. Treat each completion as a wake-up signal. Inspect all applicable runs for the same repository, PR number, head SHA, base SHA, and expected event. Results for another PR, SHA, base, or event are irrelevant.
3. If another required workflow is missing or pending, exit promptly. Its later completion triggers a fresh evaluation. Failed, cancelled, skipped, or missing checks are never success.
4. Immediately before merge, re-resolve and revalidate the PR's open/not-draft state, repository and actor admission, exact head/base, required checks, dependencies, and mergeability. Invoke the repository's canonical fail-closed merge procedure; do not duplicate or weaken its policy in workflow YAML.
5. The canonical procedure must be idempotent for duplicate/out-of-order events and serialize or atomically guard by exact PR/head/base identity. A unique `github.run_id` identifies one run but does not serialize different workflow-run events for the same PR. Do not rely on it as a cross-run lock.
6. Make post-merge guards compatible with the new event: correlate the successful authorized-merge workflow run to the merged PR using exact head branch and SHA, verify the squash/linear merge commit and its ancestry on the default branch, and reject unmatched or stale runs.
7. Do not use polling loops, sleep/retry runner waits, direct default-branch pushes, raw merge API fallbacks, or protection bypasses to escape a broken gate.

Regression coverage must include out-of-order and duplicate completions; missing, pending, failed, cancelled, and skipped checks; docs-only and code changes; stale head/base; unrelated PRs/events; already-merged idempotency; and exact post-merge PR/SHA/ancestry resolution. Verify actual `workflow_run` startup and terminal conclusion after the change reaches the default branch. PR CI success alone does not prove that the merge gate starts.

If a workflow-run gate fails before creating jobs, inspect the event, workflow syntax, concurrency expression, permissions, and repository policy as a separate startup failure. Do not call it runner starvation or change an expression based only on a hypothesis. Keep the PR and Issue open until a fresh authorized gate run proves the repaired path.

### 4. Optimize layer 2 — language and build systems

Load [language and build adapters](references/language-build-adapters.md) only after inspecting the target's actual languages, package managers, toolchains, workspace structure, and dependency graph. Select only applicable adapter sections.

Adapters are conditional procedures, not mandatory migrations. Prefer existing native incremental-build and cache capabilities first. Consider Nx, Bazel, Pants, Turborepo, sccache, remote execution, or third-party services only when measured repository evidence justifies their adoption and the operational/security cost is understood.

### 5. Preserve cache correctness and security

Load [cache security and correctness](references/cache-security-and-correctness.md) before introducing or changing cache sharing, restore keys, remote cache, or cache access across trust boundaries.

A cache is an optimization only. Cache miss, eviction, corruption, or service outage must not change build/test correctness. Cache keys must cover every input that can affect cached bytes or results; untrusted PRs must not be able to poison trusted release/default-branch cache state or access secrets.

### 6. Implement and verify

1. Write down the before/after scenario matrix and expected job selection before editing.
2. Keep event-specific diff resolution separate from test commands. PR file enumeration and push before/after comparison have different contracts.
3. Test classifier outputs exactly, including mixed changes, renames/deletions, unknown paths, empty input, pagination, malformed output, and API failure.
4. Test aggregate-gate outcomes for success, failure, cancellation, intentional/unexpected skip, and missing results.
5. For sharding, test empty/uneven suites, duration balancing, deterministic assignment, failed-shard retry, coverage merge, and flaky-test reporting.
6. Validate workflow syntax/expressions, permissions, dependency graph, cache keys, artifact identity wiring, and stable check names.
7. Run focused local tests and repository CI tests. Open a PR and inspect the complete diff; observe actual selected jobs on the exact candidate SHA.
8. Keep validation separate from publication/deployment. For artifacts, test baked-input, runtime-only, unrelated, workflow-only, and successful publish-to-immutable-artifact paths as applicable.

### 7. Measure and learn

Use [the measurement contract](references/scenario-matrix.md) and [layer-1 performance engineering](references/layer-1-performance-engineering.md). Compare equivalent events, change classes, runner types, and cache conditions. Report queue time, critical-path wall time, total runner-minutes, job count, step durations, cache hit/miss and restore/save time, retries, and duplicate execution. Prefer multiple samples with median/range.

A runner-minute reduction may coexist with unchanged wall time when queueing or serial dependencies dominate. Do not claim a speedup from unlike cold-cache/warm-cache runs or from an implementation that has no comparable baseline.

After each verified optimization, add a dated, evidence-backed entry to [the learning log](references/learning-log.md). Separate invariant, strong default, context-dependent heuristic, and hypothesis. Add regression tests for newly discovered classifier, gate, cache, or sharding failure modes.

## Completion criteria

CI optimization is complete only when:
- the baseline and repository-specific change/build matrix are documented;
- intended scenarios select the correct validation, with unknown/high-risk cases failing closed;
- required checks, security boundaries, supported platforms, and artifact integrity remain intact;
- cache and sharding behavior is deterministic and correctness-preserving;
- CI on the exact candidate SHA confirms job selection and gate behavior;
- comparable before/after measurements exist, or performance impact is explicitly unmeasured;
- PR, merge commit, workflow runs, evidence, and remaining limitations are linked.

## Failure behavior

If workflows, rulesets, run history, logs, build graph, cache boundaries, or toolchain evidence cannot be read, state the precise missing evidence and do not guess. If classification is uncertain, select full validation or fail classification. If a required check cannot run, preserve its contract and report the exact limitation; never make it optional or replace it with a weaker check. Do not merge while exact-head required checks are pending, stale, unexpectedly skipped, or failing.

## Consumer customization

Before target-specific implementation, check for `agent-customizations/skills/ci-optimization.md`. Load it as an additive extension under the [Consumer Skill Customization Contract](../../../docs/architecture/skill-customization.md). It may add local workflows, risk classes, required checks, measurement constraints, and supported toolchains; it may not weaken canonical safety, cache-security, evidence, required-check, or fail-closed invariants.

## References

- [Scenario matrix and measurement](references/scenario-matrix.md)
- [Layer-1 GitHub Actions performance engineering](references/layer-1-performance-engineering.md)
- [Layer-2 language and build adapters](references/language-build-adapters.md)
- [Cache security and correctness](references/cache-security-and-correctness.md)
- [Actionlint concurrency-queue compatibility](references/actionlint-concurrency-queue.md)
- Event-driven merge-gate design is specified in the workflow scheduling section above.
- [Evidence-backed learning log](references/learning-log.md)

### Bootstrap-managed closed-PR run cleanup

Existing-repository adoption installs `.github/workflows/bootstrap-cancel-closed-pr-runs.yml` as a Bootstrap-managed capability. It runs only when a pull request closes and cancels queued/running `pull_request` workflow runs whose GitHub run metadata explicitly associates them with that exact PR number. It paginates the run list, excludes its own run, and does not cancel runs for other PRs or non-PR events.

This cleanup is a safety net, not a substitute for workflow-level concurrency. During repository-specific optimization:
- Give each idempotent PR validation workflow a stable concurrency group keyed to the PR number (or exact logical work identity when independently verified) and enable cancellation of superseded runs.
- Keep independent PRs in independent groups; never use one global group that serializes or cancels unrelated PRs.
- Remove redundant feature-branch `push` validation only when the PR path remains authoritative and required checks still run for every relevant change.
- Separate fast policy/unit validation from expensive integration/E2E validation. Route the expensive job only for source/configuration paths that can affect it; documentation-only changes must not launch unrelated integration environments.
- Keep unknown, mixed, renamed, deleted, or unclassified changes on a conservative validation path. Do not trade away required checks to reduce run counts.
- Verify the exact required check names and the candidate SHA after changing triggers or job conditions.
