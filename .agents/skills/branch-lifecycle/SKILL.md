---
name: branch-lifecycle
description: Reconcile every branch and drive it to a verified disposition: merge, update for merge, repair, close, preserve, archive, or guarded delete; use for branch cleanup and PR lifecycle work.
---

# Branch Lifecycle

## Mission

Take a repository's branch inventory from discovery through a verified, evidence-backed disposition. The goal is not to minimize branch count; it is to ensure every branch has a justified outcome and that wanted work, audit evidence, and active dependencies are preserved.

## Trigger

Load for repository adoption, multi-step implementation, branch creation/reuse, PR completion, branch cleanup, or any task where the relationship between remote branches and active work matters.

Do not load merely to rename a branch or inspect one known ref when no lifecycle decision is involved.

## Authority

- The target repository's AGENTS.md, branch naming policy, contribution rules, merge procedure, and GitHub protections are authoritative.
- The user's current scope and explicit authorization govern whether wanted changes may be merged and whether terminal branches may be deleted.
- This Skill defines lifecycle evidence and safe operating procedure. It does not impose a numeric limit on branches, PRs, or concurrent work.
- Never infer permission to delete or rewrite a branch from its age, naming, merge status, ahead/behind count, or apparent inactivity.
- Never force-push, rewrite shared history, bypass protections, weaken CI, or write directly to a protected default branch.
- Do not classify the open Issue labeled `bootstrap:state` as project work or close it as stale backlog. It is a machine-maintained pending-work index; agents may read it but must not edit its body, title, label, assignees, or state.

## Required inputs and inventory
## Atomic Issue work claims

For new Issue-backed execution, claim exactly one deterministic Issue-linked ref using the target repository's own branch-naming policy. Before choosing its name, inspect the target's `AGENTS.md`, branch-naming policy, contribution rules, and any executable branch-name validator. The target's explicit policy and executable validator are hard constraints and take precedence over every example or fallback in this Skill. `work/issue-N-execution` is canonical for this Bootstrap repository only, and for consumers only when they explicitly adopt that pattern; it is not a universal consumer branch name. If a target requires a pattern such as `<type>/issue-N-<slug>`, use the exact accepted form. Never weaken or bypass the target validator, create a second ref to evade a conflict, or guess a branch name. Check the exact ref and open PR head/base before creating anything. GitHub's create-ref operation is the atomic claim: only one concurrent create can succeed. If creation loses with an already-exists/conflict response, resolve the exact ref again and reuse it; never overwrite the ref or choose a different branch name. Before PR creation, query the exact head/base pair; on a conflict, read back and reuse one matching open PR, and stop if the result is missing, multiple, or ambiguous. Existing legacy `issue-N-` branches remain eligible for reuse, but multiple matching branches/PRs are ambiguous. A stale or orphaned record is not deletion authorization.


1. Read repository metadata, visibility, relevant instructions, and the exact default-branch SHA.
2. Enumerate remote branch refs completely. Follow every pagination cursor/page until the API reports no next page. Record query, page/cursor, returned count, and completion state.
3. Independently enumerate open PRs across all pages. Record PR number, state, head repository/ref/SHA, base repository/ref/SHA, draft state, review state, mergeability, required checks, and update time.
4. For every open PR head, directly resolve refs/heads/<head-ref> in its head repository. Do not infer branch absence from a branch-list response. A PR can retain head-ref metadata even when its branch ref has been deleted; report these as distinct facts.
5. Enumerate relevant active workflow runs and correlate by repository, head ref, head SHA, PR number, and terminal state. A historical workflow run is not active work.
6. Inspect documented pre-PR checkpoints, linked Issues, release/evaluation records, and explicit in-progress work.
7. For evidence branches, inspect manifests, reports, test inventories, workflow conclusions, suite summaries, artifacts, and publication/index state.
8. Reconcile datasets by exact repository/ref/SHA. Preserve source evidence and identify discrepancies.

### Completeness and failure behavior

