# Issue Lifecycle Policy

## Purpose and precedence

GitHub Issues are an actionable engineering backlog, not a parking lot for uncertainty, speculative features, external approvals, or owner-operated release actions. This policy is a portable decision contract; it does not impose a universal branch policy, label taxonomy, roadmap, or Definition of Done.

Apply the target repository's `AGENTS.md`, contribution rules, issue forms, labels, roadmap, security policy, and release policy first. Preserve stronger local controls. A target may adopt stricter rules, but must not weaken existing protections to fit this baseline.

## Mandatory communication language

**English is the only permitted language for GitHub Issue and Issue-comment content.** This is a strict repository-wide rule for every agent, automation, and contributor acting under this policy:

- Write Issue titles and bodies, new comments, replies, progress updates, closure explanations, and other Issue-thread messages entirely in English.
- Do not mix English with Persian or any other natural language in the same Issue or comment. Translate the intended meaning into clear English before posting.
- Preserve code, commands, filenames, API identifiers, log excerpts, and verbatim external evidence when necessary; explain them in English. A quoted non-English source must be minimized and accompanied by an English explanation, but must not turn the authored Issue/comment into multilingual prose.
- Before submitting or editing an Issue/comment, review the complete outgoing text for non-English natural-language content. If an existing Issue or comment authored under this workflow contains non-English prose, replace or edit it into English while preserving its technical meaning and history. Do not delete the underlying Issue or erase relevant evidence.
- If language cannot be confidently normalized without changing meaning, do not publish the ambiguous text; resolve the translation first.

This requirement is mandatory and is not overridden by a user's conversation language or a target repository's less restrictive convention. A target repository may impose an even stricter format, but not a different Issue/comment language.

## Before creating or changing an Issue

1. Confirm the exact repository, default branch, current scope, and active/maintenance status.
2. Read target-local governance and issue templates.
3. Search open and relevant closed Issues, PRs, commits, milestones, and discussions for an existing owner of the same deliverable.
4. Inspect implementation and tests when the proposal describes a code gap or defect.
5. Establish the smallest next action, responsible actor, required access/capability, what is currently available, agent-executable remainder, lifecycle boundary, and observable evidence.
6. Do not mutate the backlog until duplicate discovery and policy checks are complete.

Missing access or incomplete discovery is not proof that no related work exists. Do not claim inability before checking available repository permissions, connected integrations, public contracts, workflows, and mock/test paths.

## Primary work classes

Assign one primary class to each proposed item:

| Class | Meaning | Default Issue treatment |
|---|---|---|
| `CORE_IMPLEMENTATION` | In-scope code, configuration, or documentation required by the agreed product outcome | Create or reuse an actionable Issue when independently sizeable; small changes may stay in an existing task/PR |
| `AGENT_SOLVABLE_INVESTIGATION` | Investigation possible from source, tests, public docs, or available tools | Investigate now; create a bounded follow-up only if real work remains |
| `AUTOMATED_ACCEPTANCE` | Repeatable test, static check, contract test, simulation, or benchmark for a required contract | Track when it is meaningful, implementable, and its proof boundary is explicit |
| `OWNER_ONLY_ACTION` | Private credentials, signing key, physical access, legal/payment authority, account ownership, or owner decision | Optional operator checklist by default; not an agent-owned development blocker |
| `THIRD_PARTY_ACTION` | Vendor, publisher, customer, regulator, hosting provider, or external reviewer action | Optional release/operations checklist by default; track only on explicit request or authoritative requirement |
| `POST_COMPLETION_REAL_WORLD_ACCEPTANCE` | Physical device, separate host, production account, or customer-environment acceptance | Optional after software completion unless explicitly required by product, safety, regulation, or user decision |
| `FUTURE_CONTINGENCY_OR_HYPOTHETICAL` | Speculative feature, unconfirmed defect, or unapproved future possibility | Do not create an active development Issue |

## Capability and access preflight

For each proposed next action, record:

- **Action:** the smallest concrete operation that moves the item forward.
- **Actor:** agent/contributor, owner, operator/customer, or named third party.
- **Required capability/access:** repository permission, connector/API, private credential, account role, payment authority, signing key, physical device, production environment, or external approval.
- **Available now:** whether the exact capability is available and authorized in the current execution context.
- **Agent-executable remainder:** code, tests, public-contract inspection, documentation, configuration validation, or clearly labelled simulation that can be completed without the missing capability.
- **Lifecycle boundary:** software completion, explicitly requested release/deployment, or optional post-completion operation.

Rules:

1. Never create an Issue merely to request access or wait for an owner or third party.
2. Execute repository-owned work that is possible now. Do not stop independent work because one external action is unavailable.
3. Mocks and simulations prove only their stated local contract; never present them as live production, device, customer, or vendor evidence.
4. Keep optional owner/third-party actions outside the active engineering backlog. Create a separate Issue only when the user explicitly requests tracking, target governance requires it, or an authoritative current requirement makes it mandatory and there is a concrete actor and evidence procedure.
5. When an owner-only or third-party action is a mandatory acceptance gate under an authoritative requirement or explicit user decision, it must remain visible as a tracking Issue with a concrete responsible actor, next action, and evidence procedure. Do not close a mandatory gate as not planned merely because the agent cannot perform it.
6. Close an item as `not_planned` only after confirming that the underlying work is optional or deferred, no repository-owned work remains, and no explicit tracking requirement exists. This closure is a planning disposition, not evidence that the external action passed.
7. Do not keep an active agent-owned Issue when its only next action is an unavailable owner/third-party operation and no mandatory current-scope gate exists.

## When an Issue is justified

Create a new Issue only when all applicable conditions hold:

- The work is within the user's authorized scope or an approved roadmap.
- A concrete actor can perform the next action.
- The next action is understood well enough to be actionable.
- The outcome has observable acceptance criteria and a verification method.
- No existing Issue/PR already owns the same deliverable.
- It is not merely an optional owner-only or third-party operation.
- It is sufficiently independent/sizeable to warrant an Issue under target conventions.

Do not create an Issue just because something is unknown. Investigate agent-solvable uncertainty first. Do not invent a universal requirement that every commit or branch needs an Issue; follow the target repository's own governance.

## Separate lifecycle outcomes

Do not collapse these into one generic `done`, `acceptance`, or `production-ready` gate:

1. **Software/product completion:** agreed in-scope behavior is implemented, repository-owned documentation/configuration is complete, and feasible automated checks pass.
2. **Release/deployment readiness:** packaging, deployment, publication, and release-specific requirements. These block a release only when an authoritative requirement says so; they do not automatically block software completion.
3. **Post-completion real-world acceptance or owner operation:** physical-device/customer testing, production credentials, private signing keys, account activation, marketplace submission, and similar actions. Optional unless an authoritative requirement explicitly makes them a gate.

For every criterion that could block a milestone, release, or project completion, record its authoritative requirement source, lifecycle boundary, responsible actor, exact evidence, and causal dependency effect. Existing Issue wording, labels, milestones, roadmap entries, common practice, or an agent preference do not establish mandatory status. If no authoritative requirement exists, default to non-blocking. If only the owner can resolve a genuine scope decision, preserve it as `UNKNOWN` and ask one concise question.

## False-blocker audit and dependency hygiene

A claimed blocker must satisfy all five tests:

1. Relevant to the current authorized scope.
2. Required by an authoritative source.
3. Causally prevents the stated outcome.
4. Has an actionable next step and responsible actor.
5. Is supported by current evidence.

Otherwise classify it as non-blocking, deferred, or unknown. A `blocks` relationship is reserved for an actual technical or authoritative prerequisite. Labels, milestones, parent links, and roadmap placement do not prove dependency.

When an existing Issue contains only optional unavailable external work and no repository-owned work remains, add a durable explanation and close it using the target's appropriate not-planned disposition. State explicitly that this is a planning decision, not evidence that the external action passed. If the user asks to keep it tracked, retain it as non-blocking and remove false blocker relationships/metadata where authorized.

## Issue authoring contract

An actionable Issue should include:

- **Outcome:** one concrete result.
- **Scope:** included work and important exclusions.
- **Current evidence:** relevant code, behavior, tests, and exact references.
- **Acceptance criteria:** observable outcomes, not vague aspirations.
- **Verification:** commands/checks and what they do and do not prove.
- **Ownership/dependencies:** responsible actor, genuine prerequisites, and lifecycle boundary.
- **Definition-of-Done impact:** whether this is required for software completion, release only, or optional follow-up.

Avoid vague phrases such as "production ready" without a measurable contract, unrelated bundled work, unavailable credentials as implementation tasks, hypothetical placeholders, or physical tests framed as defects without reproduction evidence.

## Preserve history and verify mutations

Before closing, rewriting, splitting, or deferring an existing Issue, read its full body, comments, labels, milestone, links, related PRs, dependency relationships, and current evidence. Preserve history; do not silently delete or rewrite Issues. Explain dispositions in a durable comment and read back every mutation.

For PR and workflow evidence, verify the exact current PR head/source SHA and actual job execution. A successful older run is stale for a newer head. A merge, closed Issue, mock test, or CI startup failure does not prove a live external acceptance.

## Non-goals

This policy does not create a global issue taxonomy, mandate labels or milestones, prescribe a universal branch naming rule, require independent reviewers where none exist, or make optional publication/device/customer acceptance a software merge gate. It does not replace the target's product-specific roadmap, security process, release process, or human authorization boundaries.
