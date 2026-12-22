# Incremental-ingestion benchmark runner

This runner was originally prepared for Issue [#301](https://github.com/mojtaba-arvin/video-service/issues/301), which is now closed and is not active provider backlog. The runner remains an optional measurement tool; no approved representative corpus or production performance claim is implied. It compares the
whole-file `S3ArtifactStore.put_file` path with the durable
`IncrementalIngestionService` path using the same pre-acquired
source, PostgreSQL database and S3 bucket.

It is a measurement tool, not a rollout approval. It never fetches source media
from source_uri; it requires pre-acquired local files and reads back its own S3
objects for validation. It does not create or delete buckets, delete benchmark
rows/objects, or change production flags. Run it only against a dedicated benchmark database and private benchmark
bucket after the database migrations are applied.

## Corpus manifest

The runner requires a separate source-specific manifest with
`purpose: incremental_ingestion_benchmark`. Do not reuse the
codec-only Sintel manifest or treat codec measurements as ingestion evidence.
Every source must include:

- A stable `source_id`, HTTPS `source_uri`,
  pre-acquired `local_path`, declared `source_length_bytes` and exact lowercase SHA-256.
- SPDX license identifier, license URL, rights holder, exact attribution,
  acquisition date, approver and HTTPS approval reference.
- Explicit `ci_use_allowed`,
  `processing_allowed`,
  `storage_use_allowed` and
  `derivatives_allowed` decisions, all true for this runner.
- A content-class label, non-empty expected metadata object, positive expected segment count and optional expiry date.

The corpus itself must set `approved_for_benchmark: true` and
include an approver and HTTPS approval reference. The runner verifies declared source length and local file hashes, then uses
`ffprobe` to compare the acquired media's container and duration with the
manifest before any benchmark write. `ffprobe` must be installed on the
operator host. Duration tolerance is 1% or 50 ms, whichever is larger. The
runner fails closed on missing permissions, expired approval, unapproved
corpus, unsafe identifiers, duplicate source IDs or unapproved placeholder
license labels (NOASSERTION, NONE or UNLICENSED). It never fetches `source_uri`. A valid
manifest is not a legal opinion; attach the actual rights decision to the
approval reference.

Example shape only (not a grant and not runnable):

```json
{
  "schema_version": 1,
  "corpus_id": "approved-ingestion-corpus-v1",
  "purpose": "incremental_ingestion_benchmark",
  "approved_for_benchmark": true,
  "approved_by": "Named rights approver",
  "approval_reference": "https://example.invalid/approval-record",
  "sources": [
    {
      "source_id": "source-class-01",
      "source_uri": "https://example.invalid/source.mp4",
      "local_path": "source.mp4",
      "sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
      "source_length_bytes": 123456,
      "expected_segment_count": 12,
      "expected_metadata": {"duration_seconds": 30.0, "container": "mp4"},
      "license_spdx_id": "CC-BY-4.0",
      "license_url": "https://example.invalid/license",
      "rights_holder": "Rights holder",
      "attribution": "Required attribution",
      "approved_by": "Named rights approver",
      "approval_reference": "https://example.invalid/source-approval",
      "processing_allowed": true,
      "storage_use_allowed": true,
      "derivatives_allowed": true,
      "ci_use_allowed": true,
      "content_class": "documentary",
      "acquired_at": "2026-01-01"
    }
  ]
}
```

## Dedicated-resource preflight

The database must be PostgreSQL with the workflow, ingestion, chunk and artifact
migrations already applied. The S3 bucket must already exist and be dedicated
to benchmark data. Credentials and endpoint are read from the normal video
service S3 settings or AWS environment variables. The runner performs a
PostgreSQL/table and write-permission preflight (a Job insert is flushed then
rolled back), plus `head_bucket`, before benchmark writes.

The mandatory `--confirm-dedicated-resources` switch is an
operator assertion, not an automatic production-safety detector. The runner
creates durable Job rows and immutable objects under unique run/session keys.
It deliberately does not delete them; retain or clean them under the dedicated
benchmark environment's own retention policy.

## Run

From the repository root:

```bash
python video-streaming/tools/benchmark_incremental_ingestion.py \
  --manifest /path/to/approved-ingestion-corpus.json \
  --output-dir /path/to/new-evidence-run \
  --bucket video-benchmark-private \
  --database-url "$WORKFLOW_DATABASE_URL" \
  --repetitions 3 \
  --chunk-size-bytes 8388608 \
  --max-pending-chunks 4 \
  --upload-concurrency 4 \
  --upload-workers 4 \
  --first-prefix-min-bytes 8388608 \
  --confirm-dedicated-resources
```

The runner caps source size at 5,000,000,000 bytes because both the whole-file baseline and incremental finalization currently use a single S3 PutObject request; chunk size is capped at 64 MiB, upload threads and upload concurrency at 256, pending chunks at 1024, repetitions at 100, and estimated in-flight chunk payloads at 512 MiB. Larger sources require multipart support and are intentionally rejected by this harness. These are safety bounds for the harness, not production recommendations.

The output directory must not already exist. The S3 client uses pinned
5-second connect and 60-second read timeouts with standard retries capped at
three attempts; these settings are included in the configuration fingerprint.
Run order alternates between baseline-first and incremental-first across repetitions. The report includes
local source paths and private S3 artifact URIs; keep the evidence directory
private and do not commit it to the repository. The tool writes
`measurements.jsonl` incrementally and a final
`benchmark-report.json` with corpus, manifest, configuration
and environment fingerprints plus p50/p95 summaries.

## Measurement semantics and limits

- Whole-file time includes `put_file` and checksum-verified
  read-back. Incremental completion includes chunk acceptance, bounded
  backpressure retries, finalization and final-artifact checksum/read-back.
- `time_to_first_prefix_seconds` is the first accepted
  contiguous prefix satisfying the byte-based `InputContract`.
  It is not player TTFB, playable-media proof or a CDN measurement.
- `logical_object_bytes_written` counts the observed
  provisional chunk-object bytes plus final artifact bytes. It is not network
  egress, storage byte-hours or provider billing.
- `backpressure_retries` counts explicit
  `IngestionBackpressure` responses from the service's
  bounded upload/reorder capacity. It does not count SDK-internal retries.
- CPU time is measured per trial. Per-trial peak RSS, scratch peak, queue wait,
  network egress and provider billing are explicitly unavailable.
- The current benchmark runner uses one process with bounded upload threads.
  The opt-in PostgreSQL/S3 integration suite separately exercises the durable
  per-ingestion reorder window with independent spawned worker processes; this
  verifies that the database re-check enforces that window across processes.
  It does not establish a global upload-concurrency cap, cross-tenant fairness,
  worker-pool fairness, or deployed worker behavior. Those and object-store
  degradation still require separate coordinated acceptance.

Synthetic fixtures may test the manifest validator, summary math and retry
accounting only. They are not corpus evidence. Do not substitute the codec
Sintel pilot for an ingestion corpus, infer ingestion performance from codec
measurements, change production defaults, or enable durable dispatch from this
runner. The former Issue #301 is closed; any future benchmark run requires a separately approved representative corpus
and the remaining multi-process, fairness, interruption/resume, cancellation,
degradation and provider-specific evidence are recorded.