- A list is complete only when pagination is exhausted and the API's terminal page/cursor is observed.
- An empty or short first page is not proof that no additional refs exist.
- A failed, permission-denied, rate-limited, truncated, or partially paginated query is INCOMPLETE, not an empty result.
- If a known PR references a branch omitted from the branch listing, directly resolve the ref and investigate pagination, head-repository mismatch, and branch deletion before classifying it.
- Do not claim a branch is absent unless the exact ref lookup in the correct head repository confirms absence.
- Do not block unrelated work merely because inventory is incomplete or many branches exist. Continue only with decisions whose evidence is complete; do not make destructive decisions dependent on incomplete inventory.

## Reconciliation contract

The consumer package does not install a GitHub inventory collector or a reconciliation library. Do not invoke an unavailable script or assume an external schema exists. Collect observations with the authenticated GitHub integration and apply this deterministic, read-only contract.

The snapshot contains:
- `branch_inventory_complete` and `pr_inventory_complete`: booleans set true only after all pages are read.
- `branches`: observations with `repository`, `ref`, and `sha`.
- `pull_requests`: observations with `number`, `head_repository`, `head_ref`, and `head_sha`.
- `direct_refs`: observations with `repository`, `ref`, `status` (`RESOLVED`, `NOT_FOUND`, or `ERROR`), and `sha` when resolved.
- `errors`: any pagination, permission, rate-limit, truncation, or lookup errors.

Reconcile each PR head independently by exact `(head_repository, head_ref)`:
1. If either inventory-complete flag is false or any required observation is unavailable, emit `INVENTORY_INCOMPLETE`; do not infer absence.
2. Find the direct-ref observation in the PR's head repository. If absent or `ERROR`, emit `UNRESOLVED`. If `NOT_FOUND`, emit `REF_ABSENT` (an unresolved lifecycle result, not deletion authorization).
3. If the direct ref SHA differs from the PR head SHA, emit `STALE`.
4. If the direct ref SHA equals the PR head SHA and the branch inventory contains the same repository/ref/SHA, emit `MATCHED`.
5. If the direct ref SHA equals the PR head SHA but the complete branch inventory omits it, emit `PR_HEAD_RESOLVED`.

Preserve the source observations and reason for every result. Sort output deterministically by repository, ref, and PR number; never mutate refs during reconciliation. Branch inventory collection, direct-ref lookups, and PR inventory remain separate read operations. These reconciliation states do not authorize lifecycle actions.

## Lifecycle classification

Classify each non-default branch independently before choosing an action:

- **Active:** supported by a current open PR head, non-terminal workflow, release/evaluation, explicit checkpoint, or owner-confirmed task. Record exact evidence and SHA.
- **Historical:** all relevant PR/workflow/checkpoint lookups completed and no current activity remains. A merged/closed PR or terminal workflow is evidence, not automatic deletion authorization.
- **Unresolved:** available evidence is contradictory or insufficient. State exactly which lookup is missing or inconsistent.

A branch may have multiple activity reasons. Do not classify by name prefix, age, raw branch count, or a single incomplete list response.

## Disposition: every branch gets an explicit outcome

For each non-default branch, choose exactly one primary disposition:

| Disposition | Meaning |
|---|---|
| MERGE | Wanted PR is review-approved as required, mergeable, dependencies satisfied, and every required check passes on the exact current head SHA. |
| UPDATE_FOR_MERGE | Wanted PR is valid but needs a safe base update or generated-output refresh; update without rewriting history and rerun checks. |
| REPAIR_THEN_REVIEW | Wanted work has conflicts, failing checks, missing evidence, or incomplete implementation; preserve it and specify repairs. |
| CLOSE_OBSOLETE | Work is superseded, abandoned, duplicated, invalidated, or no longer desired; close PR with reason, then decide branch retention separately. |
| PRESERVE_ACTIVE | A current Issue, PR, workflow, release, checkpoint, or owner-confirmed task depends on it. |
| DELETE | Terminal branch has no unique tree content to preserve, no active dependency, and deletion is authorized. |
| DISCARD | Unique tree content was reviewed and explicitly determined unwanted; no active dependency remains. Use only exact-SHA Gateway GH-005 with `lifecycle_disposition=DISCARD` and `confirm_unique_content_discard=true`; verify the discarded-path list and ref absence. |
| ARCHIVE_THEN_DELETE | The user explicitly requires recoverability, and the unique material cannot reasonably be integrated into the default branch or an existing durable record. Preserve only the minimum required material, verify it, then delete under the guarded route. |
| UNRESOLVED | Evidence is incomplete, contradictory, inaccessible, or purpose/ownership is unclear; no destructive action. |

