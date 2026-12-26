# Repository agent guide

## Product reality

**Anti-misinterpretation rule (read first):** The separate greenfield Analysis Engine does not remove provider work. This repository MUST implement Issue #613 — the versioned gRPC Transcode Provider contract and adapter — in active Milestone M2. The Engine calls this provider only through that contract; no direct Celery/FFmpeg/database/queue access is allowed. #617 is machine-generated Bootstrap state and is not evidence that #613 is unnecessary. Read [Engineering Decision Document v2](docs/architecture/video-intelligence-infrastructure-v2.md) before any architecture, backlog, milestone or dependency decision.

This repository is the independently operated VOD and Transcode Provider for the separate greenfield Video Intelligence Analysis Engine. Its implemented provider baseline includes gRPC, Celery, Redis/RabbitMQ, FFmpeg/FFprobe, S3-compatible storage, PostgreSQL-backed Job/Workflow/Stage/Attempt/Artifact/Event state, transactional outbox and recovery primitives, incremental ingestion, cancellation, and typed MCP operations. These repository capabilities are evidenced in merged code/tests and summarized in [the verified provider current state](docs/architecture/current-state.md); they do not imply production activation. Durable dispatch/admission, deployed identity and secret cutover, reapers, cgroup delegation, hard disk quotas, and production alert/rollback acceptance remain gated or disabled. Cost/codec economics, real edge acceptance, and player/CDN QoE integrations remain separate provider roadmap work. The greenfield Engine's Temporal/three-queue/GPU/model/embedding/vector architecture belongs to the separate system and is defined only by [the canonical Video Intelligence architecture](docs/architecture/video-intelligence-infrastructure.md). The provider's separate post-v0.2.1 Temporal/Go/AV1/PlanOutputs/OTel v2 migration is governed by [Provider Runtime Migration Plan](docs/architecture/provider-runtime-migration.md); it is not part of #613 and must not absorb Analysis Engine responsibilities.

Inspect the current code and tests before changing behavior. Treat
docs/architecture/current-state.md as a dated review, not a substitute for
reading implementation details.

## Engineering invariants

1. Preserve existing VOD behavior unless a tested change intentionally replaces it.
2. Keep behavior, tests, documentation, and owning Issue acceptance status in the same increment.
3. Never report success until expected artifacts are validated and publication is safe.
4. Redis TTL keys and broker messages are not authoritative durable workflow state.
5. Treat media, metadata, paths, webhook URLs, storage references, and callbacks as untrusted input.
6. Use subprocess argument arrays, never interpolated shell commands. Supervise process trees and bound time, memory, disk, and concurrency.
7. Never expose arbitrary shell, FFmpeg command lines, filter graphs, filesystem paths, or unrestricted URL fetching as an agent tool.
8. Keep provider details behind replaceable adapters. Do not add microservices, Kubernetes, a new broker, or an orchestration framework without workload evidence and an ADR.
9. Never claim cost, latency, quality, throughput, availability or reliability gains without reproducible measurements and raw evidence.
10. Never commit generated video binaries, secrets, production URLs, customer media, or copyrighted sample media without redistribution rights.
11. Reliability and observability are release requirements for every change. Define crash, duplicate, timeout, cancellation and dependency-outage behavior; durable state; telemetry; security/redaction; tests; and recovery/rollback before shipping.
12. Do not claim exactly-once delivery. Design for at-least-once delivery and idempotent effects.
13. Preserve stable Job/Workflow/Stage/Attempt/Artifact IDs and correlation context across asynchronous boundaries. Broker/provider IDs are secondary references.
14. Metrics must have bounded cardinality. Keep identifiers in traces/logs/durable events; never use Job IDs, user IDs, URLs or filenames as metric labels. Unknown measurements remain unknown, not zero.
15. A skipped required CI check is not a pass. Do not activate replay/dispatch paths until complete durable plan coverage and idempotent side-effect claims are verified.

## Required engineering reference

