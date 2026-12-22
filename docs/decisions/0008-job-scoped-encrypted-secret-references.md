# ADR 0008: Job-scoped encrypted secret references for outbound delivery

- **Status:** Accepted; core envelope persistence and worker resolution implemented; production activation gates remain external and unverified
- **Date:** 2026-11-19
- **Owners:** Video-service maintainers
- **Related:** [ADR 0002 — durable workflow state](0002-durable-workflow-state-and-typed-operations.md), [ADR 0004 — transactional dispatch](0004-transactional-dispatch-outbox-and-idempotent-execution.md), [ADR 0006 — reliability and observability](0006-reliability-and-observability-as-cross-cutting-constraints.md), [ADR 0007 — immutable execution plans](0007-immutable-execution-plan-persistence.md), [Issue #71](https://github.com/mojtaba-arvin/video-service/issues/71), [former Issue #73](https://github.com/mojtaba-arvin/video-service/issues/73)

## Context

The legacy gRPC request accepts a caller-provided `webhook_url`. The current CreateJob path copies it into Redis `JOB_DETAILS`; the Celery webhook task later reads it from that cache entry. Redis is TTL-backed operational state, not an encrypted, durable secret store. A raw URL may contain bearer material or signed query parameters.

The immutable execution-plan contract deliberately rejects raw callback URLs and credentials. PR #106 persists validated plans atomically with Job/Workflow/Stage state, but it does not implement secret storage, resolve references, or change the live Celery dispatch path. A durable plan or future outbox message must never become a new place where plaintext credentials are copied.

The gRPC boundary now establishes a RequestPrincipal and Job ownership. CreateJob encrypts callback material with AWS KMS and persists the envelope in the Job transaction. The worker resolves it only after STS identity verification and an exact Job/owner/purpose lookup. The production KMS/IAM policy and real cloud integration tests remain deployment gates.

## Decision

Introduce a narrow, provider-neutral **Job Secret Store** for sensitive delivery material. It is not a general-purpose vault and does not own webhook network policy.

### 1. Reference and persistence contract

- Generate an unpredictable opaque reference (at least 128 bits of cryptographic randomness); the reference is an identifier, not a bearer credential.
- Store a typed secret record with: secret ID, Job ID, tenant/owner scope once defined by the external identity/tenant provisioning prerequisite, purpose, ciphertext, nonce, authenticated-encryption algorithm/version, wrapped data-encryption key, key-provider/key-version reference, creation/expiry/deletion timestamps, and audit metadata.
- The execution plan, Stage projection, workflow event, Redis task projection, Celery signature and outbox payload contain only the opaque reference. They never contain plaintext, ciphertext, wrapped keys, or key-provider credentials.
- Enforce uniqueness and referential integrity for (Job, purpose, secret version). Secret lookup must validate the expected Job, tenant/owner scope, purpose, active state and retention window.
- There is no public read/list endpoint for secret values. Only the internal delivery adapter may resolve a reference, and only immediately before use.

### 2. Encryption and key management

- Use authenticated encryption (AES-256-GCM or an equivalently reviewed AEAD construction) with a fresh nonce for each encryption.
- Use envelope encryption: a per-secret data-encryption key (DEK) encrypts the value; a replaceable Key Encryption Key (KEK) provider wraps the DEK.
- Production KEKs belong in a managed KMS/HSM adapter. The application stores only the wrapped DEK and a non-secret key identifier/version.
- A local/test key provider may be used for deterministic integration tests and explicitly configured single-node development. It must fail closed when production configuration is missing; no generated or default production key is allowed.
- For the AWS KMS production adapter, the supported rotation contract is **automatic/on-demand backing-key-material rotation of the same symmetric customer-managed KMS key resource**. The KMS key ARN/identity remains the same; new GenerateDataKey operations use current key material and KMS transparently selects retained historical material when Decrypt is called for older ciphertext. No application-side DEK rewrap is needed for this same-key operation.
- Retain the KMS key resource and all encrypted Job envelopes for the complete data-retention/recovery horizon. Never disable, schedule deletion of, or delete the KMS key while any retained envelope depends on it. KMS does not retain usable historical material after the KMS key itself is deleted.
- Replacing the KMS key with a different key ARN is a separate **cross-key migration**, not automatic key rotation. It requires a separately designed, audited, bounded and resumable envelope rewrap operation with source/destination authorization, authenticated-context preservation, atomic envelope switch, idempotent retry and rollback/readability of the prior envelope. That operation is not implemented or supported by this adapter; do not silently change an alias to point existing envelopes at a different key.
- Do not claim that same-key backing-material rotation re-encrypts existing application ciphertext or mitigates compromise of a data key. Decryption must continue to use the original KMS key resource for older envelopes.
- Never use a deterministic nonce, reuse a DEK/nonce pair, or silently fall back to plaintext when decryption fails.

### 3. Authorization and resolution

- Resolve with an explicit internal context containing Job ID, tenant/owner identity, purpose and requesting adapter.
- The store checks every scope field on every read; possession of an opaque reference alone is insufficient.
- Tenant/owner identity and authorization semantics are a mandatory external deployment prerequisite before production secret resolution is enabled. Former Issue #73 was closed because the remaining provisioning and rollout evidence is not repository-executable. Until the external prerequisite is verified, no claim of production tenant isolation or public multi-tenant safety is permitted.
- The delivery adapter receives the plaintext only in process memory for the shortest possible interval. Do not return it from service methods, persist it in task kwargs, attach it to exceptions, or log it.
- The adapter must apply the separate webhook destination policy (scheme/host/IP validation, DNS-rebinding-resistant connect behavior, redirect rejection, bounded timeouts, and delivery audit). Encryption does not mitigate SSRF.

### 4. Lifecycle, audit and retention

- Create the encrypted secret in the same database transaction as the accepted Job/Workflow state and its immutable plan reference. If the transaction fails, neither Job nor secret is committed.
- Record non-secret audit events for create, resolve attempt, denied resolve, rotate, expire and delete. Audit fields include Job/tenant scope, purpose, secret ID, key version and outcome—not secret contents or destination query strings.
- Define a retention policy tied to terminal Job state and callback retry/reconciliation windows. Expiry must be explicit and observable.
- Deletion removes ciphertext and wrapped DEK (cryptographic erasure); retain only a minimal non-sensitive tombstone where audit policy requires it.
- Secret resolution failure is a typed, non-retryable configuration/security error unless the key provider explicitly identifies a transient availability failure. Never substitute a different Job's secret.

### 5. Legacy webhook migration

1. New submissions are validated and encrypted before the Job transaction commits; only the opaque reference is stored in durable and cache projections.
2. New delivery code resolves the reference using Job and tenant/owner context.
3. The callback task no longer reads raw `JOB_DETAILS.webhook_url` from Redis. Existing in-flight Jobs that depended on the old plaintext cache entry require an explicit drain/reconciliation window before rollout; the new task path does not silently fall back to plaintext.
4. Do not dual-write plaintext for new Jobs. Do not attempt to backfill an expired or missing legacy callback URL.
5. Remove the compatibility reader after the maximum legacy Job lifetime and retry horizon have elapsed and telemetry confirms no legacy reads remain.
6. Ensure mixed-version deployment behavior is explicit: old workers may continue to process only legacy payloads; new plan-driven work is not dispatched to old workers until their capability is known.

## Consequences

### Positive

- Durable plans and broker messages remain free of callback credentials.
- Secret resolution becomes auditable, scoped and independent of Redis TTL.
- Key-provider implementations can change without changing workflow contracts.
- Rotation, expiry and deletion have explicit semantics.

### Costs and limitations

- Requires a supported AEAD implementation and a managed production KEK provider.
- Adds a database migration, key-provider configuration, lifecycle operations and integration tests.
- Requires the externally provisioned caller/tenant authorization model and SSRF controls before production activation; former Issue #73 is closed as non-repository acceptance.
- Legacy in-flight callbacks need a bounded compatibility path during rollout.

## Implementation gates

Do not activate secret-reference resolution in production until all gates pass:

1. The deployment owner must establish authenticated caller identity, Job ownership/tenant scope, authorization and outbound webhook policy before activation; former Issue #73 is closed and does not represent an active code task.
2. A KMS-backed KEK provider and fail-closed configuration are available; local/test keys cannot be selected in production.
3. PostgreSQL stores encrypted values and wrapped DEKs with Job/tenant/purpose constraints; Job + secret + plan reference commit atomically.
4. Tests cover AEAD tampering, nonce uniqueness, wrong Job/tenant/purpose, unknown/retired key versions, rotation, expiry, deletion, rollback, denied access, and log/exception redaction.
5. Mixed-version and legacy TTL migration tests prove old accepted Jobs still complete without allowing new plaintext writes.
6. Delivery tests prove the resolved value is used only at the outbound boundary and is never included in Celery kwargs, events, snapshots, traces or logs.

Core secret-envelope persistence, IAM worker identity verification, worker-side decryption and the no-plaintext Redis projection are implemented on the integration branch. Production activation remains gated on deployed KMS key policy, role separation, secret lifecycle/revocation operations, mixed-version legacy Job handling, and end-to-end tests against real AWS KMS/STS. Durable plan dispatch remains disabled until the complete 13-operation handler registry and infrastructure crash/replay acceptance pass.
