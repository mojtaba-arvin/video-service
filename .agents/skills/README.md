# Public Agent Skills

This catalog is the discovery index for the portable Skills maintained by GitHub Repository Bootstrap. The canonical packages live in .agents/skills/<skill-id>/, using the open Agent Skills folder format. This path is natively discovered by OpenAI Codex and is supported by documented Copilot surfaces. Host-specific paths and limitations are in [the host compatibility guide](https://github.com/mojtaba-arvin/github-repository-bootstrap/blob/v0.1.0-dev.11/docs/architecture/agent-skill-host-compatibility.md).

A catalog entry is a selection aid, not a request to execute every Skill. Load only a matching Skill. Each Skill is independently invocable and defines its trigger, non-trigger, authority, inputs, outputs, workflow, verification, failure behavior, and owner-action boundary.

## Shared contracts and routing

| Capability | Load when | Do not load merely because |
|---|---|---|
| [GitHub Operation Routing](github-operation-routing/SKILL.md) | A GitHub operation is privileged, unsupported by the connected integration, crosses execution surfaces, or the authorized route is ambiguous. | Performing a routine supported GitHub read or collaboration action. |
| [Engineering Standards](engineering-standards/SKILL.md) | Defining or evaluating non-trivial engineering requirements, Issues, PRs, architecture, provenance, security, or licensing. | Performing a routine implementation step with no standards decision. |
| [Engineering Evidence](engineering-evidence/SKILL.md) | Planning acceptance, verifying completion, making test/release claims, or assembling requirement-to-delivery traceability. | Every trivial edit or exploratory read. |

Repository guidance contains the minimum always-on GitHub routing invariants. The full routing Skill and detailed Gateway procedure load only when their triggers match.

## Product definition and execution

| Skill | Trigger | Non-trigger |
|---|---|---|
| [Project Execution Specification](project-execution-specification/SKILL.md) | Start a new project, prepare its execution plan, or create/review a missing or stale product execution specification. | Routine implementation when the current specification is adequate. |

## Backlog and issue lifecycle

| Skill | Trigger | Non-trigger |
|---|---|---|
| [Issue Creation Decision](issue-creation-decision/SKILL.md) | Decide whether work belongs in the actionable backlog; create, split, retain, close, or defer Issues. | Routine Issue collaboration or implementation with no backlog disposition decision. |
| [Issue Naming](issue-naming/SKILL.md) | Create, review, correct, or govern human-authored Issue titles. | Routine Issue discussion with no title decision, or machine-generated transport titles governed locally. |

## Data quality and product enablement

| Skill | Trigger | Non-trigger |
|---|---|---|
| [Dataset Readiness](dataset-readiness/SKILL.md) | Assess a named dataset's fitness, quality, provenance, rights, representativeness, or operational readiness for a stated purpose. | Product ingestion architecture or dataset discovery alone. |
| [Data Enablement](data-enablement/SKILL.md) | Design or implement user/organization-owned data intake, qualification, provenance, lifecycle, privacy, evaluation, or self-hosted onboarding. | Dataset sourcing alone or a one-off readiness assessment. |

## Developer tooling and data access

| Skill | Trigger | Non-trigger |
|---|---|---|
| [CLI Data Efficiency](cli-data-efficiency/SKILL.md) | Optimize CLI/API dashboards, paginated remote data, refresh/caching, GraphQL/REST loading, or terminal table rendering. | General backend performance or non-data CLI work. |

## Build and external acceptance

| Skill | Trigger | Non-trigger |
|---|---|---|
| [Prebuilt Image External Acceptance](prebuilt-image-external-acceptance/SKILL.md) | A self-contained Docker/Oci deliverable must run on another host, or ci cannot prove an external-host claim. | Ordinary Dockerfile work or ci-only container tests. |

## GitHub Actions and change governance

| Skill | Trigger | Non-trigger |
|---|---|---|
| [Branch Lifecycle](branch-lifecycle/SKILL.md) | Reconcile branch refs, resolve every branch to merge/update/repair/close/preserve/archive/delete, complete PR stacks, or perform verified branch cleanup. | Routine single-branch operations with no lifecycle decision. |

| Skill | Trigger | Non-trigger |
|---|---|---|
| [Actions Policy Blocker Remediation](actions-policy-blocker-remediation/SKILL.md) | Reproducible evidence shows an Actions event policy rejects a run before job execution. | Test failures, workflow bugs, runner outages, missing secrets, or quota exhaustion. |
| [Commit Message Audit](commit-message-audit/SKILL.md) | Audit commit subjects/PR titles, remediate safe unmerged history, or implement target-adapted enforcement. | Writing one new commit message or rewriting merged history. |
| [Branch Policy Implementation](branch-policy-implementation/SKILL.md) | A target's branch naming policy is missing, contradictory, or explicitly needs a retrofit. | Routine branch creation or replacing coherent local controls. |

## ci performance and validation routing

| Skill | Trigger | Non-trigger |
|---|---|---|
| [CI Optimization](ci-optimization/SKILL.md) | Diagnose and improve GitHub Actions routing, workflow scheduling, runner use, test sharding, cache correctness, or language-specific build performance. | Fixing an isolated test failure without a CI design/efficiency question, or bypassing required checks. |

## Code review

| Skill | Trigger | Non-trigger |
|---|---|---|
| [Fast Code Review](fast-code-review/SKILL.md) | Review a specified pull request using three senior-level engineering-risk questions; comment only on material, evidence-backed findings. | Portfolio-wide PR discovery, automated lint/format checks, general code explanation, or implementation without a requested review. |

## Versioning and release engineering

| Skill | Trigger | Non-trigger |
|---|---|---|
| [Versioning and Release Engineering](versioning-and-release-engineering/SKILL.md) | Choose version semantics, determine the next version, prepare/publish a release, define artifact destinations, or manage compatibility and support. | Routine feature work, branch/PR lifecycle, general acceptance evidence, or deployment-only changes. |

The canonical policies and end-to-end release procedure are in [versioning policy](versioning-and-release-engineering/references/versioning-policy.md) and [release lifecycle](versioning-and-release-engineering/references/release-lifecycle.md).

## Repository engineering governance

| Skill | Trigger | Non-trigger |
|---|---|---|
| [Repository Engineering Governance](repository-engineering-governance/SKILL.md) | An existing repository needs engineering-baseline adoption, governance/protection repair, contribution-control repair, or agent-operability remediation. | New-repository initialization, ordinary feature work, or a Gateway-owned change. |

## Existing repository adoption

| Skill | Trigger | Non-trigger |
|---|---|---|
| [Bootstrap Adoption](bootstrap-adoption/SKILL.md) | Add Bootstrap-managed capabilities to an existing repository through read-only Preview and a reviewed PR. | New template creation, schema-v2 routine updates, or standalone Skill installation. |

## Repository-owned domain Skills

Consumers may maintain repository-specific domain Skills alongside the canonical Bootstrap library. Keep their package paths marked `repository-owned` in the destination manifest and list them in this section. Bootstrap updates must preserve their content and metadata; they must not be copied, renamed, deleted, or reclassified as Bootstrap-managed.

## Mandatory task-start recovery

Before every new task and every repository switch, use GitHub Connector to find the one open Issue labeled `bootstrap:state` in the exact repository and fetch its body. Validate the reserved title, v2 marker, repository identity, schema, and collection coverage; match the task by Issue, branch, or PR identity and resume matching work instead of creating duplicates.

The Issue is an eventually consistent read model, not an event ledger. Do not enumerate all Issues/PRs/branches to check freshness or search for missing work. Missing, stale, partial, or unavailable state never blocks independent work and never proves absence. If a matching Issue is marked ambiguous or unknown, do not choose a branch/PR arbitrarily or create another execution item for that Issue. The workflow is the canonical writer; agents must not edit the state Issue. See [Pending Work Recovery and Auto-merge Lifecycle](../../docs/architecture/pending-work-recovery.md).

## Auto-merge policy

After creating a PR, enable Auto-merge on that exact PR when repository-level Auto-merge is enabled and all repository-required checks, reviews, branch protections, and merge-queue rules remain enforced. The repository setting alone does not activate Auto-merge on each PR. When the setting is disabled, prefer the configured central Gateway operation `rest.repository.auto_merge.update` (GH-024) for an eligible target, using only `allow_auto_merge: true` and verifying the terminal read-back. If no eligible configured Gateway is available (for example, a private target with only a public Gateway), an authorized repository administrator may use `scripts/github-repository-bootstrap/configure_auto_merge.py OWNER/REPOSITORY --apply` as a fallback. Never silently broaden permissions or bypass protections.

Operational sequence:
1. If `allow_auto_merge` is false, qualify the configured Gateway and target, confirm GH-024 and `administration:write`, submit one `rest.repository.auto_merge.update` request with `allow_auto_merge: true`, and verify the terminal `verified` read-back. Use the helper only as the administrator fallback when Gateway is not eligible. Then read the exact target metadata and confirm `allow_auto_merge == true` before any per-PR Auto-merge action.
2. Create the intended PR and retain its exact number and head SHA.
3. Call the GitHub Connector's `enable_auto_merge` for that exact repository and PR number. Select only a merge method enabled by the repository. If the target branch uses a merge queue, do not supply a per-PR merge method that conflicts with the queue; follow the repository's queue policy.
4. Read back the exact PR from `GET /repos/OWNER/REPOSITORY/pulls/NUMBER` and confirm its `auto_merge` field is non-null and its head SHA is still the expected SHA. Do not rely on the mutation response alone.
5. If enablement or read-back fails, report the exact failure and leave the PR governed by normal protections. Never call an immediate merge operation as a fallback.

GitHub itself must continue to enforce required status checks, reviews, branch rules, and merge queues. Enabling Auto-merge is not approval, not a bypass, and not proof that the PR has merged.

## Invocation, composition, and authority

- Select Skills from their explicit task trigger, not keyword coincidence or catalog category.
- Use multiple Skills only when the request contains distinct work that each Skill owns. Shared contracts are loaded at the relevant stage, not as a universal preamble.
- The domain Skill owns task execution. Shared contracts define cross-cutting expectations; they do not duplicate or replace domain execution.
- Repository guidance owns always-applicable rules. References contain detail needed only for a specific decision or failure path. Scripts own deterministic checks where that improves reliability.
- Target-local governance and stronger controls remain authoritative. Bootstrap Skills cannot authorize actions, weaken security/privacy, or override repository policy.
- Before target-specific implementation, load the optional agent-customizations/skills/<skill-id>.md extension if present. It is additive and follows the customization contract.

## Versioning and updates

- The public Skill library and catalog are part of the Bootstrap repository's immutable snapshot. Consumers pin the full lowercase 40-character Bootstrap source commit and verify per-file SHA-256 digests in bootstrap-manifest.json.
- The Bootstrap template updater carries canonical Skill package changes through a reviewed destination PR; no floating main URL is a production version pin.
- Codex consumers receive native project discovery from .agents/skills/. Other hosts can use their native install path; see the host compatibility guide. Do not copy the same Skill into multiple paths recognized by the same host unless precedence is understood.
- gh skill can optionally install and update individual Skills with provenance and SHA pinning. It is public preview and is not required for Bootstrap or template updates.

## Maintenance

- Keep each Skill ID unique and each canonical package in one location.
- Put deep references, examples, and templates beside the owning Skill and link them from SKILL.md.
- Do not split a Skill merely because it is long; split only when a distinct task can be independently triggered and evaluated.
- Update manifest digests and tests in the same reviewed change as package content.
