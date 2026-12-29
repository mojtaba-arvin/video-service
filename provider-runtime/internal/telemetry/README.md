# Replay-safe provider telemetry contract

This package defines the propagation and cardinality boundary for Temporal
Workflow/Activity telemetry. It does not instantiate an OpenTelemetry SDK
provider or exporter; SDK instrumentation and collector-backed verification
remain part of Issue #692.

## Workflow and Activity trace shape

- Parse and validate W3C traceparent version 00 at the request boundary.
- Keep the request/Workflow context as the trace origin.
- Each Temporal Activity starts a new root span and links to the request context.
  A link is used instead of parent-child continuation so Workflow replay does
  not create misleading or duplicated parent spans.
- Only bounded workflow/activity type attributes are added here. Raw Workflow,
  Activity, Job, tenant, request and object identifiers are not metric labels.

## Metric cardinality

The metric label set is fixed to codec family, outcome, configured worker region
and tenant class. Values are enumerated/allowlisted; raw IDs and arbitrary
customer-provided strings are rejected.

## Attribute handling

Span attributes use an explicit allowlist. Authorization, tokens, source URLs,
object keys, tenant IDs, Workflow IDs and Activity IDs are not retained.
Retry attempt is bounded to the two-attempt resource policy.

The OTel SDK adapter must preserve these rules, use bounded histograms for
encode/queue/packaging durations and QoE proxy measurements, and avoid using
source URIs or identifiers as span attributes or metric dimensions.
