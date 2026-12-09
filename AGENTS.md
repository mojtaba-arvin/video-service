# Repository agent guide

## Product reality

This repository incrementally modernizes a legacy asynchronous VOD service.
The implemented baseline uses gRPC, Celery, Redis, S3-compatible storage,
FFmpeg, and FFprobe. Durable orchestration, typed agent operations/MCP, cost
attribution, optional edge execution, and playback QoE are target capabilities,
not implemented features unless code and tests prove otherwise.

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
- `docs/decisions/0010-celery-attempt-lease-worker-integration.md` — lease ownership, Celery heartbeat, processing/publication split and outbox rollout gates.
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

Follow `docs/engineering/agent-engineering-standard.md` for role selection, task lifecycle, handoffs, file ownership, parallelism, automated validation gates, GitHub change management, and runtime capability boundaries. Do not wait for human code review; preserve required automated checks and record self-review evidence. Use `.agents/skills/agent-task-orchestration/SKILL.md` when coordinating multi-role work. A profile is not a running subagent; never claim delegation or hook enforcement unless the active runtime demonstrably supports it.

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

Read `COMMIT_IDENTITY.md` before creating, amending, or reviewing commits. Maintainer-directed AI-assisted implementation uses the verified maintainer Git author identity, Mojtaba Arvin <m.arvin@live.com>, and discloses AI assistance in the PR description. Preserve every external human contributor's real author identity; never relabel contributors or rewrite historical commits. Do not use AI/agent/bot authors or bot co-author trailers. Dependabot is the only currently approved automation author, and its PR author, `dependabot/` branch, linked Bot account, exact `dependabot[bot]` name, and canonical noreply email must all match. The read-only `Commit identity` job runs inside the CI workflow and is a dependency of the required `Quality gates` aggregate on every pull request. The aggregate fails if identity validation fails. The validator is loaded from the trusted PR base once installed there, with an unprivileged bootstrap only for its introduction PR.

## GitHub Issue title convention

Follow the repository's [canonical GitHub Issue title convention](docs/engineering/issue-title-convention.md).

## Human-authored branch naming

Before creating a task branch, create or reuse a relevant Issue in this repository and use the exact issue-linked format defined in [the canonical branch naming policy](docs/engineering/branch-naming.md): `<type>/issue-<number>-<lowercase-kebab-slug>`, where type is one of `feat|fix|test|docs|refactor|perf|ci|build|chore|audit|quality`. The only human-authored exception is exactly `main`; the repository default must be migrated to `main`. Never use `develop`, `experiment`, `ops`, agent/session identifiers or opaque run metadata as new human branch names. Validate before push with `python3 scripts/validate_branch_name.py "$(git branch --show-current)"`. Existing legacy refs/open PR heads are preserved and inventoried; do not rename or delete them casually.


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

<!-- github-repository-bootstrap:skill-catalog:start -->
## Bootstrap Agent Skills

The public Bootstrap Agent Skills catalog is at `.agents/skills/README.md`. Load only Skills whose explicit triggers match the current task. This catalog is additive guidance: repository-local instructions, security requirements, privacy rules, and stronger governance always take precedence. Shared Bootstrap updates arrive through reviewed pull requests; never overwrite local customizations.
<!-- github-repository-bootstrap:skill-catalog:end -->

<!-- github-agent-gateway:required-operation-routing:start -->
## Required operation routing — do not stop at Connector capability gaps

### Canonical Gateway lifecycle Skill

For an existing Gateway installation, first read `.github/agent-gateway-skill.json`. Resolve the configured source repository through the exact `repository_config` and `repository_field` in that lock; resolve the pin through `source.ref_field`, then load `source.path` at the exact immutable `source.ref`. Confirm that `source.ref` equals `.github/agent-gateway.json`'s `gateway_ref`, and that the lock's `version` matches `VERSION` at that same source commit. Never load a floating branch/tag or silently substitute a local copy. A missing lock is expected during first-time INSTALL: use only the already-loaded, immutable, qualified Skill source and the operator-selected Gateway repository, then create the lock in the installation PR. Never infer or silently default the source repository. If an existing lock, configured repository, or pin is inconsistent, report the exact audit state and do not perform an upgrade until source qualification succeeds.

