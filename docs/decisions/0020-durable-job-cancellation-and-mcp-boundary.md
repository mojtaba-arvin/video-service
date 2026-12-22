# ADR 0020: Durable Job cancellation and MCP operation boundary

- **Status:** Accepted; durable cancellation and typed MCP operations are implemented in main; production rollout gates remain open
- **Date:** 2026-11-28
- **Related:** [Issue #76](https://github.com/mojtaba-arvin/video-service/issues/76) (closed), [Issue #73](https://github.com/mojtaba-arvin/video-service/issues/73) (closed; external deployment acceptance not implied), [PR #316](https://github.com/mojtaba-arvin/video-service/pull/316), [PR #334](https://github.com/mojtaba-arvin/video-service/pull/334), [PR #335](https://github.com/mojtaba-arvin/video-service/pull/335), [ADR 0004](0004-transactional-dispatch-outbox-and-idempotent-execution.md), [ADR 0009](0009-provider-neutral-grpc-identity-and-resource-authorization.md), [ADR 0017](0017-celery-attempt-lease-worker-integration.md)

## Decision

Cancellation is a durable Job-level state transition. PostgreSQL workflow state is authoritative; Redis/Celery revoke is a best-effort transport wake-up and must never be the sole record that a Job was cancelled.

- Persist the cancellation request and resulting Job/Workflow/Stage/Attempt transitions.
- Suppress pending dispatch intents for a cancelled Job and fence races between cancellation, dispatch, Attempt claim, and completion.
- Make repeated cancellation requests idempotent and preserve an auditable reason and state transition.
- Stop active work through the existing Attempt ownership and process-supervision boundaries; a revoke message alone is not proof that the worker or process tree stopped.
- Keep status and cancellation authorization in shared application services. Authorize the complete requested resource set before returning any status so batch responses cannot disclose cross-tenant existence.
- Keep MCP as a typed adapter over the same application services used by gRPC. Expose bounded operations and durable Job identifiers; never accept arbitrary FFmpeg command lines or bypass tenant/resource authorization.

## Implementation and current status — 2026-12-23

The repository implementation first merged in [PR #316](https://github.com/mojtaba-arvin/video-service/pull/316) on the then-active `develop` branch and was later carried to current protected `main` during the default-branch migration. Follow-up correctness fixes for sibling output preservation and validation fencing after Job-lock waits were merged in [PR #334](https://github.com/mojtaba-arvin/video-service/pull/334) and [PR #335](https://github.com/mojtaba-arvin/video-service/pull/335). Parent Issue [#76](https://github.com/mojtaba-arvin/video-service/issues/76) is closed.

The earlier status-service extraction proposal in [PR #198](https://github.com/mojtaba-arvin/video-service/pull/198) was not merged and is not the implementation source of truth. Use the merged code and tests on `main`.

Production OIDC issuer/audience/JWKS provisioning and tenant quota-policy setup remain external deployment prerequisites; former Issue [#73](https://github.com/mojtaba-arvin/video-service/issues/73) was closed as non-repository acceptance. Durable dispatch rollout remains separately gated; former Issues #212, #214, #215, and #238 were closed for the same repository-execution boundary. These closures do not authorize production activation.

## Required invariants

1. A cancellation request is durable before it is treated as accepted.
2. A cancelled Job cannot create new logical Attempts from stale or redelivered dispatch messages.
3. Attempt completion, cancellation, and lease recovery are fenced by durable ownership and state.
4. A worker revoke or process signal is not a substitute for authenticated termination evidence.
5. Status/cancel operations return only resources authorized for the caller's tenant and subject.
6. MCP and gRPC adapters call the same application/domain services and apply the same authorization policy.

## Operational boundary

Keep `WORKFLOW_DURABLE_DISPATCH_ENABLED=false` until the staging topology, workload identity/secret cutover, monitoring/rollback, and acceptance evidence are complete. Follow the [durable dispatch staging acceptance](../operations/durable-dispatch-staging-acceptance.md) and [security/webhook release runbook](../operations/security-and-webhook-receiver-release-runbook.md).

## Supersession

This ADR replaces the original proposed-state snapshot from 2026-11-28. Historical descriptions of pre-implementation Redis-only cancellation or unmerged status-service work are not current implementation claims.
