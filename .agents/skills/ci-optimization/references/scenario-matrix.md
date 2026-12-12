# ci change-classification and measurement reference

Load this reference while building the repository-specific matrix or comparing performance. Do not copy the example classes blindly; discover the target's actual build/test graph first.

## Scenario matrix

| Scenario | Typical selection | Safety rule |
|---|---|---|
| Docs-only | Policy gate + docs/link checks | Skip runtime/build suites only when docs have no generated-code, executable-example, or build coupling. |
| Source-only | Relevant language unit/static checks; add integration checks when affected | Include generated code and source-adjacent contracts where applicable. |
| Test-only | Relevant test lint/compile and targeted test suite | Test changes can expose runtime behavior; do not assume they are docs-only or cheap. |
| Dependency/lockfile/toolchain | Dependency resolution, compatibility, relevant full language tests; build checks | Determine which package/workspace is affected; root lockfiles may fan out across the repository. |
| Schema/migration/API contract | Relevant unit + contract/integration + migration compatibility checks | Include backward/forward compatibility and data safety requirements. |
| Container/Compose/infrastructure | Relevant build, config validation, integration/E2E | Do not run every platform image build if the change affects only a narrow service; preserve supported target coverage. |
| Workflow/action/policy/classifier/gate | Full applicable ci + workflow/classifier/gate tests | Treat the mechanism selecting tests as high risk; test the selector and the checks it routes. |
| Release/signing/publishing/deploy | Dedicated protected release/deploy validation | Keep side effects separate from ordinary PR validation; enforce approvals and immutable source/artifact identity. |
| Mixed changes | Union of every applicable class | A full-validation decision must not erase independent docs or other relevant checks. |
| Rename/delete/generated/submodule | Resolve both old and new paths and downstream references | Treat unresolved rename or dependency impact as unknown. |
| Unknown path or diff failure | Conservative full validation | Never default to docs-only, no-op, or success. |
| Empty diff / first commit / merge queue | Determine event semantics and available base/head | If no trustworthy comparison exists, fail closed. |

## Trigger and dependency review

For each workflow/job record:

- Trigger events and activity types; whether branch and tag filters overlap.
- Whether one SHA can start duplicate workflows through both push and PR events.
- Whether a reusable workflow is invoked more than once for the same work.
- Path filters at workflow level versus job-level conditions. Workflow-level path filtering can suppress the required PR check entirely; prefer a workflow that always emits the stable aggregate check and conditionally runs expensive jobs.
- Whether required checks bind to a workflow/job context that will disappear when a job is skipped or renamed.
- Whether conditions use correct event payload fields and handle forks, merge queues, default branch, tags, and manual dispatch.
- Whether `needs` relationships and `always()` semantics allow the aggregate gate to evaluate all intended dependencies.
- Whether job outputs are always present and parsed strictly; malformed/missing values must not silently disable jobs.

## Aggregation contract

A required aggregate gate must:

1. Depend on every required validation job.
2. Run even when a dependency fails or is skipped, using the platform's correct always-run condition.
3. Explicitly inspect each dependency result and fail on `failure`, `cancelled`, unexpected `skipped`, or missing result.
4. Distinguish an intentional skip (not selected by the classifier) from a skipped required job.
5. Reject missing or malformed classifier outputs; never coerce unknown values to false.
6. Emit the exact stable required check name configured by the branch ruleset.
7. Have tests for every result combination that matters to the policy.

## Concurrency and caching

- Concurrency groups should be scoped to the logical unit (for example, PR number or branch plus workflow), not a single global key that cancels unrelated work.
- Cancel superseded PR validation when the newer commit makes the old run obsolete. Exempt non-idempotent publish/deploy/release jobs.
- Cache keys must include the dependency lockfile, relevant toolchain/runtime version, OS/architecture where needed, and cache schema version.
- Restore keys may reuse compatible older caches but must not change dependency resolution or skip integrity verification.
- Avoid caches for tiny installs where setup overhead exceeds savings; measure hit rate and restore/save duration.
- Build artifacts once where possible; use immutable digest/artifact handoff instead of repeated expensive builds.

## Measurement contract

Capture for at least one baseline and one optimized run per representative change class:

| Metric | Meaning |
|---|---|
| Queue time | Run creation to first job start; not controlled solely by workflow design. |
| Critical-path wall time | Start of validation to completion of required gate; reflects developer feedback latency. |
| Total runner-minutes | Sum of job durations; measures compute consumption, not wall-clock latency. |
| Job count | Jobs actually started, not merely declared in YAML. |
| Step duration | Identify expensive setup, dependency, test, emulation, and build steps. |
| Cache behavior | Hit/miss, restore/save time, and key correctness. |
| Duplicate execution | Same SHA/event-purpose running redundantly. |

Compare equivalent PR/push events, similar change scope, runner architecture, and cache conditions. Prefer multiple samples and report median/range when available. Do not compare a cold-cache baseline to a warm-cache optimized run as if the entire difference came from workflow changes. Separate queue time from execution time. Report both runner-minutes and wall time; do not use one as a proxy for the other.

## Scenario acceptance table

Before editing, write expected job selection for:

- docs-only
- source-only
- tests-only
- dependency/toolchain
- integration/schema/migration
- container/infrastructure
- workflow/policy/classifier
- mixed docs + source
- mixed docs + high-risk ci changes
- unknown path
- rename/delete
- unavailable diff

After implementation, verify actual selected jobs for the scenarios feasible to exercise. If some cannot be exercised safely, report them as unverified rather than inferred.


## Artifact build, publish, and preflight lifecycle

Classify artifact-producing workflows by the inputs that affect the artifact, not by broad repository activity.

| Change / event | Expected action | Boundary |
|---|---|---|
| Baked runtime source, Dockerfile, dependency/lockfile, generated input, build config, or transitively imported build helper | Build and validate the affected artifact; publish only on the protected release/default-branch path | Maintain an explicit build-input closure. Unknown build dependencies select the conservative producer path. |
| Runtime-only launcher/preflight fetched at a pinned source revision | Run bounded preflight against the appropriate existing immutable artifact | Do not rebuild an image if the changed file is not baked into it. |
| Docs, unrelated source, or workflow-only edit | Run relevant docs/CI-definition validation; no artifact publication unless a workflow edit changes a published artifact's build inputs | Workflow-only edits that change build context, build arguments, packaging, or other artifact inputs must route through publication and artifact verification; other workflow-only edits need self-validation without running the artifact producer. |
| Successful protected publish | Trigger post-publish acceptance against the exact immutable commit tag or digest | Pass artifact identity explicitly; never resolve a mutable tag later. |
| Manual dispatch | Run the explicitly requested build or preflight mode | Preserve operator intent, validate inputs, and apply the same permissions and artifact-identity checks. |
| Missing/uncertain build-input classification | Conservative artifact build/validation or fail classification | Never silently skip a potentially affected artifact. |

For every artifact, document: (1) baked inputs and transitive helper dependencies, (2) runtime-fetched inputs, (3) producer trigger, (4) publication boundary, (5) immutable output identity, and (6) downstream acceptance trigger. Validate producer and consumer paths independently. A green PR test suite does not prove a published image is correct, and a successful image build does not prove the launcher/preflight works against that image.

When a workflow publishes an artifact and another workflow consumes it, prefer a successful-publish event or explicit workflow output carrying the immutable artifact identity. Avoid a second checkout of a moving default branch or a mutable registry tag as the source of truth.
