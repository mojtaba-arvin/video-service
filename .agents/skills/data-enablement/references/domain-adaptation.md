# Domain Adaptation Patterns

Load this reference only when adapting the shared Data Enablement architecture to a concrete domain.

## Phase 19 — Domain adaptation patterns

Use these as boundary checks, not reusable schemas or deployment templates:

| Domain | Keep these evidence boundaries separate |
|---|---|
| Forecasting / business time series | Sales history; inventory/stockouts; purchase orders; supplier lead times; replenishment; global calibration claims. |
| Audio / speech | User corpora; public benchmarks; human-gold labels; natural-conversation evidence. Keep raw audio/transcripts private and provider egress opt-in. |
| Network / delivery | Imported measurements support descriptive baselines, not retry, idempotency, failover, durability, capacity, or production-SLO claims. |
| Health-adjacent sensors | Apply consent, privacy, ethics, and rights gates. Synthetic/non-human replay is software evidence, not physiological, clinical, safety, HIL, or scientific validation. |
| Enterprise analytics | Separate catalog import/queryability from semantic correctness, decision evidence, authentication, browser security, tenant isolation, and multi-replica guarantees. |

Never transfer a pilot's schema, package format, database, or runtime to another product without a separate domain decision.
