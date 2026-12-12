# Branch Disposition Playbook

This reference turns a reconciled branch inventory into verified outcomes. It is intentionally repository-agnostic: the target repository's instructions, protections, merge policy, and the user's authorized scope remain authoritative.

## 1. Required inputs

Before making a disposition, obtain and retain:

- Target repository, visibility, default branch, exact default-branch SHA, and relevant repository instructions.
- Complete branch inventory, including pagination completion and per-page errors.
- Complete open-PR inventory, including head repository/ref/SHA, base repository/ref/SHA, draft state, review state, mergeability, required checks, and update time.
- Direct lookup of each PR head ref in its actual head repository.
- Relevant PR commit list and changed-file summary; compare branch with its base and default branch.
- Active and recent workflow runs correlated by exact repository, ref, SHA, and PR.
- Linked Issues, milestones, release/checkpoint records, and explicit in-progress work.
- Evidence manifests, reports, test inventories, artifact links, and publication/index status when the branch carries generated evidence.

Do not infer completeness from a short list. Exhaust pagination. Record failed pages as errors. A failed query is not an empty result.

## 2. Per-branch disposition matrix

Every non-default branch receives exactly one primary disposition and may have secondary actions. Use exact ref and SHA in the decision record.

| Disposition | Choose when | Required outcome |
|---|---|---|
| MERGE | An associated PR represents wanted work, is review-approved as required, all required checks pass on the current exact head, mergeability is confirmed, and dependencies are satisfied. | Merge through the repository's permitted GitHub path; verify merged PR, merge SHA, and branch deletion or remaining ref. |
| UPDATE_FOR_MERGE | The work is wanted but the PR is behind its base, has stale generated output, or needs a safe base update; the change is otherwise still valid. | Update from the exact current base using the supported update-branch operation or a normal merge commit. Re-run checks on the new exact head. Do not force-push or rewrite shared history. |
| REPAIR_THEN_REVIEW | The PR has correct intent but has conflicts, failing checks, missing evidence, or incomplete implementation. | Keep the PR/branch; identify concrete repair steps and evidence. Make changes only through an authorized branch/PR workflow; do not merge or delete while unresolved. |
| CLOSE_OBSOLETE | The PR/work is explicitly superseded, abandoned, duplicated, invalidated, or no longer desired. | Close dependent/stacked child PRs before their parent where needed; explain why and link the replacement/superseding work. Then assess branch retention separately. |
| PRESERVE_ACTIVE | A current Issue, open PR, non-terminal workflow, release, checkpoint, or owner-confirmed task depends on it. | Leave the ref intact; report the exact evidence and next milestone. |
| ARCHIVE_THEN_DELETE | Work is terminal and deletion is authorized, but the branch contains unique audit, evaluation, release, or provenance evidence that must remain recoverable. | Create an immutable annotated tag pointing to the exact branch commit (or preserve it through an accepted PR); verify tag target and required evidence files before guarded ref deletion. |
| DELETE | The branch is terminal, no unique information needs preservation, deletion is authorized, and no open PR/workflow/checkpoint depends on it. | Delete only the exact ref at the exact observed SHA; verify it is absent afterward. |
| UNRESOLVED | Evidence is incomplete, contradictory, inaccessible, or the branch's owner/purpose cannot safely be determined. | Do not merge, close, rewrite, archive, or delete. Name the missing lookup or conflict and continue read-only investigation. |

A branch with an open PR is not automatically mergeable. A merged or closed PR is not by itself permission to delete the branch. A branch without an open PR is not automatically abandoned.

## 3. PR readiness and update rules

Evaluate the current PR head, not an earlier workflow run or an earlier commit:

