# Host-local Ingestion scratch reaper

The Ingestion scratch reaper is a separate, host-local recovery process. It is
**disabled by default** and does not depend on, enable, or imply cgroup-v2
Attempt supervision.

## Safety conditions

The reaper only considers scratch records whose Ingestion session is
`COMPLETE`, `CANCELLED`, or `FAILED`, and whose finalization lease is
released or expired. Before removing anything, it verifies all of the
following against the durable ownership record:

- the configured scratch root path and its device/inode;
- the scratch child name and its recorded device/inode;
- the stable host worker ID and Linux boot ID;
- the owner PID, process start ticks, and PID-namespace inode;
- the current reaper process is in the same PID namespace as the owner.

A matching live owner process causes the claim to be released and deferred
without consuming a cleanup attempt. A PID that has exited, been reused with
different start ticks, or is a zombie is terminal. An unreadable process
identity, foreign worker/boot, namespace mismatch, root replacement, child
replacement, symlink, or unrecorded partial allocation is quarantined. The
reaper never guesses and never follows a scratch symlink.

Cleanup uses descriptor-relative, no-follow filesystem operations. Transient
filesystem errors receive bounded retries; retry exhaustion becomes
`QUARANTINED` and leaves `cleanup_pending` set for investigation.

## Configuration

Set these values on the same host and in the same PID namespace that owns the
configured Ingestion scratch mount:

| Variable | Default | Purpose |
| --- | --- | --- |
| `WORKFLOW_INGESTION_SCRATCH_ROOT` | unset | Explicit host-local scratch root |
| `WORKFLOW_HOST_WORKER_ID` | empty | Stable host identity, independent of cgroup v2 |
| `WORKFLOW_INGESTION_SCRATCH_REAPER_ENABLED` | `false` | Explicit opt-in; remains off unless deliberately enabled |
| `WORKFLOW_INGESTION_SCRATCH_REAPER_INTERVAL_SECONDS` | `60` | Continuous-run interval |
| `WORKFLOW_INGESTION_SCRATCH_REAPER_BATCH_SIZE` | `25` | Maximum records per pass |
| `WORKFLOW_INGESTION_SCRATCH_REAPER_CLAIM_TTL_SECONDS` | `600` | Fenced claim lifetime |
| `WORKFLOW_INGESTION_SCRATCH_REAPER_MAX_ATTEMPTS` | `3` | Bounded cleanup attempts |
| `WORKFLOW_INGESTION_SCRATCH_REAPER_RETRY_DELAY_SECONDS` | `30` | Delay before retry |

`WORKFLOW_HOST_WORKER_ID` must remain stable for the lifetime of the host
identity. When migrating an existing deployment that has persisted scratch or
finalization records under `ATTEMPT_CGROUP_V2_WORKER_ID`, set
`WORKFLOW_HOST_WORKER_ID` to that exact same value before disabling cgroup-v2
Attempt supervision; changing the identifier during rollout makes old records
look foreign and intentionally quarantines them. New ingestion-only deployments
should set the generic host variable directly. The reaper does not inspect
`ATTEMPT_CGROUP_V2_ENABLED`.

Do not enable the flag in shared application environments until the scratch
root, host identity, boot identity, and PID namespace have been verified.
No deployment or compose profile enables this feature automatically.

## One-shot execution

From the `video-streaming` directory:

```bash
python scripts/reap_ingestion_scratch.py --once
```

The command prints JSON counters for `claimed`, `cleaned`, `missing`,
`quarantined`, `retry`, `deferred`, and `claim_lost`. A continuous
host-local process can be started explicitly with:

```bash
python scripts/reap_ingestion_scratch.py --interval-seconds 60
```

Do not run the reaper from a different host, container PID namespace, or
scratch mount. Do not copy the scratch root to another host and reuse its
identity records.

## Quarantine handling

A quarantined record is intentionally not deleted. Inspect its durable
ownership row, host/boot identity, process identity, root/child inode evidence,
and associated Ingestion events. Resolve the cause and use the repository's
normal cleanup lifecycle; do not remove the directory manually while identity
is uncertain. A live process is deferred, not quarantined, and will be checked
again after the configured retry delay.
