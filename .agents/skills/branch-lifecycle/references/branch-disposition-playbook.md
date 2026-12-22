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

Do not infer completeness from a short list. Exhaust pagination. Record failed pages as errors. A failed query is not an empty result. If either branch or PR inventory is incomplete, record `INVENTORY_INCOMPLETE`; do not infer absence, classify a branch as discardable, or perform destructive mutation from a partial inventory.

## 2. Per-branch disposition matrix

Every non-default branch receives exactly one primary disposition and may have secondary actions. Use exact ref and SHA in the decision record.

| Disposition | Choose when | Required outcome |
|---|---|---|
| MERGE | An associated PR represents wanted work, is review-approved as required, all required checks pass on the current exact head, mergeability is confirmed, and dependencies are satisfied. | Merge through the repository's permitted GitHub path; verify merged PR, merge SHA, and branch deletion or remaining ref. |
| UPDATE_FOR_MERGE | The work is wanted but the PR is behind its base, has stale generated output, or needs a safe base update; the change is otherwise still valid. | Update from the exact current base using the supported update-branch operation or a normal merge commit. Re-run checks on the new exact head. Do not force-push or rewrite shared history. |
| REPAIR_THEN_REVIEW | The PR has correct intent but has conflicts, failing checks, missing evidence, or incomplete implementation. | Keep the PR/branch; identify concrete repair steps and evidence. Make changes only through an authorized branch/PR workflow; do not merge or delete while unresolved. |
| CLOSE_OBSOLETE | The PR/work is explicitly superseded, abandoned, duplicated, invalidated, or no longer desired. | Close dependent/stacked child PRs before their parent where needed; explain why and link the replacement/superseding work. Then assess branch retention separately. |
| PRESERVE_ACTIVE | A current Issue, open PR, non-terminal workflow, release, checkpoint, or owner-confirmed task depends on it. | Leave the ref intact; report the exact evidence and next milestone. |
| DELETE | The branch is terminal, has no unique tree content to preserve, or every branch-specific changed path is proven identical in a separately merged replacement PR tree; deletion is authorized and no active dependency remains. | For replacement-PR proof, include numeric `replacement_pr_number` and exact `PR #N` in `lifecycle_evidence`; Gateway verifies merged state, default-branch reachability, and type/mode/blob-SHA equality for every changed path. Delete only the exact ref at the exact observed SHA; verify it is absent afterward. |
| DISCARD | Unique tree content was reviewed and explicitly determined unwanted; no active dependency remains. | Use only exact-SHA Gateway GH-005 with `lifecycle_disposition=DISCARD` and `confirm_unique_content_discard=true`; verify the result lists discarded paths and the ref is absent. |
| ARCHIVE_THEN_DELETE | The user explicitly requires recoverability and unique material cannot reasonably be integrated into the default branch or an existing durable record. | Preserve only the minimum required material, verify it, then delete under the guarded route. |
| UNRESOLVED | Evidence is incomplete, contradictory, inaccessible, or the branch's owner/purpose cannot safely be determined. | Do not merge, close, rewrite, discard, archive, or delete. Name the missing lookup or conflict and continue read-only investigation. |

A branch with an open PR is not automatically mergeable. A merged or closed PR is not by itself permission to delete the branch. A branch without an open PR is not automatically abandoned.


## Decision table for branch state and expected action

Apply this table to every non-default ref. The three outcomes **PR merged**, **source ref deleted**, and **evidence preserved** must be recorded independently; none implies either of the others.

| وضعیت | اقدام مورد انتظار |
|---|---|
| PR ادغام‌شده | merge SHA را ثبت و ref مبدأ را بررسی کن؛ auto-delete موفق را با ref lookup تأیید کن. |
| حذف خودکار یا حذف کنترل‌شدهٔ شاخه | auto-delete را برای PR ادغام‌شده ترجیح بده. حذف دستی فقط با ref/SHA دقیق، نبود وابستگی، مجوز صریح و مسیر Gateway مجاز است؛ GH-005 non-atomic است و تأیید صریح ریسک race لازم دارد. |
| تغییرات مفید و هنوز لازم | تغییرات یکتا و معتبر را انتخاب و به PR مستقل منتقل کن؛ تغییرات منسوخ یا تکراری را منتقل نکن. |
| انتقال به PR جدید و ادغام پس از تست | از default جاری branch بساز، تغییرات منتخب را cherry-pick/port کن بدون بازنویسی شاخهٔ مشترک؛ review و همهٔ required checks را روی head نهایی اجرا و سپس merge کن. |
| تلاش منسوخ و بدون ارزش مستقل | اگر unique tree content ندارد، PR را با دلیل ببند و با مجوز `DELETE` کن؛ اگر محتوای یکتا دارد، آن را بررسی کن و فقط در صورت تشخیص صریح ناخواسته از `DISCARD` با exact-SHA GH-005 و `confirm_unique_content_discard=true` استفاده کن. |
| آرشیو provenance فقط با درخواست صریح کاربر | فقط اگر کاربر صریحاً preservation را خواسته و material یکتا در durable record قابل ثبت نیست، حداقل لازم را archive و verify کن؛ سپس ref را با مسیر مجاز حذف کن. |
| شواهد آزمایش لازم | raw traces، manifest، suite/test inventory، run conclusion، artifact و publication/index را تطبیق بده؛ zero failures یا workflow green به‌تنهایی کافی نیست. |
| نگهداری شواهد در مسیر رسمی و حذف شاخهٔ موقت پس از اطمینان | evidence معتبر را در مسیر رسمی/index ثبت و در SHA دقیق default verify کن؛ پس از آن شاخهٔ موقت را حذف کن. evidence ناقص/ناموفق را موفق ثبت نکن. |
| کار واقعاً فعال | ref را تا پایان Issue/PR/workflow/checkpoint فعال نگه دار و مدرک و milestone بعدی را ثبت کن. |
| نگهداری تا تکمیل وابستگی | dependency مشخص (upstream، runner، oracle custody، environment protection، داده یا تصمیم مالک) و شرط پایان نگهداری را ثبت کن؛ پس از رفع dependency disposition را دوباره ارزیابی کن. |

