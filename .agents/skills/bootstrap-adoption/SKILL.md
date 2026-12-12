---
name: bootstrap-adoption
description: Retrofit Bootstrap-managed capabilities into an existing non-template repository using a read-only Preview and a verified issue-linked PR through the authenticated GitHub integration.
---

# Bootstrap Adoption

## Trigger
Load when the user asks to add, retrofit, or adopt GitHub Repository Bootstrap capabilities into an existing repository not created from the Bootstrap template. Do not use for new template creation, schema-v2 routine updates, schema-v1 migration, or standalone installation of one Skill.

## Mission
The agent is the single entry point and coordinates Bootstrap plus its required Gateway child Skill. Use the authenticated GitHub integration's typed repository, Git-object, Issue, and PR operations; no destination clone, local GitHub CLI, package installation, PAT, or target-side secret is required.

Bootstrap's Python helpers define the deterministic Bootstrap-owned path rules and manifest semantics. The agent adapter owns the composite transaction and combines those results with the exact Gateway child plan; the helpers alone are not a complete Gateway-enabled adoption executor. Gateway-specific qualification, installation, lock generation, and operation routing are owned exclusively by the canonical `github-agent-gateway` Skill. Follow [the adoption architecture](https://github.com/mojtaba-arvin/github-repository-bootstrap/blob/v0.1.0-dev.11/docs/architecture/bootstrap-adoption-architecture.md) and [execution contract v1](https://github.com/mojtaba-arvin/github-repository-bootstrap/blob/v0.1.0-dev.11/docs/architecture/adoption-execution-contract.md). Do not ask the user to install Gateway, supply its repository/ref, or fetch its Skill manually: Bootstrap resolves its pinned Gateway config and lock, loads the canonical child Skill at that immutable SHA, and delegates Gateway work to it.

## Authority and invariants
- Resolve one exact target; obey its AGENTS.md, security, branch, PR, and governance rules.
- Pin one full lowercase 40-character Bootstrap source commit SHA for the entire operation.
- Preview is read-only. Apply requires explicit user authorization.
- Never write the target default branch, force-update refs, bypass governance, auto-merge, weaken checks, or mutate settings, secrets, variables, environments, App installations, collaborators, rulesets, or branch protection. A user may explicitly request a merge; that is not auto-merge authorization. Honor it only through the destination's documented merge procedure after all destination gates pass.
- Never request PATs, App private keys, installation tokens, or secret values.
- Use only typed operations exposed by the authenticated GitHub integration. If a required operation/permission is missing, stop before mutation; do not improvise arbitrary REST/GraphQL or shell execution.
- Never send private, internal, or unknown target identifiers/metadata to a public Gateway Inbox.

## Preflight
1. Read target metadata, visibility, archived/disabled state, default branch and exact head SHA. Read AGENTS.md and target branch/PR rules.
2. Read target `bootstrap-manifest.json` at that SHA: absent => Adoption; schema v1 => registered migration; valid v2 => existing template-update route; invalid/unknown future schema => fail closed.
3. Resolve Bootstrap `main` once to a full commit SHA. Read the manifest, manifest schema, compatibility matrix and its schema at that exact SHA; validate them.
4. From that same Bootstrap source SHA, read `.github/agent-gateway.json` and `.github/agent-gateway-skill.json`. Resolve the exact configured Gateway repository and full immutable `gateway_ref`; verify the lock's repository/ref fields agree. Fetch `skills/github-agent-gateway/SKILL.md` and `VERSION` from that exact Gateway commit, verify the locked version, then load and invoke that canonical Skill as a required child in `BOOTSTRAP_CHILD` mode. Never use a floating ref, infer another Gateway, or ask the user to repeat these values.
5. Check target branch naming policy and required PR checks. Never assume Bootstrap's branch policy applies.
6. Load the canonical Branch Lifecycle Skill from this pinned Bootstrap source and apply any target-local additive customization. Inventory branch refs with complete pagination, independently enumerate open PR heads, directly resolve every PR head ref in its head repository, and correlate active workflow/checkpoint evidence. Classify branches as Active, Historical, or Unresolved. An incomplete inventory must be reported honestly, but it is not a numeric-capacity or branch-count blocker. Verify the exact proposed branch ref and related PR/Issue before creation. Do not delete branches unless the user separately authorized cleanup and the target's exact safe-cleanup procedure is satisfied.

