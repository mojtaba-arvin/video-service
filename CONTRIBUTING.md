# Contributing

## Change policy

- Work on a focused branch; do not push feature work directly to `main`.
- Keep each pull request to one independently reviewable behavior or vertical increment.
- A behavior change must include regression tests that fail before the fix and pass after it.
- All new pull requests must target `main` and have all required CI checks green before merge. `develop` has been deleted and is not an accepted PR target.
- Do not merge while checks are pending, failing, or unavailable. A green check is evidence for the commands it actually ran, not for untested runtime or production behavior.
- Record material architecture or compatibility decisions in a short ADR under `docs/decisions/`.
- Do not claim performance, cost, or quality improvements without a reproducible benchmark and its workload definition.

## Running the regression tests

The initial test suite uses Python's standard-library `unittest` runner and the same `python-decouple` version pinned by the service:

```sh
# Install FFmpeg and FFprobe using your platform package manager first.
python -m pip install -r requirements-test-py39.txt
# For the forward-compatibility test environment, use requirements-test-py312.txt.
python video-streaming/tests/fixtures/synthetic-vod-v1/generate.py --output-dir /tmp/synthetic-vod-v1
PYTHONPATH=video-streaming python -m unittest discover -s video-streaming/tests -v
```

GitHub Actions runs this command for pull requests and pushes targeting `main` only. A separate Python 3.12 job runs the same regression suite.

The CI job now validates configuration, environment-file tracking rules, and thumbnail rendering/output validation through real FFmpeg and FFprobe executions. It still does not validate Celery orchestration, Redis, RabbitMQ, S3 publication, container builds, gRPC authentication, webhook security, or a complete VOD job. The legacy service baseline is Python 3.9, which reached end of life on 2025-10-31. CI keeps a Python 3.9 backward-compatibility job and separately runs the regression suite on Python 3.12. The Python 3.12 job covers only the current tests; it does not prove that the full service and all runtime requirements are compatible. Upgrade the production/runtime baseline in a dedicated, tested dependency and container migration.


## Agent-assisted development

Read the repository-root AGENTS.md before using an AI coding agent. It defines
the verified architecture boundaries and local verification commands. Use the
task-specific skills under .agents/skills/ for FFmpeg regression testing,
durable workflow design, MCP/agent contracts, cost and codec benchmarking,
and security reviews. These are process guides, not implemented capabilities.

## GitHub automation and enforcement

CI runs the regression suite and validates the generated synthetic corpus.
CodeQL and dependency review provide additional security feedback; Dependabot
proposes dependency and Actions updates. See
docs/engineering/github-governance.md for the recommended repository settings.

The active default-branch ruleset requires pull requests and the aggregate
`Quality gates` check. `Quality gates` includes the PR-only `Commit identity`
job as a required dependency, so an identity-policy failure blocks the merge.
No separate status-check rule or additional owner-only ruleset change is needed.


## Commit messages

Follow [docs/commit-message-policy.md](docs/commit-message-policy.md) for the canonical subject grammar, allowed types, breaking-change syntax and generated merge-commit exception. Validate a message with `python3 scripts/check_commit_message.py --message-file <path>`. Install the optional local hook with `git config core.hooksPath .githooks`; local hooks are convenience only. The PR-only `Commit message` CI job checks the squash PR title and every PR commit subject and is included in the required `Quality gates` aggregate.

## Commit identity and attribution

Follow [COMMIT_IDENTITY.md](COMMIT_IDENTITY.md) for maintainer-directed AI-assisted commits, external human authorship, prohibited AI/bot identities, Dependabot's exact exception, and the narrowly scoped Gateway GH-020 update-branch merge exception. The Gateway exception requires the exact `mojtaba-repository-automation[bot]` account and canonical author metadata, a maintainer-authored PR, exactly two parents, the exact base-into-head merge subject, the `allow-automation-commits` per-PR label, and the trusted validator's `AUTO_LOGINS`/`is_gateway_update_merge` checks; the label alone never authorizes bot implementation commits. Disclose AI assistance in PR descriptions. Never rewrite historical commits or use bot co-author trailers. The trusted read-only `Commit identity` job and the unprivileged `Commit identity policy self-test` job are dependencies of the required `Quality gates` aggregate, so identity-policy failures block merge without requiring a second owner-managed ruleset check.

## GitHub Issue title convention

Follow the repository's [canonical GitHub Issue title convention](docs/engineering/issue-title-convention.md).

## Human-authored branch naming

Create or reuse a real, relevant GitHub Issue before creating a task branch. New human-authored branches must match the canonical pattern in [the branch naming policy](docs/engineering/branch-naming.md), for example `feat/issue-123-add-audio-ingestion`. Allowed prefixes are exactly `feat`, `fix`, `test`, `docs`, `refactor`, `perf`, `ci`, `build`, `chore`, `audit`, and `quality`; `main` and the exact reserved `work/issue-N-execution` ref are the only exceptions. Do not create new `develop`, `experiment/*`, `ops/*`, arbitrary `work/*`, or agent/session-named branches.

Validate locally before pushing:

```sh
python3 scripts/validate_branch_name.py "$(git branch --show-current)"
python3 -m unittest discover -s scripts -p 'test_validate_branch_name.py' -v
```

The required `Quality gates` aggregate validates the actual PR head name after branch creation. This CI check is not a ref-creation hook. Existing nonconforming PR heads are inventoried and preserved; see the [legacy branch audit](docs/engineering/branch-naming-legacy-audit.md). `main` is the GitHub default and the only supported PR/CI integration branch. `develop` has been deleted and removed from the active ruleset scope; see the [Issue #292 migration record](https://github.com/mojtaba-arvin/video-service/issues/292) and [legacy branch audit](docs/engineering/branch-naming-legacy-audit.md).
