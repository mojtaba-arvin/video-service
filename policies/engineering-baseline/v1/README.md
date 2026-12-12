# Engineering Baseline v1

This directory contains the public, portable engineering policy package. It is designed to be copied into a target repository without any dependency on private tooling or external services.

## Files

- `engineering-policy.json`: machine-readable policy configuration and enforcement boundaries.
- `engineering-policy.schema.json`: JSON Schema for the configuration.
- `STANDARD.md`: human-readable engineering requirements and interpretation guidance.
- `ISSUE-LIFECYCLE.md`: actionable Issue creation, classification, capability preflight, lifecycle boundaries, blocker hygiene, and history-preserving disposition.

## Installation contract

Install these files under a dedicated target-owned path such as `.github/policies/engineering/v1/`, and place the target's opt-in configuration at `.github/engineering-policy.json`. The installer must never overwrite repository-owned files. A conflicting existing path must be reported for review.

## Compatibility

- Policy version: `1.1.0` (v1 major series)
- Dataset readiness: advisory only; never part of the ordinary PR merge gate.
- Commercial data use: requires separate, explicit rights-holder authorization.
- The policy is a portable baseline, not a replacement for target-specific security, architecture, CI, branch, or release requirements.
