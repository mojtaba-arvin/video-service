# Issue Decision Model

## Authority

The sole normative decision procedure is the public [Issue Lifecycle Policy](../../../../policies/engineering-baseline/v1/ISSUE-LIFECYCLE.md). Apply the target repository's stronger local governance first. This Skill reference is an invocation aid only; it does not define a second taxonomy, access policy, completion boundary, dependency rule, or blocker standard.

The policy's "mandatory acceptance gate" rule remains authoritative; this reference ensures that the rule is evaluated in the decision sequence without defining a second acceptance policy.

## Required sequence

1. Inspect the exact target repository, local governance, open and relevant closed backlog, related PRs, and current implementation evidence before any backlog mutation.
2. Apply the canonical policy's duplicate-discovery, capability/access preflight, work-classification, Issue-justification, lifecycle-boundary, and false-blocker requirements.
3. For every proposed completion gate, identify its authoritative requirement, lifecycle boundary, responsible actor, exact evidence, and causal dependency effect. Keep mandatory owner/third-party acceptance visible with a concrete tracking owner and evidence procedure; do not convert optional work into an active development blocker.
4. If an Issue is justified, use [Issue Authoring](issue-authoring.md) for a focused, measurable artifact.
5. When existing backlog items need disposition, use [Backlog Reconciliation](backlog-reconciliation.md), preserve history, and verify every mutation by read-back.
6. Continue independent, authorized work after reconciling a false or unavailable blocker. Do not stop the repository execution loop merely because one workstream depends on an owner or third party.

## Stop condition

Do not create or retain an active agent-owned Issue unless the canonical policy's actionability and ownership conditions are met. Do not duplicate its normative rules here; update the policy first when those rules change.
