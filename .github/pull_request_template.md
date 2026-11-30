## Purpose

<!-- State the behavior or risk this PR changes. -->

## Scope

- [ ] One independently reviewable behavior or vertical increment
- [ ] Human PR head follows the issue-linked branch naming contract ([legacy migration guidance](../docs/engineering/branch-naming-legacy-audit.md))
- [ ] No unrelated dependency upgrade or architecture rewrite
- [ ] Implemented capabilities remain distinct from roadmap items

## Verification

- [ ] Regression/integration tests added or updated
- [ ] Tests fail for the defect before the fix, where practical
- [ ] FFmpeg/FFprobe behavior checked with generated or licensed fixtures
- [ ] Failure, retry, cancellation, and cleanup behavior considered
- [ ] Documentation and Issue #54 updated when status or acceptance changes

## Security and data

- [ ] No secrets, signed URLs, customer data, or private media added
- [ ] Untrusted paths, URLs, metadata, and subprocess arguments reviewed
- [ ] Tenant/authentication boundaries reviewed when touched
- [ ] New dependencies have an explicit purpose and acceptable license posture

## Evidence for performance or cost claims

<!-- Include corpus/version, toolchain, hardware, parameters, repetitions,
raw results, and distinguish measured usage from estimated or billed cost. -->

## Risks and rollback

<!-- Describe remaining gaps and how the change can be reverted or disabled. -->
