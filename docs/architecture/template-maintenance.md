# Template maintenance architecture

**Status:** Accepted decision  
**Decision date:** 2026-12-09  
**Parent:** [Program issue #19](https://github.com/mojtaba-arvin/github-repository-bootstrap/issues/19)

## Decision

This repository is a reusable GitHub repository template with a safe, explicit path for maintaining shared template-owned files. It is **not** a general-purpose repository lifecycle manager, fleet control plane, or hosted service.

The engineering goal is that many independent repositories can adopt the template and later receive deliberate shared improvements without requiring a redesign, silent overwrites, weaker governance, or new mandatory infrastructure.

## Context

A template is copied once, but its shared baseline can become stale. A one-time initializer is not enough for long-term maintenance. At the same time, a central fleet manager would introduce operational dependencies and complexity that are not required to solve the actual problem.

The repository has Gateway-backed initialization, manifest schema v2, explicit path ownership, immutable observation, deterministic audit/plan, and local create-only materialization. The shared baseline updater implements the reviewable update path, and an adopting-repository Workflow exposes it to agents through the existing Gateway workflow-dispatch capability without adding a hosted service. Versioned public engineering policies—including the Issue Lifecycle Policy—and reusable Agent Skills are maintained here as canonical Bootstrap-managed artifacts. Downstream orchestration procedures consume these public contracts and must not fork their maintenance logic.

## Boundaries and responsibilities

| Part | Responsibility | Explicit boundary |
|---|---|---|
| Repository Bootstrap | Template files, initialization, manifest, ownership, compatibility, public policy and Agent Skill sources, audit, update planning, and proposing shared changes | Does not own application behavior, project files, or destination administration |
| GitHub Agent Gateway | Optional, allowlisted orchestration and identity/permission verification; dispatches the adopting repository's bounded template-update Workflow | Not a runtime dependency; no arbitrary shell, destination secrets, or general repository administration |
| Adopting repository | Owns its code, docs, configuration, CI, settings, credentials, and final merge decisions | Remains independently usable if the template or Gateway is unavailable |

The destination repository must not need a live connection to this template to build or run its own application. Shared source revisions are inputs to explicit update operations only.

## Ownership contract

Every path is classified in the destination manifest:

- **bootstrap-managed:** eligible for a proposed shared update after source pin, compatibility, digest, and destination checks.
- **repository-owned:** owned by the adopting project; never automatically replaced.
- **owner-managed:** maintained by the destination owner or through separately authorized administration; never modified by template-file synchronization.
- **externally-managed:** owned by an independently versioned component such as Gateway; recorded for visibility only and never created, replaced, deleted, or normalized by Bootstrap.

The updater's write allowlist remains exactly `owner == bootstrap-managed`. External component paths may be absent, modified, or present at a consumer; all are outside Bootstrap's update surface. See [independent component ownership](component-ownership.md).

A file being present in the template does not by itself grant permission to overwrite it. Ownership must be explicit. A modified bootstrap-managed file is a conflict by default, not consent to discard local changes.

## Shared update contract

The intended update flow is:

1. Select an immutable Bootstrap source revision and validate its compatibility with the destination manifest.
2. Observe the destination at one resolved commit SHA.
3. Compare only explicitly bootstrap-managed paths and produce a deterministic plan.
4. Treat unchanged files as no-ops, clean managed files as eligible updates, missing managed files as eligible additions, and local drift as a blocking conflict.
5. Apply only the reviewed plan on a destination branch and open a pull request.
6. Let the destination's own required checks and maintainers decide whether to merge.
7. Read back the exact resulting head and verify expected content digests before reporting success.

The Apply transaction does not write directly to the destination default branch, bypass branch protection, force-push, resolve conflicts by discarding user changes, directly merge, or enable per-PR Auto-merge. After exact PR read-back, the invoking agent may enable Auto-merge on that exact PR under the separate Auto-merge policy, provided every destination-required gate remains enforced. If safe PR creation or exact-head verification is unavailable, the operation must stop with a deterministic plan and actionable diagnostics.

Implemented by `scripts/github-repository-bootstrap/template_update.py`: the updater reads the destination manifest and managed files at one immutable default-branch SHA, reads source files at one exact Bootstrap commit, plans all changes before mutation, and creates a single Git tree/commit on a dedicated issue-linked branch. It updates the destination manifest digests and records `applied_state.source_repository`, `applied_state.source_commit`, and `applied_state.destination_base_sha` in that same commit, opens a PR, and verifies the exact PR head and every changed file by read-back. The Gateway-owned adapter checks out the immutable Bootstrap source commit approved by GH-021 and invokes `template_update_contract.py` with the exact target-scoped App-backed GitHub API client plus the verified read-only Gateway Child result. Bootstrap never mints credentials or reads an implicit token. The local `apply` command remains create-only and local; it is not the remote update mechanism.


## Operating the updater

For agent-driven updates, submit GH-021 `bootstrap.adoption` with `operation=template_update_preview` and the Gateway-approved immutable Bootstrap source SHA. Continue only from a READY, read-only Preview. Submit a separate request with `operation=template_update_apply`, the exact destination base SHA, plan digest, and deterministic `idempotency_key` returned by Preview. Do not generate or substitute the key. For an existing-PR update, include the same exact `existing_pr` binding in both requests: `pull_request_number`, `tracking_issue_number`, `head_branch`, and `head_sha`. The plan digest and idempotency key bind this context. The protected Gateway workflow correlates both requests and re-runs the planner before any Apply write.

The Gateway validates the exact target App installation and mints two distinct tokens: a target-scoped parent token for the operation and a read-only token for Gateway Child qualification. New-PR Preview uses Contents:read only; existing-PR Preview also uses Issues:read and Pull requests:read. New-PR Apply uses Contents:write, Workflows:write, Issues:write, and Pull requests:write; existing-PR Apply uses Contents:write, Workflows:write, Issues:read, and Pull requests:read. Apply does not dispatch a target-local workflow or use destination GITHUB_TOKEN. Destination reads use bounded GraphQL queries for repository metadata, exact refs/commits, the manifest and requested managed paths, and targeted Issue/PR lookups. Issue and PR creation use GraphQL mutations. Git Database REST writes are narrowly retained for blob/tree/commit/ref creation because GraphQL file-change mutations do not expose Git file modes; preserving executable bits is part of the update contract. This is an explicit, reviewed implementation exception, not permission for generic REST reads or arbitrary API calls. Gateway injects trusted actor commit identity; Bootstrap receives only the API client and identity data. No PAT, App private key, JWT, target-local token, cross-repository token access, local destination clone, or third-party Python package is required. The old target-local workflow is a read-only deprecation shim.

The local maintainer alternative remains `make template-update TARGET_REPOSITORY=OWNER/REPOSITORY SOURCE_SHA=FULL_SHA` or direct Python invocation from a Bootstrap checkout. The checkout's `HEAD` must equal the supplied `SOURCE_SHA`; the updater verifies the origin, exact HEAD, and ancestry before reading it. That local identity needs source read access and destination Contents:write, Workflows:write, Issues:write, and Pull requests:write.

Planning is all-or-nothing. For a tracked path, current content equal to the old manifest digest permits replacement; content already equal to the new source digest is a no-op; any third digest is a conflict. New managed paths are created only when absent, or adopted when already byte-for-byte identical to source. Existing untracked content is never overwritten. Source paths removed from the managed set are not deleted automatically and block the update for explicit review.

The updater creates a destination tracking Issue because this template's branch policy requires an open linked Issue. The deterministic branch name includes that Issue number and source SHA. On retry, an existing branch is reused only if its first parent is the exact current destination base and its content matches the plan; an existing PR is reused only after the same checks. A partial branch with different content is never force-updated. The default branch is rechecked before branch creation and PR creation. A race after the final check can still make a PR require an update/re-run; the destination branch is never written directly.

## Compatibility and migration

- Manifest schema v2 is the current destination contract. Schema v1 is accepted only as migration input through the explicit v1-to-v2 migration.
- The component compatibility matrix must agree with the manifest's schema version and Gateway protocol/task contracts. CI rejects inconsistent declarations.
- Shared update inputs resolve to immutable commits before reading source files. A branch name may help discover a candidate but is not an immutable execution input.
- Unknown future manifest versions and unsupported component combinations fail closed before mutation.
- Bootstrap and Gateway have independent version lifecycles; their versions are not assumed to move together.

## Security and governance

- Preserve existing protections and require the destination's own PR gate.
- Use least-privilege GitHub permissions and validate destination identity, actor authorization, source revision, target SHA, and PR linkage.
- Keep secrets in the destination's own protected settings; never copy credentials into template files or task payloads.
- Gateway initialization and Gateway-dispatched template updates are optional orchestration, not runtime requirements for normal repository operation.
- No direct default-branch writes, force pushes, ruleset bypasses, approval inflation, or weakening of tests.

## Verification strategy

Use the existing standard-library test suite and PR gate. Keep conformance deliberately small and representative:

1. Clean/minimal destination.
2. Customized destination with stronger governance and repository-owned files.
3. Destination with local changes to a bootstrap-managed file.

Tests must prove ownership preservation, deterministic planning, conflict behavior, idempotency, and exact-head checks where applicable. Live multi-repository support claims require actual owner-authorized destination evidence; fixtures alone do not prove live adoption.

## Explicit non-goals

- Central fleet inventory, dashboard, or continuous drift polling.
- A hosted control plane, database, queue, or mandatory paid service.
- Automatic updates pushed to every adopter.
- Forced uniform versions or silent synchronization.
- Generic rollback of application code or repository-owned settings.
- Arbitrary conflict resolution or destructive "reset to template" behavior.
- A broad test fleet or speculative compatibility matrix for every conceivable repository.

## Consequences

The design stays understandable and GitHub-native. Adopters retain control over review and merge policy; they may opt into GitHub Auto-merge only after the exact PR is verified and all required protections remain active. Conflicts still require human judgment. That is intentional: independent ownership is more valuable than unattended uniformity.

## Supersession

This document supersedes the former [Repository Engineering Lifecycle Manager architecture](repository-engineering-lifecycle.md), whose E1–E8 scope was broader than the product need. The old path remains as a short historical pointer; active requirements are maintained in [#19](https://github.com/mojtaba-arvin/github-repository-bootstrap/issues/19), [#107](https://github.com/mojtaba-arvin/github-repository-bootstrap/issues/107), and [#108](https://github.com/mojtaba-arvin/github-repository-bootstrap/issues/108).


## Consumer-owned Skill extensions

Bootstrap-managed Skill files are not consumer customization points. Consumers specialize a Skill through the repository-owned `agent-customizations/skills/<skill-id>.md` extension layer. These paths are intentionally excluded from `bootstrap-managed` entries in the manifest, so the updater never replaces them. The canonical Skill reads the extension as additive context; it cannot weaken canonical safety, authorization, evidence, or stronger target-local governance. See [the customization contract](skill-customization.md). A reusable improvement is proposed upstream in Bootstrap; a target-only specialization stays in the consumer extension.


## Pending Work and Auto-merge

This architecture defines how shared Bootstrap files are distributed. Runtime Pending Work semantics, state-Issue recovery, event triggers, agent preflight, and repository/per-PR Auto-merge behavior have one cross-cutting authority: [Pending Work Recovery and Auto-merge Lifecycle](pending-work-recovery.md). This document does not restate that operational contract.
