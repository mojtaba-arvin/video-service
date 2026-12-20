# GitHub Agent Gateway capabilities

This repository implements the self-hosted GitHub Agent Gateway. The current public execution surface is the Gateway Issue Inbox, backed by GitHub Actions and the operation registry in `gateway/api_contract.py`.

## Current execution model

- Request transport: one Issue in the operator's Gateway fork, using the `gateway-request:v1` marker and `schemas/gateway-request-v1.schema.json`.
- Authentication: actor identity is derived from the GitHub Issue event and checked against the fork-local trusted actor allowlist.
- Target authorization: the Gateway verifies the exact target repository is included in the operator's GitHub App installation.
- Credential handling: a short-lived installation token is minted for one target repository and the minimum permissions required by the registered operation.
- Execution: only registered REST and bounded GraphQL operations are accepted; no arbitrary URL, host, shell command, or unrestricted GraphQL is exposed.
- Results: the request Issue receives a sanitized result and exact workflow correlation. A preview or dispatch is not operation success.

## Capability source of truth

- Human-readable status: `docs/product/capabilities.md`.
- Machine-readable capability contract: `docs/reference/gateway/github-app-capabilities.json`.
- Exact API and parameter registry: `gateway/api_contract.py`.
- Endpoint-level status and official API references: `docs/reference/gateway/github-api-endpoint-catalog.json`.

A capability is not generally available merely because code exists. Check its evidence status, required App permission, target installation scope, and owner/organization scope before claiming support.

## GH-005 guarded branch deletion

The registered `rest.refs.delete` operation uses the configured central Gateway Issue Inbox; it is not available through the ordinary GitHub connector mutation surface.

- **Minimum App permissions:** `contents:write`, `administration:read`, `pull_requests:read`, `issues:read`, and `actions:read` on the exact target repository installation.
- **Required request parameters:** `ref` under `heads/`, exact `expected_sha`, exact `expected_default_branch_sha`, `lifecycle_disposition` (`DELETE` or explicit `DISCARD`), and `lifecycle_evidence` identifying the reviewed ref, full SHA, and terminal disposition.
- **Optional parameters:** `confirm_no_linked_issue_work`, `archive_tag` with `expected_archive_tag_sha`, `confirm_unique_content_discard`, replacement-PR evidence (`replacement_pr_number`, and for an open replacement also `replacement_pr_branch` and `replacement_pr_head_sha`), or the exact batch-authorization tuple (`batch_authorization_issue_number`, `batch_authorization_sha256`, and `batch_authorization_default_branch`). Include only fields required by the pinned Gateway contract and the evidence path actually used; never combine archive proof with `DISCARD`.
- **Owner standing authorization:** for a personal-owner target covered by the configured Gateway's live owner-standing branch-lifecycle policy, the authenticated owner authorization and the policy's non-atomic-race acknowledgement are verified by Gateway. Do not invent batch-authorization fields or ask for repeated per-branch acknowledgements in that covered scope. The queue/result must expose the exact owner-policy evidence. Outside that verified scope, use only the authorization mechanism required by the pinned contract.
- **Unique-content handling:** use `DELETE` when no unique tree content remains to preserve, or when an exact merged replacement PR proves every branch-specific changed path has identical type, mode, and blob SHA on the default branch. An open replacement PR is a transfer, not a merge, and must be named with its exact branch and head SHA. Use `DISCARD` only when unique content has been reviewed and explicitly determined unwanted, with `confirm_unique_content_discard: true`; never infer discardability from age, inactivity, or merge state. Archive only when the user explicitly requires recoverability and the material cannot reasonably be integrated into a PR or durable project record.
- **Preflight and result:** Gateway checks the exact target/default-branch SHAs, default/protected status, active rulesets, open PR references, linked Issue work, and active workflows. It compares the complete branch tree against the exact default tree, reports preserved/transferred/discarded paths separately, and verifies the exact ref is absent after deletion. Require terminal `gateway-result:v1` plus independent target read-back; Issue creation, queue admission, Preview, and workflow dispatch are not deletion success.
- **Race limitation:** GitHub's delete-ref endpoint has no atomic compare-and-delete. `expected_sha` and `expected_default_branch_sha` are preflight guards only (`atomic_sha_guard=false`); a race window remains between preflight and deletion. Never weaken protections or substitute raw REST/GraphQL/CLI deletion.

## Security boundary

