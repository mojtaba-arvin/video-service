# Commit identity and attribution policy

## Maintainer-directed AI-assisted work

Owner-authorized AI-assisted implementation commits use the maintainer's Git author identity:

`Mojtaba Arvin <m.arvin@live.com>`

The authenticated GitHub profile reports this email for `mojtaba-arvin`, and GitHub commit metadata associates the maintainer account with that identity. The connected profile does not expose a separate email-verification flag; if GitHub later reports a mismatch or the email is no longer associated with the account, stop maintainer-attributed commits until it is corrected.

Include the machine-readable PR marker `<!-- maintainer-directed-ai-work -->` and disclose AI assistance in the PR description. The marker requires at least one commit whose Git author maps to `mojtaba-arvin` and uses the exact name/email above. It does not imply the maintainer personally typed every line.

## Human contributors

Preserve each external human contributor's original Git author name and email. Never relabel another person as the maintainer, amend/rebase/cherry-pick their commit under the maintainer identity, or rewrite historical commits. If maintainer-directed AI work builds on an external contribution, add a separate maintainer-authored commit.

Git author fields (`commit.author`) are the attribution subject. GitHub's linked author account (`author`) is checked independently. Committer fields and the linked GitHub committer (`commit.committer` / `committer`) describe who applied or transmitted the commit; for example, `web-flow` may be a committer without being the author. A committer identity must never be substituted for the author identity.

## Prohibited identities and trailers

Ordinary implementation commits must not use AI, model, assistant, agent, or generic bot identities as the author. Known generic identities are matched exactly, not by arbitrary substrings, so real people with names such as "Claude Dupont" retain their attribution. GitHub accounts of type `Bot` and `[bot]` logins are rejected unless the narrow automation exception below applies.

Do not add AI/bot `Co-authored-by` trailers. Human co-author trailers are permitted and must retain the real contributor's identity.

## Narrow automation exceptions

Dependabot remains approved only when all of the following agree:

- The PR itself is authored by `dependabot[bot]`.
- Its head branch begins with `dependabot/`.
- GitHub links the commit author to the `dependabot[bot]` Bot account.
- The Git author name is `dependabot[bot]` and the canonical noreply email is `49699333+dependabot[bot]@users.noreply.github.com`.

The only additional exception is the Gateway App's exact GH-020 PR branch-update merge commit. It is not permission for Gateway, agents, or other bots to author implementation commits. All of the following must agree:

- The PR is authored by `mojtaba-arvin` and explicitly carries the per-PR `allow-automation-commits` label. A maintainer applies this label only when authorizing this specific base-into-head update.
- The linked GitHub author is the Bot account `mojtaba-repository-automation[bot]`, account ID `365439602`.
- Git author name is exactly `mojtaba-repository-automation[bot]` and the canonical email is `365439602+mojtaba-repository-automation[bot]@users.noreply.github.com`.
- The commit has exactly two parents and its subject is exactly `Merge branch '<base-ref>' into <head-ref>`, matching the PR's live base and head refs.
- The target validator exposes the literal `AUTO_LOGINS = {"mojtaba-repository-automation[bot]"}` allowlist in `scripts/check_commit_identity.py` and its `is_gateway_update_merge` check enforces the account ID, author metadata, parent count, exact subject, maintainer PR author, and label.
- Gateway GH-020 independently verifies the same-repository open PR, the exact expected head SHA, and the live base/head refs before updating only the PR head branch. It does not force-push or write to the default branch.

The `allow-automation-commits` label is necessary but never sufficient: it cannot grant an exception by itself, cannot authorize a different bot, and cannot authorize ordinary implementation commits. GitHub Actions commits, generic bots, agent-written implementation, and all other automation identities remain rejected. Automation remains visibly attributed to its real bot account. Bot co-author trailers are always prohibited.

## Enforcement

`scripts/check_commit_identity.py` validates every PR commit returned by GitHub, checks Git author metadata against the linked GitHub author account and account ID, distinguishes the committer, rejects bot/agent trailers, and fails closed on incomplete commit or PR-label coverage and unsafe API responses. Its literal `AUTO_LOGINS` allowlist and `is_gateway_update_merge` predicate enforce the exact Gateway account, per-PR label, two-parent merge shape, and base-into-head subject. Its fixtures cover maintainer identity, external human contributors, prohibited agent identities, bot trailers, Dependabot's narrow exception, the Gateway exception and its negative cases, and committer/author separation.

The required CI history entry point (`scripts/check_commit_identity_history.py`) hydrates the linked author account metadata for every commit before calling `validate()`. GraphQL commit connections can report automation actors as generic `User` objects; CI therefore resolves each linked login through the GitHub REST user endpoint to recover the authoritative account ID and account type. The lookup is bounded by the validated commit count and fails closed if any author metadata is missing or incomplete. This makes the narrow Gateway exception enforceable by the actual required CI check, rather than only by the standalone validator's fixtures.

The `Commit identity` job in `.github/workflows/ci.yml` runs only for pull requests, using the unprivileged `pull_request` event and read-only permissions. Once the validator exists on the PR base, this job runs that trusted base-branch copy to validate every PR commit; it never trusts the PR's modified validator for attribution. A separate `Commit identity policy self-test` job runs the PR's proposed validator only for its local `--self-test` fixtures in an unprivileged read-only checkout with no secrets or write token, and is included in the existing `Quality gates` aggregate. This tests policy changes without using untrusted code to authorize itself. The initial introduction is necessarily a bootstrap run and must be reviewed as code before merge. Do not use `pull_request_target` or privileged secrets to run untrusted PR code.

Git metadata is self-asserted: this policy cannot prove who physically typed code or detect every disguised agent identity. AI assistance must be disclosed honestly in the PR description.

The `Commit identity` job is a required dependency of the existing `Quality gates` job for every pull request. The active default-branch ruleset requires `Quality gates`, so identity failures block merge on the protected default branch. Keep the same aggregate required on compatibility `develop` during migration.

## Local convenience only

These defaults are optional convenience and are not enforcement:

```sh
git config --global user.name "Mojtaba Arvin"
git config --global user.email "m.arvin@live.com"
```

Never rewrite historical commits.

## Machine-readable identity contract

Maintainer implementation author:
- Git author `Mojtaba Arvin <m.arvin@live.com>`.
- GitHub-resolved author `mojtaba-arvin`.

Gateway GH-020 update-branch merge author:
- GitHub login `mojtaba-repository-automation[bot]`, account ID `365439602`.
- Git author `mojtaba-repository-automation[bot] <365439602+mojtaba-repository-automation[bot]@users.noreply.github.com>`.
- Static validator allowlist: `AUTO_LOGINS = {"mojtaba-repository-automation[bot]"}` in `scripts/check_commit_identity.py`.
- Required per-PR authorization label: `allow-automation-commits`; necessary, never sufficient.
- Scope: only the exact two-parent base-into-head merge commit generated by Gateway GH-020 for a maintainer-authored PR, with the exact `Merge branch '<base-ref>' into <head-ref>` subject.
