# GitHub governance for this public repository

## Verified current state

As of 17 December 2026, GitHub reports `main` as the repository default at
`892a0e1a83c1abeac40b93a03502549ca3e9b47c`. The active ruleset is
`Protect main and develop` (ID 27483712); it targets `~DEFAULT_BRANCH` and
explicitly includes `refs/heads/main` and `refs/heads/develop`. Gateway GH-026
changed the default from `develop` to `main` with an exact expected target SHA
and verified read-back. The refs were identical at the migration point.
Current policy: `main` is the only supported pull-request and automatic CI
integration branch. `develop` is a frozen, protected legacy ref retained only
while its outstanding workflow and Issue references are reconciled; do not
open new PRs against it or use it as an integration target.

The `Commit identity` validator is enforced as a dependency of the required
`Quality gates` job for pull requests. This avoids requiring an additional
ruleset write by a repository administrator while preserving a single
mandatory merge check. A failing or skipped identity job causes `Quality gates`
to fail on pull requests. The check is read-only and uses a trusted base-branch
validator after its initial installation.

## Verified active ruleset contract

The active `Protect main and develop` ruleset (ID 27483712) enforces:

- Pull requests before merging; merge and rebase are allowed. Preserve this non-squash path.
- Strict required status check: exactly `Quality gates`.
- All pull-request review conversations must be resolved.
- Branch deletion and non-fast-forward updates are blocked.
- No bypass actors are configured.
- Required approving review count is zero, code-owner approval is disabled, and last-push approval is disabled. This is intentional for the single-maintainer repository; do not add a self-approval requirement that the maintainer cannot satisfy.
- `require_extra_approval_for_unattributed_changes` is disabled; it adds no extra approval gate.

The read-only `Commit identity` job runs on every PR and is a dependency of
`Quality gates`. The aggregate explicitly fails when the identity job fails
or is skipped on a PR. Therefore the active ruleset's existing `Quality gates`
requirement also enforces commit identity; no separate status-check rule or
repository-admin ruleset edit is needed.

For runtime changes, the PR path requires Python 3.9 and Python 3.12 regression
suites and PostgreSQL correctness. Full FFmpeg/FFprobe media, Redis/Celery,
process recovery, production container and cgroup-v2 acceptance remains
required on `main` pushes and explicit integration dispatches. The stable
`Quality gates` identity must not be renamed or replaced with a conditional
leaf job.

Dependency Review remains a separate PR security signal and is not currently
a required ruleset status check. Do not silently change this contract.

## Additional recommended repository settings (not verified in this ruleset audit)