No target writes during preflight or Preview.

## Retrieval and evidence discipline

- Bind every read to the exact immutable Bootstrap/Gateway source commit or destination base SHA recorded in Preflight. Never mix file contents from different refs in one plan.
- Keep source/destination reads bounded to the manifest-declared candidate paths and the explicitly required control files. Do not enumerate or fetch unrelated application files.
- Retrieve large file sets in small deterministic batches. If a batch exceeds tool limits, is truncated, or returns an ambiguous result, retry the remaining paths sequentially, one file at a time. A failed, omitted, truncated, or unreadable response is **unknown**, never evidence that a path is absent or identical.
- Maintain a per-path evidence ledger containing repository, immutable ref, path, returned blob SHA, content SHA-256, Git mode, ownership, and read status. Do not infer file contents, modes, or digests from filenames, summaries, prior turns, or partial output.
- Before Apply, re-read every relevant source and destination path at the exact pinned refs and recompute the complete composite digest. After commit/PR creation, read back each changed path and verify bytes, mode, ownership, manifest, and commit parent against that same plan.
- If retrieval is incomplete, report the exact unresolved paths and stop before mutation; do not lower verification requirements to fit a tool-call or response-size limit.

## Preview
1. Select `desired_state.managed_paths` entries owned by `bootstrap-managed` for `standard-agent`, and obtain the Gateway-owned target installation bundle and generated config/lock from the required child Skill's qualified immutable source. Do not copy the Skill itself into the target; the target lock references the canonical Skill at its pinned source SHA.
2. Exclude these template-creation-only paths and set their destination manifest entries to `{"owner":"repository-owned"}`:
   - `.github/workflows/initialize-template.yml`
   - `scripts/github-repository-bootstrap/initialize-template-ci.sh`
   - `scripts/github-repository-bootstrap/initialize_template.py`
   - `scripts/github-repository-bootstrap/gateway_attestation.py`
   - `scripts/check_trusted_actor_policy.py`
