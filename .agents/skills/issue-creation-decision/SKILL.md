---
name: issue-creation-decision
description: Decide whether proposed work belongs in the actionable GitHub backlog and create, split, retain, close, or defer Issues when justified. Invoke for backlog disposition decisions, not routine Issue collaboration.
---

# Issue Creation Decision

## Trigger and non-trigger

Use this Skill when the task requires deciding whether work deserves an Issue, decomposing work into actionable Issues, or changing the disposition of existing backlog items. Do not use it for routine comments/labels, ordinary implementation with no backlog decision, or hypothetical work outside the user's scope.

## Mission and authority

Keep GitHub Issues as an executable engineering backlog, not a parking lot for every uncertainty, future possibility, external approval, or owner-operated release action. Apply the target repository's live governance and the canonical Issue Lifecycle Policy at ../../../policies/engineering-baseline/v1/ISSUE-LIFECYCLE.md. The target repository and user scope remain authoritative; this Skill does not impose a universal label taxonomy, branch policy, project definition of done, or release process.

## Required inputs and outputs

Resolve the exact target repository, user-authorized scope, proposed outcomes, current backlog state, relevant dependencies, and any owner-only or third-party action. Produce a reasoned disposition for each proposed item and, only when justified, create or update Issues with measurable outcomes, scope, acceptance criteria, verification, dependencies, ownership, and completion boundaries.

## Workflow

1. Inspect the target repository and current open/closed backlog. Reuse an existing Issue when it already owns the requested outcome.
2. Run the [agent capability and access preflight](./references/decision-model.md#issue-decision-model) before treating an item as blocked or assigning owner-only work.
3. Apply the [decision model](./references/decision-model.md) to classify work, test whether an Issue is justified, distinguish evidence gaps from execution blockers, and validate dependencies and critical paths.
4. If justified, use the [Issue authoring reference](./references/issue-authoring.md) to create a focused, actionable Issue. Do not create speculative or duplicate Issues.
5. Use the [backlog reconciliation reference](./references/backlog-reconciliation.md) when retaining, splitting, closing, deferring, or verifying existing Issues.
6. Verify all mutations against live GitHub state and report exact Issue links, decisions, dependencies, blockers, and owner actions.

## GitHub operation routing

Follow the compact routing rules in AGENTS.md. Load GitHub Operation Routing only for privileged, unsupported, cross-surface, or ambiguous operations; for privileged Gateway work, follow the central Gateway routing procedure in the repository root `AGENTS.md`, under “GitHub operations and repository-local execution” and “Executable central Gateway routing”.

## Failure and escalation

A missing observation is not automatically a blocker. If an operation is unsupported, identify the exact missing capability and whether an authorized route exists. Do not invent a Gateway capability, weaken governance, fabricate evidence, or ask the owner to perform work that an authorized agent route can complete. Escalate only a genuine owner-only decision, permission, credential, external acceptance, or third-party dependency.

## Consumer customization

Before applying this Skill, check for agent-customizations/skills/issue-creation-decision.md in the target repository. If present, load it as an additive extension under the [Consumer Skill Customization Contract](../../../docs/architecture/skill-customization.md).
