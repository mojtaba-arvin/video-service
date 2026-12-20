# Upload-admission host-epoch fencing

## Safety contract

Upload-admission reservations record the stable worker identity, the host boot ID, the owner's fence epoch, and the last heartbeat observation. A missing heartbeat or expired lease is **not** evidence that a remote host is dead.

A remote reservation can be reclaimed only after an operator records a fence for the exact `worker_id` and `boot_id`. Fencing increments a monotonically increasing epoch for that worker identity. The fence record is append-only and stores the operator ID, reason, evidence reference, and timestamp. A stale owner cannot renew or complete a reservation after its boot epoch has been fenced. A different boot ID is a different epoch and is not implicitly fenced.

The reaper continues to use local PID/start-tick/boot identity for same-host recovery. For remote owners, it requires the exact durable fence record; it never infers remote death from a heartbeat timeout.

## Operator workflow

Run commands from the `video-streaming/` project directory with `WORKFLOW_DATABASE_URL` configured.

1. Inspect the worker and its active reservations:

   ```sh
   python -m video_streaming.workflows.upload_admission_admin fence-state \
     --worker-id "video-worker-eu-1"
   ```

   Review `current_fence_epoch`, each active reservation's `boot_id`, `owner_fence_epoch`, `last_heartbeat_at`, and lease expiry. These timestamps are observations only. Do not fence a host merely because a heartbeat is old or a lease expired.

2. Independently verify termination of the exact host boot epoch using the infrastructure control plane or incident evidence. Record the evidence reference and the operator responsible for the decision.

3. Fence only that exact boot epoch, using the current epoch returned by `fence-state` as the optimistic-concurrency value:

   ```sh
   python -m video_streaming.workflows.upload_admission_admin fence-worker \
     --worker-id "video-worker-eu-1" \
     --boot-id "exact-host-boot-id" \
     --expected-fence-epoch 0 \
     --operator-id "operator@example.com" \
     --reason "Host termination independently verified." \
     --evidence-ref "INC-582 or an immutable infrastructure evidence URL"
   ```

4. Retain the JSON result. It contains the new `fence_epoch`, exact worker/boot identity, operator, reason, evidence reference, and `fenced_at`. Re-run `fence-state` to verify the append-only record and current epoch.

The same command with the same boot ID and identical audit evidence is idempotent. Reusing the boot ID with different audit evidence is rejected. A stale `expected_fence_epoch` is rejected; inspect state again rather than retrying with a guessed value.

## Recovery behavior

- The fence operation records evidence; it does not itself delete objects, release reservations, or run the reaper.
- A healthy, unfenced worker's reaper may claim reservations owned by the exact fenced boot epoch, even when the old lease has not expired.
- A reservation owned by an unfenced remote boot remains untouched, even when its heartbeat is missing and its lease has expired.
- The old owner’s `renew` and `complete` calls fail after fencing. A new boot ID is not fenced by an older boot's record.
- Fencing the current reaper's own boot stops that process from claiming work; another healthy worker must perform recovery.
- `last_heartbeat_at` is updated on reservation, lease renewal, and completion but is never used as proof of host termination.

The feature remains opt-in. This command does not enable upload-admission or reaper feature flags. Migration downgrade refuses while fence records, non-zero owner fence epochs, or heartbeat observations remain.
