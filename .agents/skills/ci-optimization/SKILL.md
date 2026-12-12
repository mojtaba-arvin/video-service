---
name: ci-optimization
description: Diagnose, redesign, verify, and continuously improve repository ci so each change runs the smallest safe, relevant validation set without weakening required checks, security, or release integrity.
---

# ci Optimization

## Trigger and non-trigger

**Trigger:** A repository's ci is slow, duplicated, over-broad, unreliable, expensive, or does not select validation according to the changed behavior; or the user asks to optimize ci.

**Do not invoke:** To fix an isolated test failure with no ci design question, to bypass a failing required check, or to make a workflow green by reducing coverage without an evidence-backed risk decision.

## Mission

Reduce feedback latency and unnecessary compute while preserving or improving confidence. Treat ci as a risk-based validation system, not a collection of jobs to delete. Optimize the exact requested repository only.

## Operating contract

- Inspect the live default branch, active PR workflows, reusable workflows, scripts, branch rulesets/protection, required check contexts, recent runs, jobs, steps, and representative diffs before editing.
- Follow target-local `AGENTS.md`, contribution rules, branch naming, commit policy, and engineering governance. Preserve stronger local controls.
- Use an issue-linked branch and PR when target policy requires them. Never push directly to the default branch, rewrite shared history, force-push, bypass rulesets, or weaken required checks.
- Never claim a test, benchmark, check, or merge succeeded without exact evidence tied to the candidate SHA.
- Keep ci changes additive in confidence: the new routing must fail closed when classification is uncertain.
- Do not copy one repository's directory names, languages, test commands, or thresholds into another repository without verifying applicability.

## Workflow

### 1. Establish the baseline

1. Resolve the exact repository and default branch; inspect target-local instructions and policies.
2. Inventory all workflow entry points and triggers: `push`, `pull_request` activities, `merge_group`, `workflow_call`, `workflow_dispatch`, schedules, tags, releases, and deployment events where present.
3. Trace each workflow through called workflows, scripts, Make targets, package scripts, Dockerfiles, and external services. Build a job/step dependency map.
4. Inspect path filters, job-level `if`, matrix expansion, permissions, concurrency groups, cancellation, caches, artifacts, service containers, runner architecture, image builds, and publication side effects.
5. Inspect required status-check contexts and rulesets before changing job names, conditions, triggers, or aggregation.
6. Sample recent successful and failed runs on exact SHAs. Capture event, changed paths, job/step durations, queue time, runner type, cache state, and duplicate work.
7. Classify observed waste separately from necessary cost. Do not infer a cause from a slow overall duration alone.

### 2. Define change classes and risk

Create a repository-specific change-to-validation matrix before writing workflow conditions. At minimum consider:

- Documentation-only and metadata-only changes.
- Unit-test-only changes.
- Language/source changes and their dependency/module manifests.
- Integration, contract, schema, migration, and database changes.
- Build-system, lockfile, toolchain, compiler, and dependency changes.
- Container, Compose, infrastructure, deployment, and packaging changes.
- Workflow, action, reusable-workflow, policy, validator, and ci-routing changes.
- Release, signing, publishing, and deployment changes.
- Mixed changes spanning multiple classes.
- Renames, deletions, generated files, submodules, and unknown paths.
- Empty or unavailable diff data, including first push, force-push, merge queue, and API failure.

Use the detailed [scenario matrix](references/scenario-matrix.md). A path class is a hint about impact, not proof that tests are unnecessary.

### 3. Design the smallest safe plan

1. Map each change class to explicit validation jobs and dependencies. Prefer independent jobs running in parallel.
2. Keep fast, deterministic policy checks and the required aggregate gate on every relevant PR unless a documented, verified target policy says otherwise.
3. Run documentation/link/spell checks for docs changes when those checks exist. Do not run expensive runtime suites solely because a Markdown file changed unless repository-specific dependency analysis proves that requirement.
4. Run only the relevant language, package, integration, container, or platform checks for isolated changes.
5. For mixed changes, take the **union** of required checks. Never let a full-validation flag accidentally erase a docs check or another independent check.
6. Treat changes to workflow definitions, reusable workflows, action pins, routing classifiers, policy scripts, test-selection code, and required-check aggregation as high-risk. Run the full applicable validation set and test the classifier/gate itself.
7. Unknown paths, failed diff retrieval, malformed classifier output, missing base SHA, and unrecognized change classes must fail closed to a conservative full validation plan—not silently become docs-only or skip.
8. Keep stable required check names through a reliable aggregate gate. The gate must explicitly depend on and evaluate every required job result, including failures, cancellations, skips, and missing results. Do not rely on a success-only dependency list or an implicit green status.
9. Preserve test coverage when optimizing: move checks to the narrowest relevant trigger/job, do not delete checks merely because they are slow.

