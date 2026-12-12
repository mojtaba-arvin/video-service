---
name: issue-naming
description: Define, validate, and apply consistent human-authored GitHub Issue titles; use when creating, reviewing, renaming, or governing Issues.
---

# Issue Naming

## Trigger
Load when creating a human-authored GitHub Issue, reviewing or correcting an Issue title, defining repository Issue-title conventions, or integrating title validation into CI. Do not load for routine Issue discussion that does not create or change a title, or for machine-generated protocol Issues whose exact title contract is owned by a repository-specific integration.

## Canonical format

Use `type(scope): lowercase action-oriented summary`.

```regex
^(feat|fix|enhancement|refactor|security|perf|test|docs|ci|build|chore|research|release)\([a-z0-9]+(-[a-z0-9]+)*\): [a-z0-9][a-z0-9 ,:'"/()+=_-]*$
```

- Type is required and identifies the nature of the work.
- Scope is required, lowercase kebab-case, and identifies the narrowest affected subsystem.
- Summary is lowercase, specific, action-oriented, and has no trailing period.
- Maximum human-authored title length: 100 characters.
- Avoid vague summaries: `updates`, `work`, `misc`, `fix stuff`, `changes`, `WIP`.
- The validator checks syntax and known vague summaries, not natural-language semantics.

## Types

| Type | Use |
|---|---|
| `feat` | Add a capability |
| `fix` | Correct incorrect or failing behavior |
| `enhancement` | Improve an existing capability |
| `refactor` | Restructure implementation without intended behavior change |
| `security` | Address security or authorization |
| `perf` | Improve performance or resource use |
| `test` | Add or correct tests and validation |
| `docs` | Change documentation |
| `ci` | Change CI or automation |
| `build` | Change build or packaging behavior |
| `chore` | Routine maintenance that fits no more specific type |
| `research` | Investigate an option or produce an evidence-based evaluation |
| `release` | Prepare or manage a release |

Choose the most specific type. Do not use `chore` as a catch-all for feature work or bug fixes.

## Scope guidance
Use the narrowest meaningful subsystem, e.g. `api`, `protocol`, `workflow`, `auth`, `permissions`, `policy`, `bootstrap`, `qualification`, `testing`, `docs`, or `operations`. Scopes are syntax-validated, not frozen to a central allowlist. Do not reject a valid new scope merely because it is not in the examples.

## Examples

Valid:
- `feat(api): add request validation`
- `fix(inbox): handle missing branch references`
- `enhancement(execution): support pull request branch updates`
- `security(auth): enforce operation-scoped authorization`
- `test(qualification): verify child execution attestation`
- `docs(operations): explain failure recovery`
- `research(execution): evaluate isolated child execution`

Invalid:
- `Add request validation` — missing type and scope.
- `feature(api): add request validation` — unsupported type.
- `feat(API): add request validation` — scope must be lowercase.
- `feat(api): Add request validation` — summary must be lowercase.
- `feat(api): updates` — vague summary.
- `feat(api): add request validation.` — trailing period.
- `feat(api): ` — empty summary.

## Consumer extension
Before applying this Skill, check whether `agent-customizations/skills/issue-naming.md` exists in the target repository. If present, load it and apply it under the [Consumer Skill Customization Contract](../../../docs/architecture/skill-customization.md). The extension may add local examples or narrowly scoped reserved formats, but it cannot change the canonical human-authored grammar or validator.

## Validation
Run `python3 .agents/skills/issue-naming/scripts/check_issue_title.py --title 'feat(api): add request validation'`. The validator is part of the Bootstrap package. Bootstrap CI tests accepted and rejected examples. Consumers should invoke the validator from issue-authoring automation when event-level enforcement is desired.

## Repository-specific machine titles
Do not force machine-generated transport titles into the human-authored grammar. A repository integration may define narrowly scoped reserved formats only when the exact producer/consumer are documented, the exception is validated separately, human-authored validation remains strict, and payload/schema/identity/authorization checks remain independent. Do not invent prefixes or infer exceptions. Gateway Inbox transport formats are owned by Gateway, not this generic Skill; consult its local policy and validator.

## Migration and enforcement
Apply prospectively by default. Do not mass-rename historical Issues unless the user explicitly requests a separately reviewed migration. Renaming must not alter Issue body payloads, identifiers, labels, links, or workflow semantics. A passing unit test proves validator behavior, not GitHub-side prevention. State whether enforcement is advisory, event-driven, or a required merge check.

## Consumer customization
If a repository needs additive examples or a local reserved-title exception, document it in `agent-customizations/skills/issue-naming.md`. Keep the canonical grammar and validator authoritative for human-authored titles; never place protocol exceptions in the shared Skill.