This section is an installed consumer instruction. Follow it even when the canonical Gateway Skill is not loaded in the current conversation.

**Choose the execution path from the requested operation's meaning, not from the list of direct GitHub Connector actions.** A missing direct action for a privileged operation is a reason to use the central Gateway, not a reason to abandon the task or improvise a raw API/CLI mutation.

### Routing decision

1. Classify the requested action before checking tool availability:
   - Routine collaboration and ordinary reads (read files, inspect Issues/PRs, create/comment on Issues/PRs, apply an existing Issue label) may use the connected GitHub integration when supported and authorized.
   - Privileged repository administration (delete a branch/ref, change repository metadata/template flag, manage rulesets or milestones, manage Environments, dispatch an allowlisted workflow, or another operation in the Gateway catalog) must be evaluated against the central Gateway catalog first.
   - Repository-local inspect/test/build execution uses task-v1 only.
2. For a privileged operation, read `.github/agent-gateway.json`. Its `gateway_repository` is the operator-selected Gateway Issue Inbox. Do not infer it from the target owner, the current repository, a prior unrelated conversation, or the upstream author's repository. If it is null/missing/invalid, stop before any Inbox write and ask the operator for the exact `OWNER/REPOSITORY`; do not silently fall back to upstream.
3. Inspect the configured Gateway's live `docs/product/capabilities.md` and `gateway/api_contract.py`. If the exact operation is registered, continue through Gateway even when the active direct Connector does not expose a matching delete/admin action. Do not invent a direct tool name or report that the operation is impossible solely because the Connector lacks it.
4. Before creating an Issue, use the authenticated GitHub integration to read actual metadata and `visibility` for both the configured Gateway and exact target. A public Gateway may receive only a positively verified public target. For private/internal/unknown targets, do not disclose the target identifier, ref, SHA, or payload in a public Inbox. Use an authorized private Gateway if configured; otherwise stop with the precise privacy blocker. Never rely on post-submission redaction.
5. Confirm the target is included in the Gateway App installation, the current GitHub actor is trusted by that Gateway, and the App has the exact minimum permissions for the operation. Missing grants or unknown state fail closed; never broaden permissions or bypass target protections.
6. Create exactly one Issue in the configured Gateway repository using `gateway-request:v1`, the exact registered operation and parameters, and a unique request ID. Do not put credentials or actor identity in the body.
7. Read the same Issue until its `gateway-result:v1` comment contains the same request ID and a terminal result. A preview, dispatch, or queued workflow is not success. Do not create a duplicate request while the original outcome is pending or ambiguous.
8. Independently perform target read-back by reading the target resource after a mutation when supported. For workflow dispatch, correlate the exact target run and verify its terminal conclusion. Report the exact result and any remaining race/verification limitation.

If the exact operation is not in the live Gateway registry, state the missing capability precisely. Do not substitute a direct connector/API/CLI mutation unless the user explicitly authorizes that fallback or Gateway is ineligible and the operation is not required to pass through Gateway.

### Task-v1 is not the privileged Gateway

The installed target-local task-v1 workflow is limited to `inspect`, `test`, and `build`, with `contents: read` and no secrets. It cannot delete refs or perform repository administration. Never try to extend it for privileged operations.

The Gateway Issue Inbox is not a native ChatGPT tool or MCP endpoint. ChatGPT uses the authenticated GitHub integration to create/read Issues in the configured Gateway repository. If that integration cannot access the configured Inbox, report that exact transport blocker; do not claim the Gateway was invoked.
<!-- github-agent-gateway:required-operation-routing:end -->
