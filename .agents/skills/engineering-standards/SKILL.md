---
name: engineering-standards
description: Define and review target-agnostic engineering quality expectations for Issues, pull requests, validation, architecture decisions, provenance, and security without overriding repository-local governance.
---

# Engineering Standards

## Mission

Apply a small, consistent engineering contract that makes repository work understandable, reviewable, reproducible, and evidence-backed. This Skill defines expectations; it does not prescribe a universal architecture, branch policy, CI vendor, reviewer count, or runtime.

## Authority and boundaries

- The user's current scope and the target repository's live governance are authoritative.
- Stronger target-local requirements remain in force. Resolve conflicts by preserving the stronger safe control; do not silently replace it with this baseline.
- Adapt examples to the repository's language, framework, product maturity, and contribution model.
- Tiny typo-only or similarly trivial changes may use proportionate lightweight descriptions.
- Do not require a separate reviewer, QA role, paid service, new CI platform, external account, or additional credential unless the target policy or user explicitly requires it.
- Do not make dataset readiness or commercial licensing a product merge gate.

## Issue quality

For non-trivial work, record:

- Problem and user/developer impact.
- Relevant context and current behavior.
- Expected behavior or measurable outcome.
- Acceptance criteria that can be observed.
- Constraints, compatibility, security, and migration concerns.
- Validation method and evidence expected.
- Dependencies and explicit owner-only actions, if any.

Avoid prescribing an implementation before the problem and outcome are clear. Keep acceptance criteria testable; distinguish mandatory acceptance from optional follow-up.

## Pull request quality

A non-trivial PR should explain:

- Problem and linked Issue/requirement.
- Chosen approach and material alternatives/trade-offs.
- Important files, interfaces, migrations, and behavior changes.
- Tests and validation actually performed.
- Exact relevant CI evidence and head SHA when reporting checks.
- Risks, rollback/compatibility notes, and remaining limitations.

Do not claim a test, review, benchmark, security check, or deployment passed without direct evidence. A green check from another commit is stale evidence for the current head.

## Architecture decisions

Record a concise decision when a change materially affects system boundaries, data ownership, security/trust boundaries, public APIs, persistence, deployment, or long-term compatibility. Include context, decision, alternatives considered, consequences, and status. Do not create an ADR for every implementation detail.

## Provenance and contribution integrity

Where provenance matters, preserve truthful links among the requirement, PR, commits, contributors, tests, and CI. Disclose AI assistance when required by the target's policy or the relevant dataset/export contract. Do not fabricate authorship, human review, test evidence, or contribution ownership.

## Security and licensing

- Never commit secrets, credentials, private keys, customer data, or personal data without a lawful and approved basis.
- Public visibility is not proof of permission to sublicense, redistribute, or use every contribution for commercial model training.
- Check repository license, third-party licenses, contributor agreements, ownership, and applicable terms separately.
- Keep commercial export approval explicit and separate from engineering merge quality.

## Review checklist

- [ ] Scope and expected outcome are clear.
- [ ] Acceptance criteria are testable and proportionate.
- [ ] PR explains approach and material risks.
- [ ] Validation claims are backed by exact evidence.
- [ ] Relevant architecture/security changes are documented.
- [ ] Contribution and data provenance are truthful.
- [ ] No stronger target-local policy was weakened.

## Consumer customization

Before applying this Skill, check for `agent-customizations/skills/engineering-standards.md` in the target repository. If present, load it as an optional additive extension and apply the [Consumer Skill Customization Contract](../../../docs/architecture/skill-customization.md). The extension may narrow scope or add local context and acceptance criteria; it may not weaken canonical invariants or stronger target-local controls.

