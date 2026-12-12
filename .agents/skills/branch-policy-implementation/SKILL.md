---
name: branch-policy-implementation
description: Audit or implement a target-specific branch naming policy while preserving coherent local controls and active work. Invoke for an explicit branch-policy gap or retrofit.
---

# Branch Policy Implementation

## Invocation and applicability

**Category:** Git & Change Governance.  
**Trigger:** When branch naming policy is missing, contradictory, needs a target-specific retrofit, or the user explicitly requests a branch-policy audit/implementation.  
**Do not invoke:** Routine branch creation, a universal naming-standard proposal, or a target with coherent equivalent/stronger controls.

## Purpose

Audit and, when authorized, implement a complete, enforceable **target-approved branch naming contract** in the explicitly requested repository. The implementation must fit its local workflows and automation actors.

Do not treat this as a text-only documentation task. Completion requires an executable validator, positive and negative tests, a PR CI gate (pull-request CI gate), updates to relevant agent/contributor guidance, and evidence from the exact PR head.

## Target policy authority

This Skill is a retrofit and implementation specialist, not a mandate to impose one portfolio-wide branch regex. First discover the target's default branch, documented conventions, branch-protection/ruleset behavior, automation branches, and current open work.

- Preserve a target-local policy that is coherent and equivalent or stronger.
- If policy is absent, recommend the smallest policy that fits the repository's actual workflows and the user's stated constraints; implement only when the request authorizes policy establishment.
- If policy conflicts with an explicit user requirement, implement that requirement through a migration plan.
- Never impose the VoxPipe pattern, require the default branch to be named `main`, or prohibit automation prefixes such as `agent/` unless the target owner explicitly selected that contract.
- Do not silently rename a default branch or invalidate active branches/PRs to satisfy a generic Skill template.

## Non-negotiable invariants

- A human-authored task branch must map to one real, relevant GitHub Issue in the same target repository. Create or reuse the Issue before creating the branch; never invent an Issue number.
- The slug is lowercase ASCII kebab-case and describes the work, not an agent, command, session, date, or opaque identifier.
- The validator is the executable source of truth. Use a full-string match, not a substring or prefix check. Tests must prevent documentation and executable policy from drifting.
- CI validates PR head names after the branch exists. A GitHub Actions PR check does **not** prevent arbitrary branch/ref creation. Never claim pre-creation enforcement unless a separately supported and actually configured GitHub control has been verified.
- Keep the bot-generated branch exception separate from the human validator. Exempt a GitHub-generated bot (for example Dependabot) from the PR-name step only when the target actually uses such refs and the reason is documented. Never make `dependabot/*` valid in the human regex.
- Preserve existing work. Historical legacy branches may remain as explicitly inventoried grandfathered refs; they are not valid examples or permitted names for newly created human branches/PRs. Do not mass-delete historical refs. For open PRs with legacy head names, do not silently grandfather them as compliant: inventory and report them, and plan a controlled migration. Renaming an open-PR head may close its PR; before any such rename, capture its exact head SHA, base, title, body, labels, milestone, assignees, reviewers, comments/review state, and checks. Only migrate when the replacement PR can be recreated against the same preserved commits and the user-authorized rollout permits PR recreation; verify the replacement PR and link the old PR to it. Never lose or overwrite review history silently.
- Do not bypass branch protection/rulesets, weaken required checks, force-push, reset, rewrite history, or simulate an independent review.
- Use GitHub-native operations for the target repository; do not clone it. Follow the target's own merge method and protection rules.
- Distinguish exact PR-head CI from post-merge default-branch CI. Never claim a run passed while it is queued, in progress, skipped, missing, or for a different SHA.

## GitHub operation routing

Follow the compact routing rules in AGENTS.md. Load GitHub Operation Routing only for privileged, unsupported, cross-surface, or ambiguous operations; for privileged Gateway work, follow the central Gateway routing procedure in the repository root `AGENTS.md`, under “GitHub operations and repository-local execution” and “Executable central Gateway routing”.

## Execution procedure

### 1. Resolve scope and inspect the target

1. Confirm the exact `owner/repository` supplied by the user. Do not expand to other repositories.
2. Read repository metadata, default branch and HEAD SHA, permissions, open PRs, open Issues, branch inventory, and available rulesets/branch protection.
3. Read the target's root governance and contributor documents, including where present:
   - `AGENTS.md`, `README.md`, `CONTRIBUTING.md`;
   - existing agent skills/instructions and contributor templates;
   - canonical governance/development docs;
   - `.github/workflows/**`, Makefile/task runner, test configuration and CI conventions.
4. Search the complete branch and PR inventories, not only search-result samples. Identify current naming patterns, all open PR head refs, bot refs, default/protected branches, and historical branch names.
5. Record the baseline default-branch SHA and any relevant existing CI contexts. Preserve unrelated open PRs and active work.

