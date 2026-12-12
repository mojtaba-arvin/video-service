---
name: dataset-readiness
description: Assess whether a named dataset is fit for a stated purpose across quality, provenance, rights, representativeness, and operational readiness. Invoke for dataset suitability decisions, not product ingestion architecture.
---

# Dataset Readiness

## Invocation and applicability

**Category:** Data Quality & Readiness.  
**Trigger:** When assessing whether a named dataset is suitable, sufficiently documented, lawful to use, representative, or operationally ready for a stated purpose.  
**Do not invoke:** Product data-ingestion architecture, candidate-source discovery, or ordinary application data validation.

## Mission

Assess the named dataset itself—not merely repository artifacts—for fitness for a stated intended use. Evaluate its coverage, representativeness, label quality, provenance, rights, privacy, and operational readiness. This is a separate, opt-in assessment and never a default product-development merge gate.

## Four independent dimensions

1. **Technical quality** — Is the artifact coherent, attributable, sufficiently contextualized, and accompanied by meaningful tests or engineering evidence?
2. **Provenance and rights** — Is the repository license known? Are contributors, third-party dependencies, generated code, copied snippets, and ownership boundaries understood?
3. **Privacy and security** — Have secrets, credentials, personal information, customer data, proprietary material, and sensitive operational details been excluded or approved for the exact purpose?
4. **Use authorization** — Does the rights holder explicitly permit the intended collection, retention, transformation, commercial training, redistribution, and downstream licensing?

A positive result in one dimension does not imply a positive result in another.

## Assessment workflow

- Define the exact intended use, fields/artifact types, time range, retention, recipients, and downstream rights.
- Inventory candidate Issues, PRs, commits, source files, tests, CI logs, and architecture records.
- Establish repository license and contributor/third-party rights; flag unknown ownership rather than assuming permission.
- Identify secrets, personal data, customer data, proprietary data, and security-sensitive content. Exclude by default unless an approved lawful basis and handling process exist.
- Preserve provenance links and immutable source revisions. Do not rewrite or synthesize contribution history.
- Assess quality and context separately from rights and privacy.
- Inspect the dataset itself at an immutable version or content digest. Record its schema, units, record/sample counts, collection period, source population, inclusion/exclusion rules, and known gaps; distinguish unavailable facts from zero or complete coverage.
- Evaluate coverage and representativeness against the stated intended-use population and relevant strata (such as time, geography, device, customer segment, class, or operating condition). Identify underrepresented and absent segments, sampling bias, missingness, duplicates, leakage, and distribution shift where applicable.
- Evaluate label quality for the actual target: label definitions, provenance, annotation method, inter-annotator agreement or adjudication evidence where applicable, class balance, noise, stale labels, and known ambiguity. Do not infer label quality from the presence of a label column.
- Evaluate suitability for the stated use, including whether the dataset supports the required evaluation split, baseline, metrics, and failure analysis. State what the dataset cannot support.
- Produce a readiness matrix with dataset-specific evidence, coverage/representativeness findings, label-quality findings, unknowns, exclusions, required owner/legal approvals, and a scoped decision.

## Status model

Use explicit states such as:

- `NOT_ASSESSED`
- `TECHNICALLY_READY`
- `RIGHTS_UNVERIFIED`
- `PRIVACY_REVIEW_REQUIRED`
- `OWNER_APPROVAL_REQUIRED`
- `AUTHORIZED_FOR_DEFINED_USE`
- `NOT_ELIGIBLE`

Do not collapse these into one green badge. `AUTHORIZED_FOR_DEFINED_USE` applies only to the specifically documented scope and does not grant broader rights.

## Non-goals and safeguards

- This skill does not provide legal advice or establish ownership.
- A public repository, permissive-looking license, or visible Git history is not blanket commercial-training authorization.
- Never contact contributors/providers, accept terms, sign agreements, upload repositories, grant OAuth/Git access, or disclose private information without explicit authorization.
- Never fabricate PR volume, commits, tests, review, provenance, or contributor consent.
- Keep dataset-readiness output advisory and separate from normal CI/merge gates.

## Consumer customization

Before applying this Skill, check for `agent-customizations/skills/dataset-readiness.md` in the target repository. If present, load it as an optional additive extension and apply the [Consumer Skill Customization Contract](../../../docs/architecture/skill-customization.md). The extension may narrow scope or add local context and acceptance criteria; it may not weaken canonical invariants or stronger target-local controls.

