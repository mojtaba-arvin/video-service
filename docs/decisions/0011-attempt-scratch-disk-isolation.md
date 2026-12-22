# ADR 0011: Attempt-scoped scratch disk isolation

- **Status:** Accepted design constraints; runtime backend selection pending worker-host evidence
- **Date:** 2026-11-25
- **Related:** [Issue #72](https://github.com/mojtaba-arvin/video-service/issues/72), [Issue #71](https://github.com/mojtaba-arvin/video-service/issues/71)

## Context

The existing Attempt cgroup v2 integration enforces CPU, memory and PID limits. cgroup v2 does not expose a per-cgroup hard limit for filesystem bytes. The `io.max` controller limits I/O rates; it is not a disk-capacity quota and must not be presented as one.

The legacy media task paths use worker-configured download and processed roots and request/job-derived directories. Those roots are shared by work beyond one live Attempt. Measuring or deleting a shared root cannot establish Attempt ownership, and a periodic directory walk cannot enforce a hard ceiling because a writer can exceed the sampled size between polls.

## Decision

1. **Do not claim disk isolation from cgroup v2.** CPU, memory and PID enforcement remain separate from disk-capacity enforcement.
2. **Do not use periodic `du`/directory-size polling as a hard quota.** It may later provide best-effort telemetry only after the measured tree is exclusively owned by one Attempt.
3. **Make scratch ownership Attempt-scoped.** Every transient download and intermediate must live beneath a unique Attempt root. Durable/reusable artifacts and final outputs must be stored separately and must not be removed by scratch cleanup.
4. **Enforce capacity at the filesystem boundary.** The runtime adapter may use a filesystem project quota (for example, a supported XFS/ext4 project-quota mount) or a per-Attempt bounded filesystem/volume. The concrete backend must be selected only after inspecting the actual worker filesystem, mount options, container privileges and quota support.
5. **Fail closed when enforcement is requested but unavailable.** There is no silent fallback to a shared unbounded directory or sampled-size check.
6. **Constrain cleanup to the owning Attempt.** Resolve and validate the Attempt root beneath the configured scratch root, reject symlink/path escapes, and remove it only after the Attempt process cgroup is confirmed empty. Never recursively delete a worker-wide or request-wide shared root.

## Required runtime contract

The implementation must expose:
- a stable Attempt scratch-root identity;
- configured hard byte limit and the enforcement backend/capability result;
- current and high-water allocated bytes when the backend can report them;
- a typed quota-exceeded outcome;
- cleanup result and failure reason.

Unknown or unsupported measurements remain unknown, not zero. High-water telemetry is not a substitute for an enforced quota.

## Acceptance tests

- Two concurrent Attempts cannot read, write, account or clean each other's scratch files.
- A process writing beyond the configured byte limit is blocked or fails with a typed quota-exceeded outcome before exhausting the worker filesystem.
- A retry gets a new scratch root and cannot delete a prior Attempt's committed/reusable artifacts.
- Cancellation and worker loss leave no unbounded process writing into the scratch tree; cleanup waits for process-tree termination.
- A symlink or path traversal cannot redirect cleanup outside the configured scratch root.
- A worker mount without the selected quota capability fails closed when a hard limit is configured.
- CI exercises the actual filesystem quota backend where privileged Linux support is available; mocks alone are not acceptance evidence.

## Initial repository implementation boundary (2026-12-13)

The durable workflow media and publication handlers now place their transient
manifest downloads, media inputs/intermediates, and package upload files in
private temporary directories whose names include the owning Attempt ID.
`WORKFLOW_ATTEMPT_SCRATCH_ROOT` may select an absolute dedicated filesystem
root; an empty value uses the system temporary directory. Each generated
directory is private to the worker user and is removed only after the handler
exits with the process supervisor having verified the process group/cgroup is
empty. If termination cannot be verified, the handler preserves the scratch
directory rather than unlinking files that a descendant may still hold or
write; a later recovery/reaper must remove it only after the Attempt scope is
empty.

This is path ownership and normal-lifecycle cleanup only. It does **not**:
- enforce a filesystem byte quota or provide current/high-water allocated-byte
  measurements;
- persist the generated path or reap orphan directories after abrupt worker
  loss or an unverified process termination;
- migrate every legacy Celery task's shared download/processed roots; or
- prove the selected root's mount, quota, or container privilege capabilities.

These gaps remain open under Issue #72. Do not treat the helper or a configured
scratch root as disk isolation, and do not enable a hard-limit flag until the
filesystem-boundary backend passes the privileged host acceptance tests.

## Rollout

No disk-quota feature flag is enabled by this ADR. Keep `ATTEMPT_CGROUP_V2_ENABLED=false` until the production delegated cgroup root/controllers are verified, and keep disk enforcement disabled until the worker filesystem backend passes the acceptance tests on the production-shaped host.

The optional `WORKFLOW_ATTEMPT_SCRATCH_ACCOUNTING_ENABLED` switch controls
sampled allocation telemetry only. It is disabled by default and does not select
a quota backend, configure a hard byte limit, or change enforcement behavior.

## Persisted sampled Attempt scratch allocation observations (Issue #72; 2026-12-22)

The repository now supports optional, lease-fenced allocation observations for
durable Attempt-owned scratch directories:

- Set `WORKFLOW_ATTEMPT_SCRATCH_ACCOUNTING_ENABLED=true` to enable sampling;
  the default remains `false`.
- `WORKFLOW_ATTEMPT_SCRATCH_ACCOUNTING_INTERVAL_SECONDS` defaults to 10 seconds
  and is bounded to 0.1–300 seconds.
- Each active Attempt scratch ownership row stores the latest allocated-byte
  observation, the maximum successfully sampled value, sample timestamp and
  interval, plus an explicit `AVAILABLE`/`UNAVAILABLE` status and safe error
  code. Delayed samples cannot roll the current value or high-water backwards.
- The walk is no-follow, same-device, race-aware and bounded to 10,000 entries
  and 32 directory levels. An incomplete walk records an unknown current value;
  it never writes zero as a fallback. Verified cleanup records current usage as
  zero when accounting is enabled, retaining any sampled high-water (which
  remains unknown if no successful sample occurred). Unverified cleanup makes
  current usage unknown and retains the sampled high-water.
- The sampler is telemetry only. It may miss peaks between samples, does not
  reserve bytes, and does not block a writer at the filesystem boundary.

No quota backend or hard byte limit has been selected. Their values remain
unknown until the owning worker's actual filesystem, mount options, container
privileges and project-quota/bounded-volume capability are inspected. Keep disk
enforcement disabled; sampled observations are not acceptance evidence for a
hard quota.

## Host evidence collection

The read-only diagnostic `scripts/inspect_attempt_scratch_mount.py` reports the
resolved scratch directory, visible containing mount (matched by the kernel
mount ID from an open path descriptor), filesystem type, mount and superblock
options, statvfs capacity, worker ownership and effective-ID write/search
access, and process capability observations. Run it on the actual
worker/container with the configured scratch path:

```sh
python3 scripts/inspect_attempt_scratch_mount.py
```

The diagnostic uses `WORKFLOW_ATTEMPT_SCRATCH_ROOT` when configured. If that
variable is unset, an explicit `--path` is required; the CLI does not probe or
create a temporary directory to guess a default. If the mount ID or effective
permission check cannot be observed, the report is `PARTIAL` and does not
select a quota candidate.

The report deliberately leaves the backend selection, hard limit, current
allocated bytes, and high-water allocated bytes unknown. An observed XFS
`prjquota`/`pquota` or ext4 `prjquota` mount option is only a candidate,
not proof that project quotas are enabled, assigned, writable, or enforced.
The probe does not mutate mounts, configure quotas, or replace privileged
acceptance on the deployed worker. Attach its output (with host identifiers
redacted as appropriate) to Issue #72 before selecting the runtime backend.


## Session-owned incremental-ingestion assembly scratch (PR #443; 2026-12-14)

Incremental-ingestion sessions are not Workflow Attempts and have no `WorkflowNodeContext.attempt_id`; their assembly scratch therefore has a separate owner and lifecycle. PR #443 implements the repository-owned normal-lifecycle slice:

- `WORKFLOW_INGESTION_SCRATCH_ROOT` optionally selects an absolute, pre-provisioned private root. When unset, the system temporary directory is used.
- The root and every ancestor are checked for canonical directory identity, trusted ownership and safe permissions. Configured ingestion roots are not created implicitly.
- Each finalization gets a unique private temporary directory with a short SHA-256-derived session prefix; caller-supplied ingestion IDs are not placed in filesystem names.
- Chunk downloads, source assembly and publication readback stay within that directory. The directory is cleaned on normal completion and ordinary exceptions.
- Regression tests cover configured-root containment, rejection of untrusted/missing roots before state transition, and cleanup after publication failure.

This does not persist the generated path in the database, recover/reap directories after abrupt worker loss, enforce a filesystem quota, or provide current/high-water allocated-byte accounting. Those remain Issue #72 work. Do not equate normal-lifecycle cleanup with crash recovery or hard disk isolation.


## Point-in-time allocated-byte observation (Issue #72; 2026-12-14)

The repository now has `video_streaming.scratch_accounting.allocated_bytes(root)`, a read-only observation helper for a trusted scratch root. It sums filesystem-allocated blocks (`st_blocks * 512`) rather than logical file lengths, includes directory metadata, deduplicates hard-linked regular files, counts symlink entries without following their targets, refuses symlinked root paths and cross-device traversal, and fails closed if a directory cannot be opened without following links or an entry changes/becomes unreadable during the walk.

The helper itself remains a point-in-time measurement, not a reservation,
filesystem quota, or race-free enforcement boundary. Concurrent writers can
change usage immediately after the observation. The optional Attempt sampler
documented below persists repeated observations, but its sampled high-water can
miss peaks between samples and must never be represented as a hard limit.
Filesystem-boundary quota enforcement and privileged backend acceptance remain
separate work.
