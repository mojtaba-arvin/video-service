---
name: bootstrap-adoption
description: Retrofit Bootstrap-managed capabilities into an existing non-template repository using a read-only Preview and a verified issue-linked PR through the authenticated GitHub integration.
---

# Bootstrap Adoption

## Trigger
Load when the user asks to add, retrofit, or adopt GitHub Repository Bootstrap capabilities into an existing repository not created from the Bootstrap template. Do not use for new template creation, schema-v2 routine updates, schema-v1 migration, or standalone installation of one Skill.

## Mission
The agent is the single entry point and coordinates Bootstrap plus its required Gateway child Skill. Use the authenticated GitHub integration's typed repository, Git-object, Issue, and PR operations; no destination clone, local GitHub CLI, package installation, PAT, or target-side secret is required.

Bootstrap's Python helpers define the deterministic Bootstrap-owned path rules and manifest semantics. The agent adapter owns the composite transaction and combines those results with the exact Gateway child plan; the helpers alone are not a complete Gateway-enabled adoption executor. Gateway-specific qualification, installation, lock generation, and operation routing are owned exclusively by the canonical `github-agent-gateway` Skill. Follow [the adoption architecture](../../../docs/architecture/bootstrap-adoption-architecture.md) and [execution contract v1](../../../docs/architecture/adoption-execution-contract.md). Do not ask the user to install Gateway, supply its repository/ref, or fetch its Skill manually: Bootstrap resolves its pinned Gateway config and lock, loads the canonical child Skill at that immutable SHA, and delegates Gateway work to it.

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
6. Apply the target's Branch Lifecycle Skill before any branch creation. Inventory all remote refs, open PR head refs, active workflow refs, and documented pre-PR checkpoints. Classify each non-default branch as active (with evidence), historical (only after the relevant PR/workflow/checkpoint lookups completed), or unresolved. Use the target's own active-branch limit. Raw branch count is not active capacity. If inventory is incomplete and unresolved refs could bring the active count to the limit, report `BRANCH_CAPACITY_UNKNOWN` and do not create a branch. Do not delete branches unless the user separately authorized cleanup and the target's exact safe-cleanup procedure is satisfied.

No target writes during preflight or Preview.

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
6. Plan AGENTS.md additively: apply Bootstrap's catalog pointer using the exact markers/guidance in `adoption.py`, then append the complete **Required operation routing** block returned by the Gateway child Skill from its pinned `templates/agent-capabilities.md`. Use distinct stable markers for the Gateway block. Preserve all existing text; no-op only when each complete block is already present; block partial markers, conflicting content, or unreadable/non-UTF-8 content. Never replace the file with a generated template.
7. Build the target-specific manifest with Bootstrap helper semantics plus the Gateway child plan: set target repository/default branch/profile and creation method `adopted-existing-repository`; clear Bootstrap owner settings; preserve the qualified Gateway component pin; record `.github/agent-gateway.json`, `.github/agent-gateway-skill.json`, all Gateway-owned workflows/templates/scripts, and Gateway capability metadata as `externally-managed`; set trusted actors empty; reset verification to `NOT_VERIFIED`; record immutable Bootstrap and Gateway source/base provenance; set distribution to existing-repository adoption, observed state `NOT_OBSERVED`, exact combined applied operations and empty migration history; retain selected managed paths/digests; mark excluded paths and AGENTS.md repository-owned; never copy source-owner digests for owner-managed/repository-owned files.
8. Validate the destination manifest against the pinned schemas/matrix.
9. Build one composite canonical plan document: include the Bootstrap plan plus the Gateway child's exact sorted paths, modes, SHA-256 digests, ownership, source repository/ref/version, AGENTS routing block, and conflicts. Canonicalize as UTF-8 JSON (sorted keys, compact separators, no NaN/Infinity) and hash it. Bind target, default branch, destination base, both immutable source SHAs, profile, all operations, ownership and conflicts; exclude timestamps/transport metadata. A Bootstrap-only digest is insufficient.
10. Show target/base SHA, source SHA, profile, create/adopt-identical/preserved/conflict counts, all conflicts, exact changed paths, per-path source and destination verification (expected/actual SHA-256 and mode), and plan digest when READY. Use stable blocker codes and include the exact path and expected/observed values; never report only "verification incomplete". State explicitly that no writes occurred.

The request and canonical plan bind `requested_outcome`: `pr_only` by default, or `merge_if_authorized` only when the user explicitly requested a merge. The outcome is part of the plan digest. Branch-capacity uncertainty is an Apply-admission blocker, not a reason to disguise a valid read-only file plan as a source-integrity failure.

Preview creates no Issue, branch, ref, commit, PR, workflow run, or setting change. Any conflict => BLOCKED; never Apply.