Before material architecture or runtime changes, read:
- `docs/engineering/reliability-observability-standard.md` — mandatory failure, telemetry, SLO, testing and operational readiness standard.
- `docs/decisions/0006-reliability-and-observability-as-cross-cutting-constraints.md` — accepted architecture decision.
- `docs/decisions/0017-celery-attempt-lease-worker-integration.md` — lease ownership, Celery heartbeat, processing/publication split and outbox rollout gates.
- `docs/decisions/0005-modular-core-and-replaceable-adapters.md` — module boundaries and provider replacement policy.
- For authentication, tenant ownership, callbacks, or secrets, also read:
  - `docs/decisions/0008-job-scoped-encrypted-secret-references.md` — secret storage and resolution gates.
  - `docs/decisions/0009-provider-neutral-grpc-identity-and-resource-authorization.md` — identity, ownership, and authorization contract.
- Relevant skill guides under `.agents/skills/`; security-sensitive changes must use `security-boundary-review`, and Job/Workflow/Stage/Attempt changes must use `durable-workflow-design`.

## Verification

Install test dependencies and FFmpeg/FFprobe:
~~~sh
python -m pip install -r requirements-test-py39.txt
# For the forward-compatibility test environment, use requirements-test-py312.txt.
python video-streaming/tests/fixtures/synthetic-vod-v1/generate.py --output-dir /tmp/synthetic-vod-v1
PYTHONPATH=video-streaming python -m unittest discover -s video-streaming/tests -v
~~~

The legacy service baseline is Python 3.9, which reached end of life on
2025-10-31. Keep its regression job temporarily as a backward-compatibility
check, not as a security-supported runtime target. A separate Python 3.12 job
checks only the current regression suite; it does not prove that the full
service and its runtime dependencies are Python 3.12 compatible. Upgrade the
runtime through a dedicated dependency/container compatibility increment.

## Agent operating standard

Follow `docs/engineering/agent-engineering-standard.md` for role selection, task lifecycle, handoffs, file ownership, parallelism, automated validation gates, GitHub change management, and runtime capability boundaries. Do not wait for human code review; preserve required automated checks and record self-review evidence. For Issue-backed execution, the claimant that wins creation of the exact `work/issue-N-execution` ref is the sole writer; a claimant that loses the create-ref race must stop writing to that shared branch until an explicit handoff authorizes takeover. Use `.agents/skills/agent-task-orchestration/SKILL.md` when coordinating multi-role work. Read `agent-customizations/README.md` before Bootstrap adoption or template-update work; its repository-specific no-auto-merge restriction is authoritative. A profile is not a running subagent; never claim delegation or hook enforcement unless the active runtime demonstrably supports it.

## Task-specific skills

Use the relevant procedural guide under .agents/skills/:
- ffmpeg-regression-testing — media behavior, generated fixtures, FFprobe, failure, cancellation, process cleanup.
- durable-workflow-design — Job/Workflow/Stage/Attempt/Artifact semantics, retry policy, idempotency and crash recovery.
- mcp-agent-interface — typed tools, async jobs, authorization, budgets and agent-facing contracts.
- cost-codec-benchmarking — corpus design, repeatable profile comparisons, resource metrics and billing reconciliation.
- security-boundary-review — untrusted media, subprocesses, SSRF, secrets, tenancy and artifact access.
- agent-task-orchestration — dependency planning, role selection, handoffs, parallel ownership and integration.

Skills are guidance, not evidence that the corresponding platform capability exists.

GitHub Copilot specialist profiles are defined under .github/agents/: the
media pipeline engineer can implement and test changes, the security auditor
is read-only, and the orchestration/MCP architect focuses on contracts and
state design. Keep reviewer profiles read-only and grant execute/edit access
only to agents that must change code or run tests.


## Commit messages

Follow `docs/commit-message-policy.md` for commit subjects and squash PR titles. The `Commit message` CI job validates the PR title and every PR commit with complete pagination and is a required dependency of `Quality gates`. Keep this separate from the author-attribution rules below.

## Commit identity and attribution

