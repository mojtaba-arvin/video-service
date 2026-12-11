# Repository agent guide

## Mandatory full operating guide

Before planning, editing, testing, reviewing, creating branches or PRs, or merging, read [the complete repository agent operating guide](AGENTS.full.md). It preserves the former root `AGENTS.md` guidance in full and remains authoritative for repository-specific engineering, security, GitHub, CI, review, attribution, and merge procedures. This root file is a compact entry point, not a replacement for that policy.

## Product reality

This repository incrementally modernizes a legacy asynchronous VOD service. The implemented baseline uses gRPC, Celery, Redis, S3-compatible storage, FFmpeg, and FFprobe. Durable orchestration, typed agent operations/MCP, cost attribution, optional edge execution, and playback QoE are target capabilities—not implemented features unless code and tests prove otherwise.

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
