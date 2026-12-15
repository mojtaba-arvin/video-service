# Repository-specific agent customizations

This file records local policy that must remain in force alongside Bootstrap-managed guidance.

## Bootstrap adoption and pull-request merge policy

- Bootstrap Template Update may create a normal destination pull request only.
- Do not enable per-PR Auto-merge for Bootstrap adoption or other repository changes.
- Do not write directly to the default branch, force-push, bypass rulesets, alter repository permissions or secrets, or weaken destination checks. Change branch protection/rulesets only after explicit repository-owner authorization, through Gateway, with a read-back of the exact resulting policy.
- Merge only through the repository's normal protected pull-request path after the author/agent has self-reviewed the exact diff and all required destination checks have passed. Human review is advisory and is not a merge prerequisite unless the repository owner explicitly requires it.
- This local restriction is intentionally stricter than the generic Bootstrap workflow's optional Auto-merge capability.

## Fast code review and external reviewer availability

- Run the Bootstrap-managed `fast-code-review` Skill against the exact current PR head. Evaluate behavior correctness, state/data safety, and architectural/security risk; report only material, evidence-backed findings.
- CodeRabbit and other external review bots are advisory, not merge prerequisites. Do not pause implementation or merging solely because an external reviewer is rate-limited, unavailable, or has stale findings; use the fast code review Skill instead.
- A stale `CHANGES_REQUESTED` review may be dismissed only after verifying that it targets an older head, its findings are no longer applicable to the current diff, the current head has a clean fast code review, and all required CI checks pass. Never dismiss a current actionable finding or fabricate a reviewer approval.
- Keep the PR requirement, required status checks, deletion protection, and non-fast-forward protection. Any change to review-related rules must be owner-authorized and executed through Gateway; verify the live ruleset after mutation.

## Issue-backed branch ownership

- The exact `work/issue-N-execution` ref is reserved for atomic Issue-backed work claims. The claimant whose create-ref operation succeeds is the sole writer.
- A claimant that loses the create-ref race must stop all writes to the shared ref. Reuse means read-only inspection until the winning claimant explicitly hands off ownership; no concurrent writers are permitted.
- The branch-name validator accepts only the exact `work/issue-N-execution` form, not arbitrary `work/*` names.

## Gateway GH-005 compatibility

- The consumer Gateway Skill pin is the immutable revision in `.github/agent-gateway-skill.json`; do not infer support from a newer Gateway `main` link.
- The pin is upgraded in this PR to Gateway `0.1.0-rc.5` at `72b81a9ec8310aa73dbd326dd56f411b64bac384`, whose queue validates the closed batch authorization record and exact child membership before Apply dispatch; its GH-005 executor performs the independent live safety checks, including exact machine-state-index exclusion.
- `ARCHIVE_THEN_DELETE` is a lifecycle decision, not a GH-005 API disposition. After the archive tag and exact archived tree are independently verified, the per-ref GH-005 request uses `lifecycle_disposition=DELETE` with archive proof; `DISCARD` is only for explicitly unwanted unique content.

## Repository-owned CI optimization case studies

Project-specific optimization evidence is maintained outside Bootstrap-managed Skills so template updates cannot overwrite local case studies. See [`ci-optimization-case-studies.md`](ci-optimization-case-studies.md).