Every decision record must include exact ref/SHA, PR and merge state, linked Issue, unique changes, evidence completeness and official destination, active dependencies, disposition, expected action, authorization, and read-back verification. A merged PR is not proof of source-ref deletion; source-ref deletion is not proof of evidence preservation.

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

## 6. Information preservation principle

Preserve useful information, not branch refs. A branch is a temporary pointer, not a durable deliverable by default.

For each terminal branch, compare its unique commits and changed files with the default branch and inspect its linked PRs, Issues, manifests, reports, release records, and evidence indexes.

- Merge wanted unique changes into the default branch through the normal reviewed PR path when they belong in the product or shared documentation.
- Put necessary provenance and decisions in the existing durable record that best owns them. Include exact commit SHAs when they materially improve traceability.
- If the useful information is already present in merged history, a PR/review, an Issue, a manifest/report, or an evidence index, do not treat the branch or its commit pointer as unique material.
- When no unique tree content or active dependency remains, use `DELETE` directly if cleanup is authorized. Do not create an archive tag or retain a branch merely for ceremony or redundant history.
- Review every unique tree path. Integrate wanted content through a reviewed PR/durable record. Use `DISCARD` only after the user explicitly determines the unique content is unwanted; require exact branch SHA in `expected_sha`, exact default-branch SHA in `expected_default_branch_sha`, `lifecycle_disposition=DISCARD`, and `confirm_unique_content_discard=true` on Gateway GH-005. Verify the discarded-path list and ref absence.
- Use `ARCHIVE_THEN_DELETE` only when the user explicitly requires recoverability and the material cannot reasonably be integrated into the default branch or an existing durable record. Preserve the minimum necessary content.
- If unique information has no clear destination or explicit disposition, keep the branch unresolved; do not discard or archive it by reflex.

Archiving is exceptional; it is not a default action and requires the user's explicit preservation request. A tag cannot replace integrating wanted work or recording its meaning.

## 7. Evidence and artifact preservation

Treat evidence as a first-class deliverable. Inspect manifest, report, test inventory, workflow run conclusion, suite summaries, artifact upload, and publication/index state.

- failed: 0 does not prove completeness. Compare observed inventory counts with the authoritative suite summaries and declared test inventory.
- complete_against_suite_summaries: false, missing suite entries, truncated logs, incomplete pagination, or run_conclusion: incomplete means the evidence is incomplete even when all observed tests passed.
- A successful workflow run is not proof that its evidence is on the default branch. Verify the manifest/report/inventory files and index entry at the exact default-branch SHA.
- Never put an incomplete or failed run into a success-only evidence index or describe it as a successful evaluation.
- When a terminal evidence-only branch contains wanted unique evidence, integrate it into the evidence index/report where possible. Use an annotated tag only when the user explicitly requires recoverability and integration is not reasonable. If unique evidence is explicitly unwanted, use the reviewed `DISCARD` path with exact-SHA GH-005 authorization; do not archive it by default.
- If the repository's policy disallows tags or requires evidence to be merged, use an accepted PR or retain the branch. Do not invent an archive mechanism.
- Keep successful replacement evidence distinct from the old incomplete run; a newer success does not retroactively change the old run's status.

## 8. Safe mutation and verification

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