3. Read selected source blobs at the pinned SHA; verify SHA-256 against source manifest and accept only regular modes `100644`/`100755`.
4. Read the destination tree at the exact base SHA for selected paths plus `bootstrap-manifest.json` and `AGENTS.md`. This is a bounded candidate-path inventory; never enumerate/rewrite unrelated application files.
5. Classify each managed path: absent => create; identical bytes and mode => adopt-identical/no write; differing bytes/mode, symlink, binary/unreadable blob, gitlink, or unsafe parent => BLOCKED. Preserve target-owned and owner-managed paths.
6. Plan `AGENTS.md` as a compact pointer only. Preserve all existing instructions. If the exact complete legacy Gateway routing block returned by the child is present, replace only that exact block with a pointer to `.github/agent-capabilities.md`; if the exact known legacy Gateway pointer line is present, replace only that line with the compact lock/config-aware pointer. If a routing heading or marker is partial or customized, BLOCKED. Keep the complete routing section in `.github/agent-capabilities.md`, never duplicate it in `AGENTS.md`. Keep new files and files that begin at or below 6500 characters within that limit. If an existing repository-owned AGENTS.md already exceeds 6500 characters, preserve every existing byte and add only missing compact canonical pointers/guidance with a total addition (including separators and newlines) of at most 512 characters; otherwise BLOCKED. Never truncate or rewrite unrelated instructions. If existing `.agents/skills/` and `.github/agent-capabilities.md` pointers already cover both catalogs, no-op.
7. Build the target-specific manifest with Bootstrap helper semantics plus the verified child plan: set target repository/default branch/profile and creation method `adopted-existing-repository`; clear Bootstrap owner settings; preserve the qualified Gateway component pin; record only `.github/agent-gateway.json`, `.github/agent-gateway-skill.json`, and `.github/agent-capabilities.md` as `externally-managed`; set trusted actors empty; reset verification to `NOT_VERIFIED`; record immutable Bootstrap and Gateway source/base provenance; set distribution to existing-repository adoption, observed state `NOT_OBSERVED`, exact combined applied operations and migration evidence; retain selected managed paths/digests; mark excluded paths and `AGENTS.md` repository-owned; never copy source-owner digests for owner-managed/repository-owned files.
8. Validate the destination manifest against the pinned schemas/matrix.
9. Normalize the exact child response with `build_gateway_child_plan(...)` from `adoption_contract.py`, passing the child result, exact target/default-branch/base SHA, Bootstrap-pinned Gateway repository ID, App ID, visibility, immutable commit and Skill version, destination file bytes/modes, and immutable `migration-bases/gateway-capabilities-v2.md`. The helper validates the exact three-file allowlist, source qualification, target scope, ownership, modes, base64 payloads, content SHA-256, locator/lock parity, and custom capability-document reconciliation. Combine it with the Bootstrap plan using `combine_composite_plan(...)`. The combined plan must carry `gateway_child_validation.status=READY` and `mode=BOOTSTRAP_CHILD`; `canonical_plan_document(...)` refuses a Bootstrap-only or unverified-child digest. Include sorted paths, before/after content SHA-256 and modes, ownership, migration IDs, rationales, AGENTS before/after evidence, source repository ID/App ID/visibility/ref/version, routing-block SHA, and conflicts. Canonicalize as UTF-8 JSON (sorted keys, compact separators, no NaN/Infinity) and hash it. Bind target, default branch, destination base, both immutable source SHAs, profile, all operations, ownership and conflicts; exclude timestamps/transport metadata.
10. Show target/base SHA, source SHA, profile, create/adopt-identical/preserved/conflict counts, all conflicts, exact changed paths, per-path source and destination verification (expected/actual SHA-256 and mode), and plan digest when READY. Use stable blocker codes and include the exact path and expected/observed values; never report only "verification incomplete". State explicitly that no writes occurred.

The request and canonical plan bind `requested_outcome`: `pr_only` by default, or `merge_if_authorized` only when the user explicitly requested a merge. The outcome is part of the plan digest. Branch-capacity uncertainty is an Apply-admission blocker, not a reason to disguise a valid read-only file plan as a source-integrity failure.

Preview creates no Issue, branch, ref, commit, PR, workflow run, or setting change. Any conflict => BLOCKED; never Apply.

## Apply (only after explicit authorization)
1. Re-read target metadata/default branch; it must equal Preview. Re-read manifest (still absent), source reachability and all relevant bytes/modes. Recompute plan/digest; exact match required.
2. Create/reuse tracking Issue with marker `bootstrap-adoption-source:<source-sha>:destination:<base-sha>:profile:standard-agent`, title `[Bootstrap adoption] Add shared baseline (<source-sha-12>)`, and source/base/profile/path details.
3. Re-read the default branch and exact proposed branch ref immediately before branch creation. Verify that no existing branch or open PR already owns the intended work; create from the exact preview base SHA. Use target branch naming policy; canonical name when allowed: `feat/issue-<issue-number>-bootstrap-adoption-<source-sha-12>`. Branch count and inventory uncertainty are never numeric admission controls.
4. If branch exists, inspect it; never overwrite. Reuse only if sole parent is exact Preview base, all planned paths/modes/digests match, and its open PR links the Issue with exact base/head. Otherwise PARTIAL/BLOCKED.
5. Create blobs, then one Git tree based on the exact base tree. Include only non-conflicting operations from both plans, `AGENTS.md` only when its verified compact-pointer migration changes it, the three Gateway-owned child artifacts, and the destination-specific manifest. Omit adopt-identical/preserved paths. Gateway-owned capability documentation must contain the pinned routing section while retaining every existing local section.
6. Create one commit with the Preview base as sole parent and message `chore(bootstrap): adopt baseline from <source-sha-12>`.
7. Re-read default branch before creating a new ref; if moved, stop. Create branch ref without force. Re-read before PR creation; if moved, retain branch for inspection and report STALE_DESTINATION.
8. Create one issue-linked PR against the exact default branch, following the destination's draft policy; include `Closes #<issue-number>`. The Gateway child must not create its own Issue, branch, commit, PR, or workflow run.
9. Read back PR base/head, commit parent, changed filenames, modes, every changed-file SHA-256, destination manifest, the complete Gateway routing section in `.github/agent-capabilities.md`, and `AGENTS.md` content/length/pointers. APPLIED only after all checks pass.
10. If `requested_outcome=pr_only`, leave the PR in the destination-required review state (keep it draft when required). If `requested_outcome=merge_if_authorized`, inspect the destination's documented merge procedure and required exact-head checks, T0/evidence, dependency closure, CLA/contributor acceptance, and other local gates. For an event-driven authorized merge workflow, verify its exact `pull_request`/`pull_request_target` triggers and eligibility predicates, then transition the verified PR to ready-for-review only when all preconditions pass; this event is the authorized invocation. Wait for the workflow run correlated to the exact PR number, head SHA, and base SHA, and read back PR state, merge SHA, and reachability from the default branch. For an explicitly callable workflow/script, invoke only its documented interface. Do not substitute the generic GitHub merge endpoint, auto-merge, a bypass, or a weakened check for a required local procedure. If the Connector cannot invoke or observe the authorized path, report `MERGE_EXECUTION_UNAVAILABLE` with the exact required entry point and leave the verified PR open. If a local gate is unmet, report its exact result; do not describe the PR as merged.

## Post-adoption update routing

Adoption is a one-time ownership-establishment operation. After a successful adoption PR is merged, do not run this Skill again for routine updates. Route each future request by the live destination manifest:

| Destination state | Correct route |
|---|---|
| `bootstrap-manifest.json` absent | This Bootstrap Adoption Skill: read-only Preview, then one reviewed adoption PR. |
| Supported schema v1 | The registered v1-to-v2 migration, then validate and use the normal updater. |
| Valid schema v2 | Gateway GH-021 Template Update Preview/Apply using the immutable Bootstrap source SHA pinned by Gateway; do not re-adopt or hand-copy managed files. |
| Invalid/unknown schema or ambiguous ownership | Fail closed and resolve the exact migration/conflict first. |

For a schema-v2 adopter, the agent must:
1. Read the live manifest and confirm that the target is a valid adopter. Use only the immutable Bootstrap source SHA currently approved and pinned by Gateway GH-021; do not substitute a moving branch or caller-selected commit.
2. Create a Gateway Issue Inbox request with top-level `operation: "bootstrap.adoption"` and params `contract_version: 1`, `operation: "template_update_preview"`, and the exact pinned `source_commit`.
3. Continue only after a READY, read-only Preview returns the exact destination base SHA, plan digest, changed paths, ownership inventory, and conflicts. Review the entire plan; require `no_writes=true` and `writes_performed=false`.
4. Create a separate Gateway request with a new request ID and params `operation: "template_update_apply"`, the same source SHA, the exact Preview `destination_base_sha`, `plan_digest`, and deterministic `idempotency_key` returned by that Preview. Do not generate or substitute the key. Gateway rebuilds the Child result and Preview before Apply and rejects stale or altered inputs.
5. For an existing-PR update, include the same exact `existing_pr` object in Preview and Apply: `pull_request_number`, `tracking_issue_number`, `head_branch`, and `head_sha`. The plan digest and deterministic key bind this tuple.
6. Inspect the returned issue-linked PR, exact head SHA, verified paths/modes/content digests, and required CI. Merge only through normal target protections and read back the merged Manifest.
7. Never write directly to the target default branch, silently resolve a managed-file conflict, dispatch the deprecated target-local workflow, or treat a successful Apply response as a merged update.