1. Verify the PR is open, not draft (unless the user explicitly authorizes a draft transition), and targets the intended base.
2. Check approvals and requested changes under target policy. A passing CI result does not replace required review.
3. Check all required status contexts and latest workflow runs for the exact current head SHA. Distinguish failed, cancelled, skipped, neutral, pending, and missing checks. A skipped or missing required check is not a pass.
4. Read the PR mergeability state after GitHub has computed it. UNKNOWN, stale, or unavailable is not MERGEABLE.
5. Check changed files, commits, and unique work against the current base. Confirm no unintended generated files, secrets, or policy regressions.
6. If only behind-base status blocks merge, use the repository's supported update-branch operation. Re-read the base SHA first, update the PR branch without rewriting history, then verify the new head SHA and rerun required checks.
7. If update-branch is unavailable, choose a supported ordinary merge path or a reviewed repair PR. If the required mutation is privileged/unsupported, use the configured Gateway only after verifying the exact registered capability, actor, App installation, permissions, and target eligibility.
8. Never treat a successful workflow from a different SHA as evidence for the current PR head. Never weaken or bypass a required check to make a PR mergeable.

### Failed checks versus policy/configuration blockers

Read the failing job logs and identify whether the failure is:
- A product/test assertion failure;
- An inventory/parser/completeness failure despite passing tests;
- A workflow permission or publication failure;
- A runner, quota, or infrastructure failure;
- A required check that was skipped or never emitted.

Repair the actual source of failure and rerun. Do not relabel an incomplete inventory as success, infer all tests passed from zero failures, or turn a skipped required check into a pass. If publication fails because the workflow token cannot create PRs, use the authorized PR-creation route if available; do not silently broaden repository workflow permissions.

## 4. Stacked PRs and dependencies

Build an explicit dependency graph from PR bodies, linked Issues, base refs, commit ancestry, and references to other PRs.

- For merging, satisfy parent/base dependencies first; re-evaluate child PR diffs and checks after the parent lands.
- For closing obsolete stacks, close dependent child PRs before closing their parent to avoid leaving dangling work.
- Do not merge a child merely because its parent merged. Recompute the child's diff against the updated base and rerun checks.
- If the dependency relationship is uncertain, keep the affected branches unresolved rather than guessing.
- Report the dependency order and why it was chosen.

## 5. Branches without open PRs

For each such branch:

1. Resolve its exact head SHA and compare it with the default branch and any plausible task base.
2. Inspect unique commits and changed files; do not rely only on ahead/behind counts.
3. Search linked Issues, active workflows, release/evaluation checkpoints, and documented handoffs.
4. Decide whether it is active work needing a PR, reusable work needing a new PR, superseded work, evidence-only work, or unresolved.
5. If the user asked to finish branch cleanup, do not stop at an inventory. For terminal obsolete work, close related work records where appropriate and delete only after all deletion guards pass.
6. If work is still wanted, create or update a PR only when scope, owner intent, naming rules, and validation are clear. Never invent a PR solely to make the branch count smaller.

## 6. Evidence and artifact preservation

Treat evidence as a first-class deliverable. Inspect manifest, report, test inventory, workflow run conclusion, suite summaries, artifact upload, and publication/index state.

- failed: 0 does not prove completeness. Compare observed inventory counts with the authoritative suite summaries and declared test inventory.
- complete_against_suite_summaries: false, missing suite entries, truncated logs, incomplete pagination, or run_conclusion: incomplete means the evidence is incomplete even when all observed tests passed.
- A successful workflow run is not proof that its evidence is on the default branch. Verify the manifest/report/inventory files and index entry at the exact default-branch SHA.
- Never put an incomplete or failed run into a success-only evidence index or describe it as a successful evaluation.
- When a terminal evidence-only branch must be removed, create an annotated tag with a clear archive-... name pointing to the exact branch commit. Include a message that states why it is archived and whether it is incomplete. Verify the tag object resolves to the intended commit and that the preserved commit remains fetchable before deleting the branch.
- If the repository's policy disallows tags or requires evidence to be merged, use an accepted PR or retain the branch. Do not invent an archive mechanism.
- Keep successful replacement evidence distinct from the old incomplete run; a newer success does not retroactively change the old run's status.

