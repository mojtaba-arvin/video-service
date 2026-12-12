---
name: commit-message-audit
description: Audit commit subjects and PR titles, remediate safe unmerged history, or implement target-adapted commit-message enforcement. Invoke for commit/PR-title policy work, not ordinary commit authoring.
---

# Commit Message Audit

## Invocation and applicability

**Category:** Git & Change Governance.  
**Trigger:** When asked to audit commit subjects/PR titles, remediate eligible unmerged messages, or implement commit-message and PR-title enforcement.  
**Do not invoke:** Writing a single new commit message, general PR review, or changing shared/merged history without explicit authorization.

## Purpose and invocation

Perform a complete, evidence-based audit of commit subjects and the repository's commit-message controls in the explicitly named target repository. Do not copy another repository's commit policy as a universal baseline. Derive the target contract from its actual history, contributor model, automation, and stronger local governance.

Load this canonical Skill from one pinned Bootstrap snapshot (or from the target's installed Bootstrap-managed copy) for one explicitly named target repository. Do not modify any repository other than the user-named target.

The task may request one or more of these outcomes:
- **Audit only:** inspect history and controls, report violations and gaps, make no target changes.
- **Remediate:** correct eligible, unmerged commit messages safely within the authorized branch scope.
- **Implement enforcement:** add or repair documentation, validator, tests, local hook, PR CI gate, and required-check configuration where supported.
- **Full audit and enforcement:** perform all applicable phases above.

Resolve the requested outcome from the current user request. Do not silently turn an audit-only request into a policy migration or history rewrite.

## GitHub operation routing

Follow the compact routing rules in AGENTS.md. Load GitHub Operation Routing only for privileged, unsupported, cross-surface, or ambiguous operations; for privileged Gateway work, follow the central Gateway routing procedure in the repository root `AGENTS.md`, under “GitHub operations and repository-local execution” and “Executable central Gateway routing”.

## Non-negotiable safety and evidence rules

### Mandatory commit-creation gate (all transports)

This rule applies whenever the agent is about to create a commit as part of this Skill or any other task. It is not conditional on invoking this audit Skill.

1. Before calling **any** commit-creation operation, obtain the exact target repository's canonical validator and policy, then validate the exact complete proposed commit message (including subject, body, and footers) with that validator.
2. This is mandatory for local Git, GitHub Connector, central Gateway, REST/GraphQL, automation, and every other commit-creation surface. Do not assume a GitHub API or Gateway call runs local hooks; it does not.
3. The validated bytes/text must be the exact message passed to the commit operation. If the message changes, validate again before creation.
4. If the validator is missing, inaccessible, cannot execute, returns non-zero, or cannot establish a deterministic result, fail closed: do not create the commit, push it, create/update a PR, or merge it. Report the exact validation blocker.
5. After commit creation, enumerate the complete new branch/PR commit set and validate every message again. Before creating or updating a PR, validate the exact PR title and all PR commit subjects using complete pagination. Repeat after title or head changes.
6. Local hooks and CI are defense-in-depth only. Neither replaces the pre-creation gate; CI runs too late to prevent a malformed commit from being created.

The rule does not impose Bootstrap's commit syntax on a consumer. Always use the target repository's own validator and policy. Never use a validator from another repository as a substitute.


- Target-local governance, existing public contracts, live GitHub rulesets/branch protection, and the user's explicit scope are authoritative. Never assume a universal allowed type list, scope grammar, casing rule, subject length, footer syntax, or merge strategy.
- Inspect before changing. Do not replace a target policy merely because the Django reference uses a different one.
- Never commit directly to the target default branch. Use a short-lived branch linked to a real target Issue when target policy requires issue-linked branches; follow the target's exact branch convention.
- Never force-push, reset, amend, rebase, or otherwise rewrite a protected/default branch, a branch used by other contributors/workers, a branch with an open PR unless its ownership and rewrite permission are explicit, or any merged/public history.
- Do not rewrite another author's commits or change author/committer identity to disguise authorship. Preserve author attribution. Never fabricate sign-offs, co-authors, verified signatures, or reviews.
- Do not bypass branch protection, required reviews, required checks, rulesets, or repository policy.
- A local hook is advisory enforcement and can be bypassed with `--no-verify` or by not installing it. A PR workflow validates only after a branch/PR exists; it does not prevent arbitrary ref creation. A required PR check protects merge only when GitHub branch protection/rulesets actually require the correct aggregate check. The aggregate gate must be required by branch protection/rulesets for this to be a merge control.
- Distinguish current branch/PR-head evidence from stale workflow results. Record exact commit SHAs, PR numbers, workflow run IDs, check conclusions, and URLs when available.
- Never claim the audit is complete if commit pagination, PR commit enumeration, or relevant history is incomplete.

## Phase 1 — Establish target policy and scope

1. Verify the exact repository owner/name, default branch, current default HEAD, permissions, and requested audit scope (repository-wide history, selected branches, selected PRs, or a particular range).
2. Read target-local instructions and policy documents, including where present:
   - `AGENTS.md`, `README.md`, `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`;
   - commit/PR policy docs, release and branching docs, templates, and agent instructions;
   - `.pre-commit-config.yaml`, `.gitmessage`, `.commitlintrc*`, package/build manifests, and hook installers;
   - scripts that validate commit subjects, PR titles, authors, trailers, or commit ranges;
   - every relevant `.github/workflows/**` workflow and reusable workflow;
   - branch protection/rulesets and required status-check configuration where accessible.
3. Identify the actual policy source of truth. Separate:
   - normative requirements (what messages must look like);
   - executable validator behavior;
   - local developer feedback (hooks/templates);
   - server-side PR/merge enforcement;
   - branch protection requiring the aggregate gate.
4. Identify the intended merge method (squash, merge commit, or rebase). Under squash merging, the PR title commonly becomes the final default-branch commit subject; validate it against the same contract. For merge/rebase strategies, inspect how integration commits are created and which subjects are actually checked.
5. If target policy is absent or contradictory, report the gap and propose the smallest coherent policy. Implement it only when the user requested policy establishment/enforcement. Keep a single canonical policy document and avoid duplicating type lists or syntax in multiple guidance files.

## Phase 2 — Audit actual commit messages

For any commit this workflow itself creates while remediating or implementing enforcement, apply the mandatory commit-creation gate above **before** invoking the commit operation. Validate the exact final message with the target validator; if it is unavailable or fails, stop before creating the commit. This applies equally to GitHub API/Connector and Gateway operations, not only local Git hooks.

1. Enumerate the requested commits and PRs using complete pagination. For every PR in scope, retrieve all commits, not merely the first page or the latest commit. For repository-wide history, define the reachable refs/range and limitations explicitly.
2. Inspect each commit's full message and evaluate at least:
   - subject/header syntax and allowed type;
   - scope syntax and casing, if required;
   - summary casing, imperative style (human-reviewed unless deterministically specified), whitespace, punctuation, and maximum length;
   - breaking-change marker and required non-empty `BREAKING CHANGE:` footer, if applicable;
   - body/footer placement and trailer formatting;
   - accidental generic/progress messages (for example `updates`, `work`, `fix stuff`, `WIP`) when prohibited by policy;
   - merge commits, automated/bot commits, revert commits, and release/version commits, which may need explicit policy treatment rather than accidental exceptions.
3. Audit PR titles separately. They are merge subjects for squash merges and must satisfy the same policy if the target uses that strategy. Check edited-title events and re-run status after title changes where evidence is available.
4. Report findings in a table or structured list with commit SHA (short and full when useful), exact subject, violated rule, owning PR/branch, whether merged, and recommended action. Do not label a message invalid based only on style preferences that are not in target policy.
5. Distinguish:
   - valid;
   - invalid but safely editable on an exclusively owned, unmerged branch;
   - invalid on shared/open-PR history requiring coordination or explicit authorization;
   - already merged/public history (report only; do not rewrite);
   - unknown due to incomplete access/pagination.

## Optional baseline and enforcement references

- Use [the Conventional Commit baseline](./references/conventional-commit-baseline.md) only when the target needs a starting profile; do not impose it over a coherent local policy.
- Use [the CI enforcement contract](./references/ci-enforcement-contract.md) when implementing or auditing PR title and commit-subject enforcement.

## Phase 4 — Design or adapt the policy

If enforcement is requested and no suitable policy exists:

1. Choose a policy that matches the project's release model, language/toolchain, contributor workflow, and merge strategy. Prefer a small Conventional Commit grammar when appropriate, but preserve existing conventions when they are coherent.
2. Specify the exact header grammar, allowed types, optional scope rules, casing, length, punctuation, breaking-change syntax, footer rules, and any narrowly justified bot/merge/revert exceptions.
3. Define deterministic validator rules separately from human editorial guidance. Do not claim a regex can reliably infer English imperative mood.
4. Keep policy in one canonical document. Make `AGENTS.md`, `CONTRIBUTING.md`, templates, and other docs point to it rather than maintaining competing copies.
5. Ensure PR titles are covered whenever they become the final commit subject. Document the chosen merge method and integration-commit behavior.
6. If the target already has a coherent policy, prefer fixing enforcement drift over introducing a new policy.

## Phase 5 — Safe remediation

1. Re-check branch ownership, PR state, branch protection, current head SHA, and whether commits are shared immediately before changing history.
2. For an exclusively owned, unmerged topic branch, remediation may use interactive rebase/reword only when the target's policy and the user's authorization permit it. Preserve the exact code tree and commit authorship; change only the intended message(s). Prefer a coordinated PR update and verify the resulting commit SHAs and diff.
3. Do not rewrite a branch with collaborators, active workers, unknown ownership, or an open PR unless explicit coordination/authorization and a safe replacement workflow are established. Never force-push merely to make an audit pass.
4. Never rewrite merged commits, default-branch history, release tags, or public history. Record violations as historical findings and apply enforcement prospectively.
5. Merge commits may be generated by branch updates or merge strategy. Do not blindly rebase or delete them. Determine whether the repository intentionally permits merge commits and how its validator/CI handles them; adapt only with explicit policy and safe ownership.
6. If a safe rewrite is unavailable, report the exact blocker and provide a corrected replacement subject for future commits or a new follow-up commit. Do not pretend the old message was fixed.

## Phase 6 — Implement executable enforcement

Adapt to the target's current stack; do not add heavyweight dependencies for a small check.

1. Add or update the canonical policy document with examples, rationale, allowed exceptions, installation, validation, merge-strategy behavior, and migration notes.
2. Add a deterministic validator that accepts a commit-message file or message argument, emits actionable errors, exits non-zero on violations, and handles empty input and malformed footers safely. If the repository is not Python-based, use an existing runtime/toolchain rather than adding Python solely for this task.
3. Add positive and negative tests for each rule and edge case. Include allowed types/scopes, malformed headers, casing, length boundaries, punctuation, breaking markers/footers, empty input, and exception handling as relevant. Test the validator itself, not just documentation.
4. Add a local `commit-msg` hook using the repository's existing hook manager (for example pre-commit, Husky, lefthook, or a native hook installer). Preserve existing hooks and combine configurations rather than overwriting them. Document installation in contributor guidance.
5. Optionally add a commit template to improve authoring, but do not imply that a template validates or enforces anything. Document per-clone setup if included.
6. Add PR CI validation for:
   - the PR title, when it is the eventual squash subject;
   - every commit subject in the PR, with complete API pagination;
   - relevant commit trailers/authorship only if separately required by target policy.
   Pass untrusted PR title text through an environment variable, not interpolated into shell source. Use least-privilege read-only permissions. Validate the exact PR head.
7. Make the commit-message validation job a dependency of the target's aggregate required gate. Ensure the aggregate gate fails when validation fails and cannot mask a failed job with an unconditional green result.
8. Inspect and configure GitHub branch protection/rulesets to require the correct aggregate check only when the user has authorized such configuration and the tool/API exposes it. If inaccessible, report the exact setting as UNVERIFIED; do not claim server-side enforcement.
9. Do not create duplicate standalone workflows if an existing PR gate can be extended cleanly.

### Detailed CI enforcement contract

Load the [CI enforcement contract reference](./references/ci-enforcement-contract.md) when the task includes designing or auditing PR CI, aggregate gates, branch protection, or negative-path enforcement tests. This Skill retains the high-level acceptance boundary; the reference contains the detailed implementation checklist.

## Phase 7 — Verification and rollout

Before any commit creation, validate the exact complete proposed message with the target's executable validator. After creation, validate every new commit on the branch. Before creating a PR, validate its exact proposed title and every commit subject in the complete base-to-head branch commit set (including all pages of the comparison/commit listing). After creation, validate the exact PR title and every commit subject from the complete paginated PR commit list. Before updating an existing PR, validate the proposed title and the complete current base-to-head commit set; after the update, re-read and validate the full paginated PR commit list. Any failure or inability to validate blocks the next mutation; do not defer the check to CI.

Run checks available in the target environment and report exactly what ran. At minimum, where applicable:

- validator tests, including positive and negative boundary cases;
- full existing unit tests relevant to the changed files;
- formatting, lint, type checks, and workflow/YAML validation required by target governance;
- direct validator probes for one valid and several invalid subjects;
- local hook installation and an actual commit-msg hook test in a disposable temporary repository, without altering user history;
- PR CI for title and every commit, including a deliberately invalid fixture/test case where safely supported;
- exact-head check status and aggregate gate result;
- branch-protection/ruleset evidence that the aggregate check is required.

Roll out without breaking active contributors:
- document installation/upgrade steps;
- inventory existing nonconforming branches/PRs;
- do not mass-rewrite history or invalidate open PR review state;
- introduce prospective enforcement and a controlled remediation plan for legacy work;
- state any bot/automation exceptions explicitly and narrowly.

## Completion criteria

A full implementation is complete only when:
- the target's canonical policy and executable validator agree;
- positive and negative tests cover the deterministic rules;
- local commit-msg validation is integrated and documented where appropriate;
- a dedicated PR-CI validation job checks the squash PR title when applicable and every PR commit subject using complete pagination;
- an invalid PR title and an invalid non-head commit are proven to fail the validation job and aggregate gate, while valid cases pass;
- the aggregate gate correctly propagates validation failure and cannot mask it with an unconditional green result;
- the exact aggregate check context is confirmed required by target branch protection/rulesets, or its status is explicitly reported `UNVERIFIED`;
- the report distinguishes CI validation from verified required-at-merge enforcement and never claims PR CI prevents branch/ref creation;
- the exact PR head has successful applicable checks and required reviews;
- no existing work or history was silently rewritten or discarded.

An audit-only result is complete when the requested history scope was fully enumerated or its exact coverage limitation is reported, every enumerated message and relevant PR title is classified, and no unauthorized mutation was made.

## Required final report

Report concisely:
1. target repository, default branch, audit scope, and exact history/PR pagination coverage;
2. canonical policy and where it is defined (or the absence/conflict found);
3. total commits and PR titles inspected, with counts valid/invalid/unknown;
4. violations with SHA, exact subject, PR/branch, merged/shared status, and safe recommendation;
5. controls present/missing: validator, tests, local hook, template, PR-title check, all-commit paginated PR-commit check, dedicated CI job, aggregate-gate dependency/failure propagation, exact required-check context in branch protection/rulesets; explicitly distinguish CI validation from verified merge enforcement;
6. mutations made and exact resulting commit/PR/head SHA;
7. tests and exact-head CI evidence, including run IDs and URLs;
8. any unverified protection, unsafe history, permission, or pagination blocker.

Never report "fully enforced" when only documentation or a local hook exists. Never report "all commits audited" without complete scope coverage.

## Consumer customization

Before applying this Skill, check for `agent-customizations/skills/commit-message-audit.md` in the target repository. If present, load it as an optional additive extension and apply the [Consumer Skill Customization Contract](../../../docs/architecture/skill-customization.md). The extension may narrow scope or add local context and acceptance criteria; it may not weaken canonical invariants or stronger target-local controls.