A branch with an open PR is not automatically mergeable. A merged or closed PR is not by itself permission to delete the branch. A branch without an open PR is not automatically abandoned.

Use the detailed [Branch Disposition Playbook](references/branch-disposition-playbook.md) for the full decision matrix, PR readiness, dependency ordering, evidence preservation, safe mutation, stop conditions, and final report contract.


## Decision table: PR, useful work, evidence, and active dependencies

Use this table as the primary decision aid after classification. Record the observed state and the expected action for every non-default branch; do not treat branch presence or divergence as a disposition by itself.

| وضعیت | اقدام مورد انتظار |
|---|---|
| PR ادغام‌شده | ادغام و SHA ادغام را ثبت کن؛ سپس وضعیت ref را بررسی کن. اگر GitHub حذف خودکار شاخه را انجام داده، نبود ref را تأیید کن؛ در غیر این صورت فقط با مسیر حذف کنترل‌شده و مجوز دقیق اقدام کن. |
| حذف خودکار یا حذف کنترل‌شدهٔ شاخه | برای PR ادغام‌شده، ابتدا تنظیم/نتیجهٔ auto-delete را بررسی کن. برای حذف دستی، تمام پیش‌شرط‌ها، ref و SHA دقیق، عدم وابستگی فعال و تأیید صریح ریسک GH-005 را احراز کن؛ سپس نبود ref را از GitHub بخوان. |
| تغییرات مفید و هنوز لازم | تغییرات منحصربه‌فرد را با default و کارهای جاری مقایسه کن؛ فقط مواردی را که هنوز معتبر و مطلوب‌اند به PR مستقل و کوچک منتقل کن. |
| انتقال به PR جدید و ادغام پس از تست | از شاخهٔ تازه بر پایهٔ SHA جاری default استفاده کن؛ تغییرات منتخب را منتقل کن، تست‌ها و review لازم را روی head دقیق اجرا کن و فقط پس از سبزشدن همهٔ gateها merge کن. سپس شاخهٔ موقت را حذف/تأیید کن. |
| تلاش منسوخ و بدون ارزش مستقل | اگر محتوای یکتای tree وجود ندارد، PR مرتبط را با دلیل ببند و پس از بررسی وابستگی‌ها `DELETE` کن. اگر محتوای یکتا وجود دارد، ابتدا آن را بررسی کن؛ فقط اگر صریحاً ناخواسته تشخیص داده شد از `DISCARD` با GH-005، SHA دقیق و `confirm_unique_content_discard=true` استفاده کن. کار مفید را به PR منتقل کن؛ archive پیش‌فرض نیست. |
| آرشیو provenance فقط با درخواست صریح کاربر | فقط وقتی کاربر صریحاً بازیابی را خواسته و artifact/state یکتا را نمی‌توان در PR، Issue، manifest، report یا evidence index رسمی ثبت کرد، حداقل material لازم را archive کن؛ صحت مقصد را تأیید و سپس با مسیر مجاز شاخه را حذف کن. archive/tag پیش‌فرض نیست. |
| شواهد آزمایش لازم | manifest، raw trace، test inventory، suite summary، workflow conclusion، artifact و publication/index را بررسی کن. اجرای موفق یا صفر failure به‌تنهایی اثبات کامل‌بودن evidence نیست. |
| نگهداری شواهد در مسیر رسمی و حذف شاخهٔ موقت پس از اطمینان | شواهد پذیرفته‌شده را در مسیر رسمی پروژه و index مربوط ثبت کن؛ وجود آن‌ها را در SHA دقیق default بررسی کن؛ بعد از اطمینان از کامل‌بودن و دسترس‌پذیری، شاخهٔ موقت را با مسیر مجاز حذف کن. شواهد ناموفق/ناقص را success معرفی نکن. |
| کار واقعاً فعال | اگر Issue باز، PR، workflow غیرنهایی، milestone، checkpoint یا وابستگی صریح مالک وجود دارد، ref را نگه دار و مدرک و milestone بعدی را ثبت کن. |
| نگهداری تا تکمیل وابستگی | اگر تکمیل کار به upstream، runner، oracle custody، environment protection، داده یا تصمیم مالک وابسته است، شاخه فقط تا رفع همان وابستگی نگهداری شود؛ وابستگی، مالک/مرجع و شرط پایان نگهداری را دقیق ثبت کن و پس از رفع آن دوباره disposition را ارزیابی کن. |

