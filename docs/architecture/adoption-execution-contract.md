# Adoption execution contract v1

- **Status:** Bootstrap exposes an injected credential-agnostic GitHub API client; the explicit local CLI adapter is optional. Gateway App-backed object injection and live acceptance are tracked in [Gateway #1204](https://github.com/mojtaba-arvin/github-agent-gateway/issues/1204). Historical design work: [Bootstrap #172](https://github.com/mojtaba-arvin/github-repository-bootstrap/issues/172) and [Bootstrap #173](https://github.com/mojtaba-arvin/github-repository-bootstrap/issues/173).
- **Canonical semantics:** `github-repository-bootstrap`.
- **Transport protocol:** GitHub Agent Gateway Protocol v1 when Gateway is selected.
- **Implementation note:** all Bootstrap GitHub reads and writes go through the caller-injected `GitHubApiClient` protocol in `scripts/github-repository-bootstrap/github_api_client.py`. The caller binds one client with `use_github_api_client(client)` for the complete operation. Bootstrap does not create tokens, read secrets, or select an implicit identity. `CliGitHubApiClient` is an explicit local-maintainer adapter (`--client cli`) only; Gateway must inject its own target-scoped App-backed client and must not rely on destination `github.token`.
- **Schema:** `schemas/adoption-execution-v1.schema.json`.

## Purpose

Adoption must have one product meaning regardless of whether an agent operates through the connected GitHub integration or the central Gateway. The adapters are transport/execution boundaries; they are not independent adoption engines.

The Bootstrap planner remains authoritative for source selection, manifest routing, ownership, file modes/digests, AGENTS.md additive handling, conflict classification, and manifest generation. The CLI, direct Connector agent, and Gateway adapter must produce equivalent plans for identical immutable source and destination snapshots. The standard-library helper at `scripts/github-repository-bootstrap/adoption_contract.py` provides canonical plan serialization, SHA-256 plan binding, and strict Preview/Apply request builders; adapters should reuse it rather than hand-roll these fields.

## Required Gateway dependency and child Skill

The standard-agent Bootstrap adoption entry point includes Gateway installation; it is not an optional, separately invoked user step. The required child invocation mode is `BOOTSTRAP_CHILD`, not standalone `INSTALL`. At the pinned Bootstrap source commit, the adapter reads `.github/agent-gateway.json` and `.github/agent-gateway-skill.json`, verifies the repository/ref/lock fields, and fetches `skills/github-agent-gateway/SKILL.md` plus `VERSION` from that exact Gateway commit. The Skill version must equal the lock version. The agent loads that immutable canonical Skill and delegates Gateway bundle qualification and installation to it. The child returns a read-only file plan and must not create its own Issue, branch, commit, PR, workflow run, or merge. It must not copy the Skill markdown into the consumer or maintain a second Gateway installer.

The combined Preview includes Bootstrap-owned paths plus the Gateway child's qualified target bundle, config, and lock. All Gateway-owned consumer files are marked `externally-managed`; the Bootstrap updater must never overwrite them. The generated consumer lock points to the exact Gateway repository/ref. The same issue-linked adoption PR carries the non-conflicting Bootstrap and Gateway file changes. The Gateway App installation, credentials, permissions, and Actions enablement are not repository files and are never provisioned by adoption. Adoption does not enroll trusted actors or modify the policy/manifest allowlists. Repository administration is represented by the optional schema-v2 `repository_administration` block, separate from `desired_state.managed_paths`. It declares the default requirement (`allow_auto_merge=true`, `delete_branch_on_merge=true`) while preserving the destination's merge-method and ruleset configuration. Preview is read-only. The post-merge administrative reconciliation records observed values and uses only the configured, qualified Gateway GH-024 operation for Auto-merge when the deployed operation contract and pinned Skill compatibility are verified and an administrator explicitly authorizes it. The operation must be followed by independent read-back; unavailable permissions or evidence produce `FORBIDDEN`/`UNKNOWN`, never a successful adoption claim.

The configured Gateway repository is resolved from the pinned Bootstrap configuration. Do not ask the user to supply `OWNER/REPOSITORY` again, infer a different repository, or use a floating branch/tag. If the pinned source config/lock is absent, inconsistent, unreachable, or invalid, Preview is `BLOCKED` and no destination writes occur.

## Routing

1. **Direct GitHub Connector:** use when the connected identity can perform the required repository reads and PR-scoped writes. The agent calls the supported GitHub operations directly. This is an agent-side adapter, not a Bootstrap-hosted service.
2. **Gateway child Skill:** always use for the standard-agent Gateway installation bundle. Resolve its repository/ref from the pinned Bootstrap source config/lock and invoke `BOOTSTRAP_CHILD`; do not ask for a second repository argument. This is separate from central Gateway API operations.
3. **Gateway Issue Inbox:** use for privileged API operations only when the user explicitly requests Gateway, or when the operator's GitHub App identity/permission boundary is required. Resolve the exact configured Gateway repository; never guess or silently use upstream. Check the live Gateway registry before submission.
4. **CLI:** retain as an optional local maintainer adapter for Bootstrap-only adoption until it implements composite Gateway child planning. It is not a prerequisite for the agent-side Connector path.

A direct Connector path must not silently replace an explicitly requested central Gateway API operation. The Gateway child Skill remains mandatory for standard-agent repository installation even when the connected identity can perform ordinary GitHub reads and PR writes.

## Request contract

Every operation is scoped to one exact destination repository and one immutable Bootstrap source commit.

### Preview

Required inputs:

- `contract_version = 1`
- `operation = preview`
- exact `target.repository` in owner/name form
- `source.repository = mojtaba-arvin/github-repository-bootstrap`
- full lowercase 40-character `source.commit`
- supported `profile` (initially `standard-agent`)
- `requested_outcome`: `pr_only` by default, or `merge_if_authorized` only for an explicit user merge request

The adapter resolves the destination default branch and its exact head SHA once. The composite plan is bound to the target repository identity, default branch, destination base SHA, Bootstrap source SHA, Gateway source SHA/version, profile, sorted operations from both plans, ownership decisions, and conflicts.

Preview is strictly read-only. It creates no Issue, branch, ref, commit, PR, workflow run, or repository setting change.

### Apply

Apply accepts only a prior `READY` Preview and requires:

- the same target repository, source commit, profile, and requested outcome;
- the exact `destination_base_sha` returned by Preview;
- the exact `plan_digest` returned by Preview;
- a unique `idempotency_key` for the apply attempt.

The adapter must re-read the destination default branch immediately before the first write. Any changed default branch, manifest appearance, source reachability failure, or plan digest mismatch returns a stale/blocked result and performs no write.

The plan digest is SHA-256 over canonical UTF-8 JSON (sorted object keys, compact separators, no NaN/Infinity) containing only the versioned plan identity and deterministic plan fields. It binds `requested_outcome`, per-path source and destination verification (expected/actual SHA-256 and Git mode), all Bootstrap and Gateway operations, ownership, conflicts, the pinned Gateway repository/commit/version, and immutable Bootstrap source identity. The normalized Gateway child plan must use the same canonical fields as the Bootstrap plan; `combine_composite_plan()` rejects any path overlap between the two ownership sets and merges their sorted operations/diagnostics before digesting. It excludes timestamps, transport metadata, actor display names, and volatile GitHub response fields.

### Branch admission

Branch capacity is evaluated from the destination's own governance, never from raw remote branch count. The adapter inventories branch refs, open PR head refs, active workflow refs, and documented pre-PR checkpoints. A branch is active only with current evidence; it is historical only after the relevant lookups complete; otherwise it is unresolved. The destination's active-branch limit applies. If unresolved refs could bring the active count to the limit, Apply is blocked with `BRANCH_CAPACITY_UNKNOWN`; Preview remains read-only and reports the capacity result separately. Bootstrap never deletes target branches as part of adoption.

## Result contract

The schema defines these statuses:

- `READY`: Preview is valid and conflict-free; no writes occurred.
- `BLOCKED`: deterministic ownership, compatibility, or validation conflict; no writes occurred.
- `STALE_DESTINATION`: the destination no longer matches the preview base; no writes occurred.
- `APPLIED`: the issue-linked PR exists and exact read-back verification passed.
- `PARTIAL`: a write may have occurred but terminal state could not be established; do not blindly retry.
- `ERROR`: operation failed before any write, or a terminal failure was proven.

A dispatch, created Issue, created branch, or unverified PR is never an `APPLIED` result.

## GitHub API client injection

The canonical transport contract is deliberately small:

- `GitHubApiClient.graphql(query, variables)` for bounded repository GraphQL operations.
- `GitHubApiClient.rest(method, endpoint, payload)` for the reviewed Git Database writes and PR creation required by the engine.
- `use_github_api_client(client)` binds the caller-owned implementation for one execution context; calls without an injected client fail closed.
- The optional `CliGitHubApiClient` is selected only by an explicit local-maintainer `--client cli` argument. Bootstrap never runs `gh auth status` or silently selects the current CLI identity.

The Gateway adapter constructs and owns the App-backed client after qualifying the exact target and minting the minimum-permission installation token. It passes the client object into the Bootstrap engine. The token, JWT, and private key never enter Bootstrap source files, manifests, request payloads, result payloads, logs, or artifacts. The Gateway integration and live acceptance are tracked in [Gateway #1204](https://github.com/mojtaba-arvin/github-agent-gateway/issues/1204).

## Direct Connector adapter

The agent-side Connector adapter follows this order:

1. Read destination repository metadata and exact default-branch head.
2. Read the pinned Bootstrap source manifest, schemas, compatibility contract, Gateway locator and Skill lock at the exact Bootstrap source SHA. Fetch the canonical Gateway Skill, `VERSION`, and qualified installation bundle from the exact locked Gateway commit.
3. Read the bounded destination tree and required destination blobs at the exact base SHA.
4. Run the canonical Bootstrap planning rules and the Gateway child Skill's `BOOTSTRAP_CHILD` planner; combine both path sets, ownership decisions, AGENTS routing additions, and conflicts into one versioned Preview plus plan digest.
5. For Apply, re-read destination metadata and verify the exact base SHA and plan digest.
6. Create/reuse the tracking Issue and deterministic issue-linked branch only after the complete plan is READY.
7. Create the proposed Git tree and one commit with the preview base as its parent; create the branch ref without force and open the PR against the observed default branch.
8. Read back the PR, base/head SHAs, parent, changed paths, modes, manifest, Gateway config/lock, Gateway bundle parity against the pinned Gateway commit, and every changed-file digest.
9. Return `APPLIED` only after all read-back checks pass.
10. Follow the destination's draft policy when creating the PR. If `requested_outcome=merge_if_authorized`, use only the destination's documented merge procedure after its exact-head CI, evidence, dependency, CLA, and governance gates pass. An event-driven authorized merge workflow may be invoked by the documented ready-for-review transition: verify its event triggers and eligibility predicates, mark the verified PR ready only after preconditions pass, then observe the run correlated to the exact PR/head/base and verify merged state, merge SHA, and default-branch reachability. Otherwise invoke only the explicitly callable script/workflow interface. Never substitute a generic merge API call for a required repository-local procedure. If the Connector cannot invoke or observe the authorized path, retain the verified PR and report `MERGE_EXECUTION_UNAVAILABLE`; never claim a merge. Default `pr_only` leaves the PR in the destination-required review state.

The adapter must reconcile retries by exact composite plan digest, both source SHAs, base SHA, issue correlation, branch, commit tree, and PR. A divergent partial branch is never overwritten. The destination default branch is never updated.

## Gateway adapter

Gateway uses the existing `gateway-request:v1` transport and result protocol. The adoption operation is a dedicated registered capability, not a caller-composed sequence of generic REST/GraphQL requests and not a shell command.

The request carries only bounded identifiers and contract fields (target repository, pinned source commit, profile, operation, preview digest/base for Apply, and idempotency key). It never carries caller-supplied actor identity, credentials, tokens, arbitrary URLs/hosts, shell commands, or an unbounded copy of source files.

Gateway must:

- derive the actor from the authenticated Issue event and apply its trusted-actor policy;
- verify exact Gateway instance, target visibility, App installation, and minimum endpoint permissions;
- reject private/internal/unknown targets before any public Gateway Inbox write;
- fetch source artifacts only from the fixed Bootstrap repository at the supplied immutable SHA;
- execute the same versioned plan semantics and validate the plan digest;
- scope the App token to the exact target repository and minimum Contents/Workflows/Issues/Pull requests permissions;
- serialize or reconcile concurrent/replayed Apply requests;
- recheck the exact destination base immediately before writes;
- create one issue-linked branch/commit/PR and read back the exact result;
- publish a sanitized Gateway Protocol v1 result.

The Gateway capability must be implemented and registered before it is advertised as supported. A protocol-valid Issue is not evidence that the operation exists in a particular Gateway fork or that its App has the required installation permissions.

## Safety invariants

- No writes to the destination default branch.
- No force push, ref force update, ruleset bypass, direct merge, per-PR Auto-merge mutation inside the adoption Apply transaction, or required-check weakening. After Apply verifies the exact PR head, the invoking agent may separately enable Auto-merge on that exact PR only when the repository-level setting is enabled and all destination-required checks, reviews, protections, and merge-queue rules remain enforced.
- No repository settings, secrets, variables, environments, App installations, collaborators, rulesets, or branch protection mutations.
- No target-side Gateway credential or PAT.
- No trust allowlist enrollment as part of adoption. For a Personal-owned destination, the authenticated repository owner is added only to a job-local runtime policy copy when the event owner type is `User` and the actor ID exactly matches the repository owner ID; the canonical policy and manifest remain unchanged. Organization-owned destinations and non-owner actors remain fail-closed unless separately enrolled through a reviewed change that updates both allowlists together.
- Preserve target-local governance and let the destination's own CI and maintainers decide whether to merge.
- Unknown manifest schemas, ambiguous ownership, symlinks, binary/unreadable content, and conflicting paths fail closed.
- The destination remains independent of Bootstrap and Gateway after adoption.

## Conformance and live acceptance

Conformance fixtures must prove byte-for-byte plan parity between the CLI and adapter contract for fixed source/destination snapshots, stable plan digests, stale-base rejection, no-write Preview, exact retry reuse, divergent partial-state rejection, and terminal read-back verification.

Gateway tests additionally prove actor derivation, privacy preflight, exact target installation/permissions, replay behavior, sanitized results, and ambiguous post-write recovery.

Unit tests and mocked API responses prove implementation behavior only. Live Gateway acceptance requires a configured Gateway fork, positively verified target eligibility, App installation/permissions, an actual Preview with no side effects, an actual Apply PR, exact head/base verification, and destination read-back. Until that is completed, Gateway adoption remains **not live-verified**.


## Auditable Preview and exact-plan Apply

The CLI Preview emits a stable `plan_id` and a `preview_report` conforming to `schemas/adoption-preview-report-v1.schema.json`. The report binds the immutable source commit and destination base SHA, the verifier version and SHA-256 of its implementation, the independent hash method, known-answer-test result, per-file before/after SHA-256 values, and deterministic decision counts. The plan ID is calculated from canonical JSON of the complete deterministic Preview plan and verifier identity; timestamps and transport-only metadata are excluded.

Each file decision has:
- a verification status: `MATCH`, `CONFLICT`, or `VALIDATION_ERROR`;
- an operation decision: `ADD`, `NOOP`, `CONFLICT`, or `PRESERVE`;
- source, destination, before, and after SHA-256 values where available.

An unavailable, malformed, or disagreeing hash implementation aborts Preview as `VALIDATION_ERROR`; it is never converted into a file conflict. The result explicitly reports `no_writes: true`, an empty operations list, and an empty conflict list.

CLI Apply requires the exact `plan_id` returned by a prior READY Preview through `--expected-plan-id`. It recomputes Preview, compares the plan ID, re-reads the source and destination, recomputes the plan again, and compares the plan ID before the first Issue, branch, blob, tree, commit, ref, or PR write. Any plan or destination-base change returns `STALE_PREVIEW` / `STALE_DESTINATION` without proceeding. Existing `AGENTS.md` content remains additive: catalog guidance may be appended, but local instructions are not replaced.


## Gateway child binding and composite digest

The Gateway Skill runs in `BOOTSTRAP_CHILD` mode and is strictly read-only. Its response is accepted only when the parent verifies all of the following against the same Preview:

- exact source repository, numeric repository ID, public/private visibility, optional App ID (null only when explicitly pinned as null), immutable commit and Skill version from Bootstrap's pinned locator and Skill lock;
- `source_qualification.status=VERIFIED` and `target_scope.status=VERIFIED`;
- exact target repository, default branch and destination base SHA;
- exactly three allowed Gateway-owned artifacts, with source paths, `externally-managed` ownership, regular-file modes, base64 content and SHA-256 digests;
- locator/lock parity with the pinned Gateway source; a capability migration base selected only from the destination's exact immutable Skill-lock ref and version through `GATEWAY_CAPABILITY_BASES`; the registry pins exact `templates/agent-capabilities.md` bytes and SHA-256 for each supported historical commit, while the returned child capability document must match the current pinned source SHA-256. Unknown refs, mismatched versions, and locally customized routing sections fail closed.

`build_gateway_child_plan` validates the child response and plans only the three Gateway-owned paths. `combine_composite_plan` rejects path ownership overlap and binds both plans, reconciliation evidence, file owners, before/after hashes and modes, routing-section digest, and compact AGENTS evidence. `canonical_plan_document` refuses to produce a digest unless the child result and AGENTS integration are both READY. The digest is computed over canonical UTF-8 JSON with sorted keys and compact separators.

Apply must receive the same child result and expected Preview ID. It rereads the destination default-branch SHA, rebuilds both child plans and the composite digest, and writes one reviewable PR only if the recomputed plan is identical. The child itself never creates a branch, issue, commit, PR, workflow run or merge.


For the legacy consumer AGENTS layout, the exact known Gateway operations pointer can be compacted without touching surrounding project instructions. The replacement explicitly directs agents to read the Gateway lock/config through the canonical capability document and preserves the existing capability-status pointer and read-only task restriction. Any edited/unknown line is left untouched; no general-purpose text shortening is allowed. The 6500-character ceiling remains absolute for new files and existing files that begin within the ceiling. If an existing repository-owned AGENTS.md already exceeds 6500 characters, Bootstrap may preserve it and add only the bounded canonical pointer/guidance (at most 512 characters), or perform an exact known-pointer replacement that does not increase its length. This exception never truncates, summarizes, or rewrites unrelated local instructions; unknown routing boundaries remain BLOCKED.


Gateway-backed adoption must complete GH-022 (`gateway.instance.qualify`) before GH-021 Preview. The qualification attestation is `GATEWAY_INSTANCE_QUALIFIED`; the `required_permissions` evidence must match the requested operation. A missing or stale qualification blocks execution.


## BOOTSTRAP_CHILD result contract

The Gateway adapter must return a schema-versioned wrapper with `mode: BOOTSTRAP_CHILD` and `status: READY` only after GH-022 qualification succeeds and all child files are validated. Include the sanitized `qualification` object with `status: GATEWAY_INSTANCE_QUALIFIED`, exact Gateway and target repository identities, verified App ID and installation ID, granted permissions, and `required_permissions: {"contents":"read"}`. Also include matching `source_qualification`, `target_scope` (including target repository ID, visibility, installation ID, and the Preview's exact destination SHA), `target` (default branch and destination SHA), and the pinned `source` identity.

The `files` array must contain exactly the three `bootstrap_child_files` destinations from the pinned Gateway manifest. Each entry carries the exact source path, destination path, parent-manifest ownership (`externally-managed`), Git mode, SHA-256, and base64-encoded bytes. The result also includes an `execution` object proving that it created no Issue, branch, commit, PR, workflow run, or merge. Bootstrap independently validates this contract and includes the qualification evidence, file digests, migration-base choice, and complete AGENTS routing integration in the composite digest. Any missing field, permission mismatch, target mismatch, or write-capable child execution blocks Preview and Apply. The BOOTSTRAP_CHILD qualification is deliberately limited to `contents:read`: the child only reads the pinned Gateway source and returns a verified file plan. This read-only qualification is sufficient for child reconciliation even when the destination manifest records target-local `inspect`, `test`, or `build` task types. Those task types do not imply central workflow dispatch and must not cause Template Update to require `actions:write`. A separate operation that actually dispatches a workflow must qualify `actions:write` at that operation's execution boundary.

The immutable Gateway child-capability base registry includes Gateway `0.1.1-rc.1` at `8aaf71fd9bdbef1464c23f9057afc19cbfd6e281`, verified against Skill blob `4d22631db96e7bffef8ec7e5cb10c30560e030a4` and capability-catalog blob `66a3344912f9dcff353b2ae66fd0e1fbb0c5c8ec`. The registered capability snapshot is preserved as an immutable migration base; destination-local edits still pass through the existing three-way merge and overlapping changes remain blocked. Unknown or mismatched locator/lock/version tuples continue to fail closed.

The current desired Gateway child pin is Gateway `0.1.1-rc.3` at `ffb4ad06a19341c4f072181ba2191e0209228769`, with Skill blob `a0514cae514076e849711391f86855068751f2d1`, capability-template blob `66a3344912f9dcff353b2ae66fd0e1fbb0c5c8ec`, and installed routing-document blob `15a4ff3dc494e0c0838f67dd2218ecf3ad892066` (SHA-256 `c8919cde179c72956381d3fd174ed891494125863c8110f0a18fd33e38003ea0`). The Gateway RC2 and RC1 immutable commits remain supported historical migration bases. The compatibility matrix permits Bootstrap `0.1.0` with Gateway `0.1.1-rc.3` and retains the RC2 pairing for existing adopters, preventing Template Update from proposing a downgrade to Gateway `0.1.0`.
