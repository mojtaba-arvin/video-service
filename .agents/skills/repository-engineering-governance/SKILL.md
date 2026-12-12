---
name: repository-engineering-governance
description: Audit and improve an existing repository's engineering baseline, protection, contribution controls, permissions, and agent operability. Use for explicit baseline adoption or governance repair; do not use for new-repository initialization or ordinary feature work.
---

# Repository Engineering Governance

## Trigger and modes

Use this Skill when an existing repository needs one or both outcomes:

- **Baseline adoption:** assess and apply the portable engineering baseline, including issue/PR quality, architecture records, provenance, evidence, and contribution intake.
- **Governance repair:** audit and repair repository protection, rulesets, permissions, contribution controls, workflow authorization, and agent operability.

Do not invoke for new-repository initialization, ordinary feature work, Gateway-owned implementation, or a repository that already satisfies the requested outcome.

## Mission and authority

Provide one entry point for repository-wide engineering and governance assessment without running two competing audit/repair workflows. The target repository's governance and stronger controls remain authoritative. This Skill cannot authorize a privileged mutation, require an independent reviewer where none exists, introduce paid services without consent, or weaken security, privacy, permissions, or required checks.

## Required inputs and outputs

Resolve the exact target repository, requested mode (baseline adoption, governance repair, or both), scope (audit-only or implement), current governance, and any owner-only settings. Produce an evidence-backed gap map, dispositions, implementation changes, exact-head verification, and a concise list of genuine owner actions.

## Workflow

1. Inspect the target's live repository, policies, contribution guidance, automation, and existing protections before proposing changes.
2. Select the narrowest mode that matches the request. If both modes apply, share one inventory and gap map; do not repeat the same inspection or create competing Issues.
3. Load [Baseline Adoption Workflow](./references/baseline-adoption.md) for baseline work and [Governance Repair Workflow](./references/governance-repair.md) for governance/protection work. Load both only when the request explicitly requires both.
4. Follow the compact GitHub routing rules in AGENTS.md. Load GitHub Operation Routing only for privileged, unsupported, cross-surface, or ambiguous operations; use the canonical Gateway procedure for privileged mutations.
5. Classify each control as equivalent, missing, modified, weaker, stronger, conflicting, or unverified. Reuse equivalent controls; do not install duplicate policy, validators, workflows, or templates.
6. Implement only authorized, evidence-backed gaps through the target's normal Issue/PR governance. Never write directly to protected default branches or bypass checks.
7. Verify the exact PR head, relevant checks, merge result, and resulting live configuration. Distinguish configuration evidence from actual enforcement.

## Acceptance and failure boundaries

- The requested mode has an explicit, evidence-backed gap map.
- Equivalent/stronger controls are preserved and duplicate controls are avoided.
- Every change has target-owned documentation, tests, and CI where the target supports them.
- Privileged operations use an authorized route and are read back.
- Missing permissions, owner-only settings, unavailable APIs, and third-party dependencies are reported precisely; do not disguise them as completed work.
- If the target has no real baseline or governance gap, report that and do not manufacture a PR.

## Consumer customization

Before applying this Skill, check for agent-customizations/skills/repository-engineering-governance.md in the target repository. If present, load it as an additive extension under the [Consumer Skill Customization Contract](../../../docs/architecture/skill-customization.md).