### Required decision record

For each branch, record at minimum: `ref`, exact head SHA, associated PR and merge state, linked Issue/checkpoint, unique useful changes, evidence completeness and official destination, active dependencies, selected disposition, expected action, authorization/route, and post-action verification. The decision must distinguish **PR merged**, **source ref deleted**, and **evidence preserved** as three separate facts.

### Automatic deletion is not the same as merge completion

A merged PR is complete only after the merge SHA and resulting source-ref state are verified. Prefer GitHub auto-delete for merged source branches when enabled. If auto-delete did not occur, do not assume failure or delete immediately: check branch protection, PR head repository, repository setting, and whether the source branch advanced. Manual deletion remains subject to the exact-SHA and Gateway authorization rules below. Never delete an unmerged branch merely because its PR was closed.

## PR completion and dependency handling

- Inspect the exact current PR head; an earlier successful workflow does not validate a newer SHA.
- Verify draft state, target base, approvals/requested changes, mergeability, required checks, changed files, unique commits, and current base SHA.
- Distinguish test failures from inventory/parser completeness failures, workflow publication permission failures, runner/quota failures, and skipped/missing required checks.
- A zero-failure count does not prove a complete test inventory. Compare observed entries with authoritative suite summaries.
- A skipped or missing required check is not a pass. Never weaken or bypass a required check.
- If only behind-base status blocks merge, use the supported update-branch operation or an ordinary merge update. Re-read the base SHA, update without rewriting history, verify the new head SHA, and rerun required checks.
- If update-branch is unavailable, use an authorized ordinary merge path or a reviewed repair PR. For privileged/unsupported operations, follow GitHub Operation Routing and use the configured Gateway only after verifying the exact live capability, actor, App installation, permissions, and target eligibility.
- Build an explicit dependency graph from PR bodies, linked Issues, base refs, commit ancestry, and references to other PRs.
- For merging, satisfy parent/base dependencies first; re-evaluate child PR diffs and checks after the parent lands.
- For closing obsolete stacks, close dependent child PRs before their parent. Do not merge a child merely because its parent merged; recompute the diff and rerun checks.

## Branches without open PRs

For every branch without an open PR, resolve its exact head SHA, compare unique commits and changed files against the default branch and plausible task base, and inspect linked Issues, active workflows, release/evaluation checkpoints, and documented handoffs.

Decide whether it is active work needing a PR, reusable work needing a new PR, superseded work, evidence-only work, or unresolved. If the user asked to finish cleanup, do not stop at an inventory. Do not invent a PR solely to reduce branch count.

## Information preservation principle

Preserve information, not branch objects. A branch is a temporary working reference; its continued existence is not itself an audit requirement.

Before cleanup, inspect the branch's unique commits, changed files, metadata, and linked work, then ask whether each useful item is already retained in a durable, discoverable place (for example: the default-branch history, merged PR and review discussion, Issues, release records, manifests, reports, or indexed evidence).

- Integrate wanted, unique, reusable changes into the default branch through the normal reviewed PR path when they belong in the product or shared documentation.
- Record necessary provenance or decisions in the relevant existing Issue, PR, manifest, report, or evidence index. Keep exact commit SHAs where they add traceability.
- A commit being reachable from a merged PR/default-branch history, or its SHA being recorded in a manifest/PR/Issue, does not create a need for a second archive tag or a retained branch.
- If no unique tree content or active dependency remains, choose `DELETE` directly when cleanup is authorized. Do not archive, tag, or retain a branch merely for ceremony or redundant history.
- If unique tree content exists, review the exact changed paths and decide whether each item is wanted. Integrate wanted changes through a reviewed PR or durable record. Use `DISCARD` only when the user has explicitly determined the unique content is unwanted; require exact branch SHA, exact default-branch SHA, Gateway GH-005 `lifecycle_disposition=DISCARD`, and `confirm_unique_content_discard=true`. Verify the result's discarded paths and authoritative ref absence.
- Choose `ARCHIVE_THEN_DELETE` only when the user explicitly requires recoverability and the unique material cannot reasonably be integrated into the default branch or an existing durable record. Name the exact material and why ordinary records are insufficient; preserve only the minimum required content.
- If useful unique information exists but its destination or disposition is unclear, keep the branch `UNRESOLVED`; do not discard or archive it by reflex.