Read `COMMIT_IDENTITY.md` before creating, amending, or reviewing commits. Maintainer-directed AI-assisted implementation uses the verified maintainer Git author identity, Mojtaba Arvin <m.arvin@live.com>, and discloses AI assistance in the PR description. Preserve every external human contributor's real author identity; never relabel contributors or rewrite historical commits. Do not use AI/agent/bot authors or bot co-author trailers. Dependabot remains approved only when its PR author, `dependabot/` branch, linked Bot account, exact `dependabot[bot]` name, and canonical noreply email all match. The only other automation-author exception is the exact Gateway GH-020 base-into-head PR update merge: the PR must be maintainer-authored and carry `allow-automation-commits`; the linked author must be `mojtaba-repository-automation[bot]` (account ID `365439602`) with its exact canonical name/email; the commit must have exactly two parents and the exact `Merge branch '<base-ref>' into <head-ref>` subject. The trusted validator's literal `AUTO_LOGINS` allowlist and `is_gateway_update_merge` predicate enforce the complete contract. The label is necessary but never sufficient and does not permit bot-authored implementation commits. The trusted read-only `Commit identity` job validates every PR commit from the PR base, while the separate unprivileged `Commit identity policy self-test` job runs the PR's modified validator only against local fixtures with no secrets or write token. Both are dependencies of the required `Quality gates` aggregate on every pull request, and the aggregate fails if either identity gate fails. The validator is loaded from the trusted PR base once installed there, with an unprivileged bootstrap only for its introduction PR.

## GitHub Issue title convention

Follow the repository's [canonical GitHub Issue title convention](docs/engineering/issue-title-convention.md).

## Human-authored branch naming

Before creating a task branch, create or reuse a relevant Issue in this repository and use the exact issue-linked format defined in [the canonical branch naming policy](docs/engineering/branch-naming.md): `<type>/issue-<number>-<lowercase-kebab-slug>`, where type is one of `feat|fix|test|docs|refactor|perf|ci|build|chore|audit|quality`. The only human-authored exception is exactly `main`; it is the repository default and the only supported PR/CI integration branch. Never use `develop`, `experiment`, `ops`, agent/session identifiers or opaque run metadata as new human branch names. Validate before push with `python3 scripts/validate_branch_name.py "$(git branch --show-current)"`. Existing legacy refs/open PR heads are preserved and inventoried; do not rename or delete them casually.


## Conflict-safe GitHub integration (mandatory)

The maintainer delegates branch synchronization and merge-conflict resolution to the agent. Do not ask the maintainer to resolve routine Git conflicts or paste conflict hunks. The agent owns prevention, diagnosis, resolution, verification, and GitHub tracking.

1. Before opening or updating a PR, inspect its base/head refs and compare the head against the latest target branch. Prefer short-lived, issue-linked branches and serialize merges when changes touch shared migrations, protobuf contracts, workflow schemas, or shared runtime files.
2. Before merging any PR, refresh the target branch and determine whether the PR is behind or has conflicts. Synchronize the branch using a non-destructive merge of the target branch; never force-push, reset, rebase published history, squash, or overwrite another contributor's work.
3. Resolve conflicts by inspecting both sides and their surrounding call sites/tests. Preserve compatible changes from both sides; do not mechanically choose ours/theirs. If semantics cannot be established from code, tests, contracts, and issue acceptance, document the unresolved decision rather than guessing.
4. After resolution, run focused tests for every affected behavior, relevant migration/protobuf/codegen checks, the repository regression suite, formatting/lint, and diff/whitespace checks as applicable. Verify there are no unmerged paths and no conflict markers before committing.
5. Push only a normal fast-forward update to the existing PR branch. Never force-push. Confirm the new head SHA, mergeability, exact-head CI and Dependency Review before considering the PR mergeable.
6. If the available GitHub connector cannot push branch commits, use an available authenticated GitHub workflow/contents operation only when it preserves the full tree and commit ancestry; otherwise keep working through other independent PRs and report the precise external limitation. Do not ask the maintainer to perform routine conflict resolution as a workaround.
7. Record each material conflict, resolution rationale, tests, and remaining dependency in the PR/Issue comments. Keep the maintainer informed of genuine product/legal/operational decisions, not routine Git mechanics.
8. Merge only with the repository's permitted non-squash method and only after required checks and review gates pass. Never dismiss a review, bypass branch protection, or claim unobserved CI/review success.
