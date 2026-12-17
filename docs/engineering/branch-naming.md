# Human-authored branch naming policy

## Canonical contract

Every new human-authored task branch and pull-request head MUST match this exact full-string pattern:

```regex
^(main|work/issue-[0-9]+-execution|(feat|fix|test|docs|refactor|perf|ci|build|chore|audit|quality)/issue-[0-9]+-[a-z0-9]+(-[a-z0-9]+)*)$
```

Allowed prefixes are exactly: `feat`, `fix`, `test`, `docs`, `refactor`, `perf`, `ci`, `build`, `chore`, `audit`, and `quality`. The exact reserved Issue-execution ref `work/issue-N-execution` is also allowed for the atomic Issue-claim procedure. The only other human-authored exception is exactly `main`, which is also the required repository default branch.

Examples:
- `main`
- `work/issue-123-execution` (reserved stable ref for Issue-backed execution)
- `feat/issue-123-add-audio-ingestion`
- `fix/issue-124-handle-empty-transcript`
- `docs/issue-125-update-contributor-guide`
- `chore/issue-126-refresh-ci-cache`

Invalid for new human work: `develop`, `master`, `feature/*`, `experiment/*`, `ops/*`, every `work/*` ref except the exact `work/issue-N-execution` form, `agent/*`, `release/*`, missing Issue IDs, uppercase, underscores, whitespace, empty/repeated separators, or extra path segments.

## Issue linkage and slug

Create or reuse a real, relevant GitHub Issue in this repository before creating a human task branch. The decimal number in `issue-<number>` must identify that Issue. The slug is lowercase ASCII kebab-case and describes the work; it must not encode an agent, command, session, date, or opaque run identifier. The validator checks the branch-name syntax only; maintainers and contributors must verify that the referenced Issue exists in this repository and is relevant before creating the branch. CI does not query the GitHub Issues API to establish Issue existence or relevance.

## Local validation

From the repository root:

```sh
python3 scripts/validate_branch_name.py "$(git branch --show-current)"
python3 scripts/validate_branch_name.py --self-test
python3 -m unittest discover -s scripts -p 'test_validate_branch_name.py' -v
```

The dependency-free Python standard-library validator is the executable source of truth and uses a full match. Invalid names exit non-zero.

## CI enforcement boundary

The required `Quality gates` aggregate includes a PR-only branch-name job. It validates the actual `github.head_ref` and uses the validator from the trusted PR base when available. The first introduction PR necessarily bootstraps from its own branch because the base does not yet contain the validator.

This is a pull-request-time check after a branch already exists. It is not a GitHub ref-creation hook and does not prevent arbitrary refs from being created or pushed.

## Bot policy

No GitHub-generated bot branch or open bot PR was present in the 2026-11-29 branch/open-PR inventory. Therefore CI has no bot exemption. Bot refs remain invalid in the human validator. If a verified GitHub-generated bot PR is introduced later, any exception must be limited to that authenticated bot identity in the CI condition and documented here; never add bot prefixes to the human regex.

## Legacy transition

The initial audit is recorded in [the branch inventory](branch-naming-legacy-audit.md). Historical branches and existing open PR heads are preserved unchanged; they are not valid naming examples or permitted names for new work. Six of the thirteen open PR heads at the audit date are nonconforming. Their exact branch names, head SHAs, bases and PR references are recorded. Do not rename or delete those heads casually: a GitHub branch rename may close a PR and disrupt review history. A future migration must capture PR metadata, reviews, comments and checks, preserve the commits, recreate/link a replacement PR, and verify it before retiring any old head.

## Default branch migration

GitHub's required default branch is `main`. The migration is tracked by [Issue #292](https://github.com/mojtaba-arvin/video-service/issues/292). PR #507 has advanced the configured Gateway pin to `0.1.0-rc.7`, which provides the guarded GH-026 default-branch update operation. The live repository still reports `develop` as default and has no `main` ref at this stage. Before changing the default, create `main` from the exact release-ready `develop` SHA, preserve the active `Protect develop` ruleset and all required checks, include `main` in the protection scope, and verify CI/workflow coverage on both branches. Keep `develop` as a protected compatibility branch; do not delete or force-update either ref. Change the repository default only through the supported, precondition-guarded Gateway operation after these prerequisites pass.

## Ownership and changes

This document and `scripts/validate_branch_name.py` are the canonical policy sources. Any future policy change must update the validator, tests, this document, agent/contributor guidance and PR gate together.

## Legacy pull-request transition

The required PR branch-name gate is enforced for pull requests created on or after `2026-11-30T00:00:00Z`. PR heads created before that cutoff are grandfathered only for the branch-name check so existing work can be preserved without renaming or rewriting refs. They remain listed in the legacy audit and must not be used as templates for new work. Any replacement PR or new PR created at/after the cutoff must use the canonical issue-linked name. This temporal transition is not an additional valid branch-name prefix or a permanent exception for new branches.
