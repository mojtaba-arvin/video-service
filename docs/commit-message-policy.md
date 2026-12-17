# Commit message policy

## Purpose and scope

This is the canonical policy for commit subjects and pull-request titles in
video-service. It applies prospectively to commits submitted in pull
requests and to PR titles. The protected default integration branch is `main`; `develop` is a frozen protected legacy ref and is not an integration target. For squash merges, GitHub uses the PR title as the resulting commit subject; merge-commit and rebase methods retain their corresponding commit subjects.

This policy does not govern Git author identity. Follow
[COMMIT_IDENTITY.md](../COMMIT_IDENTITY.md) for attribution and AI/bot
identity rules. Both checks are independent and are included in the required
Quality gates aggregate.

## Subject format

Use one of:

    <type>(<scope>[,<scope>...])<!>: <short description>
    <type>!: <short description>
    <type>: <short description>

The scope is optional. When present, use lowercase kebab-case scopes separated
by commas without spaces.

Allowed types:

- feat — user-visible capability.
- fix — defect correction.
- docs — documentation, policy or specification.
- test — tests and verification.
- refactor — behavior-preserving restructuring.
- style — formatting or non-functional style changes.
- perf — measured performance work.
- ci — CI and automation.
- build — packaging, dependencies and build infrastructure.
- chore — maintenance not covered by a more specific type.
- security — security controls and remediation (repository-specific).
- ops — operational workflows, acceptance harnesses and repository operations (repository-specific).
- merge — intentional non-merge-commit branch synchronization record.
- revert — revert a prior change.

Deterministic requirements:

- Type and scope use lowercase ASCII letters and digits; scopes may contain
  hyphen-separated words and comma-separated scope names.
- The summary is non-empty, starts with a lowercase ASCII letter or digit,
  has no leading/trailing whitespace, is at most 100 characters for the full
  subject, and does not end in a period.
- Do not use vague summaries such as updates, work, misc, fix stuff or WIP.
- Use a concise, specific, action-oriented summary. Prefer imperative wording;
  whether prose is genuinely imperative or sufficiently informative remains
  editorial review, not a regex claim.
- Use ! immediately before the colon for a breaking change and include a
  non-empty BREAKING CHANGE: footer in the commit message. For squash PRs,
  the PR description must contain that footer when its title includes !.

A real multi-parent merge commit is the only subject-format exception. It is accepted
only when GitHub reports at least two parents and its subject exactly matches
one of these forms. The `Merge develop and ...` form below is retained solely to
validate pre-migration historical commits; new synchronization work must use `main`:

    Merge branch '<source>' into <target>
    Merge pull request #<number> from <owner>/<branch>
    Merge develop and <short description>

A subject that merely begins with Merge but is not a real multi-parent merge
commit is not exempt. Keep merge commits rare; squash merging remains the
protected-branch strategy.

## Examples

Valid:

    feat(api): add asynchronous job status endpoint
    fix(ffmpeg): terminate child processes after timeout
    docs(governance): define commit subject policy
    test(workflows): cover cancellation retry fencing
    security(webhooks): reject unsafe redirect targets
    feat(ops,security)!: remove legacy secret transport
    merge: sync main into the isolated feature branch

Invalid:

    Update README.md
    Feat(api): add a new endpoint
    fix: fix stuff
    feature(api): add endpoint
    feat(api): add endpoint.
    feat(api):
    WIP

## Enforcement

- scripts/check_commit_message.py is the canonical executable validator.
- scripts/test_check_commit_message.py covers valid/invalid subjects,
  breaking-change footers, generated merge-commit exceptions, complete
  pagination and fail-closed API behavior.
- .githooks/commit-msg provides local feedback. Install it per clone with
  git config core.hooksPath .githooks. It is convenience only and can be
  bypassed or omitted.
- The PR-only Commit message job in .github/workflows/ci.yml validates the
  squash PR title and every PR commit subject using complete GitHub API
  pagination. It uses read-only permissions and the validator from the trusted
  PR base once available.
- Commit message is a dependency of Quality gates. The aggregate uses
  scripts/check_commit_message_gate.py to fail on failed, skipped or cancelled
  PR validation results; tests cover this failure propagation. The active branch
  protection rules require Quality gates for PRs targeting `main`; `develop` is
  frozen and is not an integration target.
- The PR workflow validates only after a PR exists; it does not prevent
  arbitrary branch/ref creation. Local hooks are not server-side enforcement.

## Legacy history and rollout

The existing `develop` and `main` history predates this policy and contains legacy
subjects that do not meet the new format. Merged/public history is audit-only:
never rewrite it to make the new validator pass. The validator applies to
current PR inputs prospectively. Open PRs are inventoried and must satisfy the
new gate before merge; remediate only on an exclusively owned branch and
without rewriting shared history.

When changing this policy, update the validator, tests, hook, contributor
guidance and CI in the same increment. Keep this file as the sole source of
truth for commit-subject grammar and allowed types.
