---
name: github-operation-routing
description: Choose an authorized GitHub execution path when an operation is privileged, unsupported by the connected integration, crosses execution surfaces, or its route is ambiguous; routine supported collaboration does not require this Skill.
---

# GitHub Operation Routing

## Mission

Choose the narrowest authorized execution path when a GitHub operation needs route selection. Routing is capability-based and action-specific; routine operations already supported by the connected integration follow compact repository guidance and do not require loading this full procedure.

## Authority and boundaries

- The user's current scope and the target repository's live governance are authoritative.
- Stronger target-local security and governance controls remain in force.
- This Skill defines portable routing principles. It is not an API proxy, token broker, general shell runner, or substitute for the target's policy.
- The connected GitHub integration, target-local Task-v1, and central GitHub Agent Gateway are distinct execution surfaces; availability of one does not imply availability of another.
- The [GitHub Agent Gateway](https://github.com/mojtaba-arvin/github-agent-gateway) owns its canonical Skill, implementation, capability registry, and privileged-operation contracts. This Skill does not duplicate those procedures.

## Classify each action independently

| Action class | Preferred route | Boundary |
|---|---|---|
| Ordinary GitHub collaboration and reads | Authenticated GitHub integration, when it exposes the exact operation | Routine repository, Issue, PR, branch, commit, and check operations do not require Gateway merely because Gateway exists. |
| Repository-local inspection and validation | Target-local Task-v1, only when installed and verified | Fixed `inspect`, `test`, and `build` tasks on an exact target SHA; use only the target's declared task contract and read-only permissions. |
| Privileged repository administration | Central Gateway, only when the exact capability is registered and the target is eligible | Require actor authorization, App installation, permission grant, resource scope, privacy eligibility, and the canonical typed request/result contract. |

Do not route an entire multi-step task through one surface when its actions have different classes.

## Read/query efficiency

- Prefer lightweight authenticated GraphQL queries for GitHub reads and collection discovery. Request only the fields needed for the current decision.
- For inventories, use cursor connections and continue until `hasNextPage=false`; Search results are discovery aids, not complete inventories.
- Use targeted follow-up GraphQL reads only for objects selected by the initial result. Avoid N+1 queries and repeated broad reads.
- Do not use REST as the default read path. Use it only when the active integration cannot expose the exact required data or action through GraphQL, and record why. If REST pagination is necessary, exhaust every page and treat a failed page as incomplete evidence.
- Use the authorized GitHub integration or registered Gateway capability for mutations. Do not replace a missing mutation capability with improvised raw REST/GraphQL calls or `gh api`.


## Capability preflight

Before execution:

1. Resolve the exact target repository, visibility, default branch, and relevant local instructions.
2. Verify that the selected integration exposes the exact requested operation.
3. For Task-v1, verify target installation, the fixed task type, the immutable target SHA, the task script at that SHA, and the declared read-only permissions. Task-v1 is not an API proxy and cannot perform privileged administration.
4. For Gateway, verify the exact operation in the live capability registry, actor authorization, App installation, granted permissions, resource scope, and the target's privacy eligibility.
5. A public Gateway Inbox must not receive private, internal, or unknown target identifiers or operational metadata. Private targets require an explicitly configured private, operator-controlled Gateway deployment.
6. Treat documentation, workflow files, and historical successful runs as design evidence—not proof that a capability is currently available.

Task-v1 installation and central Gateway availability are independent. Never infer one from the other.

## Gateway request construction and preflight validation

This procedure is mandatory for every central Gateway Issue Inbox operation: GH-005, GH-021, GH-022, GH-023, workflow, GraphQL, and future registered capabilities. It does not change the ordinary-connector route for routine operations.

### 1. Decide whether this exact action needs Gateway

- Use the authenticated GitHub integration when it exposes the exact ordinary action and target policy permits it.
- Use Gateway only when the user explicitly requires it or the active connector lacks the exact operation and that operation is registered in the configured Gateway.
- Classify each action independently. Do not send routine reads, comments, or ordinary PR collaboration through Gateway merely because a Gateway exists.
- If the operation is absent from the deployed runtime registry, stop and report the missing capability. If it exists at runtime but is absent from the consumer's pinned Skill, apply the compatibility rules below; never silently treat the old Skill as current server state. Do not substitute raw REST/GraphQL, gh api, Task-v1, another repository, or an unrelated workflow.

### 2. Resolve and verify the configured Gateway instance

1. Read `.github/agent-gateway.json` and `.github/agent-gateway-skill.json` from the exact target revision when installed.
2. Require the repository locator, numeric repository ID, App ID, visibility, full 40-character `gateway_ref`, and Skill version. Require the Skill lock's repository, ref, path, and version to agree with the config.
3. When no target config exists, use only complete operator-supplied instance configuration. Never infer the owner/repository from examples, history, upstream defaults, or the target's name.
4. Verify repository identity and visibility against live metadata. Apply public/private eligibility rules before disclosing target identifiers to the Inbox. If identity, visibility, installation, permission, or trust is unknown or mismatched, stop before creating an Issue.

### 3. Resolve the immutable consumer pin and the live Gateway runtime separately

The consumer pin and the Gateway runtime answer different questions. Never collapse them into one source of truth.

1. **Consumer identity and procedure:** resolve the exact immutable pin from the target's `.github/agent-gateway.json` and `.github/agent-gateway-skill.json`. Fetch the canonical Skill, `VERSION`, and pinned schemas from that exact full `gateway_ref`. Verify the lock's repository, ref, path, and version against the config and pinned files. This pin is the consumer's reviewed compatibility baseline; do not silently rewrite it or fetch a floating Skill as a replacement. If the exact immutable pin cannot be read or verified, stop without creating an Inbox Issue.
2. **Live implementation:** resolve the configured Gateway repository's current default-branch SHA from GitHub metadata. Inspect its current capability catalog, `gateway/api_contract.py`, request schemas, dispatch/handler code, relevant workflow files, and tests at that exact SHA. A README, capability table, old successful run, connector action name, or route string alone is not proof that the operation can execute.
3. **Deployed runtime:** identify the exact Gateway SHA that will process the request from the current queue/dispatch workflow and its run evidence. After submission, use the queue marker and Apply run to confirm the actual `gateway_sha`. If the deployed SHA is not the inspected SHA, inspect the deployed SHA before relying on its behavior. Never assume that current `main` is already deployed.
4. **Operation contract:** at the exact deployed SHA, verify the route, operation-specific schema/validator, strict parameter contract, dispatcher/handler, target scope, permission requirements, and relevant tests. Record the full SHA and blob identities for the files that establish the contract. Validate the request against the schema and operation registry that the deployed runtime actually uses.
5. **Compatibility decision:**
   - The pinned Skill governs the consumer's procedure and security boundaries; the deployed Gateway code governs which routes actually execute.
   - A read-only operation introduced after the consumer pin may be used only when its deployed route and handler are verified, the request envelope remains compatible with the pinned protocol, the exact target is independently qualified for the required read permissions, and the operation has a clear bounded read-only scope.
   - A mutation absent from the pinned Skill or its documented compatibility contract is **not** authorized merely because a newer runtime registers it. Require a reviewed consumer Skill/lock upgrade or an explicit versioned compatibility contract, plus fresh target qualification and normal authorization.
   - If the pinned and deployed schemas/protocols are incompatible, runtime identity is unknown, or any required implementation layer cannot be inspected, fail closed before mutation. For read-only diagnostics, report the precise gap rather than guessing.
6. **No historical inference:** a previous qualification, request, or successful run proves only the exact target, permission set, Gateway SHA, operation, and time captured by that evidence. Requalify when the target, permission, App installation, Gateway SHA, or operation changes.

Do not use the latest source as a silent replacement for the pinned Skill, and do not use the old pin as a substitute for inspecting the deployed implementation. Keep both identities in the execution record.

### 4. Construct the exact request envelope

Construct one JSON object with exactly these top-level keys and no others:

- `schema_version`: the deployed runtime schema's required constant, after protocol compatibility with the exact immutable pin has been established.
- `request_id`: a new unique identifier satisfying the deployed runtime schema.
- `operation`: the exact registered operation name.
- `target`: the exact verified `owner/repository` target object.
- `params`: only operation-specific parameters declared by the deployed runtime registry. Include required parameters and any optional parameters needed for the requested operation (for example, `description` for `rest.repository.metadata.update`); reject every key not declared by that operation, even if the top-level schema permits additional properties.

Do not add actor identity, requester, URL, host, token, private key, installation token, JWT, or other metadata unless the pinned schema and registry explicitly define that field. Do not fence the JSON in the Issue body. Preserve the required `gateway-request:v1` first-line marker.

### 5. Generate safe identifiers; never pass raw timezone text

- Apply the pinned schema's identifier pattern and length limits before submission. The current request contract requires `request_id` length 8–128 and the following pattern:

```regex
^[A-Za-z0-9][A-Za-z0-9._:-]{7,127}$
```

- Never put a raw ISO timestamp containing a timezone offset such as `+04:00` into an identifier; plus is not permitted by this request-ID pattern.
- Parse timezone-bearing timestamps as datetimes, convert them to UTC, and format them as digits and safe separators such as `YYYYMMDD-HHMMSS`. Store the original timestamp separately only when the operation schema defines a timestamp field.
- Build a new identifier from a validated stable prefix, normalized UTC timestamp, and fresh unique suffix. Do not repair an invalid ID by deleting characters, broad regex substitutions, or unchecked punctuation replacement; those transformations can collide.
- If a proposed `request_id` or `observation_id` is invalid, rebuild it before envelope validation and before any Issue write. Revalidate the rebuilt value against the exact pinned schema. Use separate identifiers where the operation requires both fields.

Example identifier construction (input must include an explicit timezone):

```python
from datetime import datetime, timezone
from secrets import token_hex

raw_timestamp = "2026-12-11T17:42:00+04:00"
parsed = datetime.fromisoformat(raw_timestamp.replace("Z", "+00:00"))
if parsed.tzinfo is None:
    raise ValueError("timestamp must include a timezone")
utc_stamp = parsed.astimezone(timezone.utc).strftime("%Y%m%d-%H%M%S")
request_id = f"openstrategist-portfolio-{utc_stamp}-{token_hex(4)}"
```

The generated value must still pass the pinned schema; an example is not permission to bypass validation.

### 6. Validate completely before creating the Issue

Before any Gateway Inbox write:

1. Validate the complete envelope with a Draft 2020-12 JSON Schema validator loaded from the exact deployed runtime schema, after confirming compatibility with the consumer's exact immutable pin.
2. Validate operation-specific `params` against the strict registry contract from that same deployed runtime SHA.
3. Check required fields, types, enums, patterns, lengths, exact target identity, permission prerequisites, privacy eligibility, actor trust, and unique request/idempotency identifiers.
4. Confirm the operation is registered and enabled for the exact target installation.
5. Search the configured Inbox for an existing identical request ID. If it exists, continue reading that same request; do not create a duplicate.

If any check fails, correct source data or regenerate the identifier and validate again. If the schema/registry remains unavailable, the pin/runtime compatibility is unproven, or any field remains invalid, stop without creating an Inbox Issue. Never submit a knowingly malformed envelope and rely on Gateway rejection as validation.

### 7. Submit once, then inspect the terminal response and target

- Create exactly one Issue in the verified configured Gateway repository only after every preflight check passes.
- Read that same Issue until terminal `gateway-result:v1` is available. Correlate the exact request ID, operation, target, capability ID, and result.
- If Gateway rejects the request, inspect the precise validation, authorization, privacy, installation, permission, or capability failure. Do not claim success or retry with broader permissions or an alternate unapproved API.
- If the operation is not registered, report the missing capability and route its implementation through Gateway's normal PR governance when in scope. Do not invent a replacement operation.
- A successful workflow run, Issue creation, queued request, Preview, partial child result, or `PULL_REQUEST_CREATED` nested inside a failed protocol result is not by itself terminal success.
- Require terminal protocol status and independently read back the target resource: exact ref SHA, PR/Issue identity and head/base, release/tag target, workflow conclusion, or other operation-specific postcondition. If terminal status conflicts with a possibly completed write, inspect target state before retrying and report both facts accurately.
- Claim completion only after the operation-specific postcondition is independently verified.

## Execution rules

- Use the authenticated integration directly when it supports the ordinary action and target policy permits it.
- Use Task-v1 only for its fixed, repository-local task contract. Never use it to proxy arbitrary API calls, credentials, or privileged writes.
- For privileged operations assigned to Gateway, use only the canonical typed Gateway workflow. Do not substitute Task-v1, raw API calls, a target-local privileged workflow, or an unrelated repository as a runner.
- If a required Gateway capability is missing and extending Gateway is explicitly in scope, implement and test the bounded capability in the Gateway repository through its normal governance. Otherwise report the precise missing capability, permission, scope, or privacy prerequisite.
- Never request PATs, App private keys, installation tokens, or secret values from the user.
- Owner-run commands are exceptional: reserve them for genuine owner-local actions or an explicitly authorized fallback. Explain why the connected integration and Gateway cannot perform the operation; do not leave agent-owned preparation unfinished.

## Shared Bootstrap template updates

For an existing schema-v2 Bootstrap adopter, agents MUST use the configured central Gateway's GH-021 Template Update Preview/Apply mode. Do not dispatch `.github/workflows/template-update.yml`; it is a read-only deprecation shim. Do not use the destination's `GITHUB_TOKEN`, a target-local privileged workflow, or an improvised CLI/API fallback for agent-driven updates.

### Canonical source and Gateway child freshness gate

Before submitting any new schema-v2 GH-021 Template Update Preview:

1. Read the exact destination `.github/agent-gateway.json` and `.github/agent-gateway-skill.json`; require the configured repository/ref and lock source/ref/version to agree. Resolve the live deployed Gateway SHA separately from the consumer pin, qualify the exact target installation and operation permissions, and inspect the deployed GH-021 implementation before creating the request.
2. At the exact configured Gateway immutable ref, inspect `gateway/api_contract.py`. For a **new** `template_update_preview`, use only the primary `BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMIT` value. The `BOOTSTRAP_TEMPLATE_UPDATE_SOURCE_COMMITS` collection is a compatibility allowlist, not a menu of equally current sources. A compatibility-only/historical SHA may be reused only to continue a previously admitted Preview/Apply pair that is already bound to that exact SHA; it must never be selected for a new Preview. Cross-check the capability document's current Template Update pin against the registry constant. If the primary constant and capability document disagree, fail closed and create a contract/documentation Issue.
3. Compare the installed Gateway SHA/version with the Gateway child source required by the current Bootstrap Template Update source. If the installed child is older or inconsistent, invoke the canonical Gateway Skill's `UPGRADE` procedure first and complete its normal issue-linked target PR. Re-read both locator and lock after merge, then rerun the Bootstrap Template Update Preview. GH-021 updates only Bootstrap-managed paths; Gateway-owned child files are `externally-managed` and must be upgraded through the Gateway Skill, not by selecting an older Bootstrap source.
4. Never copy `source_commit` from an older Gateway Issue, a previous failed request, a release-note entry, or a historical compatibility record. Never choose an older Bootstrap source to work around `GATEWAY_CHILD_QUALIFICATION_FAILED`, `GATEWAY_CHILD_PLAN_INVALID`, `BOOTSTRAP_CHILD_FILES_INVALID`, or manifest-contract errors. Diagnose the exact child pin/source mismatch and upgrade the Gateway child when required. Do not change the body of an admitted Gateway request; a corrected attempt requires a new Gateway Issue with a unique request ID.

1. Complete the Gateway privacy preflight for the exact target. A public Gateway Inbox may receive only positively verified public target identifiers and metadata; use the operator's private Gateway for private targets.
2. Verify that the exact target is installed in the configured Gateway App and that GH-021 `bootstrap.adoption` is enabled for `template_update_preview` and `template_update_apply`.
3. Resolve the Gateway-approved immutable Bootstrap source SHA. Callers cannot select an arbitrary source revision.
4. Create exactly one Gateway Issue Inbox Preview request:
   - Title: `[Gateway Request] bootstrap.adoption — OWNER/REPOSITORY`
   - Body first line: `gateway-request:v1`; next content is the complete JSON envelope, not a fenced code block.
   - Top-level operation: `bootstrap.adoption`.
   - For a new-PR update, params are exactly `contract_version: 1`, `operation: "template_update_preview"`, and the Gateway-approved `source_commit`; for an existing-PR update, add the `existing_pr` binding described below.
   - The existing-PR `existing_pr` object contains `pull_request_number`, `tracking_issue_number`, `head_branch`, and `head_sha`, and must be identical in Preview and Apply.
5. Wait for the terminal Gateway result. Continue only when it reports READY and `no_writes=true`, `writes_performed=false`. Review the exact changed path set, ownership, conflicts, destination base SHA, plan digest, and Preview-generated deterministic `idempotency_key`.
6. Create a separate Apply request with a new request ID and params `contract_version: 1`, `operation: "template_update_apply"`, the same source commit, the exact Preview `destination_base_sha` and `plan_digest`, and the exact `idempotency_key` returned by that Preview. For an existing-PR update, include the same `existing_pr` object used in Preview. Do not generate, recompute, or substitute the key.
7. Gateway rebuilds the read-only Gateway Child result and Preview before Apply. It rejects stale base/digest/key and injects commit identity only from the trusted actor map. Apply uses the exact target-scoped App Installation Token plus a separate read-only child token; for a new PR it requests Contents:write, Workflows:write, Issues:write, and Pull requests:write; for an existing PR it requests Contents:write, Workflows:write, Issues:read, and Pull requests:read. A new-PR Preview uses Contents:read only; an existing-PR Preview also uses Issues:read and Pull requests:read.
8. Verify the returned PR number, exact head SHA, changed paths, Git blob type/mode/content digests, and all required checks. Merge only after normal target protections pass; then read back the merged Manifest and exact default-branch SHA.

The Template Update API is credential-agnostic: Bootstrap receives an injected GitHub API client and optional trusted commit identity, never an App private key, JWT, Installation Token, PAT, or implicit local identity. The old target-local workflow remains only as a read-only deprecation shim and must never be treated as the update route.

The local `make template-update` route is an optional maintainer/developer fallback only when a local Bootstrap checkout is intentionally available. It is not the normal agent route.

## Workflow startup diagnostics

Use this procedure when a GitHub Actions run reports `startup_failure`, especially when its Jobs API result is `total_count: 0`.

1. Fetch the exact workflow run and attempt metadata: run ID, attempt, event, workflow ID/path, head SHA/ref, status/conclusion, timestamps, actor, and any available request/correlation IDs.
2. Fetch the run's check suite and check runs. GitHub defines `startup_failure` as a **check-suite** conclusion, not a check-run conclusion. A check suite normally contains one check run per workflow job; when the Jobs API and check-run collection are both empty, there are no job-level logs to inspect. Do not invent a failed job, runner, step, annotation, or log.
3. Inspect the exact workflow file at the failed run's head SHA and the workflow's enabled/disabled state. Compare the failed run with a successful run on the same repository, including event type, ref, commit, workflow path/ID, reusable-workflow dependencies, and applicable repository/organization Actions policy. Do not assume that a successful push-triggered run proves an issue-comment or dispatch event can start.
4. Query only endpoints supported by the active integration or the deployed Gateway registry. A connector's lack of an endpoint does not prove GitHub lacks the data; a route present in source does not prove the deployed runtime exposes it. If check-run annotations or a settings endpoint are unavailable, record that exact access gap and use a supported route or request a reviewed Gateway capability. Do not improvise raw REST/CLI fallbacks when Gateway is required.
5. Distinguish evidence levels: workflow file exists; workflow is enabled; event was accepted; check suite was created; jobs/check runs were created; a runner started; a job completed. Do not infer a later stage from an earlier one.
6. If the same zero-job startup failure reproduces across distinct events or a minimal independent workflow, preserve exact run IDs/attempts, UTC timestamps, check-suite IDs, job counts, workflow IDs/SHAs, and any GitHub request IDs. Escalate to GitHub Support only after the repository-side comparisons and supported read routes are exhausted. State what is known and unknown; do not label it a provider incident without evidence.

GitHub references:
- [Status checks](https://docs.github.com/en/pull-requests/reference/status-checks) defines `startup_failure` as a check-suite status.
- [Using workflow run logs](https://docs.github.com/en/actions/how-tos/monitor-workflows/use-workflow-run-logs) explains that each workflow run creates a check suite containing a check run for each job.
- [Troubleshooting workflows](https://docs.github.com/en/actions/how-tos/troubleshoot-workflows) covers trigger, execution, billing, and runner diagnosis.

## Verification

A successful API response is not completion. Read the target state back and verify the resulting resource.

Use explicit states where relevant:

- `AVAILABLE_VERIFIED`
- `INSTALLED_UNVERIFIED`
- `APPLIED_UNVERIFIED`
- `BLOCKED_CAPABILITY`
- `BLOCKED_AUTHORIZATION`
- `BLOCKED_PRIVACY`
- `BLOCKED_EXECUTION`
- `NOT_APPLICABLE`

For PRs, verify the exact current head and required checks before merge. For Gateway execution, correlate the request, workflow run, target SHA, job creation, and terminal result.

## Acceptance

- Each action uses a route authorized for that exact operation and target.
- No privileged mutation is routed through Task-v1 or an improvised API/CLI fallback.
- Private target data is never sent to a public Gateway Inbox.
- Capability claims are backed by current evidence and target state is read back.
- Stronger target-local controls are preserved.

## Consumer customization

Before applying this Skill, check for `agent-customizations/skills/github-operation-routing.md` in the target repository. If present, load it as an optional additive extension and apply the [Consumer Skill Customization Contract](../../../docs/architecture/skill-customization.md). The extension may narrow scope or add local context and acceptance criteria; it may not weaken canonical invariants or stronger target-local controls.

