---
name: project-execution-specification
description: Create, complete, and maintain a product-specific execution specification before substantive implementation, including industry adaptations, measurable acceptance, architecture, delivery, security, operations, and evidence.
---

# Project Execution Specification

## Trigger
Load when a repository is newly created or a project is being started, when planning a substantial product, or when an execution specification is missing, incomplete, or materially stale. Do not load for routine implementation tasks whose current specification is adequate.

## Mission
Ensure every project has a useful, evidence-grounded `docs/EXECUTION-SPECIFICATION.md` before substantive implementation. The document is the product and engineering contract from which the roadmap, milestones, Issues, and acceptance evidence are derived.

## Authority and safety
- Read repository instructions, README, existing product/architecture docs, manifests, code, and user-provided context before writing.
- Preserve repository-owned content. Never replace or truncate an existing execution specification. If it exists, assess it and propose additive, focused updates; apply only when the user has asked to create/update the project plan or the change is within the explicitly authorized task.
- Never invent customers, market validation, regulatory compliance, datasets, integrations, benchmarks, architecture decisions, costs, or delivery status. Mark unknowns as `OPEN`, assumptions as `ASSUMPTION`, and evidence-backed facts with their source.
- Do not force a technology stack, deployment model, MVP boundary, or business model. Explain choices and alternatives only where evidence supports them.
- Keep the shared standard generic; add industry-specific requirements only when relevant to the actual product and jurisdiction.
- Do not treat a populated document as proof that implementation, verification, compliance, or production readiness has occurred.

## Workflow
1. Inspect the repository and identify its purpose, domain, product type, intended users, existing decisions, and current implementation.
2. Check whether `docs/EXECUTION-SPECIFICATION.md` exists. If absent, create it from [the canonical template](references/EXECUTION-SPECIFICATION-TEMPLATE.md). The Bootstrap initializer also materializes this file on first initialization when absent.
3. Identify the primary industry and relevant subdomain. If ambiguous, record candidate domains and an explicit open decision rather than assigning a false certainty.
4. Define the product problem, buyer/user/operator roles, current alternatives, value proposition, differentiators, product boundaries, delivery model, and success measures. Distinguish validated facts from hypotheses.
5. Define functional requirements as user-visible outcomes and workflows. Define non-functional requirements with measurable targets or mark targets open for discovery.
6. Specify domain rules, data sources/ownership/rights, schemas, identifiers, lineage, quality, retention, migration, privacy, and failure behavior where applicable.
7. Describe architecture, component boundaries, interfaces/contracts, technology decisions and rationale, external dependencies, deployment/install/configuration, security, observability, resilience, performance, backup and recovery.
8. Add relevant industry controls. Examples: clinical safety and validation for healthcare; auditability and reconciliation for finance; equipment safety and degraded-mode behavior for industrial systems; fairness and privacy for HR; learner protection and assessment validity for education; metering and settlement correctness for energy. Determine jurisdiction and applicability; do not claim compliance from a checklist.
9. Define implementation phases and dependency order: discovery, architecture/contracts, foundation, core capabilities, integration, hardening, release readiness, and operational validation. Tailor or omit phases when justified.
10. Convert each deliverable into an actionable task with a unique ID, scope, dependencies, output, acceptance criteria, tests, risks, and evidence.
11. Define Definition of Done and separate `PLANNED`, `IMPLEMENTED`, and `VERIFIED`. Verification requires reproducible evidence, not the existence of code or documentation.
12. Review the document for contradictions, unbounded scope, untestable language, hidden external dependencies, and unsupported claims. Link related repository documents instead of duplicating them.

## Roadmap and GitHub work
- Derive milestones and Issues from the specification; do not create duplicate Issues for existing work.
- Each task must have observable outputs and testable acceptance criteria. Avoid vague tasks such as "improve architecture" without a bounded result.
- Respect the repository's branch, PR, CI, security, and release governance.
- Update the specification when a material product boundary, contract, architecture decision, acceptance target, or dependency changes.

## Verification
- Confirm the file exists at the canonical path and contains all applicable sections.
- Confirm unknowns and assumptions are explicit; no unsupported status or compliance claims are present.
- Confirm each planned milestone maps to deliverables and acceptance evidence.
- Report creation/update separately from implementation status.

## Consumer customization

Before target-specific work, load `agent-customizations/skills/project-execution-specification.md` if present, following the [Consumer Skill Customization Contract](../../../docs/architecture/skill-customization.md). Customization may add domain-specific workflows, jurisdictions, acceptance gates, user roles, deployment constraints, and evidence requirements; it must not weaken evidence standards, owner-content preservation, safety, or verification requirements.
