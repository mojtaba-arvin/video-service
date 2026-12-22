# Issue Authoring Reference

Use this reference only after the canonical [Issue Lifecycle Policy](../../../../policies/engineering-baseline/v1/ISSUE-LIFECYCLE.md) determines that an Issue is justified. The policy owns the required content, language, ownership, dependency, and lifecycle-boundary rules. Target-local Issue forms and stronger governance take precedence.

## Suggested Issue structure

Adapt to the target template; this is a concise writing aid, not a second normative checklist:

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
[Only genuine dependencies; identify who controls each action]

## Completion boundary
- [ ] Required for software Definition of Done
- [ ] Required only for release/publication
- [ ] Optional post-completion operation
```
