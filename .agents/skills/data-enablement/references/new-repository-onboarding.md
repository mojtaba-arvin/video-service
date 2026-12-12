# New Repository Onboarding

Load this reference only when applying Data Enablement during new-repository onboarding.

## Phase 18 — New-repository onboarding procedure

When the target is a new repository or a new product whose data architecture has not yet been established, run this sequence in order. Use the companion [adoption-plan template](../ADOPTION-PLAN-TEMPLATE.md) when a persistent plan is justified; do not create one for a small change that is already clear from the target's ADR and Issues:

1. **Product and data dependency statement:** identify the user, workflow, data modality, operational context, and why the product needs data. State the smallest useful workflow that can work with user-owned data.
2. **Repository reconnaissance:** read AGENTS/README, project structure, architecture, build/runtime, security policy, deployment files, tests, and CI. If the repository is new, record which foundations are absent rather than assuming them.
3. **Data-source and rights map:** classify user-owned, public/research, partner, synthetic, live operational, and maintainer-provided sources. Record authorization, intended use, license/terms, privacy class, retention, and deletion needs.
4. **Existing-capability inventory:** inspect real code for adapters, parsers, schemas, validators, storage, registries, fingerprints, evaluation, and deployment. Mark each as implemented/tested/CI-verified/externally accepted/planned.
5. **Adoption level and boundary:** select Level 0–3, justify it, map the four logical layers, and state migration triggers. Do not select Level 2/3 by default.
6. **Domain contract:** define modality-specific schema/profile and capability qualification. Preserve semantics and distinguish technical validity, domain fitness, evaluation fitness, and external evidence.
7. **Security and operations:** define quarantine, size/resource limits, parser isolation, access/tenant boundary where applicable, secrets/egress, private storage, backups, retention, deletion, and safe observability.
8. **Reproducibility and evaluation:** specify identity/fingerprint, immutable snapshot needs, transformation lineage, exact run configuration, result provenance, and evaluation protocol.
9. **Self-hosted product path:** identify a clean local installation and data onboarding journey. Prefer a documented Docker/Compose or prebuilt-image path when it fits the target; do not require users to install project dependencies on the workstation merely to try the product. Hosted services remain optional unless explicitly required.
10. **Architecture decision and roadmap:** create a concise target-local ADR only for material decisions; update the existing roadmap/work ledger; create task-level Issues only for verified gaps and actual dependencies.
11. **Vertical implementation slices:** deliver one useful end-to-end workflow at a time: intake → validation/qualification → domain use → result/provenance → removal/retention. Avoid building empty layers or infrastructure without a consumer.
12. **Acceptance and handoff:** test the user journey on a clean environment with synthetic fixtures or authorized test data, verify security/failure paths, exact-head CI, and documented limitations. Separate software readiness from external, scientific, physical, and customer acceptance.

The new-repository deliverables are not a mandatory set of files. Produce only what the target's governance and product complexity justify. At minimum, the repository must have an explicit supported input boundary, a useful data-consuming workflow, a way to understand validation/qualification outcomes, privacy/rights handling, reproducible result context where needed, and a tested self-hosted onboarding path appropriate to its maturity.
