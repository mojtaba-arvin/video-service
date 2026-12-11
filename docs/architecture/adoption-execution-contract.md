# Adoption execution contract v1

- **Status:** Connector/CLI contract implemented in Bootstrap; Gateway adapter remains pending implementation and live acceptance in [Gateway #660](https://github.com/mojtaba-arvin/github-agent-gateway/issues/660). Historical design work: [Bootstrap #172](https://github.com/mojtaba-arvin/github-repository-bootstrap/issues/172) and [Bootstrap #173](https://github.com/mojtaba-arvin/github-repository-bootstrap/issues/173).
- **Canonical semantics:** `github-repository-bootstrap`.
- **Transport protocol:** GitHub Agent Gateway Protocol v1 when Gateway is selected.
- **Implementation note:** the agent-side Connector adapter remains responsible for combining the Bootstrap planner and Gateway child planner. The local CLI is Bootstrap-only until it implements the same composite plan; it must not claim Gateway-complete adoption.
- **Schema:** `schemas/adoption-execution-v1.schema.json`.

## Purpose

Adoption must have one product meaning regardless of whether an agent operates through the connected GitHub integration or the central Gateway. The adapters are transport/execution boundaries; they are not independent adoption engines.

The Bootstrap planner remains authoritative for source selection, manifest routing, ownership, file modes/digests, AGENTS.md additive handling, conflict classification, and manifest generation. The CLI, direct Connector agent, and Gateway adapter must produce equivalent plans for identical immutable source and destination snapshots. The standard-library helper at `scripts/github-repository-bootstrap/adoption_contract.py` provides canonical plan serialization, SHA-256 plan binding, and strict Preview/Apply request builders; adapters should reuse it rather than hand-roll these fields.

## Required Gateway dependency and child Skill

The standard-agent Bootstrap adoption entry point includes Gateway installation; it is not an optional, separately invoked user step. The required child invocation mode is `BOOTSTRAP_CHILD`, not standalone `INSTALL`. At the pinned Bootstrap source commit, the adapter reads `.github/agent-gateway.json` and `.github/agent-gateway-skill.json`, verifies the repository/ref/lock fields, and fetches `skills/github-agent-gateway/SKILL.md` plus `VERSION` from that exact Gateway commit. The Skill version must equal the lock version. The agent loads that immutable canonical Skill and delegates Gateway bundle qualification and installation to it. The child returns a read-only file plan and must not create its own Issue, branch, commit, PR, workflow run, or merge. It must not copy the Skill markdown into the consumer or maintain a second Gateway installer.

The combined Preview includes Bootstrap-owned paths plus the Gateway child's qualified target bundle, config, and lock. All Gateway-owned consumer files are marked `externally-managed`; the Bootstrap updater must never overwrite them. The generated consumer lock points to the exact Gateway repository/ref. The same issue-linked adoption PR carries the non-conflicting Bootstrap and Gateway file changes. The Gateway App, credentials, permissions, Actions enablement, and trusted actor authorization are not repository files and are never provisioned by adoption.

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
- scope the App token to the exact target repository and minimum Contents/Issues/Pull requests permissions;
- serialize or reconcile concurrent/replayed Apply requests;
- recheck the exact destination base immediately before writes;
- create one issue-linked branch/commit/PR and read back the exact result;
- publish a sanitized Gateway Protocol v1 result.

The Gateway capability must be implemented and registered before it is advertised as supported. A protocol-valid Issue is not evidence that the operation exists in a particular Gateway fork or that its App has the required installation permissions.

## Safety invariants

- No writes to the destination default branch.
- No force push, ref force update, ruleset bypass, auto-merge, or required-check weakening.
- No repository settings, secrets, variables, environments, App installations, collaborators, rulesets, or branch protection mutations.
- No target-side Gateway credential or PAT.
- No trust allowlist enrollment as part of adoption; Task-v1 remains inactive by default.
- Preserve target-local governance and let the destination's own CI and maintainers decide whether to merge.
- Unknown manifest schemas, ambiguous ownership, symlinks, binary/unreadable content, and conflicting paths fail closed.
- The destination remains independent of Bootstrap and Gateway after adoption.

## Conformance and live acceptance

Conformance fixtures must prove byte-for-byte plan parity between the CLI and adapter contract for fixed source/destination snapshots, stable plan digests, stale-base rejection, no-write Preview, exact retry reuse, divergent partial-state rejection, and terminal read-back verification.

Gateway tests additionally prove actor derivation, privacy preflight, exact target installation/permissions, replay behavior, sanitized results, and ambiguous post-write recovery.

Unit tests and mocked API responses prove implementation behavior only. Live Gateway acceptance requires a configured Gateway fork, positively verified target eligibility, App installation/permissions, an actual Preview with no side effects, an actual Apply PR, exact head/base verification, and destination read-back. Until that is completed, Gateway adoption remains **not live-verified**.


---

**Snapshot provenance:** mojtaba-arvin/github-repository-bootstrap@46101c07f463f6e5eaa8025e1da5e6ec7af87b20. This copy is repository-owned supporting documentation, not a Bootstrap-managed path; future updates require a reviewed repository change.
