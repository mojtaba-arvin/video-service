# ci optimization learning log

This is an evidence ledger, not a generic best-practice list. Add a new dated entry after each repository optimization with verified run/commit evidence. Keep project-specific details in case studies; promote only validated, portable conclusions into the parent Skill or scenario matrix.

## Evidence classification

- **Invariant:** required for safe ci routing across repositories.
- **Strong default:** broadly useful; validate against target architecture.
- **Context-dependent:** useful only under recorded conditions.
- **Hypothesis:** not yet sufficiently validated; do not encode as a rule.

Each entry must record: date, repository visibility, issue/PR, exact commit SHA, workflow run IDs and URLs, baseline and optimized scenario, changed behavior, measured metrics, validation coverage, limitations, confidence, and any superseded entry.

## 2026-12-11 — GHIF: path-selective PR validation

- **Repository:** [mojtaba-arvin/ghif](https://github.com/mojtaba-arvin/ghif) (public).
- **Tracking:** [Issue #177](https://github.com/mojtaba-arvin/ghif/issues/177), [PR #178](https://github.com/mojtaba-arvin/ghif/pull/178).
- **Merged commit:** `abfd98afe47ce33c10a5a945e0d01e947440484f`.
- **Observed baseline:** A documentation-only change had started Go tests (~2m21s), Compose E2E (~2m05s), and container validation (~3m18s). The same commit was also validated through both branch-push and PR event paths, duplicating work.
- **Implemented:** Path classification into docs, Go, Compose, container, and full-validation dimensions; a single PR-centered validation path for feature branches; conservative full validation for unknown paths and ci routing/workflow changes; explicit aggregate-gate evaluation; classifier/gate tests; documented scenario policy.
- **Verified evidence:** [Initial full PR validation run](https://github.com/mojtaba-arvin/ghif/actions/runs/48766510067) completed successfully on the PR candidate. [Post-merge image publication run](https://github.com/mojtaba-arvin/ghif/actions/runs/48767078728) was a separate publication flow, not PR validation. The latter was still in progress at the last observation; do not claim its terminal outcome.
- **Regression discovered during implementation:** Full-validation and unknown-path branches initially risked suppressing the docs check for mixed changes. The classifier was corrected to preserve the union of selected checks, with explicit mixed-change regression tests.
- **Portable lessons:**
  - **Invariant:** Unknown paths and failed diff retrieval must never become a low-cost skip; fail closed.
  - **Invariant:** A required aggregate gate must explicitly reject failed/cancelled/unexpectedly skipped or missing dependencies.
  - **Invariant:** Mixed changes require the union of checks; setting a full-validation flag must not erase independent validations such as docs.
  - **Strong default:** Avoid duplicate push + PR validation of the same feature-branch SHA when one authoritative PR workflow is sufficient.
  - **Strong default:** Keep a stable required aggregate check while routing expensive jobs selectively.
  - **Context-dependent:** A documentation-only PR may skip Go, integration, Compose, and image builds only after confirming docs do not affect generated artifacts, executable examples, build inputs, or release metadata.
  - **Context-dependent:** Container publication remains a separate post-merge concern; do not conflate it with PR validation or accidentally suppress a legitimate release/publish trigger.
- **Performance outcome:** The optimized PR full-validation run succeeded, but an equivalent optimized docs-only run and a multi-sample before/after comparison were not captured in the evidence available for this entry. **Latency improvement is therefore not yet quantitatively verified.**
- **Confidence:** High for the observed baseline duplication and classifier/gate regression; medium for generalized routing lessons; performance gain unmeasured.
- **Follow-up:** On the next docs-only PR, record selected jobs, queue time, critical-path duration, and runner-minutes; compare against the baseline under similar runner/cache conditions.


## 2026-12-11 — iOS Sim Call Recorder: multi-domain CI routing

- **Repository:** [mojtaba-arvin/ios-sim-call-recorder](https://github.com/mojtaba-arvin/ios-sim-call-recorder) (public).
- **Tracking:** [PR #250](https://github.com/mojtaba-arvin/ios-sim-call-recorder/pull/250).
- **Candidate SHA:** de94b8716027edbcba18e3c1a9494fb95da758a1.
- **Merged commit:** 3269f148234ea19b8b6761b6a94b226b40357e6e.
- **Verified runs:** [Release preflight #663](https://github.com/mojtaba-arvin/ios-sim-call-recorder/actions/runs/48766988473) and [iOS marketplace archive #94](https://github.com/mojtaba-arvin/ios-sim-call-recorder/actions/runs/48766988458), both completed successfully on the exact candidate SHA.
- **Observed problem:** A docs change had been reported to start an unnecessarily broad iOS/product CI matrix. The exact comparable docs-only baseline run was not retained in the evidence reviewed for this entry; do not infer a measured speedup from the implementation run.
- **Implemented:** Replaced a binary product-vs-adoption decision with independent backend, Swift, iOS Simulator, audio, Terraform, repository-policy, and docs dimensions. PR diffs use the PR-files API; push diffs use explicit before and after SHAs with the compare API. Missing/empty paths and unknown paths select the conservative full matrix. Workflow and classifier edits select all dimensions. The shared CallRecorderCore package selects both Swift package tests and iOS Simulator tests. The device archive workflow is limited to packaging/resource metadata and its own workflow definition.
- **Exact selected jobs on the high-risk CI-change PR:** classifier; commit identity; commit message; audio analyzer; Backend on PostgreSQL 16 and 17; Swift Core; Terraform; XCTest on iPhone 16 and iPhone 16 Pro; repository policy; and the unsigned iPhoneOS Release archive. All completed successfully. The archive workflow ran because its own workflow definition was changed, which is an intentional self-validation trigger.
- **Implementation regression caught:** Adding the classifier to the aggregate policy job's needs graph invalidated an existing workflow-contract test that still expected the old dependency list. The test expectation was updated to match the intended graph, and the final candidate's workflows passed. This is a useful reminder to test workflow topology as code, not just classifier path outputs.
- **Portable lessons:**
  - **Invariant:** Event-specific diff retrieval is part of correctness. A PR-files API and a push compare API have different inputs and response shapes; test each event path independently.
  - **Invariant:** A rename has two semantically relevant paths. Include both previous_filename and the new filename in classification; deletions must remain classifiable without a checkout existence test.
  - **Invariant:** The classifier output schema and the workflow needs graph are one contract. Assert output names, exact booleans, dependencies, and fail-closed behavior in tests.
  - **Invariant:** A green classifier or policy gate does not prove selected product jobs passed. Confirm that either the aggregate gate evaluates every selected result or the branch ruleset independently requires each selected check context.
  - **Strong default:** Keep fast PR hygiene checks (commit identity/message) separate from expensive product suites, and keep a lightweight docs validator runnable without invoking unrelated platform matrices.
  - **Context-dependent:** A shared library consumed by both package-level and app-level tests should trigger both validation layers; a narrower app-only package should not automatically fan out to unrelated package tests.
  - **Context-dependent:** Restrict device archive/build workflows to packaging, entitlement, resource, project-generation, and build-configuration inputs, but keep the workflow definition itself in the trigger set so changes to the validation mechanism exercise it.
- **Measurement:** The final Release preflight run lasted approximately 16 minutes (10:47:23–11:03:26 UTC); the archive workflow lasted approximately 2 minutes (10:47:23–10:49:20 UTC). These were high-risk workflow/classifier changes and intentionally ran the broad matrix, so they are not an optimized docs-only measurement. No comparable docs-only before/after pair or multi-sample median was captured. **Latency savings remain unmeasured.**
- **Limitations and follow-up:** The reviewed classifier tests cover docs-only, backend-only, shared Swift/iOS, iOS app/package, Terraform, audio, policy, workflow, unknown, and empty-path cases. They do not yet demonstrate rename-old-path coverage or an end-to-end docs-only Actions run; add those before treating those scenarios as empirically verified in this repository.
- **Confidence:** High for the exact run outcomes, selected jobs, and workflow-contract regression; medium for portable routing lessons; no quantitative confidence in latency improvement.
- **Supersedes:** None. This case study complements GHIF's path-selective PR validation entry; it does not replace it.


## 2026-12-11 — resilient-delivery: path-selective validation and workstation artifact lifecycle

- **Repository:** [mojtaba-arvin/resilient-delivery](https://github.com/mojtaba-arvin/resilient-delivery) (public).
- **Tracking:** [PR #139](https://github.com/mojtaba-arvin/resilient-delivery/pull/139) (path-scoped validation), [PR #141](https://github.com/mojtaba-arvin/resilient-delivery/pull/141) (workstation image/preflight lifecycle).
- **Merged commits:** `c2de9626c33f34f53a5479eac1bd29b3bc9eea57` and `8d48173110c554efca9a648e700f84d3a5a8d474`.
- **Observed problem:** Documentation and unrelated changes were triggering broad product validation and multi-architecture workstation image work. Image build and launcher preflight were coupled to broad push activity rather than their actual inputs.
- **Implemented:** Complete changed-path classification for PRs and default-branch pushes; focused docs/governance validation; component-specific suites; conservative full baseline for unknown/shared/high-risk paths; stable required aggregate check; image build selection based on baked runtime inputs; bounded launcher preflight against an existing image; post-publish preflight against the immutable commit-SHA image; retained intentional manual dispatch.
- **Scenario evidence:** [PR #142](https://github.com/mojtaba-arvin/resilient-delivery/pull/142) exercised Markdown-only routing: the shared classifier and docs validation ran while the full baseline did not; the temporary test PR was closed and its fixture removed. [PR #143](https://github.com/mojtaba-arvin/resilient-delivery/pull/143) exercised governance-only routing: governance/policy parsing validation ran without the full baseline; that temporary PR was also closed and its fixture removed.
- **Workflow/run evidence limitation:** PR links and merged commit SHAs are retained. Exact Actions run IDs/log URLs and comparable pre/post duration samples are not present in the evidence snapshot used for this entry; do not invent them or claim a quantified latency reduction. Smoke-test observations are qualitative selection evidence, not complete proof of every event path.
- **Portable lessons:**
  - **Invariant:** The same change classifier should apply to PR and default-branch push semantics, but each event needs its own correct diff source and explicit base/head resolution.
  - **Invariant:** A required aggregate gate must remain stable and evaluate selected suite results; classifier success alone is not product validation.
  - **Strong default:** Keep docs and narrow governance checks cheap and independent; preserve the union for mixed changes and fail closed for unknown/shared inputs.
  - **Strong default:** Treat image build, publication, and post-publish acceptance as an artifact lifecycle with a separate input closure; workflow self-validation must not automatically rebuild the artifact.
  - **Context-dependent:** A runtime launcher fetched at a pinned source SHA can be tested against an existing image without rebuilding it, provided the launcher is not baked into the image and the image identity is explicit.
  - **Context-dependent:** Trigger downstream preflight only after successful publication and pass the immutable SHA-tag/digest, rather than resolving a mutable tag.
- **Validation and limitations:** Docs-only and governance-only PR routing were exercised. The case study does not retain evidence for all product-area combinations, a push-to-main matrix exercise, all shared/unknown edge cases, or a full image publish/preflight run in the available snapshot. These remain explicit follow-up scenarios; do not infer them from the two smoke tests.
- **Confidence:** High for recorded merged changes and qualitative docs/governance selection observations; medium for portable artifact lifecycle patterns; performance improvement and complete event-matrix coverage remain unmeasured/unverified.
- **Supersedes:** None. Complements the GHIF and iOS case studies; does not replace them.
