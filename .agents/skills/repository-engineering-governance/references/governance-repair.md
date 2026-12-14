# Governance Repair Workflow

## Invocation and applicability

**Category:** Repository Governance & Agent Operability.  
**Trigger:** When an existing repository's protection, contribution, permissions, agent-operability, or repository governance controls need an evidence-based audit or repair.  
**Do not invoke:** New repository initialization, ordinary feature implementation, or Gateway-owned work that belongs to the Gateway Skill.

## Mission and scope

Repair or complete governance in an **existing** GitHub repository so it is safe and practical for agent-led engineering. This Skill does not create repositories, initialize new repositories from a template, or distribute the public project-template payload. New repositories are created from the public `github-repository-bootstrap` template using GitHub's **Use this template** flow. The destination-owned initialization workflow is then invoked through the configured Gateway when privileged initialization is required.

## Required inputs

- Exact target `OWNER/REPO`.
- Requested scope: audit only, repair, or complete governance.
- Any explicitly authorized owner-only settings changes.


## Authority and invariants

- Discover live state before proposing or applying changes; resolve actual default branch and exact HEAD.
- Preserve stronger or equivalent target-local rules. Never replace branch naming, commit, CI, review, release, or security policy merely to resemble another repository.
- Require normal PR governance for file changes. Never push to default branch, force-push, bypass protection, add bypass actors, or weaken required checks.
- No mandatory human reviewer by default; follow explicit user intent and target policy.
- Never guess required check names. Derive them from current exact-head workflow runs or a newly verified aggregate gate.
- Use connected GitHub Integration for supported ordinary API actions. Rulesets, repository metadata, protected-ref deletion, workflow dispatch, and other privileged administration must follow the canonical Gateway Skill and live capability registry.
- Never request/expose PATs, App keys, installation tokens, or secret values. Do not create a repository-side privileged workflow as a Gateway substitute.
- Report `VERIFIED`, `MISSING`, `INACCESSIBLE`, `UNSUPPORTED`, and `NOT_APPLICABLE` separately. A failed read is not proof that a setting is absent.

## Execution

1. Inspect root instructions, README, contribution/security docs, issue/PR templates, workflows, scripts, tests, architecture docs, license, manifest, current rulesets/branch protection, Issues, branches, open PRs, Actions availability, and exact-head checks where accessible.
2. Build a target-specific gap map covering protection, required checks, issue/PR traceability, branch/commit policy, agent access, Gateway capability states, metadata/features only where relevant, and secrets/privacy/licensing/release boundaries.
3. Classify each setting/file as `MATCH`, `MISSING`, `MODIFIED`, `WEAKER`, `STRONGER`, `CONFLICT`, or `UNVERIFIED`.
4. Add missing guidance/templates only when no equivalent exists. Reconcile modified files with diff-based review; preserve project-owned content. Never make checks optional, lower thresholds, or add bypass.
5. Keep hardware/device, production, customer, signing, external-host, and owner-only acceptance separate from ordinary PR checks unless explicitly required.
6. For engineering baseline installation or assessment, use the sibling [baseline adoption workflow](./baseline-adoption.md) and share the same repository inventory and gap map.
7. Resolve the canonical Gateway Skill only through the installed consumer lock. Read `.github/agent-gateway.json` and `.github/agent-gateway-skill.json`; follow the lock's `source.repository_config` plus `source.repository_field` to resolve the exact configured repository; follow `source.ref_field` to resolve the immutable source SHA, and read `source.path` and `version` from the lock. Require the resolved repository to agree with the operator-selected Gateway repository, the resolved SHA to equal `.github/agent-gateway.json`'s `gateway_ref`, and the full immutable pin to be valid. Fetch `SKILL.md` and `VERSION` from that exact repository and commit; require `VERSION` to equal the lock before invoking the Skill. If the config or lock is absent, inconsistent, inaccessible, or unqualified, stop with an explicit Gateway state. Never use a hard-coded historical SHA, a floating ref, or an inferred upstream repository. The canonical Gateway Skill owns task-v1 qualification, installation, upgrade, audit/repair, central capability registry, privacy rules, and smoke tests; do not duplicate it or claim readiness from file presence alone.
8. Use normal issue-linked branch/PR for file changes. Execute supported direct GitHub Integration actions directly. Route privileged actions only through registered Gateway capabilities and verify request correlation, terminal result, and target read-back.
9. If neither direct integration nor Gateway supports a required operation, report the exact missing capability and stop that mutation; do not generate raw `gh api` as a default substitute.
10. Re-fetch changed files/settings and verify exact PR head, applicable checks, and post-merge default-branch state.

## Acceptance

- Existing-repository-only scope; no new-repository creation workflow remains.
- Every gap/mutation is tied to live evidence and exact target.
- Stronger local governance and project-owned files are preserved.
- Gateway and Task-v1 states are reported independently.
- No privileged mutation bypasses the registered Gateway path.
- Exact PR/commit/check/read-back evidence and genuine blockers are reported.

