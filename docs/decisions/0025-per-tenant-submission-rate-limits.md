# ADR 0025 — Per-tenant rolling submission rate limits

- **Status:** Accepted; implementation in progress under Issue #613
- **Date:** 2026-12-23
- **Owners:** Service maintainers
- **Related:** ADR 0010, Issue [#613](https://github.com/mojtaba-arvin/video-service/issues/613), [Transcode Provider v1 contract](../architecture/transcode-provider-v1.md)

## Context

ADR 0010 provides an atomic per-tenant active-Job cap. It intentionally does not limit how many new Jobs a tenant may submit over time. The external Transcode Provider contract requires both controls: a tenant must not be able to create an unbounded burst of accepted work merely because its active Jobs finish quickly.

A process-local token bucket is not safe across multiple gRPC replicas. A Redis-only counter is not authoritative because it can be cleared or diverge from PostgreSQL. A second mutable reservation counter would create another state machine to reconcile.

## Decision

1. Add `max_submissions_per_minute` to the existing per-tenant Job quota policy. The value is positive and independently configurable from `max_active_jobs`.
2. Existing policies receive a migration default of **60 accepted submissions per rolling 60-second window**. Operators must review and may override this value for each tenant through the authenticated quota-administration RPC.
3. Enforce the limit in the same PostgreSQL transaction as new Job admission. The repository locks the tenant policy row with `SELECT ... FOR UPDATE`, rechecks idempotency, counts that tenant's Job rows with `created_at >= now() - 60 seconds`, checks the rate limit and active-Job cap, then inserts the new Job before commit.
4. The committed Job row is the durable rate-limit event. No separate rate counter, Redis-only limiter or process-local state is authoritative.
5. The rate count includes accepted new Jobs regardless of whether they are currently active or already terminal. A terminal transition releases the active-Job slot but does not erase the submission event from the current 60-second window.
6. Idempotent replay returns the original Job before rate admission and does not consume another submission slot. Reusing the key with a different request remains an idempotency conflict.
7. The tenant policy-row lock serializes submissions for the same tenant; tenants remain independent. The existing `(owner_tenant_id, created_at)` Job index supports the rolling-window count.
8. The provider returns `RESOURCE_EXCEEDED` when either the active-Job cap or rolling submission limit is reached. `GetCapabilities` discloses the authenticated tenant's active limit, submissions-per-minute limit and 60-second window.
9. Policy changes remain versioned and immutable-audited with previous and new active/rate limits, operator identity and reason.

## Data and API changes

- Migration file `0040_tenant_submission_rate_limits.py` (Alembic revision ID `0040_tenant_rate_limits`, within Alembic's 32-character version column limit) adds `max_submissions_per_minute` to `workflow_tenant_job_quota_policies` and previous/current values to `workflow_tenant_job_quota_audit`.
- `ProvisionTenantJobQuotaPolicyRequest.max_submissions_per_minute` is additive. Zero from an older client selects the migration-compatible default of 60.
- `TenantJobQuotaPolicyResponse` returns the configured rate limit. Audit events expose `max_submissions_per_minute_available`; the migration leaves historical audit values `NULL` and does not backfill them to 60. The protobuf response uses numeric sentinel 0 with availability false for those historical rows, while newly recorded events set availability true.
- `TranscodeProvider.GetCapabilities` returns `tenant_max_active_jobs`, `tenant_max_submissions_per_minute`, and `submission_rate_window_seconds=60`.

## Acceptance tests

- A tenant at its rate limit cannot submit a new Job even if its previous Job has already reached a terminal state.
- A same-request idempotent replay does not consume a second rate slot.
- A different tenant can submit while the first tenant is rate-limited.
- Concurrent PostgreSQL admissions for one tenant cannot exceed its configured rolling-window limit.
- Rate-policy updates increment the policy version and create an immutable audit event containing previous/current rate limits.
- Missing policy, disabled enforcement and failed persistence fail closed; no Redis/process-local counter is used.
- Migration downgrade refuses to discard customized rate policies or audit history.

## Consequences

The active-Job cap and submission-rate limit now share one tenant policy and one atomic admission boundary, but remain distinct dimensions. Operators must provision and reconcile both values before enabling quota enforcement. The default of 60/minute is a migration compatibility value, not a substitute for workload-based tenant review.