### 2. Establish the effective contract

1. Use the target-approved contract discovered in Phase 1, or define the smallest suitable contract only when the user has authorized establishing one.
2. Compare it with target-local rules and actual workflows. Do not assume the target uses Python, a workflow named `validate.yml`, or a particular docs layout.
3. If an existing policy conflicts with an explicit user requirement, present the exact conflict and implement the requested replacement through a migration plan. Otherwise preserve the existing coherent policy.
4. Keep the approved contract in one canonical location. Preserve required target-specific prefixes and exceptions, including automation branches, when they are part of the repository's legitimate workflow.
5. Identify GitHub-generated branches. Add a CI-only bot exemption only if needed; make the validator itself reject bot names.

### 3. Create or reuse a tracking Issue and implementation branch

1. Search for an existing open Issue covering this exact policy implementation. Reuse it if it is genuinely the same task.
2. Otherwise create a relevant Issue using target Issue-title conventions, with objective, requirements, safety constraints, and acceptance criteria.
3. Create a topic branch linked to that Issue and compliant with the target-approved contract. Do not violate existing naming rules merely to satisfy this Skill.
4. Re-fetch the branch and Issue to verify the exact branch name and association before writing.

### 4. Add the canonical policy documentation

Create or update one canonical target document (prefer the existing governance/docs structure; otherwise use a clear path such as `docs/governance/branch-naming.md`). It must state:

- exact target-approved pattern and allowed prefixes/exceptions;
- the target's actual default branch and its treatment by the validator; do not rename it unless explicitly requested;
- real Issue linkage and slug rules;
- compliant and non-compliant examples;
- how to validate locally;
- CI's PR-time enforcement boundary;
- bot exception, if any, and why it is narrow;
- legacy-branch transition policy;
- ownership/source of truth and how future policy changes are made.

Avoid conflicting duplicate policy documents. Other docs should link to the canonical contract rather than inventing alternate patterns.

### 5. Implement the executable validator

1. Use the target's established language/tooling where practical. If there is no suitable existing validator framework, a dependency-free Python standard-library script is a reasonable portable choice.
2. Keep the approved pattern in one executable location and validate it with a full match. Reject malformed names according to the actual contract, not arbitrary restrictions inherited from another repository.
3. The validator should accept the actual default branch, every explicitly allowed human prefix/exception, and only valid names under the target-approved contract.
4. Provide a clear CLI contract: valid input exits zero; invalid input exits non-zero and explains the required format.
5. Do not copy the validator into multiple scripts. If configuration is needed, load it from one canonical machine-readable source and test that docs/examples remain consistent.

### 6. Add meaningful positive and negative tests

Tests must cover at least:

- actual target default branch accepted;
- every target-approved prefix and exception accepted;
- missing Issue marker/number rejected;
- missing slug rejected;
- unsupported prefixes rejected while legitimate legacy/automation prefixes remain handled according to the approved transition policy;
- uppercase, underscores, spaces, trailing/leading separators, repeated separators, extra path segments, and newline input rejected;
- bot-generated refs remain invalid in the validator even if CI has a documented bot exemption;
- CLI exit codes and diagnostic output.

Use the target's normal test runner and ensure the new tests are included in the existing test discovery path. Do not claim tests ran unless CI or an actual execution result proves it.

### 7. Add the PR CI gate

1. Integrate the validator into the existing PR validation workflow/job where practical. Prefer reusing an existing job/check context over adding a new required context.
2. Run only for `pull_request` events and pass the actual PR head ref (for GitHub Actions, normally `github.head_ref`) as data to the validator. Do not validate the merge ref or base branch in place of the head.
3. If a bot exemption is necessary, make the condition explicit (for example, the authenticated PR author is the known GitHub bot) and explain it in the canonical doc. Do not exempt all forks or all external contributors.
4. Ensure CI paths/filters include the new validator, tests, docs, and workflow changes; avoid accidentally skipping the new gate.
5. Do not create a new status context or alter branch protection/rulesets unless separately necessary, authorized, and supported by verified target policy.
6. State clearly: this is a PR gate after branch creation, not a GitHub ref-creation hook.

### 8. Update agent and contributor instructions

Update the target's existing sources rather than creating parallel instruction systems:

- root `AGENTS.md`: document the target-approved naming contract, Issue linkage requirements if applicable, local validation, and any allowed automation prefixes;
- `CONTRIBUTING.md` or equivalent: canonical format, examples, validator command, and link to the canonical policy;
- relevant agent skills/task-execution instructions: require policy discovery, Issue reuse/creation, name validation before branch creation/push, and safe handling of legacy refs;
- templates/examples/scripts that create branches: replace stale human-authored examples and generation logic.

Do not edit irrelevant documents or rewrite historical PR records. Search for stale examples across the repository before finishing.