### 4. Remove duplicate and avoidable work

- Inspect whether the same commit is validated once for branch `push` and again for `pull_request`. Choose a single authoritative PR validation path where safe; retain separate push checks only when they serve a distinct purpose such as default-branch, tag, release, or deployment validation.
- Use workflow-level or job-level concurrency to cancel obsolete runs for the same PR/ref when safe. Do not cancel release, deployment, migration, or other non-idempotent operations without an explicit safety design.
- Avoid serial job dependencies that do not represent real prerequisites.
- Use dependency and build caches with correct keys, restore prefixes, lockfile/toolchain inputs, and safe fallback behavior. A cache miss must affect speed, not correctness.
- Avoid rebuilding the same artifact in multiple jobs: build once, pass immutable artifacts/digests, and validate/promote the same artifact where practical.

#### Artifact producer/consumer boundaries

Treat a published image or other expensive artifact as its own lifecycle, separate from ordinary CI validation:

- Identify the complete set of inputs that change artifact bytes, including transitive build scripts/helpers, dependency manifests and lockfiles, generated inputs, build configuration, and relevant source. Trigger the producer only when this input closure changes.
- Distinguish baked inputs from runtime-fetched inputs. A launcher or preflight script fetched at a pinned source SHA does not necessarily require rebuilding an image; validate that script against the appropriate existing immutable image instead.
- Keep documentation, unrelated source, and workflow-only edits out of artifact publication unless they are actual artifact inputs. Still validate a changed workflow or publisher definition as CI code; self-validation does not imply publishing a new artifact.
- Publish from the protected post-merge path, tag by immutable commit SHA or digest, and pass that exact identity to downstream smoke/preflight jobs. Do not let a downstream job race against a mutable `latest` tag or silently test a different artifact.
- Trigger post-publish acceptance only after a successful publish, and make it consume the exact published digest/SHA. Keep manual dispatch for deliberate operator-requested rebuilds or preflights, with explicit inputs and the same safety checks.
- Test both sides of the boundary: a baked-input change selects the producer and its acceptance; a runtime-only change selects the bounded consumer/preflight; unrelated/docs/workflow-only changes do not publish. If the build-input closure is uncertain, choose the conservative producer path.

- Right-size matrices to supported platforms and actual compatibility risk. Keep required platform coverage; do not remove architectures just to reduce minutes.
- Avoid unnecessary checkout depth, repeated setup, redundant dependency installs, and repeated service startup.
- Separate validation from publishing/deployment. PR validation must not publish mutable production artifacts or deploy unless that behavior is explicitly required and safely isolated.
- Use pinned actions and least-privilege token permissions. Performance changes must not widen trust or permissions.

### 5. Implement and verify

1. Write down the before/after matrix and expected job selection for representative scenarios before editing.
2. Add or update a deterministic classifier where path-based selection is complex. Keep its logic testable outside GitHub Actions.
3. Add table-driven tests for each change class, mixed changes, renames/deletions, unknown paths, empty input, and classifier failure. Assert the exact output flags.
4. Test the aggregate gate with success, failure, cancelled, skipped, and missing dependency scenarios.
5. Validate workflow syntax, expressions, permissions, dependency graph, output wiring, and job names. Run focused local tests and repository ci tests available.

#### Classifier contract and event semantics

Treat the classifier as production policy code. Its inputs, outputs, and dependency graph are part of the CI contract:

- Resolve changed paths with the correct event-specific source: pull-request file enumeration for PRs; an explicit before → after comparison for pushes. Do not assume one event's payload or API response shape applies to another.
- Enumerate every page and validate the response shape. Preserve both the old and new path for renames; classify deleted paths even though they no longer exist at the head. Never filter the diff by checking whether a path exists in the checkout.
- Treat empty, truncated, malformed, unavailable, or unauthenticated diff data as unknown. Select full validation or fail classification so the required gate fails; never reinterpret an API failure as an empty docs-only diff.
- Emit a fixed, explicit set of machine-readable outputs (for example, one boolean per validation dimension). Test exact outputs, not only whether a classifier command exits successfully. Keep dimensions independent so mixed changes select the union of checks.
- Pass event-specific base/head values explicitly. First pushes with an all-zero base, manual dispatch, unsupported events, and missing comparison inputs must use the conservative full plan.
- Every conditional validation job must consume the classifier's declared outputs. The required gate must fail if classification itself fails. If the gate is intended to aggregate product validation, it must also evaluate every selected validation result; otherwise verify that the individual selected job contexts are independently required by the active ruleset. A gate that checks only classifier success and policy checks is not evidence that product tests passed.
- When changing a job's needs graph or check names, update workflow-contract tests that assert that graph. A test failure caused by stale dependency expectations is a signal to update the test contract deliberately—not to remove the new dependency.
- Workflow definitions, classifier code, output wiring, and aggregate-gate logic are high-risk changes: deliberately exercise the full applicable matrix, including the classifier and gate tests, before merge.

