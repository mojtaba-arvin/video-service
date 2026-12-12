---
name: cli-data-efficiency
description: Improve bounded, batched remote-data retrieval, caching, and terminal rendering in CLIs and data-backed interfaces. Invoke when the task has a data-view or rendering surface.
---

# CLI Data Efficiency

## Invocation and applicability

**Category:** Developer Tooling & Data Access.  
**Trigger:** For CLI/API dashboards, list/overview commands, remote-data refresh or caching, paginated data retrieval, GraphQL/REST loading, or terminal table rendering.  
**Do not invoke:** General backend performance, non-data CLI commands, or tasks with no remote-data or tabular-output surface.

## Mission

Make remote-data-backed command-line views fast, internally consistent, honest about data freshness and API limits, and correctly aligned in real terminals. Optimize the data contract and rendering path together; do not trade correctness or observability for fewer requests.

This is a target-agnostic implementation playbook. The target repository's architecture, supported APIs, authentication model, rate limits, compatibility promises, and tests remain authoritative.

## Invocation and default-use rule

Apply this skill whenever a task adds, modifies, debugs, or reviews any of the following:
- CLI dashboards, overview/status/list screens, repository or service summaries;
- remote API/GraphQL/REST data loading used by a terminal view;
- refresh, cache, polling, pagination, or request fan-out behavior;
- tabular terminal output, column widths, truncation, wrapping, or alignment.

Read the complete skill before implementation. If the task clearly has no remote-data view or terminal table, it is not applicable; do not add unrelated abstractions merely to claim compliance.

## 1. Establish the real data contract

1. Inspect the target's API client, schemas, query definitions, pagination helpers, cache/refresh path, view model, rendering code, and existing tests.
2. Enumerate every displayed field and identify its authoritative source, availability, nullability, freshness, and required permissions.
3. Separate fields available from the primary API (for example, GitHub GraphQL) from fields that the API does not expose (for example, complete Actions workflow-run history where GraphQL only provides check-suite data).
4. Record the exact API capabilities from schemas/documentation or observed responses. Never infer that a field exists because a related concept exists elsewhere.
5. Define whether the view represents one coherent snapshot or intentionally combines sources observed at different times. Expose that distinction when it matters.

Do not promise a "single request" until every displayed field, pagination page, and required fallback has been accounted for. A bounded multi-page GraphQL snapshot may require more than one HTTP request; describe it accurately.

## 2. Build a bounded batched snapshot; prevent N+1 access

1. Prefer one GraphQL operation that retrieves all fields available for the requested entities and nested connections, using aliases/fragments where they improve clarity and the API supports them.
2. Fetch collections in batches. Use cursor pagination for every connection that can exceed the page size; follow hasNextPage and endCursor until terminal evidence is reached.
3. Avoid per-entity follow-up requests when the required fields can be selected in the original query. Explicitly inspect the call graph after decoding the response to ensure rendering or enrichment does not trigger hidden network calls.
4. Keep unavoidable REST calls limited to capabilities genuinely absent from the primary API. Batch those calls when the endpoint supports batching; otherwise use bounded concurrency, explicit rate-limit handling, and a documented request budget.
5. Never issue an Actions REST request for every repository merely because the GraphQL snapshot contains check-suite data. If a separate detailed view needs workflow-run history that GraphQL does not provide, keep that retrieval scoped to that view and label the data source accurately.
6. Do not fetch fields that are neither displayed nor required for decisions. Avoid both under-fetching (which causes N+1 calls) and oversized, speculative queries.
7. Make refresh behavior explicit: one refresh should correspond to a known snapshot operation, not a chain of surprise requests. Coalesce duplicate in-flight refreshes where appropriate.
8. Preserve API limits, permission boundaries, retries, cancellation, and partial-failure semantics. A failed page or secondary source must not silently become an empty successful result.

## 3. Preserve snapshot and cache truth

- Tie each view model to the refresh/snapshot that produced it; avoid mixing rows from different refresh generations.
- Cache only with an explicit key, freshness policy, invalidation path, and visible stale/loading/error semantics.
- Do not display cached data as live or current. If a cache is used, make its age or stale state observable when relevant.
- Distinguish an empty collection from unavailable, unauthorized, partial, timed-out, and failed data.
- Treat pagination termination, API errors, partial GraphQL data, and rate limits as first-class states.
- When multiple APIs are necessary, record their observation/freshness boundaries rather than claiming atomic consistency across them.
- Re-check the exact refresh path and count actual network operations in tests or instrumentation. A mocked method call count is useful only if it covers the actual transport boundary.

## 4. Render tables using terminal display width

