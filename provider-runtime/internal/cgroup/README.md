# Attempt-scoped cgroup v2 execution

This package currently contains two runners with different acceptance status:

- `Runner` is the earlier transient `systemd-run --scope` implementation. It remains for compatibility and its existing Linux/systemd regression test, but it is not the atomic-admission contract for new process-bearing Temporal Activities.
- `AttemptRunner` is the accepted process-admission path. It invokes the native `video-cgroup-exec` helper, which uses `clone3(CLONE_INTO_CGROUP)` with the already-configured cgroup directory fd. There is no fork-then-move or uncontained fallback.

## AttemptRunner contract

Before admitting a child, `AttemptRunner`:

1. Verifies that the configured path is a unified cgroup v2 filesystem and that `cpu`, `memory`, and `pids` are both available and enabled in `cgroup.subtree_control`.
2. Creates a unique `attempt-<attempt-id>` cgroup and applies `cpu.max`, `memory.max`, `memory.swap.max`, `memory.oom.group=1`, and `pids.max`.
3. Reads every configured control back and refuses admission on any mismatch or missing kernel interface.
4. Captures the cgroup device/inode and host boot ID, then persists the exact Attempt/Stage/Job/Workflow/worker/lease-hash ownership in PostgreSQL before starting the helper.
5. Passes the open cgroup directory as fd 3 and a private admission-status pipe as fd 4 to `video-cgroup-exec`; the helper creates the child atomically inside that cgroup and reports `ADMITTED`/`REJECTED` over fd 4. The child closes fd 4 before `exec`, so workload stdout/stderr cannot forge the helper's admission result.

The reference first-attempt profile remains 80% CPU, 2 GiB memory, zero swap, a 256-task ceiling, and a 120-second hard timeout. A resource-exceeded retry may use the separately configured 4 GiB profile. The caller supplies the profile; the runner does not silently upgrade or fall back.

On timeout, cancellation, or a leader that leaves descendants behind, the runner verifies the recorded cgroup identity, seals `pids.max=0`, writes `cgroup.kill=1`, and requires `cgroup.events populated=0`. It reads CPU, memory, OOM, and PID counters, signs the cross-language v1 termination receipt with Ed25519, and persists the verified receipt append-only. Cleanup is marked pending before removing the empty cgroup; durable ownership is marked `CLEANED` only after removal succeeds and a receipt exists. If identity, termination, receipt persistence, or cleanup cannot be confirmed, the runner fails closed and leaves the scope fenced for reconciliation. After process start, each lifecycle write uses a fresh detached context with a finite timeout so caller cancellation cannot suppress the durable termination/cleanup record. Lease expiry is rechecked after the Stage, Attempt and Job rows are locked. A first verified receipt may be persisted from `CLEANUP_PENDING` when no receipt exists; an existing receipt remains immutable and hash-checked.

Receipt canonicalization and verification match the Python implementation in `video_streaming.execution.termination_receipts`. The existing Python supervisor continues to reconcile orphaned Go/Python scopes after worker restart using the shared ownership and receipt tables.

## CI and deployment boundary

The Linux cgroup acceptance job builds `video-cgroup-exec` from `.docker-compose/video-streaming/cgroup_exec.c`. It runs the systemd regression on the Ubuntu host, then runs the atomic-admission integration test in a disposable privileged Docker container with the host cgroup namespace and an unconfined container seccomp profile. This is required because the hosted runner's default container seccomp policy can deny `clone3`; the container is privileged only inside the ephemeral CI VM and is not a production deployment environment. Both tests target the runner's delegated user-manager cgroup subtree. The job exercises normal completion, descendant termination, cancellation, CPU/memory/PID enforcement, receipt persistence, and cleanup, then uploads metadata and test output, verifies the SHA-256 manifest, and reads the artifact back. The regular Go tests also cover control-file read-back, receipt signing/verification, and fail-closed behavior.

This CI rehearsal is not dedicated-host benchmark evidence and does not authorize deployment. Issue #628 remains the separate deployed-host acceptance gate for the exact kernel, systemd delegation, filesystem quota, and worker image. The Temporal production-dispatch flag remains disabled until the complete migration gates are satisfied. The Go runner is not yet wired into every standalone Temporal Activity; that integration remains part of the dependent Activity work.