Gateway files declared `externally-managed` are outside Bootstrap's updater ownership. When the user requests a Gateway update, invoke the canonical Gateway Skill in `UPGRADE` or `AUDIT` mode. It resolves the configured Gateway repository from the target locator, qualifies a newly reviewed immutable Gateway commit and strictly newer Skill version, reconciles the complete Gateway-owned bundle against its installed source, and updates the Gateway locator/lock plus changed Gateway files in one normal target PR. Keep `.github/agent-gateway.json` `gateway_ref` and `.github/agent-gateway-skill.json` `source.ref` identical. Do not overwrite consumer modifications or install a target-local updater/credential.

Bootstrap and Gateway have independent source SHAs, versions, ownership, and release lifecycles. A Bootstrap update does not upgrade Gateway-owned files; a Gateway UPGRADE does not replace Bootstrap-managed policy/workflows/scripts. If both are requested, qualify and plan both immutable source revisions, preserve their separate ownership, and use the repository's documented reviewed-PR process; never imply that one update automatically includes the other. Operational App installation/permissions and trusted-actor enrollment remain separate from repository-file synchronization.


For initial-adoption Apply, the target App write set is `contents:write`, `workflows:write`, `issues:write`, and `pull_requests:write`; the separate `BOOTSTRAP_CHILD` file-plan token remains read-only. For GH-021 Template Update permission qualification, use the exact operation-specific set: new-PR Preview `contents:read`; existing-PR Preview adds `issues:read` and `pull_requests:read`; new-PR Apply `contents:write`, `workflows:write`, `issues:write`, `pull_requests:write`; existing-PR Apply `contents:write`, `workflows:write`, `issues:read`, `pull_requests:read`. A read-only Preview qualification is not Apply authorization.

## Gateway child-skill handoff

Bootstrap adoption is not complete unless the Gateway child Skill has completed its `BOOTSTRAP_CHILD` planning and returned a machine-verifiable result. The child Skill owns Gateway source qualification and the exact Gateway-owned file bundle; Bootstrap's adapter owns the combined Preview/PR transaction. Invoke the Skill from the exact `gateway_ref` and version in the Bootstrap source config/lock. The child must return this result shape (no prose-only acceptance): `schema_version=1`, `mode=BOOTSTRAP_CHILD`, `status=READY`, `source_qualification.status=VERIFIED` with exact repository, numeric repository ID, immutable commit, visibility, App ID (null only when the pinned config explicitly has no App ID), and Skill version; `target_scope.status=VERIFIED` with exact target repository and destination base SHA; exact target/default-branch/base identity; exact source repository/repository ID/commit/visibility/App ID/version; and exactly three file entries for `.github/agent-gateway.json`, `.github/agent-gateway-skill.json`, and `.github/agent-capabilities.md`. Each file entry includes its exact source path, `owner=externally-managed`, Git mode, SHA-256, and base64 content. Generate the target locator and lock from the pinned templates by substituting only the verified repository identity, commit, visibility, optional App ID, and Skill version. Preserve null App ID; never infer or invent one. Do not return or modify Bootstrap-owned policy, workflow, or task scripts. No Issue, branch, commit, PR, workflow run, or merge is permitted in child mode.

Pass that result through `build_gateway_child_plan(...)` and `combine_composite_plan(...)`; never hand-construct or assume child validation. The child plan must include before/after hashes and modes, ownership, migration ID/rationale, and the routing-block digest. The composite digest must bind those fields plus the Bootstrap plan and AGENTS evidence. A missing child response, invalid pin, wrong target/base, missing file, mode mismatch, digest mismatch, ownership overlap, or capability merge conflict makes the whole Preview BLOCKED. Apply must reuse the exact child result and recompute the identical composite plan before writing.