## Apply (only after explicit authorization)
1. Re-read target metadata/default branch; it must equal Preview. Re-read manifest (still absent), source reachability and all relevant bytes/modes. Recompute plan/digest; exact match required.
2. Create/reuse tracking Issue with marker `bootstrap-adoption-source:<source-sha>:destination:<base-sha>:profile:standard-agent`, title `[Bootstrap adoption] Add shared baseline (<source-sha-12>)`, and source/base/profile/path details.
3. Re-run the target's branch inventory immediately before branch creation. Require `capacity=AVAILABLE`; do not infer capacity from total remote refs. Use target branch policy; canonical name when allowed: `chore/issue-<issue-number>-bootstrap-adoption-<source-sha-12>`.
4. If branch exists, inspect it; never overwrite. Reuse only if sole parent is exact Preview base, all planned paths/modes/digests match, and its open PR links the Issue with exact base/head. Otherwise PARTIAL/BLOCKED.
5. Create blobs, then one Git tree based on the exact base tree. Include only non-conflicting create paths from both Bootstrap and Gateway child plans, AGENTS.md if create/append, the Gateway locator/lock/capability documentation, and destination-specific manifest. Omit adopt-identical/preserved paths.
6. Create one commit with the Preview base as sole parent and message `chore(bootstrap): adopt baseline from <source-sha-12>`.
7. Re-read default branch before creating a new ref; if moved, stop. Create branch ref without force. Re-read before PR creation; if moved, retain branch for inspection and report STALE_DESTINATION.
8. Create one issue-linked PR against the exact default branch, following the destination's draft policy; include `Closes #<issue-number>`. The Gateway child must not create its own Issue, branch, commit, PR, or workflow run.
9. Read back PR base/head, commit parent, changed filenames, modes, every changed-file SHA-256, destination manifest and additive AGENTS.md. APPLIED only after all checks pass.
10. If `requested_outcome=pr_only`, leave the PR in the destination-required review state (keep it draft when required). If `requested_outcome=merge_if_authorized`, inspect the destination's documented merge procedure and required exact-head checks, T0/evidence, dependency closure, CLA/contributor acceptance, and other local gates. For an event-driven authorized merge workflow, verify its exact `pull_request`/`pull_request_target` triggers and eligibility predicates, then transition the verified PR to ready-for-review only when all preconditions pass; this event is the authorized invocation. Wait for the workflow run correlated to the exact PR number, head SHA, and base SHA, and read back PR state, merge SHA, and reachability from the default branch. For an explicitly callable workflow/script, invoke only its documented interface. Do not substitute the generic GitHub merge endpoint, auto-merge, a bypass, or a weakened check for a required local procedure. If the Connector cannot invoke or observe the authorized path, report `MERGE_EXECUTION_UNAVAILABLE` with the exact required entry point and leave the verified PR open. If a local gate is unmet, report its exact result; do not describe the PR as merged.

## Gateway child-skill handoff

Bootstrap adoption is not complete unless the Gateway child Skill has completed its `BOOTSTRAP_CHILD` planning and its non-conflicting Gateway-owned bundle is included in the same adoption PR. The child Skill owns Gateway bundle selection and qualification; Bootstrap's agent adapter owns the combined Preview/PR transaction. The target's generated `.github/agent-gateway.json` inherits the exact configured Gateway repository and immutable SHA from the pinned Bootstrap source config/lock. Keep `trusted_actor_ids` empty: repository adoption must not enroll actors or grant authority. The canonical Skill is loaded from the exact `gateway_ref` in the Bootstrap source config/lock. Do not duplicate its implementation or copy its Skill markdown into the target. Install only the Gateway-owned locator, Skill lock, and capability documentation prescribed by the child Skill. Do not copy Bootstrap-owned policy, workflow, or task scripts from the Gateway bundle; those come from Bootstrap's own pinned manifest. The configured Gateway locator is inherited from the pinned Bootstrap configuration; no extra user command or manually supplied `OWNER/REPOSITORY` is part of adoption.

This repository-content installation does not install a GitHub App, grant App permissions, enable Actions, provision credentials, or enroll trusted actors. Those remain explicit operator-side prerequisites and must be reported separately. Never place Gateway secrets or tokens in the target.

## Retries and results
- Issue without verified PR is not APPLIED; branch without verified PR is PARTIAL.
- Never blindly retry ambiguous writes. Inspect marker, branch, parent/tree, PR, source/base pins and digests first. Reuse only an exact match; never overwrite divergent work.
- If base moved, rerun Preview; never rebase/carry the old plan.
- Results: READY, BLOCKED, STALE_DESTINATION, PARTIAL, APPLIED, ERROR. A dispatch, Issue, branch or unverified PR is never APPLIED.
- Report source/base/head SHAs, Issue/PR links, changed paths, exact-head CI and read-back. State the actual terminal PR state; report unmerged only when merge was not requested, was blocked, or did not complete.

## Consumer customization
Check `agent-customizations/skills/bootstrap-adoption.md`; if present, load it under the [Consumer Skill Customization Contract](../../../docs/architecture/skill-customization.md). It may narrow scope/add criteria, never weaken invariants.
