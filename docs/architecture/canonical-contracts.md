# Canonical Contract Map

**Status:** Architecture index

**Authority:** This file is an inventory and navigation aid only. It does not redefine or override the canonical sources listed below.

## Contract ownership

| Contract | Single authoritative source | Executable/distributed consumers | Secondary documentation rule |
|---|---|---|---|
| Repository component ownership and file update authority | `bootstrap-manifest.json` | Template updater, adoption planner, manifest validators | Architecture docs explain the model; they must not maintain a second path-ownership list. |
| Manifest data shape | `bootstrap-manifest.schema.json` | Manifest parser/validator, adoption and update workflows | Do not restate field-level schema constraints in Skills. |
| Component compatibility | `component-compatibility.json` | Bootstrap/Gateway compatibility checks and release tooling | Release docs explain how to use the matrix; they do not duplicate its values. |
| Engineering baseline | `policies/engineering-baseline/v1/engineering-policy.json` and its paired schema | Policy validators and generated consumer policy | `STANDARD.md` and `README.md` explain the policy; the JSON plus schema define machine-readable policy. |
| Issue lifecycle and backlog decisions | `policies/engineering-baseline/v1/ISSUE-LIFECYCLE.md` | Issue-creation-decision Skill and repository operators | Skill references link here; they do not create a second lifecycle policy. |
| Branch naming | `docs/branch-naming-policy.md` | `scripts/check_branch_name.py`, branch policy tests and PR workflow | The validator is the executable implementation and must be tested against this document. |
| Commit message grammar | `docs/commit-message-policy.md` plus `scripts/check_commit_message.py` | Commit hooks, PR commit validator and policy workflow | The script owns deterministic parsing; this document owns the human-facing contract and limitations. |
| Verified content digests | `scripts/github-repository-bootstrap/hash_validation.py` | Template update, adoption planning/apply/migration, preview and integrity checks | One dual-implementation SHA-256 verifier and path-aware wrapper; callers must not implement or bypass digest verification. |
| Shared repository access and immutable source checkout | `scripts/github-repository-bootstrap/repository_access.py` and `source_checkout.py` | Template update and adoption engines | Remote GitHub reads/Git Database operations and local immutable source verification are shared infrastructure; domain modules must not import these helpers from the template-update engine. |
| Pending Work recovery | `docs/architecture/pending-work-recovery.md` | `pending-actions-v2.schema.json`, `pending_actions.py`, event/manual workflows, agent preflight | This architecture decision owns lifecycle semantics; schema and code implement it. Other docs link here. |
| Adoption request/result protocol | `docs/architecture/adoption-execution-contract.md` and `schemas/adoption-execution-v1.schema.json` | Adoption adapters, planner, apply engine and Gateway child Skill | `bootstrap-adoption-architecture.md` owns the adoption decision; it must reference the protocol rather than restate its wire format. |
| Template update protocol | `schemas/template-update-contract-v1.schema.json` and `docs/architecture/template-maintenance.md` | Preview/apply engine, updater workflows and Gateway operations | Skills describe invocation; they do not fork the request/result contract. |
| Package declaration schema | `schemas/package-integrity-v1.schema.json` | Package validator and package-contract parser | Owns the JSON data shape; do not restate field-level constraints. |
| Package membership and dependency inventory | `package-integrity.json` | Package validator, adoption Preview/Apply | Owns selected package members and explicit dependency edges; does not grant file ownership. |
| Package integrity semantics | `docs/architecture/package-integrity-contract.md` | Package validator, adoption Preview/Apply, source CI | Owns dependency closure, diagnostics, final-filesystem validation, and plan-binding semantics. |
| Version semantics and compatibility | `.agents/skills/versioning-and-release-engineering/references/versioning-policy.md` plus `component-compatibility.json` | SemVer/deprecation guidance, compatibility validator, manifest compatibility checks | The matrix owns supported pair values; the policy owns their interpretation. |
| Release transaction and publication evidence | `.agents/skills/versioning-and-release-engineering/references/release-lifecycle.md` | Release validators, protected tag/Release workflows and versioning Skill | Owns source snapshot, reviewed PR head, final release commit, publication read-back, and consumer acceptance procedure; links to version policy for semantics. |
| Agent Skill discovery | `.agents/skills/README.md` | Host-specific Skill discovery and Bootstrap manifest | Individual Skills define their own trigger and responsibility; the catalog is the only public discovery index. |
| Consumer Gateway operation routing | `docs/gateway-operation-routing.md` and the locked Gateway Skill/configuration | Consumer `.github/agent-capabilities.md` and Gateway Issue Inbox | Bootstrap documents the boundary; Gateway owns privileged operation semantics. |

