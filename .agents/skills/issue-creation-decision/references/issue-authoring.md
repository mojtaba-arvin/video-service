# Issue Authoring Reference

Use this reference after the decision model concludes that an Issue is justified.

## Mandatory language gate

Before creating or editing any Issue-thread content, apply the mandatory English-only communication rule in `policies/engineering-baseline/v1/ISSUE-LIFECYCLE.md`. Issue titles, bodies, comments, replies, and progress/closure updates must be written entirely in English. Review the complete outgoing text before submission; translate non-English prose rather than mixing languages. Preserve necessary code, commands, identifiers, and raw evidence, with English explanation. When auditing existing content, edit non-English prose into English without erasing its technical meaning or history.

## Phase 3 — Create a high-quality Issue

Use the repository's existing templates and labels. Do not impose a global title format or label set.

A task Issue should normally contain:

- **Outcome:** user/product value and the observable end state.
- **Scope:** what is included and explicitly excluded.
- **Current evidence:** relevant code paths, behavior, logs, source links, or existing decisions.
- **Acceptance criteria:** testable, bounded, and phrased as outcomes rather than vague activity.
- **Verification:** exact automated/manual method and the limits of what it proves.
- **Dependencies:** only real prerequisites; identify their owner and whether they block implementation or only release.
- **Ownership:** the actor able to perform the next step.
- **Definition-of-Done impact:** whether this is required for software completion, release readiness, or optional post-completion operation.

Avoid:
- "make production ready" without concrete outcomes;
- "verify everything" without a test matrix;
- a list of unrelated deliverables in one Issue;
- acceptance criteria that require unavailable credentials or third-party approval when those are not mandatory;
- vague future bug placeholders;
- treating "not tested on my device" as a defect without a reproducible failure.

### Suggested Issue structure

Adapt to the target template; this is a content guide, not a mandatory literal template:

```markdown
## Outcome
[Observable user/product outcome]

## Scope
- Included:
- Excluded:

## Current evidence
[Relevant implementation, reproduction, decision, or source references]

## Acceptance criteria
- [ ] [Testable outcome]
- [ ] [Testable outcome]

## Verification
[Automated/manual method, exact environment, and what it does not prove]

## Dependencies and ownership
[Only real dependencies; identify who controls each action]

## Completion boundary
- [ ] Required for software Definition of Done
- [ ] Required only for release/publication
- [ ] Optional post-completion operation
```

For Issues that are optional owner/third-party/manual acceptance tasks, prefer a release checklist over a development Issue. If the user explicitly requests an Issue, label and describe its non-blocking status using target conventions.