Archiving is an exceptional preservation mechanism; it is not a default action and requires the user's explicit preservation request. A tag is not a substitute for integrating wanted work or recording its meaning.

## Evidence preservation

- A successful workflow run is not proof that its evidence is on the default branch. Verify manifest/report/inventory files and the index entry at the exact default-branch SHA.
- complete_against_suite_summaries=false, missing suite entries, truncated logs, incomplete pagination, or run_conclusion=incomplete means evidence is incomplete even when all observed tests passed.
- Never put an incomplete or failed run into a success-only evidence index or describe it as a successful evaluation.
- A newer successful run does not retroactively change the status of an older incomplete run.
- If a terminal evidence-only branch contains wanted unique evidence, integrate it into the evidence index/report where possible. Use an annotated tag only when the user explicitly requires recoverability and integration is not reasonable. If the unique evidence is explicitly unwanted, use the reviewed `DISCARD` path with exact-SHA GH-005 authorization; never archive it by default.
- If repository policy disallows tags or requires evidence to be merged, use an accepted PR or retain the branch. Never invent an archive mechanism.

## Safe execution and deletion

### Create and reuse

1. Read target naming conventions and choose a unique, descriptive name consistent with them.
2. Before creating a ref, check the exact branch name and linked PR/Issue for existing work.
3. Reuse an existing branch only when its base/parent, current SHA, intended task, and changed content are verified as the same work. Do not overwrite divergent work.
4. Create from the exact observed base SHA. Re-read the default branch immediately before creation; if it moved, refresh the plan.
5. Keep unrelated work on other branches untouched. Branch count is not an admission control.

### Close and clean up

- Close or merge PRs only under explicit user intent and the target's merge procedure.
- Close obsolete stacked child PRs before their parent; merge parent dependencies before reevaluating child PRs.
- Delete a branch only when cleanup is explicitly authorized, the exact ref and expected SHA are verified, it is not the default/protected branch, no open PR or active workflow/checkpoint depends on it, and target policy permits deletion.
- If unique tree content exists, do not use `DELETE` unless the complete branch-specific changed-path content is proven preserved by a separately merged replacement PR. In that case include numeric `replacement_pr_number` and name the exact `PR #N` in `lifecycle_evidence`; Gateway verifies the PR merged into the current default branch and exact type/mode/blob-SHA equality for every changed path. If no such proof exists, use `DISCARD` only when the content is explicitly unwanted and the exact-SHA GH-005 request includes `lifecycle_disposition=DISCARD`, `expected_sha`, `expected_default_branch_sha`, and `confirm_unique_content_discard=true`; verify the returned discarded paths and ref absence.
- Archive only when the user explicitly requires preservation and ordinary durable records cannot retain the material; verify the minimal preservation target before deleting.
- Re-read the ref immediately before deletion. If the SHA changed, stop and re-evaluate.
- Never describe an expected-SHA guard as atomic unless the exact live operation contract proves atomic compare-and-delete. Gateway GH-005 explicitly documents a non-atomic preflight SHA comparison because GitHub's delete-ref endpoint has no atomic compare-and-delete. For a cleanup batch, create one closed Gateway authorization Issue using the versioned `gateway-authorization:v1` JSON contract in the [Gateway batch authorization guide](https://github.com/mojtaba-arvin/github-agent-gateway/blob/main/docs/security/gh005-batch-authorization.md). The record must bind the exact target repository, default-branch name/SHA, non-atomic acknowledgement, and complete unique set of `(ref, expected_sha, disposition)` tuples. Compute SHA-256 over the exact UTF-8 Issue body. Every per-ref GH-005 child request must carry `batch_authorization_issue_number`, `batch_authorization_sha256`, and `batch_authorization_default_branch`, plus that branch's exact `expected_sha`, reviewed `expected_default_branch_sha`, disposition/evidence, and required no-linked-work confirmation. Do not ask the user to repeat the same race acknowledgement for every branch. Gateway verifies that the record is closed, unchanged, authored by the same actor, and contains the exact child tuple before Apply dispatch; each branch still receives independent live checks for SHA, protection/rulesets, PRs, linked Issues, active workflows, and unique content. A changed SHA or failed precondition stops only that branch. Batch authorization never overrides a failed safety check, authorizes default/protected refs, or permits discarding unique content without the explicit `DISCARD` contract. If the exact live Gateway contract or per-branch expected SHA is unavailable, preserve the affected branch; never substitute raw REST/GraphQL/CLI deletion.
- Re-read the exact ref after deletion and verify authoritative absence. A dispatch or preview is not proof of success.
- Re-enumerate the full branch and open-PR inventories after cleanup and verify pagination completion.
- Prefer GitHub's automatic deletion after a merged PR when configured; do not manually delete an unmerged or advanced branch.