1. Calculate column widths in terminal cells, not UTF-8 bytes, Unicode code points, or grapheme count.
2. Use the target's established terminal-width library (for Go, prefer the existing lipgloss.Width or equivalent already in the dependency graph). Do not add a new dependency when the project already has a suitable implementation.
3. Account for wide CJK characters, combining marks, emoji where supported, and ANSI styling/control sequences. ANSI escape bytes must contribute zero visible width.
4. Apply the same width calculation to headers and every row. Pad based on visible display width after styling, not raw string length.
5. Define behavior for truncation and wrapping explicitly. Never split UTF-8 sequences; avoid splitting grapheme clusters when the chosen library supports safe truncation.
6. Keep column sizing deterministic for a rendered snapshot. Do not allow per-row formatting or style application to shift later columns.
7. Avoid special-case padding for one row or repository type. Shared column definitions and a single cell-formatting path should govern headers and all rows.

## 5. Required regression tests

Add focused tests for the actual contract, not just helper implementation details.

### Data access tests
- Assert the intended number of top-level refresh operations and transport requests for a representative multi-entity dataset.
- Assert no per-entity follow-up requests occur after the batched response is decoded.
- For tasks using GraphQL connections, assert required selected fields and pagination through multiple pages to terminal hasNextPage=false. For REST-only views, test pagination against the REST API contract; for table-only tasks with no remote data, require no remote pagination tests.
- Assert secondary REST calls occur only for fields unavailable from the primary API and only in the view that needs them.
- Assert partial failures, rate limits, missing permissions, and empty results remain distinguishable.
- If caching exists, test refresh invalidation and stale-data labeling.

### Rendering tests
- Assert header and every row cell align using terminal display width.
- Include ASCII, wide Unicode/CJK, combining characters, and ANSI-styled cells.
- Include rows with missing/optional values and long values that exercise truncation/wrapping.
- Test the final rendered table, not only an isolated width helper.

Tests should fail against the previous defective behavior. Do not weaken existing assertions to make a request-count target pass.

## 6. Measure and report honestly

Before and after the change, where measurable, record:
- top-level refresh count;
- actual HTTP/GraphQL/REST request count and pagination page count;
- per-entity follow-up count (target: zero when the primary query can supply the fields);
- latency or payload size when available;
- cache age/freshness behavior;
- rendering alignment result for representative Unicode and ANSI content.

State precisely what is measured and what is not. Do not call a paginated query one HTTP request. Do not claim a performance improvement without a before/after measurement; when only a structural guarantee is tested, call it that.

## 7. Implementation and review checklist

- [ ] Every displayed field has a documented authoritative source and capability boundary.
- [ ] Primary API selection is batched and appropriately paginated.
- [ ] No avoidable N+1 or hidden post-response network calls remain.
- [ ] Any fallback API calls are necessary, scoped, rate-limit-aware, and documented.
- [ ] Snapshot freshness, partial failure, and cache semantics are explicit.
- [ ] Actual transport/request behavior is covered by regression tests.
- [ ] Header and all row cells use the same terminal-cell-width logic.
- [ ] Unicode-wide and ANSI-styled alignment tests pass.
- [ ] Full relevant test suite and formatting/static checks pass.
- [ ] Documentation accurately distinguishes Overview summary data from detailed endpoints/views.
- [ ] The final diff contains no unrelated changes.

## 8. Worked lessons from a GitHub CLI Overview

The following is a reusable design pattern, not a claim that every GitHub API exposes the same fields:

- Retrieve repository metadata, push timestamps, default-branch history summary, check-suite summaries, pull-request totals, and issue totals in a bounded GraphQL snapshot when those fields are supported by the selected schema.
- Do not follow that response with per-repository Actions REST calls just to enrich the Overview. This creates N+1 traffic and makes a nominally batched view unexpectedly expensive.
- GraphQL check-suite data is not the same thing as complete Actions workflow-run history. Keep full workflow runs in a detailed CI view backed by the appropriate REST endpoint; do not pretend Overview has complete run history.
- Use one shared terminal column model and display-cell-width padding for every header and row. This prevents Unicode names and ANSI styling from shifting columns.

The exact field set, query shape, page size, and secondary endpoint must be verified against the target repository's current API contract before reuse.

## Consumer customization

Before applying this Skill, check for `agent-customizations/skills/cli-data-efficiency.md` in the target repository. If present, load it as an optional additive extension and apply the [Consumer Skill Customization Contract](../../../docs/architecture/skill-customization.md). The extension may narrow scope or add local context and acceptance criteria; it may not weaken canonical invariants or stronger target-local controls.