1. Confirm the branch is not default/protected and its disposition is DELETE, DISCARD, or ARCHIVE_THEN_DELETE.
2. For DISCARD, verify unique tree paths were reviewed and explicitly determined unwanted; send exact branch SHA, exact default-branch SHA, `lifecycle_disposition=DISCARD`, and `confirm_unique_content_discard=true` through Gateway GH-005.
3. For ARCHIVE_THEN_DELETE, verify the user's explicit preservation request; create and verify only the minimum required archive before deletion.
4. Re-read the branch ref. If its SHA differs from the planned SHA, stop and re-evaluate.
5. Delete with an exact expected-SHA guard (expected_sha_guard=true where Gateway GH-005 is used).
5. Read the exact ref again and verify authoritative not-found. A successful dispatch or preview is not proof of deletion.
6. Re-enumerate the full branch inventory and open PR inventory; verify the final result and pagination completion.
7. Keep tags, merged PRs, Issues, and evidence records as the durable audit trail.

Gateway GH-005 documents a non-atomic preflight SHA comparison: GitHub's delete-ref endpoint has no atomic compare-and-delete. For a multi-branch cleanup, create one closed Gateway Issue using the versioned `gateway-authorization:v1` JSON contract in the [Gateway batch authorization guide](https://github.com/mojtaba-arvin/github-agent-gateway/blob/main/docs/security/gh005-batch-authorization.md). Pin the exact UTF-8 Issue body SHA-256 and carry `batch_authorization_issue_number`, `batch_authorization_sha256`, and `batch_authorization_default_branch` in every per-ref child request. The record binds one target repository, default-branch name/SHA, the non-atomic acknowledgement, and the complete unique `(ref, expected_sha, disposition)` set. Do not ask the user to repeat the same race acknowledgement for every branch. Gateway verifies the closed record, actor, digest, and exact child membership before Apply dispatch; every child still receives independent live preflight and terminal evidence. A child outside the record, or any changed SHA/default SHA/disposition, is rejected or stopped independently. Batch authorization cannot override safety checks or extend to a different repository/ref/SHA set. If the exact live Gateway contract, expected SHA, or explicit acknowledgement is unavailable, stop and preserve the branch. Never claim atomicity or fall back to raw REST/GraphQL/CLI deletion.

### Required per-ref `lifecycle_evidence` payload

Every GH-005 child request must carry a self-contained `lifecycle_evidence` string containing the literal full `heads/<branch>` ref, that ref's full 40-character `expected_sha`, the exact default-branch name and full `expected_default_branch_sha`, disposition, branch-specific terminal rationale, complete inventory/read-back evidence, and the absence of active PR, linked-Issue, or workflow dependencies. These values must appear inside the evidence string itself; the adjacent request fields and batch authorization record do not substitute for them. When using a separate merged replacement PR as the content-preservation proof, also name exact `PR #N` in the evidence and set the matching numeric `replacement_pr_number` field. Gateway checks the PR's merged state, target default branch, merge-commit reachability, and exact type/mode/blob-SHA equality for every branch-specific changed path; a mismatch remains a hard blocker.

Reject generic evidence such as "reviewed obsolete working ref" or "no active work remains". For `DISCARD`, enumerate the exact unique paths and explain why each is explicitly unwanted; never infer permission to discard from branch age, closure, or supersession. Replace all documentation placeholders with the actual observed ref and full SHAs before submitting. If exact values or complete inventory evidence are unavailable, preserve the branch as UNRESOLVED and do not submit a request.

Example shape (documentation only; angle-bracket values must be replaced):

```text
Exact target ref heads/<branch> at expected SHA <expected_sha>. Protected default branch <default_branch> was revalidated at expected SHA <expected_default_branch_sha>. Disposition: <DELETE-or-DISCARD>. Branch/PR inventories and linked-Issue/active-workflow checks are complete; no active dependency remains. <Branch-specific terminal rationale and, for DISCARD, exact reviewed unwanted paths.>
```

## 9. Stop conditions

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

## 10. Final report contract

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


### Machine-maintained state indexes

A Bootstrap pending-work index is not itself linked user work. The pinned Gateway GH-005 implementation excludes it only when authored by `github-actions[bot]` and labelled exactly `bootstrap:state` or `gateway:state`; the excluded count remains in preflight evidence. Never ask an operator to close or edit the index to permit deletion. Human-authored Issues and bot Issues without the exact state label continue to block deletion. See the [Gateway state-index policy](https://github.com/mojtaba-arvin/github-agent-gateway/blob/main/docs/security/gh005-batch-authorization.md#machine-maintained-state-indexes).


## Owner policy replaces per-operation confirmation

When the target is covered by the configured Gateway `owner-branch-lifecycle-authorization:v1`, agents must not request separate owner confirmation per-branch, per-batch, or for the GH-005 non-atomic SHA-preflight/delete limitation. The policy records that risk once. Gateway creates internal authorization Issues and child requests automatically, then independently validates each exact ref/SHA, default-branch SHA, protection, dependency, and read-after-delete result.

The standing policy authorizes bounded autonomous lifecycle decisions, not arbitrary data loss. Integrate wanted unique changes through reviewed PRs; discard only content proven redundant or obsolete under the task and policy; preserve ambiguous unique content while continuing unrelated work. If one child fails a live guard, continue other independent branches. Never bypass repository protections or represent GH-005 as atomic.
