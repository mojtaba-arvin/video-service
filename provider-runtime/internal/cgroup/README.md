# Attempt-scoped cgroup v2 runner

The Go runner builds a transient systemd user scope for one FFmpeg Activity
Attempt. It requires the unified cgroup v2 cpu, memory and pids controllers and
fails closed when the controller interface is unavailable.

The reference profile applies an 80% CPU quota, a 2 GiB first-attempt memory
limit, no swap, a 256-task ceiling and a 120-second hard timeout. A single
resource-exceeded retry may use 4 GiB. Workflow, Activity and Attempt identity
is hashed into the unit name so provider identifiers are not exposed in the
systemd unit listing.

The command is passed as an absolute executable path plus an argument vector;
no shell is involved. Each attempt receives CPU, memory, swap and PID limits,
with `OOMPolicy=kill` so an OOM kills the complete scope rather than leaving
child processes behind. The runner captures command diagnostics through a file
descriptor (not an inherited pipe), so cancellation can proceed to scope cleanup
when descendants still hold stdout/stderr open. On timeout or cancellation it
kills the complete scope and requires `cgroup.events populated=0` before
confirming termination. The result records the unit and cgroup path, systemd unit `Result`, outcome, exit code, duration, termination confirmation, and OOM evidence from `memory.events` or the systemd unit result when the kernel removes the cgroup before read-back.

The Linux/systemd CI acceptance job provisions a delegated user manager and
checks the actual `cpu.max`, `memory.max`, `memory.swap.max`, `memory.oom.group`
and `pids.max` values. It exercises normal completion, process-tree cancellation,
and a real memory OOM; unit tests cover fail-closed behavior when the scope event
interface is missing and verify OOM classification.

This package is not yet wired into the Temporal Activity lifecycle. Remaining
work is to implement atomic Attempt admission, persist resource counters and a
durable termination/cleanup receipt, and connect the runner to the Go Temporal
Activity lifecycle. The existing CI rehearsal is not dedicated-host benchmark
evidence. Do not enable production Temporal dispatch or run on a deployed host
from this package alone. Run package tests with `go test -race ./...` from the
provider-runtime module.