### 9. Legacy transition and PR safety

Classify legacy refs in an audit table with branch name, current SHA, default/protected status, open/closed PR references, and proposed disposition.

- Default branch: preserve its current name and protection. Rename it only when the user explicitly requests that migration and approves the dependency/protection plan. Other protected refs: preserve unless a separate user-authorized change is required.
- Open-PR heads: preserve unchanged during the initial policy rollout; do not rename, delete, or retarget them as casual cleanup. A renamed head may close its PR. For any nonconforming open-PR head, document it as an outstanding compliance blocker and prepare a lossless migration plan; execute PR-head renames/recreation only when explicitly authorized after explaining review-history consequences.
- Bot-generated refs: preserve; document the narrow CI exemption if applicable.
- Historical branches with no open PR: do not mass-rename or delete. Keep them as legacy refs and require the new policy only for newly created human branches/new PRs, unless the user separately authorizes a carefully scoped migration.
- Unique or ambiguous work: preserve and report.
- Closed-PR branches: do not infer that closure makes deletion safe. Any separate cleanup must prove the tip is merged/reachable or otherwise explicitly authorized, and must be a separate operation.

The policy rollout must not silently turn a legacy branch into a deleted work item. Apply the approved contract to newly created human-authored branches according to its effective date. Historical branches may remain inventoried legacy artifacts. For open PR heads, assess whether the approved contract applies and preserve review history; any migration that risks closing/recreating a PR must be explicitly authorized. Do not report full compliance while any branch covered by the effective policy remains nonconforming.

### 10. Review, verify, and merge

1. Inspect the complete diff and changed-file list. Check for unrelated edits, duplicate policy sources, stale examples, and workflow path-filter omissions.
2. Verify the validator and tests are actually called by CI.
3. Open/update a PR linked to the tracking Issue. Include policy, files changed, legacy transition decision, CI limitation, exact verification evidence, and known exceptions.
4. Verify checks on the exact current PR head SHA. A successful older-SHA run is stale.
5. Inspect reviews/threads and mergeability when available. Do not simulate an independent review.
6. Merge only when the user authorized completion and GitHub accepts the merge under the target's configured protections. Use the exact inspected head SHA for the merge request. If GitHub rejects it, preserve the exact error; do not bypass.
7. Re-fetch PR and default branch to verify merge state and merge SHA. Check the post-merge default-branch workflow separately; report it as pending/in progress until terminal success or failure is observed.
8. Verify automatic branch deletion; do not manually delete unmerged or advanced work.

## Acceptance checklist

A task is complete only when each applicable item has evidence:

- [ ] Target repository and default branch verified.
- [ ] Existing branch/PR inventory and conflicts reviewed.
- [ ] The target-approved pattern is implemented; no unrelated global regex or branch-name migration is imposed.
- [ ] Conflicting target-local naming policies and examples replaced everywhere.
- [ ] Existing default branch name and protection are preserved, unless a specifically authorized migration was completed.
- [ ] Canonical branch policy document added/updated.
- [ ] Executable full-match validator added/updated.
- [ ] Positive and negative tests added and included in normal test discovery.
- [ ] PR CI gate invokes validator on the actual head branch name.
- [ ] CI bot exception, if any, is narrow and documented; validator still rejects bot refs.
- [ ] `AGENTS.md`, contributor guidance, and relevant agent skills updated.
- [ ] Stale human-authored examples/generators reconciled.
- [ ] Legacy branches and open PR heads preserved with transition documented.
- [ ] Exact PR-head checks passed; reviews and branch protection respected.
- [ ] Merge state/SHA verified if merge was authorized.
- [ ] Post-merge default-branch CI reported separately and truthfully.

## Required final report

Report, without claiming unsupported success:

1. Target repository, default branch and policy pattern.
2. Tracking Issue and PR links.
3. Canonical doc, validator, tests, CI workflow, and agent/contributor files changed.
4. Exact PR head SHA and CI run/check evidence (including skipped jobs).
5. Legacy/open-PR handling and any bot exception.
6. Whether the PR merged; merge SHA if verified.
7. Post-merge CI state separately: passed, failed, in progress, skipped, or not observed.
8. Remaining blockers or explicitly deferred migration work.

Never label the task "fully enforced" if only the PR CI gate exists: describe it as PR-time validation, because branch creation itself is not blocked by that check. Never claim universal branch-name compliance while any active human-authored branch or open-PR head remains nonconforming.

## Consumer customization

Before applying this Skill, check for `agent-customizations/skills/branch-policy-implementation.md` in the target repository. If present, load it as an optional additive extension and apply the [Consumer Skill Customization Contract](../../../docs/architecture/skill-customization.md). The extension may narrow scope or add local context and acceptance criteria; it may not weaken canonical invariants or stronger target-local controls.

