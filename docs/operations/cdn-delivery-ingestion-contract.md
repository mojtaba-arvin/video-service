# Provider-neutral CDN delivery ingestion contract

This is a reusable repository contract, not a provider integration. No CDN provider, export format, credential, or retention policy is selected here.

## Source-client boundary

A provider-specific client implements `fetch_page(cursor, page_size)` and returns a `DeliverySourcePage` containing only normalized `DeliveryEvent` instances, a bounded opaque cursor, and a `has_more` flag.

The provider parser must discard raw request/response data before returning events. It must not pass through raw URLs/query strings, IP addresses, cookies, authorization headers, viewer identifiers, request bodies, or provider-native payloads. Normalized events must use the existing allow-listed `DeliveryEvent` contract and the adapter's configured source identifier.

## Runner semantics

`DeliveryEventIngestionRunner` applies:
- Requested page size is bounded to 1–500 and pages per run to 1–100; each returned page must contain no more than the requested page size, or the whole page is rejected before repository writes.
- Cursor length bounded to 512 characters; control characters and repeated/non-advancing pagination cursors fail closed.
- At-least-once replay through the repository's unique `(source, source_event_id)` key and payload fingerprint.
- Delayed and out-of-order source timestamps; ingestion does not assume provider event ordering.
- Typed `rate_limited` and `unavailable` outcomes without copying provider exception text into the result.
- Cursor advancement only after every normalized event in the page has been ingested. A partial page failure is replay-safe because already committed events are idempotent.
- A `page_limit_reached` result that returns the checkpoint for the next bounded invocation.

The runner does not persist provider cursors. A concrete provider integration must store its checkpoint in an approved durable deployment store only after the returned page checkpoint is accepted. Cursor values must not be logged or exposed through metrics.

## Synthetic evidence

The repository tests exercise pagination, delayed/out-of-order events, duplicate replay, bounded page runs, rate limiting, provider outage, malformed raw records, and repeated cursors with synthetic fixtures. These tests establish the generic ingestion contract only. They do not establish provider parser correctness, event completeness, CDN coverage, or production QoE.

## External gates before a real adapter

A provider-specific implementation still requires:
1. Explicit source/provider and export/API approval from the deployment owner.
2. Credential ownership, rotation, least-privilege scope, and secret-manager placement.
3. Retention/privacy approval for every source field and the deployed checkpoint store.
4. Documented timestamp semantics, export delay, pagination, sampling, rate limits, retries, and backfill behavior.
5. A staging sample correlated to the exact published manifest Artifact and optional playback session.
6. Coverage and missing-signal reporting; partial exports must never be represented as total CDN coverage.

No provider credentials or billable resources are provisioned by this contract.
