---
name: actions-policy-blocker-remediation
description: Diagnose and remediate proven GitHub Actions event-policy startup blockers without weakening workflow or repository security. Invoke only after evidence identifies event-policy rejection as the root cause.
---

# GitHub Actions Policy Blocker Remediation

## Invocation and applicability

**Category:** GitHub Actions & CI Governance.  
**Trigger:** When a reproducible GitHub Actions run is blocked before job execution by a repository/organization/enterprise event policy.  
**Do not invoke:** A failing test, workflow syntax/runtime bug, missing secret, runner outage, quota exhaustion, or ordinary CI diagnosis without event-policy evidence.

## Mission and completion boundary

Resolve verified GitHub Actions event-policy blockers without weakening workflow security, required checks, branch protection, or trust boundaries. The target repository is explicitly named by the user; never expand scope.

**A manual owner command is exceptional, not the default completion path.** First determine whether the exact policy operation is registered in the canonical Gateway capability catalog. If it is, route it through Gateway and verify its result. If it is not, extend Gateway when that work is in scope; otherwise report the precise missing capability. Provide an owner-local command only when the action genuinely requires the owner's local authenticated session or the user explicitly authorizes that fallback. Complete all agent-owned preparation before handing it over.

Do not force a code change or PR when the workflow is already correctly implemented and the blocker is exclusively an Actions event policy. In that case, finish the diagnosis and evidence record, then use the registered Gateway capability if available. If no such capability exists, extend Gateway when authorized or report the exact capability blocker; provide an owner-local command only when the owner session is genuinely required or explicitly authorized.

## GitHub operation routing

Follow the compact routing rules in AGENTS.md. Load GitHub Operation Routing only for privileged, unsupported, cross-surface, or ambiguous operations; for privileged Gateway work, follow the central Gateway routing procedure in the repository root `AGENTS.md`, under “GitHub operations and repository-local execution” and “Executable central Gateway routing”.

## 1. Establish the exact target and reproduce the blocker

1. Confirm the exact `owner/repository` and workflow path from the user's request or live failing run. Do not use a remembered repository or workflow path.
2. Read target-local `AGENTS.md`, `README.md`, contribution/security guidance, relevant workflow files, called scripts, tests, and existing Issues/PRs. Target-local policy is authoritative.
3. Inspect repository visibility, default branch, current workflow file at the relevant base/head, workflow enabled state, trigger events, permissions, environment/secret use, concurrency, reusable workflows, and all referenced scripts/actions.
4. Fetch the exact failing workflow run, event, head SHA, jobs, and logs. Confirm whether the failure is a zero-job `startup_failure`, an actual job failure, a runner/queue issue, or a skipped/cancelled run.
5. Inspect repository Actions policies and, where accessible, organization/enterprise policy context. Record the exact API response and whether the caller can administer repository Actions settings.
6. Compare failing and successful runs by date, event, workflow path, repository visibility, and exact SHA. Never infer an event-policy block solely from a generic red badge.

### Root-cause classification

Classify the failure before proposing a settings mutation:

- **EVENT_POLICY_BLOCKED**: evidence shows GitHub rejected/blocked the workflow event before jobs were created; the active Actions event policy excludes that event; and the observed failure matches the documented platform policy.
- **WORKFLOW_INVALID**: syntax, schema, invalid trigger, invalid reusable-workflow reference, or workflow configuration error.
- **PERMISSION_DENIED**: token/job permissions, repository Actions permissions, fork restrictions, or environment authorization prevented execution after workflow admission.
- **RUNNER_OR_QUEUE**: runner unavailable, concurrency, capacity, or queue delay.
- **WORKFLOW_CODE_FAILURE**: a job started and failed in a step.
- **ORG_OR_ENTERPRISE_POLICY**: a higher-level policy prevents the event or repository-level remediation.
- **UNKNOWN**: evidence is incomplete or contradictory.

For a public repository using `pull_request_target`, check the current GitHub documentation and effective policy for the documented default event restrictions and enforcement date. Treat platform behavior as time-sensitive; verify the current docs instead of hard-coding an old date as a timeless fact.

Do not emit an Actions-policy command for any classification other than a verified repository-scoped `EVENT_POLICY_BLOCKED`. For `ORG_OR_ENTERPRISE_POLICY`, identify the owning administrator and do not pretend a repository policy can override it.

## 2. Security review before any edit

For a trusted workflow such as `pull_request_target`, inspect the complete trust boundary:

- The workflow must not check out or execute untrusted pull-request head code with a privileged token.
- Use the trusted base revision for policy/configuration inspection; validate untrusted metadata as data.
- Keep `permissions` least-privilege and explicit. Use read-only permissions unless a specific trusted operation demonstrably needs more.
- Pin third-party actions to immutable commit SHAs where target policy requires it; do not broaden permissions to compensate for an event-policy block.
- Do not expose secrets in logs, artifacts, PR comments, command output, or generated files.
- Keep path filters, job conditions, concurrency, and required aggregate-check behavior intact.
- Never switch a trusted `pull_request_target` workflow to `pull_request` merely to make it start. Never execute PR code in a privileged context.
- Never remove, rename, make optional, or weaken a required check to get a green PR.
- Never add an admin bypass, change merge protections, or grant repository-wide event permission when a workflow-scoped policy is supported.

If the workflow itself is unsafe or invalid, prepare and validate the necessary code correction first. Do not ask the owner to change settings until the repository-side work is complete and the intended workflow is ready.

## 3. Prepare all agent-owned repository work

Before submitting a Gateway request or showing any justified owner-local command:

1. Decide whether the target workflow/code/docs actually need changes. Avoid cosmetic or speculative edits.
2. If changes are needed, create/reuse a relevant target Issue, create a target-compliant Issue-linked branch, implement the complete fix, add/update focused tests, run available validators, open a PR, and inspect its complete diff.
3. Ensure the PR is in the intended final state before owner settings change: no missing files, no pending code authoring, no unresolved agent-owned preparation. Keep the PR unmerged if the policy gate itself is required to pass before merge.
4. Record the exact workflow path, event name, target repository, PR/head SHA (if applicable), current failing run IDs, and the precise expected policy.
5. If no repository change is needed, document why: the workflow is already correctly configured and the failure is external event admission only. Do not create a no-op PR.
6. Do not publish private control-plane instructions, names, IDs, or paths in the target repository. Target Issues/PRs must stand alone.

The desired repository policy must be as narrow as the platform supports:
- Target: the exact repository.
- Enforcement: `active`.
- Workflow path condition: include only the exact workflow path; exclude list empty unless a verified target-specific exclusion is necessary.
- Rule: `restrict_action_events`.
- Allowed events: preserve any existing allowed events and add only the blocked event required by this workflow.
- Do not add actor restrictions or unrelated permissions.

## 4. Route the policy mutation through the canonical capability

1. Read the canonical Gateway Skill and inspect the live capability catalog for an exact repository Actions-policy operation. Do not infer support from a generic ruleset capability or a documentation example.
2. Verify target visibility before any Inbox request. The public Gateway Inbox must not receive private, internal, or unknown target identifiers or metadata. A private target requires an explicitly configured private Gateway deployment/inbox.
3. If the exact operation is registered and the target is eligible, submit the typed allowlisted request through Gateway. Bind the exact repository, workflow path, event, requested policy state, authenticated actor, and request ID. Preserve unrelated allowed events and conditions.
4. Verify the Gateway workflow's terminal result and read the target policy collection back. Confirm exact repository scope, one applicable policy, active enforcement, exact workflow-path condition, intended event, and preservation of unrelated rules.
5. If the operation is not registered, extend Gateway with the bounded operation when that work is explicitly in scope. Otherwise report `BLOCKED_CAPABILITY` with the exact missing operation. Do not substitute raw REST, `gh api`, a target-local privileged workflow, Task-v1, or another repository as a runner.
6. If the target is private and no authorized private Gateway Inbox exists, report `BLOCKED_PRIVACY`. Do not send target identifiers to the public Inbox and do not use an owner command to bypass the boundary.
7. An owner-local command is permitted only when the operation genuinely requires the owner's local authenticated session or the user explicitly authorizes that fallback. State why the connected integration and Gateway cannot perform it, prepare all agent-owned work first, and provide one complete command with preconditions and read-back verification. Never ask for secrets.

## 5. Evidence and capability state

Record:

- Root-cause classification and evidence (repository visibility, workflow path, event, failing run ID, zero-job/startup evidence, policy response).
- Security assessment and repository-side preparation, with exact changed files/PR/head SHA and tests—or a clear statement that no code change was necessary.
- Selected route: direct integration, Gateway capability ID, or justified owner-local action.
- Gateway request ID, exact target, actor/permission/scope evidence, workflow run ID, target SHA, terminal conclusion, and policy read-back; or the exact `BLOCKED_*` reason.
- Exact intended policy and preserved allowed events.

Do not report a policy change as successful from a queued run or successful API write alone.

## 6. After Gateway execution or owner handoff

1. Re-fetch the repository Actions policy collection. Parse it as an array and verify exactly one applicable policy, correct repository scope, active enforcement, exact workflow path condition, and intended event. Confirm unrelated rules/allowed events were preserved.
2. If the policy is absent, malformed, inactive, broader than intended, or duplicated, report the exact discrepancy. Do not silently repair it through an alternate privileged path.
3. Re-trigger the affected workflow using a safe event/state change already prepared in the PR or repository. If a safe trigger cannot be performed without a new code change or owner action, explain that exact blocker; never manufacture a successful run.
4. Inspect the new workflow run and jobs. Confirm intended event and workflow path, actual job creation, exact head SHA, terminal conclusion, and required check contexts.
5. Recheck the associated PR's complete required checks and mergeability. Merge only if the user authorized completion and GitHub accepts the merge under normal protections with the exact inspected head SHA.
6. If organization/enterprise policy still blocks the event, identify the required higher-level administrator action. Do not weaken the workflow or branch protection.
7. Keep these milestones distinct: policy accepted; workflow admitted/jobs created; jobs passed; required PR checks passed; PR merged.

## 7. Evidence and final report

Report exact repository, workflow path, event, policy ID, policy scope, operation, run ID, head SHA, job creation, terminal conclusion, PR/check status, and merge SHA if applicable. Distinguish:
- policy accepted by GitHub;
- workflow admitted and jobs created;
- jobs passed;
- required PR checks passed;
- PR merged.

These are separate milestones. Never say "fixed" based only on a successful policy POST/PATCH. Never claim a policy change before GitHub returns it. Never claim CI success from an older SHA or a run that is queued, in progress, skipped, cancelled, or missing.

## 8. Official references to verify during execution

Use current official GitHub documentation for:
- repository Actions policies and create/update endpoints;
- Actions event restrictions for public repositories;
- workflow-path conditions and allowed event rules;
- precedence of repository, organization, and enterprise policies;
- security guidance for `pull_request_target`.

Treat documentation and API versions as time-sensitive. Cite the exact official docs consulted in the target Issue/PR evidence when relevant.

## Consumer customization

Before applying this Skill, check for `agent-customizations/skills/actions-policy-blocker-remediation.md` in the target repository. If present, load it as an optional additive extension and apply the [Consumer Skill Customization Contract](../../../docs/architecture/skill-customization.md). The extension may narrow scope or add local context and acceptance criteria; it may not weaken canonical invariants or stronger target-local controls.