### Required GH-005 child evidence (non-optional)

Before creating each per-ref `rest.refs.delete` Gateway request, write a self-contained, branch-specific `lifecycle_evidence` string. The string MUST contain, verbatim:

- The complete target ref including the `heads/` prefix (for example, `heads/feature/example`).
- The complete 40-character `expected_sha` for that exact ref.
- The exact protected default-branch name and its complete 40-character `expected_default_branch_sha`.
- The selected disposition (`DELETE` or `DISCARD`) and why this exact ref is terminal.
- The completed branch/PR/linked-Issue/active-workflow checks and the evidence that no active dependency remains.
- For `DISCARD`, the exact unique paths reviewed, why each is explicitly unwanted, and confirmation that no wanted change is being thrown away. A closed Issue or merged PR alone does not establish that unique content is unwanted.
- When a different merged replacement PR is the preservation proof for this branch, include numeric `replacement_pr_number` in the request params and name the exact `PR #N` in this evidence string. Gateway independently verifies the merge commit is reachable from the exact default-branch SHA and every branch-specific changed path has identical type, mode, and blob SHA in that replacement merge tree; a PR reference alone is not proof.

Generic statements such as "reviewed obsolete working ref", "no active work remains", or "exact SHA revalidated" are invalid on their own. They do not identify which ref or SHA the evidence concerns and Gateway request validation will reject them. Do not rely on sibling requests, the batch authorization Issue, or the request's other fields to supply identifiers missing from `lifecycle_evidence`.

Use this shape, substituting actual observed values before submitting the request (never submit angle-bracket placeholders):

