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
no shell is involved. On timeout or cancellation the runner kills the complete
scope and checks that systemd reports it inactive/failed before confirming
termination.

This package is not yet wired into the Temporal Activity lifecycle. The next
increment must persist the actual cgroup path, resource counters, memory.events,
and a durable termination/cleanup receipt; verify cgroup.events reports
populated=0 before scratch cleanup; and add Linux/systemd integration tests.
Run the package tests with `go test -race ./...` from the provider-runtime module.
Synthetic unit tests are not host acceptance. Do not enable Temporal dispatch
or run on a deployed host from this package alone.