1. Completed 17 December 2026: `main` is the default branch. The protected `develop` ref is now frozen legacy state, not a supported integration branch. See [Issue #292](https://github.com/mojtaba-arvin/video-service/issues/292).
2. Enable automatic deletion of head branches after PR merge.
3. Preserve merge commits and rebase merges. Do not require squash merging; maintainers use non-squash history-preserving merges.
4. Set the default GITHUB_TOKEN permission to read-only; each workflow declares
   the minimum permissions it needs.
5. Restrict Actions to GitHub-authored and verified actions used by this repo,
   or explicitly allow-list required actions.
6. Enable the dependency graph, Dependabot alerts, and Dependabot security
   updates. [Dependabot version updates are available for all repositories](https://docs.github.com/en/code-security/concepts/supply-chain-security/dependabot-version-updates).
7. Secret scanning [runs automatically and for free on public repositories](https://docs.github.com/en/code-security/how-tos/secure-your-secrets/detect-secret-leaks/enable-secret-scanning). Enable user-facing alerts and push protection where offered; these options are not all enabled automatically. The [repository security settings guide](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/enabling-features-for-your-repository/managing-security-and-analysis-settings-for-your-repository) describes the dependency-graph, Dependabot-alert, and push-protection switches.
8. Code scanning is available for public repositories. This repository already
   uses GitHub's low-maintenance [CodeQL default setup](https://docs.github.com/en/code-security/how-tos/find-and-fix-code-vulnerabilities/configure-code-scanning/configure-code-scanning).
   PR #61 produced a GitHub Advanced Security CodeQL check with no new alerts.
   Keep this default setup and do not add a second advanced workflow unless a
   concrete customization need justifies replacing it.
9. [Standard GitHub-hosted runner usage is free for public repositories](https://docs.github.com/en/billing/concepts/product-billing/github-actions); larger runners are billed. Keep media fixtures small and generate them at runtime.
   Advanced CodeQL analysis uses Actions workflows; standard hosted-runner
   usage remains free for this public repository.

## Agent customization

Shared, portable skills live in .agents/skills so they can be used by coding
agents that support the Agent Skills convention. GitHub Copilot-specific
custom agent profiles live in .github/agents. The project uses AGENTS.md for
cross-agent repository instructions and .github/copilot-instructions.md for
Copilot repository instructions. See GitHub's [agent skills](https://docs.github.com/en/copilot/how-tos/copilot-on-github/customize-copilot/customize-cloud-agent/add-skills) and [custom agent profiles](https://docs.github.com/en/copilot/reference/custom-agents-configuration) documentation.

## Solo-maintainer merge policy

A focused branch is self-reviewed by its author/agent against the diff, tests,
security boundaries and acceptance criteria; all required automated checks
must pass, and the PR is merged with the repository's permitted merge or rebase method; do not squash away individual commits. Human approval is not a merge gate and
work must not wait for a human review. The active ruleset already requires zero
approving reviews. Keep required CI, identity validation, migration rehearsals,
and resolution of actionable review conversations; do not bypass those
controls or claim an independent review that did not occur. Any non-blocking
human feedback can be handled asynchronously as follow-up work.

## Branch cleanup

Delete only after checking open PRs, linked Issue work, active workflow runs,
and comparing the branch with the current default branch. Merged PR branches,
abandoned experiments superseded by merged changes, and historical branches
with zero unique commits are candidates. Do not delete the frozen `develop` ref
until its outstanding Issue/workflow dependencies are reconciled and Gateway
GH-005 confirms the guarded deletion preflight. Never delete an open PR head or
a branch with unique work not yet integrated. Prefer the GitHub automatic
head-branch deletion setting for future merges.

## CI execution policy and cost controls

The CI workflow uses an always-running change-classification job and one stable
aggregate status check named `Quality gates`.

- Documentation-only updates run the local Markdown-link validator and skip
  media/database/runtime jobs. If any non-documentation path is included, the
  complete runtime suite still runs.
- Runtime changes run Python 3.9 and Python 3.12 regression suites in parallel,
  the VOD integration path, and PostgreSQL repository tests on Python 3.12.
  The Python 3.9 PostgreSQL repository suite is part of the integration job,
  reusing its existing database service.
- FFmpeg is installed only in the VOD integration job. The Python regression
  and PostgreSQL-only jobs do not install media binaries; the real thumbnail
  and HLS/DASH package suites run once in the FFmpeg job.
- The standalone synthetic-corpus generation step is omitted because the
  HLS/DASH harness creates and validates its own temporary fixtures.
- FFmpeg/FFprobe are checked before installation; apt update/install occurs
  only when the integration runner does not already provide both binaries.
- Pip caching remains keyed to the corresponding pinned requirement file.
- The change classifier fails closed: an unknown/empty diff runs all checks.
- Concurrency cancels superseded commits for the same PR/ref. Independent PRs
  and workflows remain isolated.
- The aggregate check is the branch-protection contract. Individual conditional
  jobs should not be required directly because a skipped job is expected for
  unrelated change classes.

Avoid reducing runtime coverage to make CI faster. Optimize duplicated setup,
redundant services and irrelevant test categories first.

## Workflow security and cost

- Pin third-party actions to full commit SHAs and let Dependabot update them.
- Keep permissions minimal and never use pull_request_target to execute
  untrusted PR code.
- Cancel superseded runs with concurrency groups.
- Do not upload generated media as Actions artifacts unless required.
- Use scheduled analysis and limit redundant jobs.
- Treat CI success as evidence only for the commands it actually ran.

## Administrative settings outside repository code

The active `Protect main and develop` ruleset has been read back through the configured Gateway. It continues to protect the default branch and the frozen legacy ref; automatic PR/CI integration is main-only. The qualified Gateway GH-014 ruleset update and GH-026 default-branch operation are available through the target's pinned Gateway instance and were used for this migration. Other repository-level settings (security switches, default token permissions,
automatic head-branch deletion, and allowed Actions) remain administrative
settings. Do not create owner-only follow-up tasks for a check that can be
enforced through the existing required `Quality gates` aggregate.


## Default-branch migration completed (historical record)

Issue #292 completed on 2026-12-17. The following records the immediate post-migration state; the current main-only integration policy is stated at the top of this document. `main` is the GitHub default at `f9f73df596fffc4e7acce1a87af2a5cfc6b39e61`; `develop` remains protected as a compatibility branch. Gateway request [#7610](https://github.com/mojtaba-arvin/github-agent-gateway/issues/7610) changed the repository default from `develop` to `main` only after verifying the exact target SHA, and the result read back `default_branch=main` with `verified=true`. Gateway request [#7609](https://github.com/mojtaba-arvin/github-agent-gateway/issues/7609) updated ruleset #27483712 to `Protect main and develop`, explicitly covering both refs and `~DEFAULT_BRANCH`. The final ruleset retains strict `Quality gates`, deletion protection, non-fast-forward protection, merge/rebase methods and no bypass actors; it requires review-thread resolution. At that point, push CI and Dependency Review included both branches and PR synchronization supported both bases. Those workflow references have since been retired: current triggers and PR synchronization target `main` only. Keep the frozen `develop` ref protected until dependent work is migrated; do not force-update it.