- The operator owns the GitHub App, App ID, private key, and trusted actor allowlist.
- Target repositories never receive the Gateway private key, JWT, installation token, or project PAT.
- Repository operations use repository-scoped installation tokens; organization-owned Projects v2 additionally requires an explicit Organization Projects permission grant.
- GitHub repository rules, branch protections, organization policies, and target-owned workflow controls remain authoritative.
- Missing permissions are denied; Gateway never retries by broadening permissions.

## Verification

Run the repository test suite with Python 3.12+:

```bash
python3 -m unittest discover -s tests -v
```

Live acceptance evidence is recorded in the machine-readable capability contract. Evidence from the upstream operator's App does not configure or verify a new fork.


## Bootstrap adoption (GH-021)

- **Operation:** `bootstrap.adoption` over Gateway Protocol v1.
- **Pinned source:** the canonical Bootstrap implementation is checked out from the fixed public repository at immutable commit `920bc03e92feb555c362bfd939f6cfa516058708` (Bootstrap VERSION `0.1.0-dev.9`); Gateway control-plane VERSION is `0.1.0-dev.27`; callers cannot select another revision. Existing schema-v2 adopters route through the ownership-aware composite Template Update contract; targets without a manifest retain initial adoption.
- **Preview parameters:** exactly `contract_version=1`, `operation=preview`, `source_commit=920bc03e92feb555c362bfd939f6cfa516058708`, and `profile=standard-agent`; read-only with `contents:read`, `issues:read`, and `pull_requests:read`.
- **Apply parameters:** the same contract/source/profile fields with `operation=apply`, plus the exact Preview `destination_base_sha`, Bootstrap's `composite_plan_digest` as `plan_digest`, and a unique `idempotency_key`. The protected workflow requests `contents:write`, `workflows:write`, `issues:write`, and `pull_requests:write` for the exact target; token minting fails if the installation does not grant the requested subset.
- **App identity:** `GATEWAY_APP_ID` and `GATEWAY_APP_PRIVATE_KEY` are consumed only by the protected GitHub App token action, which creates the short-lived JWT and target-scoped Installation Token. GH-022 verifies the App ID, installation ID, exact target repository ID/scope, and the operation-specific minimum permissions before Bootstrap Preview/Apply.
- **Child execution:** Gateway reads the three `bootstrap_child_files` from the exact Gateway commit pinned by Bootstrap, validates the manifest/tree/modes and source digests, builds the Gateway `BOOTSTRAP_CHILD v1` plan, then adapts it to the pinned Bootstrap adoption input schema. The child is read-only and declares all execution flags false.
- **Target writes:** the Gateway `BOOTSTRAP_CHILD v1` CLI is read-only and returns the verified three-file plan. Bootstrap's parent validates that result, then creates the tracking Issue, adoption commit/ref/branch, and PR using the exact target-scoped App Installation Token with `GH_TOKEN == GH_APP_TOKEN`. The workflow token is used only for Gateway Inbox/audit work and Gateway-source reads. The result carries the real child validation and Bootstrap composite digest; no `NOT_RUN` fallback is accepted.
- **Safety:** actor comes from the authenticated Gateway Issue event; Apply is serialized per target, replay-checked, stale-base guarded, PR-only, and read-back verified. Private keys, JWTs, and Installation Tokens never enter destination files, result payloads, logs, or artifacts.
- **Acceptance:** exact-head CI and live App-backed Preview/Apply against a non-template destination remain required before claiming end-to-end acceptance.


### Existing schema-v2 adopters — Gateway-owned Template Update

The same registered `bootstrap.adoption` operation has a separate, explicitly versioned existing-adopter mode. It does not reuse the legacy adoption engine or dispatch a target-local workflow.

