# ADR 0022: Durable ownership for legacy Celery task scratch

- **Status:** Accepted implementation constraints; repository-owned code migration is merged on `main`. Former [Issue #469](https://github.com/mojtaba-arvin/video-service/issues/469) was closed because the remaining owning-host and mixed-version migration/rollback acceptance requires an external operator; this closure does not authorize retirement of legacy mounts.
- **Date:** 2026-12-16
- **Related:** [Issue #72](https://github.com/mojtaba-arvin/video-service/issues/72), [Issue #469](https://github.com/mojtaba-arvin/video-service/issues/469), [ADR 0011](0011-attempt-scratch-disk-isolation.md), [ADR 0017](0017-celery-attempt-lease-worker-integration.md)
- **Non-goals:** retiring legacy mounts before migration, treating Redis/Celery state as durable ownership, changing public task arguments/results, or claiming hard filesystem quota enforcement.

## Context

The legacy `download_input` and `create_playlist` Celery chain still uses request-level shared directories under `TMP_DOWNLOADED_DIR` and `TMP_PROCESSED_DIR`. The current path-component validation prevents traversal, but it does not isolate retries or duplicate deliveries, prove ownership after worker loss, or establish that a local path returned by one task is still valid when a downstream task runs on another worker.

The public `request_id` is a correlation key and may be supplied directly to exported Celery tasks. It is not a filesystem owner identity. Redis progress counters and task return values are not durable cleanup authority.

## Decision

### 1. Separate durable execution identity from request correlation

- Allocate an opaque server-generated UUID for each durable legacy scratch execution and persist it in PostgreSQL before any scratch directory is created.
- Bind the execution record to the durable Job, task family, and stable stage/input identity. Enforce a unique idempotency key for the same Job/stage so duplicate delivery resolves to the same execution record.
- Never derive a path component, owner ID, lease token, or cleanup authority from caller-controlled `request_id`, `input_number`, `output_id`, S3 key, or a Celery task ID.
- Preserve the existing public task arguments and result fields. Add only optional, internally propagated execution metadata; reject a missing/invalid durable owner when the new path is enabled rather than silently reverting to shared paths.

### 2. Persist ownership before filesystem mutation

- Add a durable `LegacyTaskExecution` record with a stable execution UUID, Job/stage binding, execution state, attempt generation, worker ID, boot ID, process PID/start ticks/PID-namespace identity, lease-token digest/expiry, and verified file metadata.
- Extend the shared scratch-ownership ledger with a `LEGACY_TASK` owner kind and a foreign-keyed execution identity. Preserve the existing `ATTEMPT` and `INGESTION` constraints and compatibility view.
- Register the intended root and child before creating them. Persist root and child device/inode before writing payload bytes. Each cross-stage re-fetch receives its own scratch-owner record, retaining the original host/boot/process identity instead of overwriting it on the execution row. Store only opaque references, hashes, sizes and bounded status/error codes; never persist payloads, signed URLs or raw lease tokens.
- Use an explicit `WORKFLOW_LEGACY_TASK_SCRATCH_ROOT`. Execution UUIDs, not request IDs, form child names. Root/child creation, verification and deletion reuse the existing no-follow descriptor-relative path primitives.

### 3. Make the task handoff portable and verifiable

- A successful download publishes a durable handoff record containing the execution UUID, source bucket/key reference, file size, SHA-256, and verified local root/child/file identity. The broker message carries the opaque execution UUID and immutable source reference, not cleanup authority.
- A downstream processing task verifies the durable record, digest, inode, host and boot identity before using a local file. A path string in a Celery result is only a hint, never proof of ownership.
- If the downstream task runs on a different host/boot or the recorded local file is unavailable, it must obtain the immutable source again from the authorized S3 adapter into its own Attempt-scoped scratch. It must not read or delete a foreign host's local path.
- Processing output remains under the existing Attempt-scoped scratch boundary. Remove the legacy shared output-root dependency only after every output call site and compatibility path has migrated.

### 4. Retain input scratch until every output consumer is terminal

- Register the immutable set of output consumer keys after the download handoff and before output tasks are dispatched. Keys are stable output IDs, not task IDs or caller-controlled filesystem components.
- Keep one durable consumer row per expected output. Consumer completion is idempotent for the same terminal outcome and rejects conflicting outcomes.
- A successful output consumer is complete only after its artifact publication succeeds. Terminal failures and cancellations are recorded separately from retryable attempts.
- The input execution remains non-terminal while any registered consumer is pending. Do not mark its scratch cleanup-pending or allow the reaper to claim it after only the first output finishes.
- When every consumer is terminal, aggregate the execution outcome deterministically: any failed consumer makes the execution failed; otherwise any cancelled consumer makes it cancelled; otherwise it is complete. Only then may all owner-scoped scratch records become cleanup-pending.

### 5. Fence retry, duplicate delivery, revoke and worker loss

- Each execution attempt obtains a fresh opaque lease token; persist only its digest. All register, activate, handoff, renew, complete and cleanup transitions lock the execution row and compare the current generation, lease digest, worker, boot and process identity.
- Long-running S3 transfers renew the lease from bounded progress callbacks, and FFprobe/processing boundaries assert ownership before handoff. A failed renewal fences the worker; raw lease tokens never enter Celery kwargs, task results, Redis, logs or events.
- Duplicate deliveries return the existing completed handoff or contend on the same lease; they never create a second mutable directory for the same execution generation.
- Retry after an incomplete download creates a new child generation. A previous generation is immutable and may be reaped only after its exact process is proven terminal.
- Revocation is durable and idempotent. Cleanup waits for the owning process to exit; a Celery revoke signal or task return is not proof that descendants have stopped writing.
- Worker loss leaves an `ACTIVE` or `CLEANUP_PENDING` durable row. A host-local reaper may delete only when the Job/execution is terminal, no lease is live, the worker and boot match the local host, the exact recorded process is terminal, and root/child/file identities still match. Unknown, foreign, reused-PID, symlink, traversal, or inode-mismatch cases are quarantined.

## State model

| State | Meaning | Permitted next states |
|---|---|---|
| `ALLOCATING` | Owner and intended child committed; directory may not exist yet | `ACTIVE`, `MISSING`, `QUARANTINED` |
| `ACTIVE` | Root, child and downloaded file identity are durably verified | `HANDED_OFF`, `CLEANUP_PENDING`, `QUARANTINED` |
| `HANDED_OFF` | Immutable file metadata is committed for downstream consumers | `CLEANUP_PENDING`, `QUARANTINED` |
| `CLEANUP_PENDING` | Owner is terminal or cleanup was interrupted; deletion awaits exact process/host proof | `CLEANED`, `MISSING`, `QUARANTINED`, `CLEANUP_PENDING` |
| `CLEANED` | Exact verified child removed | terminal |
| `MISSING` | Verified root exists but child is absent | terminal audit state |
| `QUARANTINED` | Identity or safety proof is insufficient | terminal until explicit operator reconciliation |

A separate attempt-generation/lease state is required; the scratch state above must not be used as a substitute for Celery task state.

## Migration and rollback

1. Add schema and repository operations with downgrade guards that refuse to discard live legacy ownership rows.
2. Integrate download and processing tasks behind a default-off migration flag; keep old task signatures and result payloads compatible.
   The task-path switch `WORKFLOW_LEGACY_TASK_SCRATCH_ENABLED` and the cleanup switch `WORKFLOW_LEGACY_TASK_SCRATCH_REAPER_ENABLED` are independent and both remain false until their respective full-graph and owning-host acceptance gates pass.
3. Prove concurrent same-request tasks, retries, duplicate deliveries, cross-host handoff, revoke races, worker loss, PID reuse, symlink/root replacement and downgrade safety with PostgreSQL and real filesystem tests.
4. Enable only after exact-head CI and a controlled worker-host acceptance. Keep old roots/mounts while any old-version task may still be running.
5. Remove `TMP_DOWNLOADED_DIR`, `TMP_PROCESSED_DIR` and their Compose mounts only after a live call-site inventory is empty, the in-flight task window has drained, and rollback no longer requires them.

The legacy scratch reaper has an independent default-off flag. It must not depend on cgroup v2; host/process identity and descriptor-relative deletion are mandatory. This ADR does not enable reaping or disk enforcement.

## Required acceptance

- Two concurrent executions with the same request ID cannot read, overwrite, or delete each other's scratch.
- Download-to-processing handoff survives retry and duplicate delivery with verified file identity; cross-host processing safely re-fetches from the immutable source.
- Revocation and cleanup remove only the exact execution-owned directory after its process scope is terminal.
- Worker loss leaves durable recoverable ownership; the host-local reaper never deletes paths from another host or boot.
- Symlink, path traversal, root replacement, inode mismatch, PID reuse and foreign-owner cases quarantine rather than recursively delete.
- PostgreSQL tests cover lease/claim races, retry, revoke, duplicate delivery, worker restart and migration rollback.
- Existing legacy task arguments, result payloads and gRPC/Celery integration behavior remain compatible.
- No legacy root or mount is removed before the migration and rollback gates pass.
