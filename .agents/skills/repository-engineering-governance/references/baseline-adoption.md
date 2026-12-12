# Engineering Baseline Adoption Workflow

## Invocation and applicability

**Category:** Engineering Quality & Standards.  
**Trigger:** When assessing or applying a shared engineering baseline to an existing repository, or resolving a concrete standards gap in its contribution/engineering workflow.  
**Do not invoke:** Every routine code change, a blanket architecture rewrite, or replacing stronger target-local policy.

## Mission

Bring an explicitly named legacy repository toward the shared engineering baseline without imposing a foreign architecture or weakening existing controls. This is an execution skill, not a report-only audit.


## Required inputs

- Explicit target repository allowlist.
- Desired scope (assessment only, implementation, or rollout).
- The target's live GitHub access and any owner-only actions already authorized.

Do not infer a broad portfolio from a prior run. The current user request defines the target allowlist.

## Canonical public policy source and ownership

The public `github-repository-bootstrap` repository is the canonical owner of the portable engineering baseline, including its policy files, versioning, manifest digests, compatibility, and safe shared-update mechanism.

Read the current public source rather than relying on a SHA copied into this Skill:

- [Engineering Baseline package](https://github.com/mojtaba-arvin/github-repository-bootstrap/tree/main/policies/engineering-baseline/v1/)
- [Issue Lifecycle Policy](https://github.com/mojtaba-arvin/github-repository-bootstrap/blob/main/policies/engineering-baseline/v1/ISSUE-LIFECYCLE.md)
- [Template maintenance architecture](https://github.com/mojtaba-arvin/github-repository-bootstrap/blob/main/docs/architecture/template-maintenance.md)
- [Shared baseline update instructions](https://github.com/mojtaba-arvin/github-repository-bootstrap#manifest-lifecycle-and-shared-baseline-updates)

Use the shared public Skills as the portable contracts:
- [Engineering Standards](https://github.com/mojtaba-arvin/github-repository-bootstrap/blob/main/.agents/skills/engineering-standards/SKILL.md) for cross-repository quality expectations.
- [Engineering Evidence](https://github.com/mojtaba-arvin/github-repository-bootstrap/blob/main/.agents/skills/engineering-evidence/SKILL.md) for requirement-to-delivery traceability.
- [GitHub Operation Routing](https://github.com/mojtaba-arvin/github-repository-bootstrap/blob/main/.agents/skills/github-operation-routing/SKILL.md) for action-by-action GitHub capability selection.

This specialist is responsible for target-specific assessment and adaptation only. It must not maintain a second canonical policy package, hardcode an old Bootstrap commit, duplicate the shared updater, or invent an alternate distribution mechanism.

## Target-specific execution contract

1. Read the current public baseline and the target's local `AGENTS.md`, contribution rules, issue/PR templates, workflows, scripts, tests, architecture, license, security, release, and repository protection.
2. Apply the public Issue Lifecycle Policy when assessing or changing the target backlog. The target's own rules remain authoritative where stronger or more specific.
3. Identify whether the target is already a Bootstrap adopter by inspecting its manifest and managed-path declarations; do not infer adoption from copied files or documentation alone.
4. For a valid schema-v2 Bootstrap adopter, use only the public Bootstrap's pinned-source, digest-checked, destination-PR update mechanism for paths declared `bootstrap-managed`. Respect conflicts and destination CI. Never force the updater onto an arbitrary repository.
5. For a non-adopter or a target without a valid manifest, do not copy the full baseline package or create a synthetic Bootstrap manifest merely to obtain an update path. Prefer a concise link to the public policy in target agent guidance and adapt equivalent local controls only where the target actually needs them.
6. If the target explicitly requires an offline local snapshot, treat that copy as target-owned. Record its public source URL, observed source commit, policy version, and content digests; preserve it on later runs and report drift for review rather than silently replacing it.
7. Keep target-local configuration, branch/issue conventions, security, CI, and release rules under target ownership. Stronger controls win; unreadable or conflicting state is not weakened.

## Execution

### 1. Inspect before changing

Read the target's root guidance, README, contribution guide, issue/PR templates, workflows, scripts, tests, architecture docs, license, and current rulesets/branch protection where accessible. Inspect active Issues, branches, PRs, and exact-head checks. Identify current conventions and ownership of managed files.

### 2. Build a target-specific gap map

For each baseline concern, record one of: present, partially present, missing, conflicting, or unverifiable.

- Issue quality and acceptance criteria.
- PR description and validation evidence.
- Issue-to-PR-to-commit traceability.
- Exact-head test/CI evidence.
- Architecture decision recording.
- Contribution/provenance handling.
- Secrets, privacy, license, and data-use boundaries.
- Optional dataset-readiness assessment separation.

Do not label a repository non-compliant merely because it uses a different but equivalent implementation.

### 3. Resolve ownership and conflicts

For each canonical policy path:

1. If absent, it is eligible for additive installation.
2. If present and byte-identical to the pinned source, keep it and record it as installed.
3. If present but different, inspect the difference. Preserve stronger or equivalent target-local rules; never overwrite it automatically. If safe reconciliation is possible, prepare a narrow PR; otherwise mark the path `CONFLICTING` and explain the exact owner decision required.
4. If the local config already exists, preserve it and verify its schema/invariants. Do not reset its settings to defaults.

Do not append generic content to existing AGENTS or templates when a short reference or the current project-specific text already provides equivalent or stronger guidance.

### 4. Install the pinned policy package (explicit offline-snapshot requests only)

Only when the target explicitly requests an offline local snapshot, and when there is no conflict, add the four public policy files and the local config if absent. For reference-only adoption (the default), do not install a second policy package, create its lock manifest, or add package-integrity tests; keep the canonical public-policy references and target-local adaptations instead. For an explicitly requested snapshot, add `.github/policies/engineering/manifest.json` with:

- `schema_version`, `policy_id`, and `policy_version`.
- Public source repository and immutable source commit.
- One `source_blob_sha1` for each of the four bootstrap-managed policy files, using the Git blob SHA returned by GitHub for the exact source file.
- The local config path and `owner: repository-owned`; its seed fingerprint may be recorded as informational metadata but must not be part of the enforced managed-file list.

Update AGENTS.md with a concise reference to `.github/policies/engineering/v1/STANDARD.md`. State explicitly that target-local AGENTS, architecture, security, branch, CI, and release rules remain authoritative and stronger controls win.

### 5. Adapt contribution intake only where needed

- Keep an existing Issue template if it already captures problem/context, expected outcome, acceptance criteria, constraints, and validation.
- Add bug/feature forms only when the repository has no equivalent intake. Adapt fields to the project's work ledger, domain, and data/security boundaries.
- Keep an existing PR template if it already captures the requirement, approach, changes, validation evidence, risks, and limitations.
- Add a PR template only when missing. Do not duplicate or replace a stronger project-specific template.
- Preserve project-specific issue title, branch, commit, and linkage conventions.

### 6. Add lightweight integrity tests (explicit offline snapshot only)

Only when the target explicitly requested the offline snapshot described in Step 4, use the repository's existing test harness and standard library to add a test that:

- Loads the local config and versioned schema.
- Computes Git blob SHA-1 (`sha1("blob " + byte_length + NUL + content)`) for the four managed policy files and compares it with the lock manifest.
- Asserts `dataset_readiness.merge_gate` remains false and commercial export requires explicit authorization.
- Confirms the target-local config is owner-managed and can be changed without invalidating the source-file lock.

Do not add a new CI workflow solely for these tests. Integrate with the existing test discovery path.

### 7. Implement through normal repository governance

Use a real Issue when required or useful and follow the target branch/commit/PR policy. Keep changes cohesive. Avoid external dependencies and paid services unless explicitly authorized. Keep public target content free of private commands references.

### 8. Verify and reconcile

Fetch back changed files. Run the target's existing validation path when available; otherwise state what could not be executed. Verify exact PR head, relevant checks, reviews required by target policy, and merge result. Do not merge while required evidence is pending or stale.

For a portfolio rollout, process the explicit allowlist sequentially. Do not reapply to completed pilots, create duplicate Issues, or add a portfolio status document. Use each target's Issues/PRs and checks as the source of truth.

## Acceptance

- The gap map is evidence-based and target-specific.
- The current public Bootstrap policy is referenced as the canonical source; no stale source SHA or duplicate policy package is maintained by this specialist.
- Existing stronger controls and repository-owned content are preserved.
- Target-local changes are limited to necessary references or explicitly requested offline snapshots with provenance.
- No dataset readiness rule blocks ordinary product merges.
- No private Skill, prompt, or repository path is copied into the target.
- Final reporting identifies exact PR/commit/check evidence and only genuine owner blockers.

