# ADR 0013: Transparent commit identity and attribution

- Status: Accepted
- Date: 2026-11-28
- Issue: #204

## Context

The repository accepts maintainer-directed AI-assisted implementation, external human contributions, and genuine automation. Git metadata must not falsely attribute human work to the maintainer or present an AI agent as a human contributor. GitHub's linked author and committer accounts are distinct from the raw Git author and committer fields.

## Decision

1. Maintainer-authorized AI-assisted implementation uses `Mojtaba Arvin <m.arvin@live.com>` as the Git author and discloses AI assistance in the PR description.
2. External human author name/email fields are preserved. Maintainer follow-up work is committed separately; historical commits are never rewritten.
3. Generic AI/assistant/agent identities, Bot accounts, and bot co-author trailers are rejected for ordinary implementation work.
4. Dependabot remains approved only when its PR author, `dependabot/` branch prefix, linked Bot account, Git author name `dependabot[bot]`, and canonical email `49699333+dependabot[bot]@users.noreply.github.com` all match.
5. The only additional automation exception is the exact Gateway GH-020 PR branch-update merge. The PR must be authored by `mojtaba-arvin` and carry the per-PR `allow-automation-commits` label; the commit author must resolve to `mojtaba-repository-automation[bot]` (account ID `365439602`) and use its exact canonical name/email; the commit must have exactly two parents and the exact `Merge branch '<base-ref>' into <head-ref>` subject. `scripts/check_commit_identity.py` must expose the literal `AUTO_LOGINS = {"mojtaba-repository-automation[bot]"}` set and enforce all of these conditions. Gateway separately verifies the same-repository open PR and expected head SHA before merging current base into only the PR head. The label is necessary but never sufficient; it does not authorize implementation commits or any other bot.
6. The validator uses Git author metadata plus GitHub's linked author account for attribution. Committer metadata is inspected separately and never replaces the author.
7. The read-only `Commit identity` job in the CI workflow validates the complete PR commit list with the trusted base-branch validator. A separate unprivileged `Commit identity policy self-test` job runs the PR's modified validator only against local self-test fixtures, with read-only permissions and no secrets; both jobs are dependencies of the existing required `Quality gates` aggregate. This tests proposed policy changes without allowing the PR validator to authorize its own commits. The workflow uses the unprivileged `pull_request` event, not privileged pull-request triggers.
8. Local Git defaults are convenience only. The policy never rewrites historical commits.

## Consequences and limits

Git metadata cannot prove who physically typed code or reliably detect every disguised agent identity. The active `Protect main and develop` ruleset requires the `Quality gates` aggregate, which depends on the PR-only identity job and fails when that job fails or is skipped. No separate ruleset mutation or additional owner-only check configuration is required. The initial policy-introduction PR was a one-time bootstrap exception because the validator was not yet present on the trusted base. That historical exception does not create an ongoing human code-review or approval requirement.

## Validation

The validator's standard-library self-tests exercise maintainer identity, external humans with product-like names, prohibited generic agents, bot author accounts, bot co-author trailers, human co-author trailers, Dependabot's exact exception, the exact Gateway update-branch bot identity and per-PR label, rejected wrong Gateway account/name/email/parent/message/PR/label cases, rejected GitHub Actions bot authors, committer/author separation, unsafe API origins, and incomplete commit/label pagination.
