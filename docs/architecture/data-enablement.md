# Data Enablement Architecture

**Status:** Architecture baseline for adoption by independently maintained repositories  
**Decision owner:** Each target repository retains authority over its implementation  
**Scope:** Products that receive, process, transform, analyse, evaluate, or produce evidence from data

## 1. Executive decision

Adopt a **Bring Your Own Data (BYOD), self-hosted, evaluation-ready** product direction for data-dependent repositories.

The product must be useful with data that an authorized user or organization already possesses. A maintainer-provided benchmark corpus may be included as an example, fixture, optional benchmark, or community contribution, but it must not be a prerequisite for ordinary product use unless the product's actual purpose inherently requires a reference corpus.

The ecosystem shares architecture principles and assessment procedures, not a mandatory runtime platform, storage service, package, schema implementation, or deployment dependency. Every repository owns its own adapters, domain contracts, persistence, security boundary, UI/CLI/API, and release lifecycle.

The goal is not to make every project a generic data platform. It is to make each product accept the smallest useful set of authorized inputs, explain what those inputs can support, and preserve traceability from source data to result and claim.

## 2. Problem and product principle

A product can be blocked for two different reasons:

1. **Product-use dependency:** the product cannot perform its intended workflow unless the user supplies a particular class of data.
2. **Evidence dependency:** maintainers cannot substantiate a performance, scientific, operational, or domain claim without independent data and a suitable evaluation protocol.

BYOD should reduce the first dependency. It does not erase the second.

A missing public dataset should normally change the evidence state, the scope of a data-dependent feature, or the choice of baseline. It should not automatically prevent implementation of the data intake, user workflow, deterministic processing, diagnostics, or local demonstration.

A file that parses successfully is not automatically suitable for a use case. A dataset that is suitable for a use case is not automatically a representative benchmark. A successful benchmark is not automatically evidence for production, safety, clinical, financial, or population-wide claims.

## 3. Goals

- Accept authorized user-owned, organization-owned, public, partner-provided, synthetic, or generated inputs through appropriate project-specific boundaries.
- Allow the user to understand the required data, supported formats, schema, quality, limitations, and intended use before expensive processing.
- Separate source bytes, normalized representations, derived datasets, experiment inputs, outputs, and published evidence.
- Make relevant work reproducible through immutable references, fingerprints, transformation metadata, and configuration/version capture.
- Qualify each dataset against a named capability or evaluation objective instead of returning one global valid/invalid result.
- Keep local and self-hosted usage useful without a managed account, paid API, shared control plane, or maintainer-operated data service.
- Preserve privacy, ownership, consent, licensing, retention, tenant isolation, and deletion boundaries.
- Support community contributions without requiring contributors to publish data they do not have the right to redistribute.

## 4. Non-goals

This architecture does not require:

- One centrally hosted data lake, data catalog, or multi-project registry.
- A common runtime library imported by all repositories.
- Microservices, Kafka, Airflow, Spark, Kubernetes, or a lakehouse stack for small single-machine products.
- One universal schema for time series, audio, physiological signals, telemetry, network measurements, images, or documents.
- Uploading private data to GitHub Actions, public object storage, issue attachments, logs, or analytics services.
- Replacing domain-specific algorithms, scientific protocols, hardware tests, human review, or external acceptance with generic ingestion.
- Treating synthetic fixtures as real-world ground truth.
- Mandatory cloud credentials, accounts, paid services, or external providers for the local core workflow.

## 5. Architecture model

The logical flow is:

    Data Sources
      -> Source Adapters
      -> Intake and Quarantine
      -> Package Metadata and Resource Registry
      -> Technical Inspection and Validation
      -> Domain Qualification
      -> Domain Processing and Transformations
      -> Immutable Evaluation Snapshot
      -> Product Engine or Experiment Runner
      -> Result, Evidence, and Lineage

These are logical responsibilities, not mandatory deployable services. A small project may implement several stages as functions in one process. A mature product may use separate workers and object storage where measured scale, isolation, or reliability requires them.

### 5.1 Data sources

Possible sources include:

- Local files, folders, removable media, and archives.
- User-owned or organization-owned databases.
- Official APIs, webhooks, and approved partner feeds.
- Object storage and versioned data repositories.
- Audio, image, video, sensor, telemetry, or network-measurement streams.
- Public research datasets and benchmark corpora.
- Synthetic and simulator-generated fixtures.

The project must declare which sources it supports. Do not promise arbitrary connectors because the architecture has an adapter interface.

### 5.2 Source adapters

An adapter translates a specific source into the project's intake boundary. It owns source-specific concerns such as authentication, pagination, rate limits, file enumeration, framing, decoding, retries, and source metadata.

Keep source-specific behavior outside domain algorithms. Prefer a small explicit adapter contract over a speculative plugin framework. Add plugin discovery only when independently developed or user-installed adapters are a real requirement.