The pinned Gateway capability document is the canonical home for the full **Required operation routing** section. Append only that exact section to an existing customized `.github/agent-capabilities.md` using the registered immutable base; preserve all other content. In `AGENTS.md`, keep only compact pointers to the skill catalog and `.github/agent-capabilities.md`. If an exact old managed routing block is present, replace only that exact block with the pointer. Preserve every unrelated instruction and block. For an existing file above 6500 characters, add only the compact pointers described above (at most 512 added characters); never shorten or rewrite it. Keep `trusted_actor_ids` empty: repository adoption must not enroll actors or grant authority. Do not copy the child Skill markdown into the target.

This repository-content installation does not install a GitHub App, grant App permissions, enable Actions, provision credentials, or enroll trusted actors. Those remain explicit operator-side prerequisites and must be reported separately. Never place Gateway secrets or tokens in the target.

## Retries and results
- Issue without verified PR is not APPLIED; branch without verified PR is PARTIAL.
- Never blindly retry ambiguous writes. Inspect marker, branch, parent/tree, PR, source/base pins and digests first. Reuse only an exact match; never overwrite divergent work.
- If base moved, rerun Preview; never rebase/carry the old plan.
- Results: READY, BLOCKED, STALE_DESTINATION, PARTIAL, APPLIED, ERROR. A dispatch, Issue, branch or unverified PR is never APPLIED.
- Report source/base/head SHAs, Issue/PR links, changed paths, exact-head CI and read-back. State the actual terminal PR state; report unmerged only when merge was not requested, was blocked, or did not complete.

## Consumer customization
Check `agent-customizations/skills/bootstrap-adoption.md`; if present, load it under the [Consumer Skill Customization Contract](../../../docs/architecture/skill-customization.md). It may narrow scope/add criteria, never weaken invariants.


## Gateway qualification and child execution

Before a Gateway-backed adoption or Template Update Preview/Apply, invoke `gateway.instance.qualify` (GH-022) for the exact target repository and the exact operation-specific `required_permissions` set. Require a `READY` qualification with the configured Gateway repository ID, immutable source commit and Skill version, operator-owned App ID, installation ID, target repository ID, visibility compatibility, allowlisted actor, and every required permission for the requested mode. Do not treat a `contents:read`-only qualification as authorization for Apply. A successful token mint alone is not a substitute for source and installation qualification.

The parent and child must produce **one composite canonical plan document and digest**. Execute the pinned Gateway Child in `BOOTSTRAP_CHILD` mode as a read-only operation. Its result must bind the exact Gateway source commit, target repository and destination SHA, manifest-declared child files, file modes, owners, SHA-256 digests, and complete Gateway routing block. Bootstrap validates the result and includes all three Gateway-owned destinations, reconciliation evidence, and AGENTS routing integration in the composite digest. A missing child response is reported as `MISSING` with blocker `GATEWAY_CHILD_RESULT_REQUIRED`; stale, malformed, or non-`READY` child results are reported as `BLOCKED`. All block Preview and Apply. Child mode must not create issues, branches, commits, pull requests, workflows, or merges.


The qualification result must include the exact attestation `GATEWAY_INSTANCE_QUALIFIED`; verify its `required_permissions` field explicitly before continuing. Missing attestation or permission evidence is a hard stop.


The adapter handoff is mandatory: invoke the pinned Gateway Skill and pass its exact machine-readable `BOOTSTRAP_CHILD` result to the Bootstrap planner as `gateway_child_result`. For the CLI adapter, provide the parsed result through `--gateway-child-result-file`; for a direct GitHub Connector adapter, pass the returned object without reserialization or field synthesis. Never substitute a placeholder, cached result from another target/base SHA, or inferred file content. The planner validates the result against the live target SHA and pinned Gateway identity on every Preview and again before Apply. Missing or malformed adapter output must return a stable blocker and must not create an Issue, branch, blob, tree, commit, ref, or PR.
