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
| [ci Optimization](ci-optimization/SKILL.md) | Diagnose, redesign, measure, or continuously improve ci triggers, path/job selection, duplicated runs, validation cost, or feedback latency. | Fixing an isolated test failure without a ci design/efficiency question, or bypassing required checks. |

## Code review

| Skill | Trigger | Non-trigger |
|---|---|---|
| [Fast Code Review](fast-code-review/SKILL.md) | Review a specified pull request using three senior-level engineering-risk questions; comment only on material, evidence-backed findings. | Portfolio-wide PR discovery, automated lint/format checks, general code explanation, or implementation without a requested review. |

## Repository engineering governance

| Skill | Trigger | Non-trigger |
|---|---|---|
| [Repository Engineering Governance](repository-engineering-governance/SKILL.md) | An existing repository needs engineering-baseline adoption, governance/protection repair, contribution-control repair, or agent-operability remediation. | New-repository initialization, ordinary feature work, or a Gateway-owned change. |

## Existing repository adoption

| Skill | Trigger | Non-trigger |
|---|---|---|
| [Bootstrap Adoption](bootstrap-adoption/SKILL.md) | Add Bootstrap-managed capabilities to an existing repository through read-only Preview and a reviewed PR. | New template creation, schema-v2 routine updates, or standalone Skill installation. |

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