- **Pinned source:** `mojtaba-arvin/github-repository-bootstrap` at immutable commit `09a0bc5f89fe85f289c4dc4fbc164eaeff1968e8` (Bootstrap VERSION `0.1.0-dev.11`). The legacy adoption pin above remains unchanged.
- **Preview:** `contract_version=1`, `operation=template_update_preview`, and the exact pinned `source_commit`; existing adopters require `contents:read`. If `existing_pr` is supplied, Preview also requires `issues:read` and `pull_requests:read` and binds the exact open PR, tracking Issue, head branch, and head SHA. Preview returns the composite plan digest, exact destination base SHA, changed path set, merge-base evidence, and payload-bound idempotency key; it must report `no_writes=true` and `writes_performed=false`.
- **Apply:** `contract_version=1`, `operation=template_update_apply`, the same source SHA, and the exact Preview `destination_base_sha`, `plan_digest`, and `idempotency_key`. Existing-adopter updates require `contents:write`, `issues:write`, and `pull_requests:write`. If `existing_pr` is supplied, the minimum is `contents:write`, `issues:read`, and `pull_requests:read`: update the same PR branch with a non-force fast-forward merge commit, never create a new Issue/branch/PR, and never write the default branch. Template Update does not request `workflows:write`.
- **Execution:** the protected Gateway workflow mints the exact target-scoped write token and a separate read-only Gateway Child token from the same App installation. The adapter rebuilds the Child result and Preview before Apply, rejects stale base/digest/key, injects only the trusted actor-map commit identity, then invokes Bootstrap's `template_update_contract.py` through the caller-injected App-backed client.
- **Writes and verification:** Bootstrap creates/reuses one tracking Issue, branch, and PR; it never writes the default branch or auto-merges. Read-back verifies the PR head, exact changed paths, Git blob type/mode, and content digests. Ambiguous post-write failures are returned as `PARTIAL` and require reconciliation; they are never reported as success.
- **Credential boundary:** no destination-local `github.token`, `GITHUB_TOKEN`, PAT, or target workflow is used for Template Update writes. The Gateway App owns token minting; Bootstrap remains credential-agnostic.
- **Acceptance:** contract/adapter tests and exact-head CI are required; live acceptance on the named consumer is separate and remains pending until Preview, Apply, PR CI, and Manifest read-back all pass.

## Bootstrap self-adoption (GH-021)

- **Target:** the canonical `mojtaba-arvin/github-repository-bootstrap` repository only.
- **Engine/source release:** `source_commit` must equal the Gateway-approved immutable Bootstrap self-adoption source commit (`BOOTSTRAP_SELF_ADOPTION_SOURCE_COMMIT`, immutable commit `00a267317b9a5c93e191de7b890c27ceca80ac5a` (Bootstrap VERSION `0.1.0-dev.11`)) and resolve to the published GitHub Release whose API metadata reports `immutable: true`; its tag must resolve to the same full commit SHA. The legacy `bootstrap.adoption` source pin remains separate.
- **Candidate:** `candidate_commit` is a distinct full SHA descended from the source release; it must have been created after the release publication timestamp. Gateway checks ancestry and creates a detached candidate worktree.
- **Preview:** read-only; returns a deterministic `plan_digest` bound to the release tag/SHA, candidate SHA, exact destination base SHA, and exact updated manifest bytes.
- **Apply:** requires the exact Preview `destination_base_sha`, `plan_digest`, and unique `idempotency_key`. It recomputes the plan and fails closed on any mismatch.
- **Write set:** `bootstrap-manifest.json` only. Managed file contents, modes, and ownership classifications are preserved. Destination base must equal the released source SHA; a newer destination is never downgraded.
- **Permissions:** Preview requests `contents:read`; Apply requests only `contents:write`, `issues:write`, and `pull_requests:write` for the exact target repository.
- **Execution:** Gateway injects its target-scoped App HTTP client into the pinned Bootstrap engine. Apply supplies commit author/committer metadata only from the trusted actor map. No destination workflow token, user PAT, or implicit CLI identity is used.

## Gateway instance qualification (GH-022)