## 7. Safe mutation and verification

### Before merge/close/delete

- Confirm the user authorized the relevant action. "Clean up/resolve branches" authorizes disposition within the stated repository/scope, not arbitrary merge of unrelated or unreviewed work.
- Re-read the exact PR/ref/SHA immediately before mutation.
- Confirm the target is not the default/protected branch.
- Confirm no active workflow or dependent checkpoint requires the branch.
- Confirm target policy and the exact operation route.

### Route

- Use the authenticated GitHub integration for ordinary supported PR collaboration and reads.
- For privileged or unsupported ref deletion, branch administration, or workflow operations, load the repository's GitHub Operation Routing Skill and use the configured Gateway only when the exact capability is live, the target is eligible, and App permissions are sufficient.
- Never submit private, internal, or unknown target identifiers/metadata to a public Gateway Inbox.
- Task-v1 is not a privileged GitHub API proxy and cannot be used to delete refs.
- Do not fall back to raw REST, arbitrary GraphQL mutations, shell, or CLI when a required Gateway capability is missing and Gateway is required.

### Exact-SHA deletion

1. Confirm the branch is not default/protected and its disposition is DELETE or ARCHIVE_THEN_DELETE.
2. If archiving, create and verify the annotated tag first.
3. Re-read the branch ref. If its SHA differs from the planned SHA, stop and re-evaluate.
4. Delete with an exact expected-SHA guard (expected_sha_guard=true where Gateway GH-005 is used).
5. Read the exact ref again and verify authoritative not-found. A successful dispatch or preview is not proof of deletion.
6. Re-enumerate the full branch inventory and open PR inventory; verify the final result and pagination completion.
7. Keep tags, merged PRs, Issues, and evidence records as the durable audit trail.

Gateway GH-005 documents a non-atomic preflight SHA comparison: GitHub's delete-ref endpoint has no atomic compare-and-delete. Treat the expected SHA as a best-effort race check, never as an atomic lease. Before any GH-005 deletion, obtain explicit operator confirmation naming the exact repository, ref, expected SHA, and acknowledging the race window; broad branch-cleanup authorization does not imply this acknowledgement. If the exact live Gateway contract, expected SHA, or explicit acknowledgement is unavailable, stop and preserve the branch. Never claim atomicity or fall back to raw REST/GraphQL/CLI deletion.

## 8. Stop conditions

Stop destructive actions and mark the branch UNRESOLVED if any of the following applies:

- Branch or PR inventory is incomplete or a relevant page failed.
- Exact ref lookup failed, head repository is uncertain, or the observed SHA changed.
- Required checks are pending, skipped, missing, failed, or belong to another SHA.
- Required review is missing or requested changes remain.
- Mergeability is unknown or conflicts have not been resolved.
- A dependent PR/workflow/checkpoint is still active.
- Evidence is incomplete and no verified preservation path exists.
- Gateway/connector route, target eligibility, or required permission is unverified.
- The branch may contain uncommitted-to-PR unique work and its disposition is unclear.

Do not turn a stop condition into a numeric branch-capacity rule. Continue with independent branches whose evidence is complete.

## 9. Final report contract

Provide a compact but complete reconciliation:

- Repository and exact default-branch SHA.
- Whether branch and PR inventories are fully paginated.
- Final branch count, with default branch distinguished.
- One row per non-default branch: ref, exact head SHA, associated PR, disposition, reason/evidence, and action result.
- PR merges/closes with PR number and merge SHA or close reason.
- Branch updates with old/new head SHA and checks rerun on the new SHA.
- Archived evidence tags with exact target SHA and completeness status.
- Deleted refs with expected SHA and verified absence.
- Preserved/unresolved branches with the exact remaining blocker.
- Confirmation that no protected default branch was rewritten and no required checks were bypassed.

Never report "all branches resolved" if any branch is UNRESOLVED or inventory is incomplete. Separate completed actions from proposed next actions.
