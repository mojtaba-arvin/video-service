---
name: data-enablement
description: Design or implement a product's user-owned-data intake, qualification, provenance, lifecycle, privacy, evaluation, and self-hosted operating model. Invoke when data is a product capability or adoption blocker, not for dataset sourcing alone.
---

# Data Enablement Architecture

## Invocation and applicability

**Category:** Data Architecture & Product Enablement.  
**Trigger:** When a data-dependent product needs user/organization-owned data intake, qualification, provenance, lifecycle, privacy/tenancy, evaluation, or self-hosted onboarding designed or implemented.  
**Do not invoke:** Dataset sourcing research alone, a one-off dataset quality assessment, or unrelated product architecture.

## Mission

Make the target product useful with authorized data that its users or organizations already possess, without making maintainer-owned datasets or a central ecosystem data platform a prerequisite.

This is an end-to-end architecture and implementation Skill. Depending on the user's request, it can assess, plan, implement, test, document, and prepare a mergeable change. Do not stop at an assessment or roadmap when implementation was requested. It is not permission to redesign an unrelated product, build a generic data lake, create a shared runtime dependency, or invent product scope. Use the user's explicit repository allowlist and lifecycle goal. The target repository owns its implementation and its source of truth.

The detailed architecture baseline is [the Data Enablement Architecture RFC](../../../docs/architecture/data-enablement.md).

## Boundaries with other skills

- Use this Skill for product architecture: intake, source adapters, quarantine, metadata/registry, technical validation, domain qualification, transformations, snapshots, lineage, evaluation and evidence.
- Treat external dataset sourcing, publisher access, rights/terms, and acquisition planning as a separate workstream. This Skill focuses on product ingestion architecture and does not depend on a separate research Skill.
- Use the target repository's roadmap-execution, issue-creation, branch, security, data-governance, and release procedures as applicable. Target-local governance always overrides generic examples here.
- Do not create a new source-discovery report merely because a BYOD feature is being designed. Do not claim a data source is available or licensed without source-specific evidence.

## Non-negotiable principles

1. **User-owned data first:** the product should support an authorized user bringing data they already possess wherever that makes product sense.
2. **No mandatory central platform:** each product remains independently runnable and self-hostable. Shared concepts do not imply shared services, packages, storage, accounts, or credentials.
3. **Domain specificity:** use project-specific schemas and qualification profiles. A common package/provenance envelope must not flatten audio, time series, sensors, telemetry, network measurements, or documents into one domain schema.
4. **No duplicate engines:** inspect and reuse existing readers, adapters, registries, fingerprints, artifact stores, evaluation runners, and evidence manifests. Add only the missing capability.
5. **Validity is not usefulness:** technical validation and qualification for a named capability are separate results.
6. **Evidence honesty:** ingestion and successful execution do not establish benchmark representativeness, scientific quality, clinical safety, production reliability, or customer acceptance.
7. **Private by default:** never assume user data may be shared, published, sent to CI, uploaded to GitHub, or used for training.
8. **Self-hosted core:** local functionality must not require optional cloud accounts, paid APIs, or hosted control planes unless the explicit product contract says otherwise.
9. **Scope reduction, not claim reduction:** preserve a useful deterministic, human-in-the-loop, local, diagnostic, or narrower workflow when a data-dependent advanced feature cannot yet be validated. Never weaken a safety or evidence threshold to make the scope appear complete.

## Phase 0 — Resolve scope and current repository state

1. Confirm the exact repository and user-authorized objective. Do not expand beyond the named repository list.
2. Read the root agent instructions, README, contribution guidance, architecture overview, ADR index, roadmap/work ledger, manifests, security/privacy/data policies, relevant CI, and release/Definition-of-Done rules.
3. Read only the active Issues, PRs, branches, and source files needed to understand the proposed data boundary. Preserve active work and ownership; do not edit overlapping paths or shared contracts without reconciliation.
4. Establish the current default branch SHA and the exact refs/blobs used for any later write.
5. Identify the lifecycle boundary: software completion, release readiness, external/physical acceptance, research evidence, or future capability.
6. Classify every data-related dependency as product-use input, implementation fixture, benchmark input, evidence prerequisite, or external owner/third-party action. These categories must not be conflated.

Do not begin with a blank-slate redesign. The objective of discovery is to locate the smallest viable change.

## Phase 1 — Classify the data dependency

Document:

- Product workflow/capability that needs data.
- User/operator who owns or can lawfully provide the data.
- Data modality and scale, including streaming versus batch.
- Source options already implemented and their supported contracts.
- Whether data is used for runtime operation, configuration, training, inference, evaluation, monitoring, or published evidence.
- Whether the product can have a useful non-data-dependent or lower-data-dependency workflow.
- Which claims require independent data, ground truth, real-world conditions, human review, hardware, or external authorization.

