---
name: engineering-evidence
description: Establish and audit traceability between requirements, GitHub Issues, pull requests, commits, tests, CI runs, architecture decisions, and release evidence.
---

# Engineering Evidence

## Mission

Make the path from requested outcome to delivered and verified change traceable using the target repository's existing systems of record. Prefer GitHub Issues, PRs, commits, checks, reviews, and release records over a new status database.

## Workflow

1. Resolve the authorized scope and identify the canonical requirement or Issue. Reuse an existing Issue where possible; create one only when authorized or required by target policy.
2. Inspect live branch, PR, commit, and check state. Record exact base/head SHAs before interpreting CI.
3. Link the PR to its requirement using the target's supported syntax. Keep scope coherent and avoid artificial PR splitting.
4. Ensure the PR explains behavior, approach, validation, risks, and remaining limitations.
5. Tie validation to the exact candidate commit. Distinguish local tests, CI checks, review, merge, release, and external acceptance.
6. Record material architecture decisions in the target's established ADR/design location.
7. On completion, reconcile Issue state, PR state, merge commit, and exact-head checks. Close work only when its acceptance contract is satisfied.

## Evidence rules

- Evidence must be attributable to a resource, commit SHA, workflow run, test output, or review record.
- A successful run on an older SHA is stale for a newer head.
- A workflow dispatch or queued run is not a successful check.
- A merge does not prove deployment, external acceptance, or production usage.
- A test plan is not a test result; an agent statement is not independent evidence.
- If an API or permission prevents verification, state the precise unavailable evidence and continue other authorized work.
- Never fabricate review, CI, benchmark, hardware, security, or user acceptance.

## Output

Provide a compact evidence map:

| Requirement | Implementation | Validation | State |
|---|---|---|---|
| Issue or acceptance criterion | PR/commit/file | Exact test/check/run and SHA | Verified / partial / blocked |

Use links to canonical GitHub resources. Avoid duplicating this map in a frequently updated repository status file unless the user explicitly requests one.

## Consumer customization

Before applying this Skill, check for `agent-customizations/skills/engineering-evidence.md` in the target repository. If present, load it as an optional additive extension and apply the [Consumer Skill Customization Contract](../../../docs/architecture/skill-customization.md). The extension may narrow scope or add local context and acceptance criteria; it may not weaken canonical invariants or stronger target-local controls.