## Source-of-truth rules

1. **One contract, one authority.** A normative requirement has one canonical specification. A schema, policy, workflow, implementation, and explanatory guide may all exist, but each has a distinct role.
2. **Executable code implements; it does not silently redefine.** When behavior differs from its specification, fix the implementation or explicitly revise the canonical contract in the same reviewed change.
3. **Generated/distributed copies are not new authorities.** Consumer copies, generated files, manifest digests, and compatibility locks must be traceable to their immutable source.
4. **References replace copied rules.** Secondary docs should state why and when a contract matters, then link to its authority. They must not copy full tables, thresholds, allowlists, permission sets, or lifecycle rules.
5. **No parallel validators.** A deterministic rule has one canonical validator or implementation. Other tools call it, test it, or verify its output rather than maintaining a second parser or allowlist.
6. **Preserve ownership boundaries.** Repository-owned, owner-managed, and externally-managed files/settings remain outside Bootstrap overwrite authority unless the manifest explicitly grants it.
7. **No broad module split without a dependency reason.** Split a module only when its responsibility, inputs/outputs, and dependency direction become clearer and focused tests can prove the boundary. Do not add a wrapper or abstraction that merely forwards calls.
8. **Version contract changes explicitly.** Breaking data-shape changes require a new schema/version and a migration or compatibility path. Do not silently change the meaning of an existing schema version.
9. **Manifest digests move with source changes.** Every modified Bootstrap-managed file and every new managed artifact must have its exact SHA-256 digest updated in the same change.
10. **Architecture inventory stays an index.** This file records ownership and dependency direction; detailed semantics remain in the canonical source files.

## Module boundaries

| Module | Owns | Must not own |
|---|---|---|
| Manifest and schema validation | Desired-state shape, path ownership, digest integrity | Repository task execution or privileged GitHub settings |
| Repository access | Bounded GitHub GraphQL/REST reads, Git tree/blob/ref/commit access, canonical repository/path validation, validated Git Database writes | Template update and adoption engines | No dependency on domain engines; accepts an injectable GraphQL transport for deterministic tests. |
| Source checkout | Exact origin/HEAD/default-branch ancestry checks, local Git tree inventory and blob decoding | Template update, adoption preview/apply and migration | No remote API or template-update dependency. |
| Adoption | One-time inventory, ownership classification, deterministic preview/apply transaction | Ongoing template synchronization |
| Template update | Immutable-source preview/apply for already-adopted repositories | First-time adoption, destination-specific settings, or independent repository-access/source-checkout implementations | Legacy shared-access exports are forward-only compatibility wrappers; `repository_access.py` and `source_checkout.py` own the implementations. |
| Pending Work | Compact recovery read model and duplicate-work prevention | General backlog management, task history, or branch/PR mutation |
| Engineering policy | Portable baseline contracts and policy validation | Consumer-specific product requirements |
| Skills | Agent-facing discovery, triggers, inputs/outputs and orchestration guidance | Duplicate normative policy or parallel executable validators |
| Gateway integration | Privileged, explicitly registered GitHub operations | Repository-local application runtime or permanent consumer dependency |

## Reconciliation checklist

When a contract changes:

- [ ] Identify its canonical source in this map.
- [ ] Search all consumers and references before editing.
- [ ] Change the canonical specification and executable implementation together where required.
- [ ] Remove or replace stale duplicated prose; preserve historical decisions only when clearly marked as superseded.
- [ ] Update schemas, migrations, tests, Skills, workflows, catalog entries, compatibility locks, and manifest digests that consume the contract.
- [ ] Verify no contradictory instructions or dangling references remain.
- [ ] Record any intentionally deferred module split or duplicate removal with a concrete reason; do not leave it as an unbounded architecture TODO.