Classify sources as applicable:

| Source class | Examples | Required treatment |
|---|---|---|
| User or organization provided | Files, database exports, owned corpora | Private intake, ownership/rights declaration, retention and deletion |
| Public or research | Research corpus, public API, benchmark | Source-specific access, license, coverage and intended-use review |
| Partner supplied | Customer, supplier, lab, vendor | Agreement/consent, bounded transfer, provenance and access rules |
| Generated or synthetic | Fixtures, simulators, deterministic examples | Clearly label synthetic; use for software tests and limited robustness only |
| Live operational | Product telemetry, events, customer usage | Separate runtime controls, consent, tenancy, security, retention and observability |
| Maintainer contributed | Example data, curated benchmark | Same licensing, provenance and representativeness review as other data |

A source may have multiple roles, but its legal and evidence boundaries remain explicit.

## Phase 2 — Inspect existing capabilities before proposing new architecture

Build a compact evidence map:

| Concern | Existing implementation | Gap | Source evidence |
|---|---|---|---|
| Input formats / source adapters | | | |
| Intake safety / quarantine | | | |
| Schema or data contract | | | |
| Technical validation | | | |
| Domain qualification | | | |
| Metadata registry / catalog | | | |
| Raw and derived storage | | | |
| Fingerprinting / snapshots | | | |
| Provenance / lineage | | | |
| Transformation pipeline | | | |
| Evaluation runner and result registry | | | |
| Tenant / privacy / retention / deletion | | | |
| CLI / API / UI onboarding | | | |
| Local Docker / self-hosted path | | | |

For each claimed existing capability, inspect code and tests, not only README descriptions or Issue titles. Record whether it is implemented, tested, CI-verified, externally accepted, or merely planned.

Search for canonical Issues and PRs before proposing work. Reuse an existing Issue when it owns the same deliverable. A closed Issue is not proof of implementation; verify the merged code and acceptance evidence. An open Issue is not proof that the capability is absent; inspect current implementation.

Do not add another CSV loader if the product already reads CSV. Look for the real gap: onboarding, safety, qualification, provenance, snapshot linkage, access control, user feedback, or evaluation reproducibility.

## Phase 3 — Define the smallest useful BYOD workflow

State the first user journey in product terms. Examples:

- Select a local dataset or configure a permitted source.
- Inspect schema and preview only safe, bounded metadata/sample.
- Map input fields to the product's domain contract.
- Run technical validation.
- Show a capability-specific qualification report, including missing prerequisites and limitations.
- Save or reference a reproducible snapshot when needed.
- Run one useful product workflow or evaluation.
- Show the result, provenance and what it does not prove.
- Let the user remove the dataset and apply retention/deletion semantics.

Avoid building every step as a UI. A CLI, API, local folder convention, or guided file-based import may be the right first interface. Choose the simplest entry point consistent with existing users and deployment.

When full automation lacks data, narrow the workflow deliberately. Examples include:
- deterministic analysis or rules before model-driven automation;
- user-confirmed field mapping before inferred semantic mapping;
- sales-only forecast before inventory optimization;
- transcript-provided evaluation before claims about diarization or natural conversation;
- simulator replay before physical sensor claims;
- offline benchmark fixture before current production network claims.

Name excluded functionality and exact evidence needed to reopen it. Never fabricate missing data or silently lower a safety threshold.

## Phase 4 — Choose an adoption level

Use the smallest justified level from the RFC:

- **Level 0 — Direct input:** one stable local input, one workflow, simple validation.
- **Level 1 — Governed intake:** multiple sources or recurring imports need adapters, quarantine, manifests, provenance, and qualification.
- **Level 2 — Dataset workspace:** users need dataset discovery, preview, semantic mapping, reuse, permissions, and lifecycle management.
- **Level 3 — Managed data plane:** measured scale, concurrency, operational isolation, or governance justifies distributed workers/storage.

Record why the selected level is enough and which measured/product trigger would justify the next level. Do not introduce microservices, distributed queues, data lakes, or a plugin marketplace without demonstrated need.

## Architecture contract

