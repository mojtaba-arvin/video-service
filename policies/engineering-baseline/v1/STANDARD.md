# Engineering Baseline v1

## Purpose and precedence

This baseline makes non-trivial engineering changes understandable, traceable, and verifiable. It is a minimum portable contract, not a universal architecture or CI implementation.

Target-local governance, security controls, architecture, branch rules, release requirements, and applicable law remain authoritative. Stronger controls must be preserved. Conflicts or unreadable state must be surfaced rather than silently resolved by weakening a control.

## Issue quality

For non-trivial work, record the problem, relevant context/current behavior, expected outcome, observable acceptance criteria, constraints, and validation method. Trivial changes may use proportionate descriptions.

## Pull request quality

For non-trivial changes, explain the requirement/problem, chosen approach, meaningful changes, validation actually performed, and material risks/limitations. Link the governing Issue when target policy or the scope requires it. Do not invent a universal issue-linking syntax or branch naming convention.

## Evidence and traceability

Preserve the relationship between requirement, PR, commits, tests, and CI. Report exact head SHAs for CI evidence; older successful runs are stale for a newer head. Distinguish tests, review, merge, deployment, release, and external acceptance.

## Architecture decisions

Record decisions when a change materially affects system boundaries, data ownership, security/trust boundaries, public interfaces, persistence, deployment, or long-term compatibility. A decision record should capture context, decision, alternatives, consequences, and status. Avoid creating an ADR for every implementation detail.

## Provenance

Preserve truthful contributor/source attribution and disclose AI assistance where required by target policy or the relevant agreement. Never fabricate authorship, human review, tests, benchmarks, or acceptance.

## Security and licensing

Exclude secrets, credentials, personal information, customer data, and proprietary material by default. Assess repository license, third-party licenses, contributor agreements, ownership, and intended use separately.

Public visibility is not blanket permission to sublicense contributions, redistribute source, or use all repository history for commercial model training. Commercial collection, retention, transformation, training, redistribution, and downstream licensing require explicit rights-holder authorization for the defined scope.

## Dataset readiness is separate

Dataset readiness is opt-in and advisory. It must not be a required check for ordinary product PRs, a merge blocker, or an implied permission grant. Technical quality, provenance/rights, privacy/security, and explicit use authorization are independent dimensions.

## Implementation guidance

- Reuse the repository's existing templates, validators, CI, tests, and architecture decision process.
- Do not install a duplicate workflow if an existing aggregate gate can host a deterministic check.
- Do not add a dependency, paid service, external account, or new token requirement merely to satisfy this baseline.
- Never overwrite repository-owned files or weaken stronger controls.
- Keep generated target documentation self-contained; it must not reference private instruction repositories.
