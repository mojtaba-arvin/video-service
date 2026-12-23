# Repository agent guide

## Mandatory full operating guide

Before planning, editing, testing, reviewing, creating branches or PRs, or merging, read [the complete repository agent operating guide](AGENTS.full.md). It preserves the former root `AGENTS.md` guidance in full and remains authoritative for repository-specific engineering, security, GitHub, CI, review, attribution, and merge procedures. This root file is a compact entry point, not a replacement for that policy.

## Product reality

**Anti-misinterpretation rule:** The separate greenfield Analysis Engine does not remove provider work. This repository MUST implement Issue #613 — the versioned gRPC Transcode Provider contract and adapter — in active Milestone M2. The Engine calls this provider only through that contract; no direct Celery/FFmpeg/database/queue access is allowed. #617 is machine-generated Bootstrap state and is not evidence that #613 is unnecessary. Read [Engineering Decision Document v2](docs/architecture/video-intelligence-infrastructure-v2.md) before any architecture, backlog, or dependency decision.

This repository is the independently operated VOD and Transcode Provider for the separate greenfield Video Intelligence Analysis Engine. Its implemented provider baseline includes gRPC, Celery, Redis/RabbitMQ, FFmpeg/FFprobe, S3-compatible storage, PostgreSQL-backed Job/Workflow/Stage/Attempt/Artifact/Event state, transactional outbox and recovery primitives, incremental ingestion, cancellation, and typed MCP operations. These repository capabilities are evidenced in merged code/tests and summarized in [the verified provider current state](docs/architecture/current-state.md); they do not imply production activation. Durable dispatch/admission, deployed identity and secret cutover, reapers, cgroup delegation, hard disk quotas, and production alert/rollback acceptance remain gated or disabled. Cost/codec economics, real edge acceptance, and player/CDN QoE integrations remain separate provider roadmap work. The greenfield Engine's Temporal/three-queue/GPU/model/embedding/vector architecture belongs to the separate system and is defined only by [the canonical Video Intelligence architecture](docs/architecture/video-intelligence-infrastructure.md).

Inspect current code and tests before changing behavior. Treat `docs/architecture/current-state.md` as a dated review, not a substitute for implementation evidence.

## Non-negotiable engineering invariants

- Preserve existing VOD behavior unless a tested change intentionally replaces it.
- Keep behavior, tests, documentation, and owning Issue acceptance status in the same increment.
- Never report success until expected artifacts are validated and publication is safe.
- Redis TTL keys and broker messages are not authoritative durable workflow state.
- Treat media, metadata, paths, webhook URLs, storage references, and callbacks as untrusted input.
- Use subprocess argument arrays; supervise process trees and bound time, memory, disk, and concurrency.
- Never expose arbitrary shell, FFmpeg command lines/filter graphs, filesystem paths, or unrestricted URL fetching as agent tools.
- Keep provider details behind replaceable adapters. Do not add distributed infrastructure without workload evidence and an ADR.
- Do not claim cost, latency, quality, throughput, availability, or reliability gains without reproducible measurements and raw evidence.
- Never commit generated video binaries, secrets, production URLs, customer media, or copyrighted sample media without redistribution rights.
- Reliability and observability are release requirements. Define crash, duplicate, timeout, cancellation, dependency-outage, durable-state, telemetry, security/redaction, test, recovery, and rollback behavior.
- Design for at-least-once delivery and idempotent effects; never claim exactly-once delivery.
- Preserve stable Job/Workflow/Stage/Attempt/Artifact IDs and correlation context.
- Metrics must have bounded cardinality. Unknown measurements remain unknown, not zero.
- A skipped required CI check is not a pass. Do not activate replay/dispatch paths without verified durable plan coverage and idempotent side effects.

## Canonical engineering policy

Read the detailed guide above and the applicable canonical references before the corresponding work:

- `docs/engineering/reliability-observability-standard.md` and the accepted reliability/observability ADRs.
- `docs/engineering/agent-engineering-standard.md` for roles, lifecycle, handoffs, ownership, validation, and agent capability boundaries.
- `COMMIT_IDENTITY.md` and `docs/commit-message-policy.md` before authoring commits or PR titles.
- `docs/engineering/issue-title-convention.md` and `docs/engineering/branch-naming.md` before creating Issues or branches.
- Issue titles must follow the literal grammar `<type>(<scope>): <description>`; the linked issue-title policy is canonical.
- Relevant architecture decisions under `docs/decisions/`; for authentication, tenant ownership, callbacks, or secrets, read the applicable security/identity decisions.
- Relevant procedural guides under `.agents/skills/`; skills are guidance, not evidence that a platform capability exists.

## Verification entry point

Install test dependencies and FFmpeg/FFprobe, then run the repository regression suite:

```sh
python -m pip install -r requirements-test-py39.txt
python video-streaming/tests/fixtures/synthetic-vod-v1/generate.py --output-dir /tmp/synthetic-vod-v1
PYTHONPATH=video-streaming python -m unittest discover -s video-streaming/tests -v
```

The legacy Python 3.9 job is a backward-compatibility check, not a security-supported runtime target. The Python 3.12 regression job does not prove full service/runtime dependency compatibility.

## GitHub and agent operation boundaries

- Follow the complete operating guide for Issue/PR lifecycle, branch naming, commit identity, conflict resolution, CI, review, and protected-branch merge requirements.
- Use the connected GitHub integration for routine collaboration when supported.
- Use the configured central Gateway for registered privileged operations; do not substitute a direct connector action for an explicitly requested Gateway operation.
- Use target-local task-v1 only for its fixed `inspect`, `test`, and `build` tasks with read-only permissions. Never use task-v1 for privileged mutations.
- Preserve repository-owned instructions and customizations during Bootstrap adoption. Shared capabilities arrive through reviewed PRs; never overwrite local policy or claim runtime activation without live evidence.

<!-- github-repository-bootstrap:skill-catalog:start -->
## Bootstrap Agent Skills

The public Bootstrap Agent Skills catalog is at `.agents/skills/README.md`. Load only Skills whose explicit triggers match the current task. This catalog is additive guidance: repository-local instructions, security requirements, privacy rules, and stronger governance always take precedence. Shared Bootstrap updates arrive through reviewed pull requests; never overwrite local customizations.
<!-- github-repository-bootstrap:skill-catalog:end -->

<!-- github-agent-gateway:required-operation-routing:start -->
## Required operation routing

Follow the complete, canonical Gateway routing and privacy contract in [`.github/agent-capabilities.md`](.github/agent-capabilities.md). Resolve and qualify the Gateway Skill only through the installed consumer config and immutable lock before any privileged operation. Ordinary supported collaboration may use the connected GitHub integration; privileged operations must use the exact registered Gateway capability. Never bypass protections, disclose private target data to a public Inbox, or substitute raw API/CLI mutations.
<!-- github-agent-gateway:required-operation-routing:end -->