Follow the [Architecture reference](#architecture-reference) below for the domain-neutral design. It points to the canonical Data Enablement Architecture RFC and identifies the sections to load for the target product; do not duplicate that architecture in this Skill.

## Phase 10 — Issue decomposition and execution plan

Before creating Issues:
1. Search for current and relevant historical Issues, PRs, ADRs, code and tests.
2. Reuse canonical work. Do not create a second Issue for a deliverable already owned by an active PR or Issue.
3. Separate independent concerns: source adapter, intake safety, domain contract, qualification, storage/versioning, UX, security/tenancy, evaluation, docs and release preparation.
4. Create only actionable repository-local Issues with an actor, concrete change, testable acceptance criteria, verification, actual dependencies and clear completion boundary.
5. Never create an Issue in one repository to track another repository's implementation.
6. Distinguish product completion, release readiness, external acceptance and optional future work.
7. Follow exact target title, labels, milestone, branch and PR policies. Do not impose the source repository's policies on target repositories.

A suggested Issue should include:

- Outcome and target user.
- Current implementation/evidence and the exact gap.
- Included and excluded scope.
- Data/source contract and security/privacy constraints.
- Acceptance criteria.
- Verification commands or workflow and what they do not prove.
- Dependencies and who controls them.
- Whether it is required for product completion, release, or post-completion acceptance.

If the assessment finds no meaningful gap, create no Issue. Record the evidence supporting that conclusion.

## Phase 11 — ADR and documentation

Create or update a target-local ADR only for material architecture decisions or where target policy requires one. The ADR must compare the existing approach with at least one viable simpler alternative. It must state adoption level, contracts, domain extensions, storage, privacy/security, lifecycle, provenance, qualification, evaluation and migration triggers.

Update architecture docs, onboarding guide, schema/profile docs, data cards or contributor guidance only where necessary. Never create a generic status ledger solely to narrate the work. GitHub Issues/PRs/commits and the target's existing work ledger remain authoritative.

Document:
- who can provide data and how;
- supported source/format/size limits;
- whether data stays local or where it is stored;
- how to inspect, validate, qualify, snapshot, run and remove it;
- what happens on failure;
- supported and unsupported capabilities;
- examples that are synthetic or real and their rights/evidence status.

## Phase 12 — Verification and acceptance matrix

Tailor the matrix to the feature:

| Area | Minimum proof |
|---|---|
| Input limits | Accepted boundary and rejected oversized/malformed cases |
| Parser safety | No traversal/unsafe extraction; bounded resource use |
| Schema validation | Missing/wrong/extra fields and version mismatch cases |
| Qualification | Capability-specific pass/partial/fail/unknown examples |
| Provenance | Source, digest, schema/profile and transformation linkage |
| Snapshot | Reproducible reference; mutation detected |
| Privacy | No raw sensitive data in logs, Issues, CI artifacts or telemetry |
| Tenancy | Cross-tenant read/write/delete denied where applicable |
| Retention | Documented lifecycle and verified deletion behavior where required |
| Evaluation | Exact input snapshot/protocol/config/model and honest evidence class |
| Self-hosting | Clean local path without optional paid/hosted dependency |
| UX/docs | User can understand input requirements, limitations and next action |

A mock, fixture, local simulator, or unit test proves only the boundary it actually exercises. Keep live provider, production, physical-device, research ethics and human-subject acceptance distinct.

## Phase 13 — Report and handoff

Produce a concise target-specific result containing:

1. Product workflow and data dependency classification.
2. Existing capabilities reused and canonical Issues/PRs.
3. Adoption level selected and why.
4. Chosen data boundary, contracts, lifecycle and storage design.
5. Domain qualification and evidence boundaries.
6. Security/privacy/licensing/tenancy decisions and unknowns.
7. ADR and docs created or updated.
8. New Issues created, reused, or deliberately not created.
9. Exact paths, branch, commit and PR where implemented.
10. Tests and exact-head CI actually verified.
11. Product-completion blockers versus release, external acceptance and deferred work.
12. The next unblocked implementation slice.

Never call the product BYOD-ready because an RFC or Issue exists. Distinguish proposed, implemented, tested, CI-verified, merged, integrated, released and externally accepted.

## Anti-patterns

Do not:
- Build a central shared platform before several products demonstrate the same operational need.
- Create a universal data schema that erases domain semantics.
- Add a new CSV/Parquet/audio loader that duplicates current support.
- Equate successful parsing with fitness for a workflow.
- Accept one dataset for every capability or every performance claim.
- Require public redistribution of private data.
- Upload raw data to CI or GitHub to simplify tests.
- Replace human gold data, real-world observations, HIL, or consent with synthetic fixtures.
- Introduce a database server, message broker, workflow engine, or Kubernetes without demonstrated scale needs.
- Leave owner-only legal, payment, account, credential, or physical actions as generic development blockers.
- Close an Issue as complete because documentation or a plan was written.


## Architecture reference

The [Data Enablement Architecture RFC](../../../docs/architecture/data-enablement.md) is the single source of truth for the logical layers, lifecycle states, domain profiles, and design-pattern guidance (sections 5, 7, 14, and 15). Apply those concepts as modules/functions/jobs/services only where the target requires them; do not duplicate the RFC here or turn logical layers into mandatory services. Preserve the target's actual adoption level, domain semantics, explicit lifecycle transitions, and evidence boundaries.

## Phase 17 — Execute the repository change, not only the architecture proposal

Select the execution mode from the user's explicit request:

- **Assess:** inspect and report the existing architecture and gaps; do not write files or create Issues unless requested.
- **Plan:** create/update ADR, roadmap, and actionable Issues; do not claim product implementation.
- **Implement:** modify the target code/docs/tests in the approved scope, run repository-declared checks, and prepare a PR.
- **Complete / merge:** continue through exact-head verification and merge only under target policy and the user's authorization.

When implementation is requested:

1. Read target instructions and current default-branch state. Discover existing branches, Issues, PRs, and active work before choosing a branch.
2. Reuse an existing canonical Issue and issue-linked branch when they own the work. Do not create a duplicate architecture or implementation Issue.
3. If the repository has an exact default-branch SHA, create a coherent issue-linked branch from that observed SHA. If the repository is empty and has no default-branch SHA, do not attempt branch creation from a missing ref: use only an owner-authorized repository initialization path (such as the approved template/bootstrap flow) to establish the initial default branch, then re-read its SHA before creating the issue-linked branch. If that initialization is not explicitly authorized or available, stop before mutation and report the missing foundation. Never push directly to an existing protected default branch, force-push, or bypass protections.
4. Implement the smallest complete user journey, including failure paths and documentation. Do not substitute an RFC, mock, placeholder, or TODO for the requested product capability.
5. Add synthetic fixtures only where safe and appropriate. Never place private/user data in source control or CI.
6. Run targeted tests first, then the target's required full checks. Record exact commands, outputs, commit SHA, and what was not exercised.
7. Open/update a PR with scope, decisions, acceptance criteria, verification, limitations, and related Issue references.
8. Inspect the complete diff, exact PR head, reviews, conflicts, and exact-head checks. If the user asked to merge, call the merge operation with the fetched expected head SHA and an allowed merge method; GitHub's enforcement is authoritative.
9. Only after a successful merge, verify the merged PR and default-branch contents; close the Issue only when its acceptance criteria are actually met. If implementation ends with an open PR, report the PR and its exact head/check state instead; do not perform merged-state verification or close the Issue.

If the connector cannot expose a check listing, do not claim checks passed. Do not treat an empty auxiliary status response as proof that GitHub cannot merge; for an explicitly authorized merge, use the guarded merge API and respect its result. Never weaken a required check, branch rule, evidence threshold, or independent approval requirement to force completion.

Load [New Repository Onboarding](./references/new-repository-onboarding.md) only when the task includes creating or onboarding a new repository.


Load [Domain Adaptation Patterns](./references/domain-adaptation.md) only when adapting the architecture to a specific domain.


## Phase 20 — Operational completion gate

Before reporting a repository as data-enabled, verify each applicable item with evidence:

- [ ] An authorized user can identify and provide a supported data source using documented steps.
- [ ] Intake has explicit bounds, error handling, and safe cleanup; untrusted input is not consumed prematurely.
- [ ] Source identity, rights/classification, and relevant provenance are recorded.
- [ ] Technical inspection/validation is distinct from capability qualification.
- [ ] Qualification names the exact product capability and explains partial/unknown/rejected outcomes.
- [ ] The domain engine consumes the qualified input through a clear boundary.
- [ ] Results are linked to the exact input version, relevant transformations, model/algorithm, configuration, and evaluation protocol.
- [ ] User data remains private by default and is absent from GitHub, CI, logs, telemetry, and public artifacts unless a reviewed explicit workflow allows otherwise.
- [ ] Retention and deletion behavior are defined and tested where applicable.
- [ ] A clean local/self-hosted install and first-use workflow is tested without mandatory paid services or maintainer datasets.
- [ ] Failure, cancellation, limits, and security cases are tested.
- [ ] Independent benchmark, scientific, safety, physical, and customer acceptance gates remain explicit and are not inferred from import success.

Mark each item **not applicable** only with a short reason. Report the product's exact maturity state: proposed, implemented, tested, CI-verified, merged, released, or externally accepted. Never collapse these states into a single "done" label.

## Consumer customization

Before applying this Skill, check for `agent-customizations/skills/data-enablement.md` in the target repository. If present, load it as an optional additive extension and apply the [Consumer Skill Customization Contract](../../../docs/architecture/skill-customization.md). The extension may narrow scope or add local context and acceptance criteria; it may not weaken canonical invariants or stronger target-local controls.

