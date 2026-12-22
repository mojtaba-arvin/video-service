# Transcode Provider vision

> **Scope and authority:** This document describes only the existing `video-service` repository as a VOD/transcoding provider. It is not the target architecture for the greenfield Video Intelligence Analysis Engine. The authoritative Analysis Engine design is [Video Intelligence Infrastructure — Build-from-Scratch Architecture](video-intelligence-infrastructure.md); the precedence rules are in the [architecture authority and contradiction audit](architecture-authority-and-contradiction-audit.md).

## 1. Product role

This repository provides independently operated VOD and media-transformation capabilities to consumers that need a transcode/package provider. It is external to the greenfield Analysis Engine. The Analysis Engine may call this service through a stable, versioned provider adapter when preprocessing, transcoding, packaging, or supported media transformation is required.

The provider is not the Analysis Engine and must not absorb its analysis runtime, data model, or infrastructure.

## 2. Provider responsibilities

- Accept authenticated, authorized media-operation requests through its supported gRPC contracts.
- Execute supported VOD/transcode/package operations using its existing provider implementation.
- Maintain provider-owned job lifecycle, retries, cancellation, storage, artifact publication, and operational telemetry.
- Advertise only capabilities that are implemented and qualified; consumers must not infer codec, profile, concurrency, or media-format support.
- Expose stable job status, result/artifact references, structured errors, and auditable lifecycle behavior through a versioned provider contract.
- Remain independently deployable and operable so provider failures do not compromise Analysis Engine workflow state or unrelated consumer workloads.

## 3. Explicit non-responsibilities

This repository does not own the greenfield Analysis Engine's:

- Temporal cluster, Go Workflow Worker, Child Workflows, or analysis-control/CPU/GPU task queues;
- ASR, diarization, OCR, visual detection, tracking, VLM inference, or schema extraction pipeline;
- EmbeddingGemma 2 shared multimodal embedding space or Qdrant retrieval;
- polymorphic AnalysisRun/Artifact/Evidence data model;
- Analysis Engine per-Artifact cost record and its SLOs;
- 12-week P0–P5 implementation sequence or the 13-consumer integration plan.

Those are governed by the authoritative architecture document, not by this provider's historical VOD roadmap.

## 4. Existing implementation boundary

The current repository uses its existing gRPC, Celery, PostgreSQL, Redis/RabbitMQ, FFmpeg/FFprobe, and S3-compatible storage implementation. These facts are recorded in [verified current state](current-state.md). They describe the provider's present implementation; they do not justify selecting Celery for the Analysis Engine or migrating the Analysis Engine onto this provider's internal database, queue, task, or deployment model.

No replacement of the provider's existing Celery runtime with Temporal is authorized by the Analysis Engine decision. Temporal belongs to the separate greenfield Engine.

## 5. Codec and preprocessing boundary

The Analysis Engine source architecture defines AV1-first target policy and explicit HEVC/H.264 compatibility fallbacks. This provider must expose actual qualified codec/profile capabilities through its adapter contract. It must not claim universal AV1 support, nor silently reinterpret the Engine's policy as proof that this repository already supports every requested profile.

The Analysis Engine's Phase 1 core analysis path does not depend on transcoding. Provider operations are invoked only when preprocessing, thumbnail/preview generation, packaging, or another declared transformation is required.

## 6. Provider quality and rollout

Provider-specific roadmap items remain governed by their own issues, tests, and operational acceptance. Existing production feature flags and deployment gates remain in force. A passing provider CI job is not evidence that the separate Analysis Engine exists or has passed its P0–P5 gates.

Any proposal to change the Analysis Engine's seven architectural commitments or P0–P5 sequence requires an explicit superseding decision against the authoritative source document. Any provider contract deviation must be versioned and tested for consumer compatibility.