### 5.3 Intake and quarantine

Treat every external input as untrusted.

Before normal processing, enforce the relevant bounds: allowed source and file types, maximum bytes, decompressed size, record count, archive depth, path traversal protection, processing time, memory, CPU, network egress, and parser limits. Reject or isolate malformed and suspicious input.

Do not execute uploaded scripts, notebooks, macros, model code, or arbitrary query text as part of intake. If untrusted code execution is an actual product feature, design and verify a separate sandbox boundary.

Quarantine is a logical safety state. It may be a temporary directory, local database row, object-storage prefix, or isolated worker depending on the project.

### 5.4 Package metadata and resource registry

Keep metadata separate from the storage of data bytes. A registry may be an embedded SQLite database, filesystem manifest, application database, or an external service chosen by the target.

A package should identify the dataset, version or snapshot, resource list, schema/profile, source, provenance, intended use, rights/access restrictions, integrity information, and validation/qualification reports.

The common model in this RFC is conceptual. It is not a published cross-project schema or a claim of compatibility with an external standard. Projects may map to Frictionless Data Package, Croissant, BagIt, DVC, MLflow, OpenLineage, or other established formats when a concrete interoperability need exists. Do not adopt a dependency just to claim standards compliance.

### 5.5 Technical inspection and validation

Technical validation answers whether an input is structurally safe and consistent with the declared contract.

Examples include format decoding, checksum verification, required fields, types, units, schema version, timestamp parseability, encoding, bounds, duplicate identifiers, and internal consistency.

A technical validation report should identify checks performed, failures, warnings, software/profile version, and the exact input snapshot. Validation must be deterministic where practical and must not silently mutate the original source.

### 5.6 Domain qualification

Qualification answers: **which product capability or claim can this dataset support, under which limitations?**

Qualification must be scoped by named use case, capability, or evaluation protocol. Use outcomes such as QUALIFIED, PARTIALLY_QUALIFIED, NOT_QUALIFIED, and UNKNOWN, with reasons and missing evidence.

Examples:

- Sales history may qualify for a sales forecast while not qualifying for stockout-censored demand estimation.
- Audio with transcripts may qualify for a transcription diagnostic while not qualifying for speaker-independent evaluation if speakers are not identified.
- Sensor traces with timestamps may qualify for a software replay while not qualifying for physiological, clinical, or hardware validation.
- Network measurements may qualify for a reproducible benchmark fixture while not representing current performance for every production route.

Qualification is not a certification and must not overstate what the input proves.

### 5.7 Domain processing and transformations

Domain processing belongs to the target project. The shared approach is to make transformations explicit, versioned where material, testable, and reproducible.

Record the input snapshot, transformation or pipeline version, configuration, relevant random seeds, output references, warnings, and failed rows or segments where safe. Preserve the raw source when retention policy permits; otherwise preserve sufficient metadata and a documented deletion record without retaining prohibited content.

### 5.8 Evaluation and evidence

An evaluation binds a specific immutable input snapshot to a named protocol, implementation/model version, configuration, runtime environment, and output.

Separate:
- Development fixtures and smoke tests.
- Synthetic or simulator tests.
- Public benchmark results.
- Independent or human-reviewed ground truth.
- Customer or operational observations.
- Physical-device, clinical, regulatory, or external acceptance.

Each evidence class supports different claims. Do not combine them into one score or one generic passed state.

## 6. Minimal conceptual package

A project may use a JSON, YAML, database, or other representation. The following is an illustrative conceptual shape, not a frozen universal schema:

~~~yaml
package:
  id: stable-project-local-identifier
  version: "1"
  created_at: timestamp
  resources:
    - id: resource-1
      location: project-controlled-storage-reference
      media_type: application/example
      size_bytes: measured-size
      checksum:
        algorithm: sha256
        value: content-digest
  source:
    kind: user_upload
    reference: optional-source-reference
    acquired_at: timestamp
  ownership:
    owner_reference: opaque-owner-reference
    classification: private
    license_or_terms: declared-terms-reference
    redistribution: prohibited
  schema:
    name: domain-schema-name
    version: "1"
  provenance:
    parent_packages: []
    transformations: []
  intended_uses:
    - capability-or-evaluation-profile
  reports:
    technical_validation: report-reference
    qualification: report-reference
~~~

Projects should define required fields and extensions for their domain. Do not store secrets, access tokens, personal records, raw private paths, or unnecessary identifying metadata in a shareable manifest.

## 7. Lifecycle and state model

A typical lifecycle is:

1. REGISTERED — source and intended use have been declared.
2. QUARANTINED — bytes or source references are isolated from normal processing.
3. INSPECTED — format, size, structure, and safe-to-process properties have been examined.
4. VALIDATED — applicable technical checks have passed or have explicit warnings.
5. QUALIFIED — a named use case has a documented qualification result.
6. SNAPSHOTTED — an immutable or content-addressed evaluation input has been fixed.
7. PROCESSED — domain transformations or product processing have completed.
8. EVALUATED — results have been produced against a named protocol.
9. RETAINED, ARCHIVED, or DELETED — lifecycle and retention policy has been applied.

Not every product needs every state as a persisted database enum. Keep only the states needed for its real lifecycle and support failure/rejection/withdrawal states explicitly. Qualification may be different for different capabilities; one package may be qualified for one use and not another.

## 8. Provenance, immutability, and reproducibility

At minimum, capture what is applicable and safe:

- Stable package and resource identity.
- Content checksum or another integrity mechanism.
- Original source and acquisition time.
- Publisher/version/DOI or source reference where available.
- Declared license, terms, consent, and intended use.
- Schema/profile version.
- Transformation chain and output references.
- Evaluation protocol, code/model version, configuration, seed, and runtime details.
- Validation and qualification report identities.

Use immutable snapshots for experiments where reproducibility matters. Content-addressed storage can deduplicate identical bytes, but a hash is not access control, proof of ownership, or proof of licensing. A manifest is not a substitute for preserving the actual input or its legally permitted reference.

Avoid copying large datasets into Git. Use repository fixtures only when small, licensed, safe, and appropriate for source control. Larger or restricted data should be fetched through an explicitly governed acquisition path or supplied by the user at runtime.

## 9. Storage and deployment

Choose storage according to actual product needs:

- Local filesystem for small single-user tools and disposable intake.
- Embedded database for metadata and local operational state.
- Local/object storage for large immutable resources and derived artifacts.
- Existing tenant-scoped application storage where the product already has user or organization boundaries.
- External catalog or data-lake systems only when scale, collaboration, governance, or interoperability justify the operational cost.

Keep raw resources, derived resources, evaluation artifacts, and application state logically distinguishable. Use separate retention/deletion rules. Do not introduce a database server or distributed queue solely to implement a registry.

Local/self-hosted mode must have a documented configuration and lifecycle. Cloud/object-storage adapters are optional unless the product's explicit core use case requires them.

## 10. Privacy, security, rights, and tenancy

- Data remains private by default. Sharing, publication, and redistribution require explicit authority and compatible rights.
- Record owner-provided license/terms and intended uses; do not infer rights from public availability, a platform's general policy, or technical downloadability.
- Respect consent, purpose limitation, minimization, retention, deletion, and applicable jurisdictional obligations.
- Do not upload sensitive data to public GitHub Issues, PRs, logs, CI artifacts, telemetry, or support bundles.
- Keep credentials in the deployment's secret store or environment; never put them in manifests, examples, reports, commits, or logs.
- Apply tenant-scoped authorization to metadata, raw data, derived resources, reports, caches, history, and recovery paths whenever the product supports multiple users or tenants.
- A tenant identifier in metadata alone does not enforce isolation. Enforce access at the storage/query boundary and test cross-tenant access and deletion.
- Treat archive and media parsers, document content, transcriptions, metadata, and embedded instructions as untrusted input.
- Provide bounded processing, safe temporary-file handling, and cleanup after cancellation and failure.

Projects handling health, biometric, financial, employment, precise-location, children's, confidential, or security-sensitive information require domain-specific privacy and governance before real data is collected or used.

## 11. Private and community data lanes

Keep two independent lanes:

**Private data lane:** user/organization-owned inputs remain in the user's configured deployment and access boundary. The product may retain permitted metadata and results under its privacy/retention policy, but it must not publish the source bytes or make them visible to other users.

**Community data lane:** a contributor intentionally contributes data, metadata, schema, or benchmark fixtures under clearly declared rights and governance. Review provenance, license, privacy, safety, reproducibility, and maintenance burden before accepting it.

A contributor may share a schema, a synthetic fixture, aggregate diagnostics, a data card, or an acquisition recipe without sharing the underlying private dataset. The product must not imply that community participation requires raw-data publication.

## 12. Qualification and claim boundaries

Use separate language for:
- **Integrity:** bytes and references are intact.
- **Technical validity:** input conforms to technical requirements.
- **Domain qualification:** input supports one or more specified capabilities.
- **Evaluation fitness:** input and protocol are appropriate for a particular comparison.
- **Evidence strength:** resulting evidence supports a specific, bounded claim.

Never infer representativeness from sample size alone. Evaluate coverage, sampling, temporal/geographic scope, label quality, missingness, duplicates, leakage, confounding, domain shift, and collection method as relevant.

For supervised evaluation, define ground truth provenance and annotation rules. For time series, guard temporal leakage. For speech/audio, consider speaker/session leakage and transcript/annotation quality. For sensors, preserve sample semantics, units, calibration and timing. For network measurements, preserve vantage point, route, time window, and measurement method.

