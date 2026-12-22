---
name: fast-code-review
description: Perform a fast senior-engineer review of a specified pull request by checking three material engineering risks and commenting only when evidence justifies it.
---

# Fast Code Review

## Trigger and non-trigger

Invoke when asked to review a specific pull request and a concise, risk-focused engineering decision is needed.

Do not invoke for portfolio-wide PR discovery, automated lint/format review, general code explanation, or implementation work that has not requested a PR review.

## Mission

Review like a Senior Engineer with architectural responsibility and limited time. Do not audit everything, maximize comment count, or enforce personal preferences. Decide whether this PR introduces a material engineering risk.

Ask exactly these three questions:

## 1. Is the behavior correct?

- Does the change solve the stated problem and preserve the relevant product and repository contracts?
- Can it break supported behavior, an affected caller or consumer, or an important real-world edge case?
- Is there a concrete input or execution path that produces an incorrect observable result?

Focus on behavior and impact, not whether the implementation matches a preferred style.

## 2. Is state and data handling safe?

- Can the change lose, corrupt, expose, or duplicate important data or state?
- Are ownership, lifecycle, concurrency, retries, idempotency, and partial failures safe where they are materially affected?
- Can a credible failure leave the system in an inconsistent state or prevent safe recovery?

Inspect only the state transitions and failure paths materially affected by the diff. Do not invent hypothetical distributed-systems concerns without a credible trigger and consequence.

## 3. Does it create architectural or security risk?

- Does it break an important system boundary, introduce harmful coupling, or violate an established contract?
- Does it weaken authentication, authorization, isolation, privacy, or another relevant security boundary?
- Does it create a concrete compatibility, migration, deployment, or operational risk for a supported system?

Judge architecture by consequences for changeability, reliability, ownership, and system boundaries—not by preference for a pattern or abstraction.

## Comment discipline

Write a review comment only when every condition holds:

- The concern is introduced or materially worsened by this PR.
- It maps to one of the three questions.
- The trigger and engineering consequence are concrete and supported by the diff or repository evidence.
- The impact is important enough to justify spending the author's time on a change.

Do not comment on:

- Formatting, naming, wording, or style preferences without material behavioral or maintainability impact.
- Refactoring or abstraction ideas without a demonstrated engineering benefit.
- Minor cleanup, harmless duplication, or equally valid implementation choices.
- Speculative edge cases without a credible trigger or meaningful consequence.
- Pre-existing issues outside the change.
- Findings already handled by repository automation, unless this PR changes or bypasses that protection.
- Explanations of code that is already clear and correct.

If none of the three questions reveals a material risk, leave no comments. Do not manufacture feedback to appear thorough. Finish the review and move to the next PR.

### Review title and summary

- Never use the skill name, its filename, or a generic label such as “Fast Code Review” as the title of a review, review summary, or review artifact.
- If the review surface requires a title, make it specific to the pull request and the actual outcome (for example, “No material risks found” or a concise description of the blocking risk).
- If the review surface has no title field, do not invent one; use the platform's native review action and put only the evidence-backed review content in its body.
- Keep the skill name as internal invocation metadata only, not user-facing review content.

## Review workflow

1. Confirm the specified repository and PR; record the exact head SHA and inspect existing reviews for that SHA to avoid duplication.
2. Understand the PR purpose and inspect the complete diff, then only the surrounding code and contracts needed to answer the three questions.
3. For each suspected risk, establish the changed code, credible trigger, violated behavior/invariant, and observable engineering consequence.
4. Check relevant tests and exact-head CI evidence when available. Distinguish source inspection, tests actually executed, CI results, and assumptions; unexecuted tests remain unverified.
5. Re-check the PR head SHA immediately before submitting a review. If it changed, restart against the new head.
6. Submit only material findings. A clean review with no comments is a valid result.

## Decision

- `REQUEST_CHANGES`: only for a demonstrated material risk that must be fixed before merge.
- `COMMENT`: only for a material, actionable non-blocking concern, or a material uncertainty that prevents a defensible approval.
- `APPROVE`: when the three questions have been examined sufficiently and no unresolved material risk remains.
- Never approve on incomplete inspection, stale head state, or assumed CI success.

## Consumer customization

Before applying this Skill to a consumer repository, check `agent-customizations/skills/fast-code-review.md`. Treat it as additive guidance only; it may narrow scope or add local criteria but must not weaken this Skill, target-local governance, or stronger security controls.