```text
Exact target ref heads/<branch> at expected SHA <40-character-expected_sha>. Protected default branch <default_branch> was revalidated at expected SHA <40-character-expected_default_branch_sha>. Disposition: <DELETE-or-DISCARD>. Branch and PR inventories are complete; exact PR, linked Issue, and active-workflow checks found no remaining dependency on this ref. <State the branch-specific reason it is terminal. For DISCARD, enumerate every reviewed unique path and state why it is explicitly unwanted.> The exact batch authorization record and per-ref tuple were verified. If applicable, also state `Replacement PR #<number> is merged into <default_branch> and its merge tree matches every branch-specific changed path exactly`; set the numeric `replacement_pr_number` request field to that same number. Omit the field when no separate replacement PR is being used.
```

The `<...>` tokens above are documentation placeholders only. The submitted string must contain the actual full ref and actual full SHAs. If any value or inventory evidence is unavailable, do not create the request; keep that branch UNRESOLVED.

## Execution routing

- Use the authenticated GitHub integration for ordinary supported GitHub reads and PR collaboration.
- For privileged or unsupported ref deletion, branch administration, or workflow operations, load the GitHub Operation Routing Skill and use the configured Gateway only when the exact capability is live, target is eligible, and App permissions are sufficient.
- Never submit private, internal, or unknown target identifiers/operational metadata to a public Gateway Inbox.
- Task-v1 is not a privileged GitHub API proxy and cannot delete refs.
- Do not fall back to raw REST, arbitrary GraphQL mutations, shell, or CLI when Gateway is required and the exact capability is missing.
- Never claim an operation succeeded based on Issue creation, dispatch acceptance, or preview alone. Require a terminal Gateway result and live target read-back.

## Stop conditions

Mark a branch UNRESOLVED and stop destructive actions if inventory is incomplete; exact ref lookup failed; the observed SHA changed; required checks are pending, skipped, missing, or failed; required review is missing; mergeability is unknown; dependencies remain active; evidence has no verified preservation path; Gateway route/eligibility/permission is unverified; or unique work may be present but its disposition is unclear.

Do not turn stop conditions into numeric branch-capacity rules. Continue with independent branches whose evidence is complete.

## Required report

Report the repository and exact default-branch SHA; branch/PR inventory pagination completion; final branch count; and one row per non-default branch with ref, exact head SHA, associated PR, disposition, reason/evidence, and action result.

Also report PR merges/closes with PR number and merge SHA or close reason; branch updates with old/new head SHA and checks rerun; archived tags with target SHA and evidence completeness; deleted refs with expected SHA and verified absence; and preserved/unresolved branches with exact blockers.

Never report "all branches resolved" if any branch is UNRESOLVED or inventory is incomplete. Confirm that no protected default branch was rewritten and no required checks were bypassed. Separate completed actions from proposed next actions.

## Consumer customization

Check agent-customizations/skills/branch-lifecycle.md; if present, load it under the [Consumer Skill Customization Contract](../../../docs/architecture/skill-customization.md). It may add repository-specific inventory sources, branch naming context, and cleanup safeguards, but it may not impose a shared numeric branch limit or weaken explicit authorization and exact-SHA checks.


### Machine-maintained pending-work indexes

Do not close or edit the Bootstrap pending-work index merely to unblock branch deletion. The pinned Gateway GH-005 executor ignores an open Issue only when it is authored by `github-actions[bot]` and carries the exact `bootstrap:state` or `gateway:state` label. The excluded count is recorded as sanitized preflight evidence. Human-authored Issues and bot Issues without those exact labels remain blockers and must be resolved normally. See the [Gateway GH-005 state-index policy](https://github.com/mojtaba-arvin/github-agent-gateway/blob/main/docs/security/gh005-batch-authorization.md#machine-maintained-state-indexes).


## Owner standing authorization and no-prompt continuation

For repositories covered by the configured Gateway `owner-branch-lifecycle-authorization:v1`, do not ask for per-branch delete approval, batch authorization, repeated non-atomic-risk acknowledgement, or confirmation to continue routine branch lifecycle work. Gateway creates any internal GH-005 authorization records and binds them to exact live refs/SHAs. The authorization is scoped by Gateway to the authenticated owner and exact target repository owner; Bootstrap adoption alone does not grant coverage.

Continue autonomously: merge wanted work through reviewed PRs after required checks; repair conflicts and failing CI; close superseded PRs; and request guarded deletion for terminal refs with no active dependency. Port useful unique changes before cleanup. Never silently discard ambiguous content. A failed preflight blocks only that branch action; continue all independent branches, PRs, and roadmap tasks. Default/protected refs, required checks/reviews, privacy boundaries, exact-SHA revalidation, and repository-local stronger controls remain mandatory. The GH-005 race is acknowledged once at policy enrollment and remains non-atomic.

If policy coverage is absent or revoked, continue non-destructive work and record the precise missing capability; do not prompt for an acknowledgement that should be centrally managed.

## Gateway request immutability and replacement

A Gateway request Issue is an immutable transport envelope once it has been admitted. A Preview run, queue marker, admission record, or any result that records the request digest means the request identity is fixed.

- Before submission, validate the complete heads/... ref, exact branch name, full 40-character expected SHA, exact default-branch SHA, disposition, and disposition-specific lifecycle evidence. The lifecycle_evidence text must literally contain the branch name and expected SHA; generic statements are insufficient.
- After admission, never edit the Issue body, request ID, target, or params and never reuse the Issue to replace a request. A changed body produces an identity/digest mismatch; /gateway retry is not a repair for an immutable admission mismatch.
- To correct an admitted request, create a new Gateway Request Issue with a new unique request_id and corrected complete evidence. Link the replacement from the old Issue, then close the superseded Issue with the appropriate reason.
- Correct an Issue in place only when Gateway evidence explicitly confirms that no immutable admission record was created and the request remains pre-admission. If uncertain, fail closed and create a replacement Issue.
- Before resubmitting a deletion, resolve the exact target ref. If it is already absent, do not recreate it or dispatch another delete; record the read-back and close the stale request.
