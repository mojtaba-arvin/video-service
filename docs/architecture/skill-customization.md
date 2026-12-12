# Consumer Skill Customization Contract

## Decision

Use a composition/decorator pattern for repository-specific customization. Bootstrap owns and versions the canonical Skill. A consumer adds a small repository-owned extension that the canonical Skill reads at invocation time.

Do not edit a copied Bootstrap-managed Skill and do not subclass or fork it in place. The template updater may replace a clean Bootstrap-managed file with the selected source snapshot; local edits to that file are a conflict, not a customization mechanism.

## Where a consumer customizes

Create only the extension needed for the Skill:

    agent-customizations/
    └── skills/
        ├── issue-creation-decision.md
        ├── data-enablement.md
        └── <other-skill-id>.md

The exact file name is the canonical Skill ID. Files under agent-customizations/ are consumer-owned. They are intentionally absent from Bootstrap-managed paths, so normal template updates do not replace them.

## What an extension may contain

- Product and user context specific to this repository.
- A narrower scope, supported platforms, or domain-specific assumptions.
- Repository-local paths, commands, workflows, labels, schemas, or integration points.
- Additional acceptance criteria, evidence locations, and operational constraints.
- Local implementation preferences that do not conflict with the canonical Skill or repository governance.

Keep the extension concise. Reference existing ADRs, policies, and scripts instead of copying them.

## Precedence and conflict handling

Apply this order:

1. Applicable law, platform policy, and the target repository's stronger security/privacy/governance controls.
2. Canonical Bootstrap Skill's safety, authorization, evidence-integrity, and acceptance invariants.
3. Consumer extension's additive context and narrower implementation choices.
4. Generic examples and optional recommendations.

An extension may narrow or specialize the procedure; it may not weaken canonical invariants or override stronger target-local controls. If a conflict remains, preserve the stronger rule, identify the exact conflict, and ask only if a genuine owner decision is required. Never silently reinterpret the canonical Skill.

## Update lifecycle

- Bootstrap updates only Bootstrap-managed paths through a reviewed consumer PR.
- Consumer extensions remain repository-owned and are not rewritten by the Bootstrap updater.
- If a local change should benefit every adopter, propose it upstream in Bootstrap; do not maintain a private fork in the consumer.
- If a consumer no longer needs an extension, remove its own file through its normal repository governance.
- Never put secrets, tokens, private keys, or sensitive personal data in extension files.

## Skill author contract

Every Bootstrap Skill must check its matching agent-customizations/skills/<skill-id>.md file before applying target-specific implementation choices. The extension is optional; absence means use the canonical Skill with target-local governance and project evidence.
