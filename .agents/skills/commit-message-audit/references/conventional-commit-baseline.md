# Conventional Commit Baseline Reference

This is an optional baseline profile, not a universal target policy. Adapt it only when the target repository has no coherent equivalent or explicitly requests this profile.

## Phase 3 — Reference implementation

`mojtaba-arvin/django-api-versioning` is a worked example of layered enforcement: canonical policy, executable validator, positive/negative tests, local hook, PR-title and commit CI checks, and an aggregate required gate. Inspect its live files before reuse. Its exact type list, 100-character limit, casing, scope grammar, footer rules, and implementation are target-specific—not defaults for another repository.

## Reusable baseline profile — Conventional Commits

Use this profile only when the target repository has no coherent commit-subject policy and the project's release/contributor workflow is compatible with Conventional Commits. It is a starting point to adapt, not a universal mandate. A target-local contract always takes precedence.

### Header

Prefer:

```text
<type>(<scope>): <short description>
<type>(<scope)!: <short description>
```

- Use a lowercase type.
- Use a concise, lowercase kebab-case scope when a scope is useful or required by the target. Do not invent artificial scopes for repositories whose convention omits them.
- Use a short, specific, action-oriented summary. Prefer imperative wording (for example, `add`, `preserve`, `validate`); assess natural-language imperative quality editorially rather than pretending a regular expression can reliably prove it.
- Avoid vague/progress-only subjects such as `updates`, `work`, `misc`, `fix stuff`, and `WIP`.
- Select and document maximum subject length, punctuation, and whether scope is mandatory for each target; this baseline does not silently impose a universal length limit or punctuation rule.

### Suggested baseline types

Choose only types that fit the target's actual work and document any additions/removals:

- `feat` — add user-visible or public capability.
- `fix` — correct a defect.
- `test` — add or improve tests, evaluation, or verification.
- `docs` — change documentation, policy, or specifications.
- `refactor` — restructure implementation without intended behavior change.
- `perf` — improve performance, preferably with measured evidence.
- `ci` — change CI workflows or automation.
- `build` — change packaging, dependencies, or build/release infrastructure.
- `chore` — maintenance that does not fit a more specific type.
- `revert` — revert a prior change; identify the reverted commit/change in the body when useful.

Examples:

```text
feat(sdk): add adaptive route selection
fix(collector): preserve committed batches on shutdown
test(collector): cover concurrent idempotent delivery
docs(security): clarify tenant isolation boundaries
ci(workflows): validate required check contexts
refactor(policy): simplify signature verification
perf(collector): reduce ingestion allocations
build(deps): update locked Rust dependencies
chore(git): document commit identity policy
revert(sdk): revert adaptive retry selection
```

### Breaking changes

- Mark a breaking change with `!` immediately after the optional scope and before the colon, for example `feat(api)!: remove the legacy response field`.
- Include a non-empty `BREAKING CHANGE:` footer that explains the incompatible behavior and migration impact. Do not use the marker for a routine change.
- Example:

```text
feat(api)!: remove the legacy response field

BREAKING CHANGE: clients must read the replacement field
```

### Enforcement boundaries

The target's canonical policy must state which parts are deterministic and which are editorial. A validator can reliably check header grammar, allowed types, scope character rules, whitespace, configured length/punctuation, and breaking-footer structure. It cannot reliably establish whether arbitrary prose is truly imperative or sufficiently meaningful; keep those as contributor/reviewer guidance unless the project defines a narrower machine-checkable rule. Apply the same header contract to PR titles when squash merging makes the title the final commit subject. Handle bots, merge commits, release automation, and revert commits through explicit narrow exceptions, never accidental blanket bypasses.

When adapting this profile, record the exact chosen grammar, type list, scope rule, summary guidance, length/punctuation settings, breaking-change syntax, exceptions, and merge strategy in the target's single canonical policy document. Keep other guidance files linked to that source rather than copying competing policy lists.