Keep event resolution and job-selection logic separate from test commands. Artifact producer/consumer routing is a separate decision from test-suite routing. Repository-specific case studies are recorded in [the learning log](references/learning-log.md); use them as evidence, not as copied directory maps.
6. Open a PR and inspect the complete diff. Ensure required check contexts are still emitted and rulesets still require the intended aggregate gate.
7. Observe actual ci on the exact PR head SHA. Verify selected jobs—not merely workflow success—and inspect skipped jobs and reasons.
8. Test representative PR scenarios when feasible: docs-only, source-only, test-only, dependency/build config, workflow change, mixed change, and unknown path. For published artifacts, separately exercise a baked-input change, a runtime-only/launcher change, an unrelated change, and successful publish-to-immutable-artifact acceptance. Use safe test branches/PRs; do not manufacture green evidence.
9. After merge, verify the default-branch workflow and any separate publish/release flow. Do not confuse PR validation with post-merge publication.

### 6. Measure and compare

Use the measurement contract in [scenario matrix and measurement](references/scenario-matrix.md). Compare equivalent events, change classes, runner types, and cache states. Report wall-clock feedback time, queue time, total runner-minutes, number of jobs, and critical-path duration. Distinguish observed values from estimates. A reduction in runner-minutes can coexist with unchanged wall-clock time if parallelism or queueing dominates.

### 7. Learn and evolve the Skill

After each repository optimization that has verified evidence:

1. Extract only reusable engineering lessons; remove project-specific identifiers and commands unless they are clearly labeled as a case study.
2. Add a dated case-study entry to [learning log](references/learning-log.md), including repository (public only), exact PR/commit/run links, observed symptom, change, validation, measured outcome, limitations, and confidence.
3. Separate **invariant**, **strong default**, **context-dependent heuristic**, and **open hypothesis**. Never promote one project's observation into a universal rule.
4. Update the scenario matrix or workflow only when evidence changes a decision rule. Keep the entrypoint concise and load references on demand.
5. Add a regression test for every newly discovered classifier or aggregate-gate failure mode.
6. Mark superseded lessons with the replacement entry; do not silently delete history or leave contradictory active guidance.
7. Recompute the manifest SHA-256 for every changed Skill package file and update the catalog/manifest in the same reviewed change.
8. Re-run Skill package tests, relative-link checks, and manifest validation. Do not update consumers until the Bootstrap change is merged and version-pinned.

## Completion criteria

ci optimization is complete only when:

- The baseline and target change matrix are documented.
- Each relevant scenario selects the intended checks, and unknown/high-risk cases fail closed.
- Required status-check contexts and security boundaries remain intact.
- The aggregate gate cannot hide a failed, cancelled, skipped, or missing required job.
- Tests cover the classifier and gate, including mixed and failure cases.
- Actual ci runs on the exact candidate SHA confirm job selection.
- Before/after measurements use comparable runs, or the absence of measurable improvement is stated.
- PR, merge commit, workflow runs, and remaining limitations are linked.

## Failure behavior

- If workflow files, required-check rules, run history, or logs cannot be read, state the precise missing evidence and do not guess.
- If the change classifier cannot safely classify a path, choose full validation.
- If a required check cannot run due to platform limits, preserve the check contract and report the blocker; do not make it optional or replace it with a weaker check.
- If a PR's exact-head checks are pending, stale, skipped unexpectedly, or failing, do not report completion or merge.
- If comparable before/after runs are unavailable, report the implementation as verified but the performance impact as unmeasured.

## Consumer customization

Before applying this Skill, check for `agent-customizations/skills/ci-optimization.md`. Load it as an additive extension under the [Consumer Skill Customization Contract](../../../docs/architecture/skill-customization.md). It may add local workflows, risk classes, required checks, and measurement constraints; it may not weaken required checks, security, or fail-closed behavior.
