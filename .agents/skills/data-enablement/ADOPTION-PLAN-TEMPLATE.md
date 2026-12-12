# Data Enablement Adoption Plan

> Copy this template into a target repository only when its governance and project complexity justify a persistent adoption plan. Keep it concise and link the canonical architecture RFC and this Skill.

## Product and user

- Product capability:
- Primary user/operator:
- Data modality and operating context:
- Why data is currently a blocker:
- Smallest useful user-owned-data workflow:

## Data-source and rights map

| Source class | Candidate source | Owner/authorization | Intended use | Privacy/rights/retention constraints | Status |
|---|---|---|---|---|---|
| User/organization-owned | | | | | |
| Public/research | | | | | |
| Partner-supplied | | | | | |
| Synthetic/generated | | | | | |
| Live operational | | | | | |
| Maintainer-contributed | | | | | |

## Existing capability inventory

| Concern | Existing code and tests | Evidence state | Actual gap |
|---|---|---|---|
| Source adapters / intake | | | |
| Quarantine / input safety | | | |
| Domain contract / schema | | | |
| Inspection / profiling | | | |
| Technical validation | | | |
| Capability qualification | | | |
| Storage / registry / snapshots | | | |
| Provenance / lineage | | | |
| Domain engine integration | | | |
| Evaluation / result registry | | | |
| Privacy / tenancy / retention | | | |
| Local install / Docker / onboarding | | | |

## Adoption decision

- Selected level: Level 0 / 1 / 2 / 3
- Why this is the smallest sufficient level:
- Four logical layers and their current target-owned components:
  1. Intake & quarantine:
  2. Package & registry:
  3. Engineering pipeline:
  4. Domain engine & evaluation:
- What is explicitly not being built:
- Measured/product trigger for the next level:

## Domain contract and qualification

- Supported source/resource types:
- Required schema/units/labels/semantics:
- Versioning strategy:
- Capability-specific qualification profiles:
- Partial/unknown/rejected outcomes:
- What successful qualification permits:
- What it explicitly does not prove:

## Lifecycle and reproducibility

- Lifecycle states/transitions actually required:
- Stable identity/fingerprint:
- Snapshot/immutability strategy:
- Transformation/version lineage:
- Evaluation input/model/config/protocol linkage:
- Retention/deletion behavior:

## Security, privacy, and operations

- Authorization and ownership declaration:
- Quarantine/parser/resource limits:
- Tenant/access boundary:
- Secret and network-egress policy:
- Private storage and backup/recovery:
- Logging/telemetry minimization:
- Consent/license/ethics/legal prerequisites:
- Failure/cancellation cleanup:

## Self-hosted first-use journey

1. Installation method:
2. How the user supplies data:
3. How inspection/validation/qualification is explained:
4. First domain workflow and result:
5. How the user exports/removes data:
6. Clean-environment verification:

## Issues and delivery plan

| Slice | Existing/new Issue | Dependency | Acceptance proof | Status |
|---|---|---|---|---|
| First end-to-end workflow | | | | |
| Security/retention | | | | |
| Reproducibility/evaluation | | | | |
| Deployment/onboarding | | | | |

## Acceptance and evidence boundary

- Tests and exact commands:
- Exact-head CI:
- What was implemented and merged:
- What remains release/physical/scientific/customer acceptance:
- Explicit unknowns and next unblocked slice:
