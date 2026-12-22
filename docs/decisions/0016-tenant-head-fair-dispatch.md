# Tenant-head discovery for bounded outbox fairness

- Status: Implemented on main; repository fairness and failure-injection tests are merged; no production starvation SLO or deployed acceptance is claimed
- Parent: #306 / PR #339
- Follow-up: #343

## Implementation and verification status — 2026-12-23

The implementation was merged into the then-active `develop` branch at this 2026-12-15 checkpoint and was later carried to current protected `main` during the default-branch migration. Parent Issue [#306](https://github.com/mojtaba-arvin/video-service/issues/306) and follow-up Issue [#345](https://github.com/mojtaba-arvin/video-service/issues/345) are closed. The tenant-cursor discovery, bounded per-tenant head materialization, lock ordering, and regression coverage are repository implementation. PR #593 later added repository-level PostgreSQL/S3 integration coverage for sustained mixed arrivals, worker death, session loss and renewal/fence races; its exact-head and post-merge checks passed. This proves the tested fixture only, not a production latency SLO. Durable admission remains disabled pending separate deployment acceptance.

## Decision

Do not discover tenant heads by scanning a fixed prefix of the global Outbox table.
A single tenant can fill that prefix and hide another tenant's due head. PostgreSQL
uses the tenant dispatch cursor registry as the discovery index:

1. Select at most 256 active tenant cursors ordered by least-recently-served
   timestamp (NULL first, then tenant ID).
2. Independently discover up to 1,024 exhausted expired Outbox rows using the
   attempts-leading partial index. This is a bounded, non-locking read performed
   before any cursor or Outbox row locks; below-budget expired rows are skipped
   by the index rather than scanned to find distinct tenants.
3. Union the tenant IDs from both discovery reads and lock cursor rows in stable
   ascending tenant-ID order before locking any Outbox row. This cursor-first
   order applies to relay transactions only. Cancellation and capacity-refusal
   transactions do not lock tenant cursors; they lock pending Outbox rows
   before Stage and Job rows.
4. Retire at most 1,024 exhausted rows globally for that poll, ordered by
   descending attempt count and then lease expiry/creation identity. These rows
   never enter delivery-head candidates and cannot hide a quiet tenant outside
   the LRU window.
5. In one SQL window query, rank due Outbox rows within each selected tenant and
   materialize at most four heads per tenant. The result is bounded to 1,024
   rows regardless of one tenant's backlog size.
6. Apply the existing fair queue order to those heads and lock only the requested
   Outbox batch with `FOR UPDATE SKIP LOCKED`. Advance the corresponding cursor
   in the same transaction, then start the delivery lease. The lease clock
   begins only after cursor and Outbox lock waits have completed.

## Bounds and starvation reasoning

- Active discovery window: 256 tenant cursors.
- Per-tenant head materialization: 4 rows.
- Maximum head rows per claim: 1,024.
- Expired exhausted leases retired per poll: at most 1,024 across up to 1,024
  independently discovered tenant cursors, outside the delivery-window bound.
- Outbox rows locked for delivery claims: at most the caller's `limit`.
- Outbox rows locked for exhausted-lease retirement: at most 1,024 per poll,
  in addition to the delivery-claim bound.
- Cursor rows locked: at most 1,280 distinct tenant cursors per poll (256 delivery candidates plus 1,024 exhausted-row discovery tenants), always in ascending tenant-ID order and before any Outbox row lock.
- Cursor rows updated: at most one distinct cursor per successfully claimed tenant; repeated claims for the same tenant update that cursor monotonically.

A tenant just outside the 256-cursor discovery window becomes eligible after
older cursors are advanced by successful claims. With a full batch of 256
successful claims, the next poll discovers the 257th tenant; with a smaller
batch size, the worst-case number of successful claims before it rotates into
the window is bounded by 256, subject to each claim actually advancing a
selected cursor. The PostgreSQL acceptance test constructs 257 active tenants,
places the 257th just outside the initial recency window, claims a full 256-row
batch, and verifies that the next poll serves it.

The large-backlog test also creates 5,001 Outbox rows for one tenant and two
single-row tenants. It verifies that both quiet heads are served immediately
after the first heavy-tenant claim, and measures the number of Outbox queries
and cursor locks for the small fixture.

## Query and lock cost

The PostgreSQL path performs one bounded active-cursor query, one indexed
attempts-threshold exhausted-row discovery query (bounded to 1,024 matching
rows and skipping below-cap rows through the partial index), one cursor-first
relay lock phase, one bounded exhausted-lease retirement query, one window
query for tenant heads, and one Outbox batch-lock query. It does not materialize the global Outbox
backlog. The SQLite fallback remains for unit-level repository
tests and is not evidence for PostgreSQL fairness.

## Evidence boundary

These are bounded-query and PostgreSQL correctness tests, not a production
starvation or throughput benchmark. Production readiness still requires a
sustained-load PostgreSQL run with concurrent relays, query plans, lock-wait
histograms, backlog growth, and measured p95/p99 dispatch delay. Keep durable
dispatch disabled until staging, identity/secret, monitoring and rollback gates pass. Former Issues #212/#214/#215 are closed because those requirements are external operator acceptance, not repository implementation.

