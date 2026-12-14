# Existing Repository Adoption Architecture

- **Status:** Accepted architecture; implementation tracked by [#149](https://github.com/mojtaba-arvin/github-repository-bootstrap/issues/149).
- **Decision date:** 2026-12-09
- **Related work:** [#151](https://github.com/mojtaba-arvin/github-repository-bootstrap/issues/151), [#152](https://github.com/mojtaba-arvin/github-repository-bootstrap/issues/152), [#153](https://github.com/mojtaba-arvin/github-repository-bootstrap/issues/153), [#154](https://github.com/mojtaba-arvin/github-repository-bootstrap/issues/154)

## Context

The existing Bootstrap lifecycle supports two capabilities: creating a new repository from the GitHub template and updating explicitly Bootstrap-managed paths in a destination that already has a valid schema-v2 manifest and the consumer update workflow. A repository created years ago, or built independently, has no safe first-adoption path. It cannot use the existing updater because that updater correctly requires a destination manifest and known ownership baseline.

The product need is to add Bootstrap capabilities to such repositories without recreating them, replacing their architecture, overwriting local conventions, or introducing a second long-term synchronization mechanism.

## Decision

Add a first-class **Adopt existing repository** operation. Adoption is a one-time enrollment and ownership-establishment process. After its PR is merged, all ongoing shared-file updates use the existing manifest-v2, immutable-source, PR-oriented template updater.

Adoption and synchronization are distinct operations with explicit routing:

1. No Bootstrap manifest: inventory and plan adoption.
2. Valid current manifest: use the existing template-update path; do not re-adopt.
3. Supported older Bootstrap manifest/snapshot: run an explicit registered migration, validate, then use the existing updater.
4. Unknown/future schema, incompatible component combination, or ambiguous ownership: fail closed with diagnostics.

## Operating model

### Inputs and immutable observation

- Resolve the destination repository identity, default branch, and one immutable destination base commit SHA.
- Require one full lowercase 40-character Bootstrap source commit SHA. Verify it belongs to the Bootstrap repository and is reachable from its default branch before reading source artifacts.
- Read source content only from that pinned source commit and destination content only from the resolved destination SHA.
- Inspect a bounded, documented set of relevant repository paths and metadata. Do not copy or enumerate application data, secrets, repository settings, or unrelated project content.
- Produce a deterministic machine-readable plan and readable summary. Preview is read-only and is the default operation.

### Ownership and conflict rules

Every path proposed by adoption receives an explicit destination ownership classification.

| Observed destination state | Adoption disposition |
|---|---|
| Source path absent in destination | Eligible additive creation as bootstrap-managed |
| Existing bytes and file mode exactly match pinned source | Eligible adoption into bootstrap-managed ownership |
| Existing destination file is project-specific or has different bytes | Preserve as repository-owned; do not replace |
| Existing owner-operated configuration or settings | owner-managed; never modify through file adoption |
| Existing path collides with a required Bootstrap artifact and cannot be safely extended | Blocking conflict with explicit resolution choices |
| Existing valid manifest | Route to sync/migration, not adoption |

A file is never considered Bootstrap-owned merely because its path matches a template path. Adoption must not silently take ownership of customized content. A local change to an already-managed file is a conflict, consistent with the existing updater.

AGENTS.md is repository-owned. If it is absent, the adoption PR creates an additive entry point. If it exists, the PR appends only the missing deterministic Bootstrap catalog pointer and a compact pointer to `.github/agent-capabilities.md` for the complete Gateway Required operation routing contract, each with separate markers. The complete routing contract lives only in `.github/agent-capabilities.md`; do not duplicate it in AGENTS.md. Existing content is preserved byte-for-byte; partial/conflicting markers, unsafe encoding, non-regular files, or unreadable content block the plan. If each complete block is already present, no change is needed. The file remains repository-owned after adoption and is never updated by the Bootstrap updater.

### Default adoption profile

The first supported profile is `standard-agent`. It adopts the public Skill catalog and packages, engineering policy contracts, Skill customization references, the read-only Task-v1 workflow/scripts, the shared template-update workflow, and the Gateway-owned installation bundle. It does not copy every file from the template repository.

The following template-creation and source-owner administration paths are explicitly excluded from the adopted baseline:

- `.github/workflows/initialize-template.yml`
- `scripts/github-repository-bootstrap/initialize-template-ci.sh`
- `scripts/github-repository-bootstrap/initialize_template.py`
- `scripts/github-repository-bootstrap/gateway_attestation.py`
- `scripts/check_trusted_actor_policy.py`

These paths are recorded as repository-owned in the generated destination manifest. This is an explicit opt-out: later template updates must not reinstall template-initialization machinery or owner-specific policy administration. The required Gateway component is part of the standard-agent adoption transaction. Bootstrap resolves `.github/agent-gateway.json` and `.github/agent-gateway-skill.json` at its pinned source commit, loads the canonical Gateway Skill from the exact locked Gateway commit, and delegates Gateway-specific source qualification and target bundle installation to that child Skill. The Gateway Skill itself is not copied into the destination; its source and version are pinned by the consumer lock. The Gateway child bundle is limited to `.github/agent-gateway.json`, `.github/agent-gateway-skill.json`, and `.github/agent-capabilities.md`; these remain `externally-managed`, so Bootstrap's updater cannot overwrite them. Bootstrap continues to own the shared agent policy, task workflow, and task scripts. This installs repository artifacts only; it does not install a GitHub App, grant permissions, enable Actions, provision credentials, or enroll trusted actors.

Task-v1 policy, workflow, and scripts are installed from Bootstrap's own pinned manifest. The Gateway child plan must not return these overlapping paths. The generated policy and manifest trusted-actor lists remain empty. Task-v1 cannot authorize any actor until a destination owner separately opts in through a reviewed change that updates the two allowlists together.

### Manifest seeding

Generate a schema-v2 manifest from the pinned Bootstrap contract plus observed destination state; never copy the source repository's manifest verbatim. The generated manifest must:

- Set repository identity and default branch to the destination.
- Record the exact Bootstrap source repository and commit used for adoption.
- Include only files actually proposed as Bootstrap-managed and record their SHA-256 digests and source paths.
- Mark destination-specific files as repository-owned and external settings/configuration as owner-managed only where their ownership is known.
- Initialize observed/applied state from the exact destination base and adoption plan; do not carry over source repository verification runs, trusted actor IDs, owner identity, or target-specific operational claims.
- Preserve the exact Gateway repository/ref and Skill lock resolved from the pinned Bootstrap source; install the Gateway-owned target bundle through the canonical Gateway child Skill; record those paths as `externally-managed`. Preserve the source manifest's non-secret `gateway` runtime contract verbatim in the destination manifest; clearing it would sever the pinned component/workflow contract. Keep trusted actors empty. Adoption never installs credentials or grants App access.
- Validate against the current manifest schema and component compatibility matrix before any write. The matrix pins Bootstrap exactly and defines the minimum supported Gateway development line; each consumer's exact Gateway commit is separately locked and GH-022 qualified.

Unknown ownership is not guessed. If a valid manifest cannot be produced without inventing target-specific values, adoption stops and reports the missing owner decision.

### Apply and review

Applying a ready plan creates one issue-linked destination branch and pull request. The operation must:

1. Re-read the destination default branch and verify it still equals the planned base SHA.
2. Create the tracking Issue and deterministic branch only after the complete plan passes validation.
3. Create one Git tree/commit containing the adoption snapshot, including the generated manifest and consumer update workflow.
4. Create the branch ref without force and open a PR against the observed default branch.
5. Read back the exact PR head, parent/base, manifest, and every changed file digest before reporting success.
6. On retry, reuse an Issue/branch/PR only when the exact plan, parent SHA, source SHA, and contents match. Never overwrite a divergent partial branch.

The adoption Apply transaction performs no default-branch writes, force pushes, ruleset bypass, direct merge, repository-setting/permission/secret changes, branch-protection changes, or weakening of destination checks. It does not enable per-PR Auto-merge as part of the transaction. After exact PR read-back, the invoking agent may enable Auto-merge on that PR only under the separate policy and only when all destination-required gates remain enforced.

### Bootstrap-to-sync handoff

The adoption PR installs the managed artifact set needed for subsequent Bootstrap maintenance. After the destination merges that PR, its owner or authorized agent uses the configured Gateway's `template_update_preview` with a new pinned Bootstrap SHA, then submits `template_update_apply` only from a READY Preview using its exact destination base SHA, plan digest, and idempotency key. For an existing PR, bind the same PR number, tracking Issue, head branch, and head SHA in both requests. The retired consumer-side template-update workflow is a read-only deprecation shim, not the update mechanism. The adoption engine is not used for later updates and does not become a second source of truth.

Because a legacy destination does not yet contain the consumer update workflow, it cannot dispatch that workflow before adoption. The initial adoption operation is therefore executed by an agent-side direct GitHub Connector adapter, the optional local CLI adapter, or a dedicated central Gateway capability. These are execution adapters over one versioned contract; none is a separate adoption planner. The direct Connector path does not require a destination clone. The Gateway capability must be registered and live-verified before it is advertised as available. See [the shared adoption execution contract](adoption-execution-contract.md).

### Migration

Manifest migration remains the responsibility of the existing ordered schema migration registry and compatibility contract. The supported v1-to-v2 remote migration is previewable and, when explicitly applied, creates an issue-linked PR that changes only bootstrap-manifest.json. It validates the legacy schema, destination identity, current component compatibility, and the trusted-actor allowlist against the existing agent policy; missing or inconsistent policy state fails closed. It clears old verification evidence because a schema migration is not fresh proof about the destination. After merge, subsequent shared-file updates use the Gateway Preview/Apply procedure described in [template maintenance](template-maintenance.md); do not dispatch the retired consumer-side workflow. Adoption must not create an alternate schema versioning system. Partial Bootstrap snapshots that cannot be mapped unambiguously to the current ownership model require an explicit migration or fail closed; unknown future schemas are never downgraded.

## Security and independence

- Use the authenticated maintainer's GitHub CLI identity and least privilege: destination Contents:write, Workflows:write, Issues:write, and Pull requests:write for apply; read-only permissions for preview.
- No destination PAT, Gateway secret, credential, or privileged identity is copied into repository content.
- Do not modify GitHub settings that are outside repository contents, including Actions permissions, secrets, variables, environments, App installations, collaborators, rulesets, and branch protection.
- Preserve stronger target-local governance and let the destination's own required checks and maintainers decide whether to merge.
- The destination remains independently buildable and operable if Bootstrap and Gateway are unavailable.

## Implementation boundaries

- Python standard library and the existing GitHub CLI/API patterns; no new mandatory dependency or hosted service.
- Reuse the current manifest schema, compatibility matrix, source pinning, Git tree/commit/ref mechanics, issue-linked PR rules, and exact-head verification where possible.
- Keep adoption inventory bounded and explicit. Do not introduce a fleet inventory, background drift polling, central database, or dashboard.
- A deterministic preview is a first-class operation and must be safe to run repeatedly.

## Verification

Conformance covers a minimal legacy repository, a customized repository with stronger governance, partial Bootstrap overlap, an already-adopted repository, and an ambiguous/conflicting repository. Tests prove deterministic planning, ownership preservation, manifest validity, idempotency, stale-head rejection, retry safety, and the handoff to the existing updater.

Fixtures and mocked GitHub responses do not prove live adoption. A live adoption claim requires an explicitly authorized destination, a reviewed PR, exact-head verification, and destination read-back.

## Consequences

Existing repositories can gain shared Bootstrap capabilities without being recreated. The cost is an explicit one-time adoption PR and manual resolution of genuine collisions. This is intentional: preserving destination ownership and governance is more important than forcing uniformity.

## Execution adapter contract

The canonical request/result contract is versioned independently from any transport. [Adoption execution contract v1](adoption-execution-contract.md) defines Preview, Apply, plan digest, idempotency, result statuses, Connector sequencing, Gateway security requirements, and conformance. The JSON Schema is [schemas/adoption-execution-v1.schema.json](../../schemas/adoption-execution-v1.schema.json).

The direct GitHub Connector is an agent-side adapter: the agent performs supported reads and Git data/Issue/PR operations under its connected identity. Gateway is a dedicated registered capability using the existing Gateway Protocol v1 Issue Inbox; it is not implemented by chaining arbitrary generic REST/GraphQL requests. The agent adapter must combine the Bootstrap plan and Gateway child plan into one canonical digest and preserve the same issue-linked branch/one-commit/PR and read-back invariants. CLI remains optional and Bootstrap-only until composite parity is implemented. Central Gateway API adoption remains optional and must not use a public Inbox unless both Gateway and target visibility are independently verified and the target is public.

## Required Gateway dependency

Gateway is a first-class child dependency of the standard-agent Bootstrap install/adoption path, not an optional manual follow-up. The Bootstrap source's `.github/agent-gateway.json` and `.github/agent-gateway-skill.json` are the authoritative locator/ref and lock. The agent validates the complete Gateway operator config and Skill lock, then submits GH-022 `gateway.instance.qualify` through the configured Gateway Inbox for the exact target with `contents:read` as the minimum permission. It requires `GATEWAY_INSTANCE_QUALIFIED` and verifies the returned immutable Gateway ID/SHA/Skill version, App ID, target ID, installation ID, and permission map. Only then does it fetch the canonical Gateway Skill and `VERSION` from that exact immutable commit, verify equality, and invoke the Skill's `BOOTSTRAP_CHILD` procedure as part of the same Preview and adoption PR. The Skill remains canonical in the Gateway repository and is never vendored into Bootstrap or the consumer. Gateway-owned target files are externally managed and excluded from Bootstrap overwrite/update ownership.

The GH-022 qualification result proves that the configured Gateway App installation and requested minimum permission subset were available for the exact target at qualification time. The adoption PR proves only that the repository files and source lock were prepared. It does not prove that Actions are enabled or that permissions remain unchanged after qualification; those remain operational prerequisites and must not be represented as installed by the file PR.

## Explicit non-goals

- A dedicated central Gateway API adoption operation; GH-022 is qualification only, while the required Gateway child Skill is invoked by the Bootstrap agent adapter.
- Fleet management, continuous monitoring, automatic rollout, hosted control plane, dashboard, or database.
- Automatic rewriting of existing project files or repository settings.
- Generic reset-to-template, destructive conflict resolution, or automatic ownership transfer.
- Adding a new Gateway protocol.

## Supersession

This decision extends [the template maintenance architecture](template-maintenance.md); it does not supersede it. The existing updater remains canonical for every post-adoption update.