## 13. Adoption levels

Choose the smallest architecture that delivers the actual user workflow:

| Level | Appropriate when | Typical capability |
|---|---|---|
| 0 — Direct input | One local input format and one clear workflow | Existing reader, explicit validation, useful error report |
| 1 — Governed intake | Multiple sources or recurring user imports | Adapter boundary, quarantine, manifest/provenance, capability qualification |
| 2 — Dataset workspace | Users need discovery, preview, mapping, reuse, and lifecycle management | Catalog, profiling, mapping, access control, snapshots |
| 3 — Managed data plane | Demonstrated scale, concurrency, isolation, or operational requirements justify it | Separate workers, object storage, queues, observability and retention automation |

Do not choose a higher level for architectural fashion. State the reason and migration trigger for any future level.

## 14. Domain profiles

The common responsibilities remain stable; domain contracts must not be homogenized.

- Tabular/business data: keys, types, units, temporal coverage, duplicates, missingness, currency/timezone, entity mapping, and target-label meaning.
- Time series/forecasting: grain, horizon, calendar, hierarchy, stockout censoring, promotion/covariate availability time, inventory snapshots, PO/receipt semantics, and chronological splits.
- Audio/speech: format, sample rate, channels, duration, language, transcript provenance, speaker/session identity, segmentation, consent, and speaker-disjoint splits where required.
- Sensors/health-adjacent data: sample rate, timestamp clock, units, calibration, device/firmware/protocol identity, missing samples, fault state, privacy, consent, and external ethics requirements.
- Network/telemetry: schema version, collection vantage, route/origin, time window, aggregation, environment, privacy minimization, idempotency, and separation of customer telemetry from public fixtures.
- Documents/images/video: format, dimensions, OCR/annotation provenance, content safety, personal data, embedded metadata, retention and parser isolation.

These are examples, not mandatory universal fields. Each project must select only relevant requirements.

## 15. Design patterns and implementation guidance

Use patterns only where they reduce coupling or make a required property testable:

- Ports and Adapters for source/storage integration boundaries.
- Pipeline for ordered intake, validation, transformation, and evaluation stages.
- Strategy for interchangeable parsers, validators, splitters, or transformations when variants are real.
- Specification for named qualification rules and capability-specific requirements.
- Registry for explicit discovery of supported adapters, schemas, profiles, and immutable snapshots.
- State Machine for non-trivial lifecycle transitions.
- Immutable Artifact and Content-addressed Storage for reproducible snapshots.
- Provenance/Lineage for source-to-result traceability.
- Tenant-scoped Resource for multi-user isolation.
- Dependency Injection at the narrow boundary needed for local testability.

A function or small module is often sufficient. Do not create class hierarchies, generic plugin systems, CQRS, microservices, or orchestration layers without a demonstrated requirement.

## 16. Relationship to dataset sourcing research

Dataset sourcing research is complementary to product data enablement:

- Dataset discovery research determines which external/public/partner sources exist, what they contain, how to obtain them, and whether the intended use is permitted and operationally sustainable.
- Data enablement determines how the product accepts authorized data, represents it, validates it, qualifies it for a workflow, manages its lifecycle, and evaluates it.

A project may need one, both, or neither. User-provided data does not remove the need to examine rights, consent, or access. Conversely, identifying a publicly accessible dataset does not establish that the product has a safe, usable intake path.

Do not perform the same broad source-discovery exercise twice. Use an appropriate repository-local or external research procedure for source acquisition questions, and use this architecture and its companion Skill for product data architecture and engineering. No particular private Skill library is required.

## 17. Architecture decision record requirements

Create an ADR in the target repository when the proposal materially changes a domain contract, storage/lifecycle boundary, privacy/tenant model, supported input contract, data lineage model, or evaluation claim boundary.

The ADR should state:
- Context and user/product problem.
- Existing capabilities and why they are insufficient (if they are).
- Alternatives, including retaining the current simple approach.
- Decision and adoption level.
- Data/source contract and owned boundaries.
- Security, privacy, licensing, tenancy, retention, and deletion effects.
- Validation, qualification, and evaluation semantics.
- Consequences, rejected alternatives, migration, and reopen triggers.

Do not create an ADR for a routine additive adapter that follows an established contract unless target policy requires it.

## 18. Definition of done

A data-enablement work unit is complete only when its scoped user workflow is implemented and documented, input safety and rights boundaries are addressed, technical validation and capability qualification are distinct, relevant provenance/snapshot behavior is testable, failure paths are covered, and evaluation claims match the evidence actually available.

A plan, ADR, issue, manifest example, or synthetic fixture alone does not implement the user workflow. A merged intake feature does not establish independent benchmark performance, scientific validity, physical-device acceptance, or production fitness.