- **Operation:** `gateway.instance.qualify` over Gateway Protocol v1.
- **Parameters:** the complete operator-selected `instance_config` object and an explicit `required_permissions` map. No tokens, private keys, installation IDs, or arbitrary URLs are accepted.
- **Read boundary:** the Gateway workflow token reads the selected Gateway repository by numeric ID, verifies the explicit locator resolves to the same ID, and reads the pinned commit, `VERSION`, and canonical Skill. The exact-target App token reads target metadata and its repository scope through `GET /installation/repositories`; App ID and installation ID are taken from the protected token-mint action outputs. Successful token creation with the requested permission subset is the grant evidence. Do not call JWT-only `GET /installation` with an installation token.
- **Result:** structured `GATEWAY_INSTANCE_QUALIFIED` or stable `GATEWAY_*` failure code/stage. A failed qualification is never converted to success.
- **Safety:** GET-only; no Issue, branch, commit, PR, workflow dispatch, or merge. Existing public-Inbox visibility preflight remains authoritative and rejects private/internal/unknown targets.
- **Acceptance:** live App-backed qualification verified against `mojtaba-arvin/github-repository-bootstrap` on Gateway main SHA `4a29ccc77d1ad29a9abbfc05d7724689924f3400`; target ID `1486049318`, App ID `6081322`, Installation ID `189590100`, `contents:read`, and attestation digest `b5c5d54d571279976db345b17a8b8b8420e9ef7dc3588a2bd5f311b3b1ed5f8c` were recorded in [Issue #869](https://github.com/mojtaba-arvin/github-agent-gateway/issues/869) and [Apply run](https://github.com/mojtaba-arvin/github-agent-gateway/actions/runs/48322766577). GH-021 integration acceptance remains pending exact-head checks and live App-backed Preview/Apply.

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


### GH-022 — Gateway instance qualification

- **Operation:** `gateway.instance.qualify` over Gateway Protocol v1.
- **Purpose:** qualify the operator-selected Gateway repository, immutable commit and Skill version, exact target repository, and the target's App installation before a Bootstrap parent consumes Gateway-owned files or performs a later operation.
- **Parameters:** the complete non-secret `instance_config` from `schemas/gateway-instance-config-v1.schema.json` plus an explicit `required_permissions` map. The numeric App ID is identity metadata, not a credential. Never include a token, private key, JWT, installation ID, or actor identity in the request.
- **Verification:** the protected Gateway workflow uses its read-only token for Gateway source reads and its exact-target App installation token for target metadata and `GET /installation/repositories`. The App ID and installation ID come from the protected token-mint action outputs. The operation never calls JWT-only `GET /installation` with an installation token.
- **Result:** require top-level `status: ok` and `data.qualification.status: GATEWAY_INSTANCE_QUALIFIED`; compare the returned Gateway ID/SHA/Skill version, App ID, target ID, installation ID, and explicit permission map. Every failure or mismatch stops the parent flow.
- **Safety:** GET-only; no target Issue, ref, commit, PR, workflow run, settings, or merge is created. A public Gateway qualifies public targets only; private/internal/unknown targets require an explicitly configured private Gateway and never fall back to a public Inbox.
- **Boundary:** qualification is not authorization for a later mutation. The parent still applies its own policy and obtains explicit user intent for high-impact actions.
<!-- github-agent-gateway:required-operation-routing:end -->


## Public personal-owner installation inventory (GH-023)

- **Operation:** `rest.installation.repositories.list` over the Gateway Issue Inbox.
- **Actor binding:** owner ID/login must match the authenticated actor on the re-fetched source Issue; the target must be an exact public repository owned by that actor and present in the same App installation.
- **Token exception:** only this operation mints an installation-wide token, with `metadata:read` and no repository write permission. It remains inside the protected Gateway workflow and is never passed to the target or returned.
- **Filtering:** paginate `/installation/repositories` to completion, reject duplicate/truncated/malformed inventory, and filter to explicitly public repositories owned by the actor before constructing any result. Private/internal/unknown records and counts are not emitted.
- **Result:** public repository immutable IDs and locators, verified owner, default branch, archived/disabled state, observation timestamp, and non-secret installation identity.
- **Acceptance:** unit/negative tests are not live evidence; require a protected App-backed run and sanitized read-back before claiming production support.


**Existing-adoption PR binding:** optional `existing_pr` must contain exactly `pull_request_number`, `tracking_issue_number`, `head_branch`, and `head_sha`. Apply requires the same object as Preview. The canonical plan digest binds the PR delta, merge base, current default-branch SHA, and per-path merge evidence. Conflicts fail closed; an exact Apply replay is recognized by its commit marker and parent order and performs no additional writes.

## GH-026 guarded default-branch update

The configured Gateway pin includes `rest.repository.default_branch.update` (GH-026). Use it only after the target branch exists and the migration's workflow, open-PR, and protection prerequisites are verified. The operation requires `administration:write` and binds `expected_current_default_branch`, `default_branch`, and the exact lowercase 40-character `expected_target_sha`. Gateway rechecks both branch/default preconditions immediately before a single-field `default_branch` update, then reads back repository metadata and the target ref. It does not create refs, change rulesets, or weaken branch protection. Submit through the configured Gateway Issue Inbox and independently verify the terminal result and target metadata.
