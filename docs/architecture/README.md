# Architecture documentation map

This directory contains two different kinds of material. They must not be confused.

## Video-service product architecture

These are the canonical product documents:

- [Product vision](vision.md) — intended product outcomes and logical target architecture.
- [Verified current state](current-state.md) — merged code and remaining acceptance gaps.
- [ADR 0023](../decisions/0023-greenfield-video-intelligence-analysis-engine.md) — separate greenfield Analysis Engine and this repository's Transcode Provider boundary.

The [decision record index](../decisions/README.md) owns the accepted design-decision inventory. The [roadmap](../roadmap/README.md) owns outcome maturity and backlog status. The [execution plan](../product/EXECUTION_PLAN.md) owns delivery sequencing and release gates.

## Repository-engineering and Bootstrap policy material

Some files in this directory describe reusable repository governance, template adoption, Skill customization, or component ownership rather than the video-processing product. Examples include:

- `adoption-execution-contract.md`
- `bootstrap-adoption-architecture.md`
- `component-ownership.md`
- `data-enablement.md`
- `skill-customization.md`
- `template-maintenance.md`
- `repository-engineering-lifecycle.md`
- `agent-skill-host-compatibility.md`

These files are retained because they are part of the repository's Bootstrap-managed engineering baseline and are referenced by shared agent Skills or provenance records. They are **not** service runtime architecture, deployment instructions, or product roadmap requirements. Do not use them to infer how the video service is deployed.

The historical Repository Engineering Lifecycle proposal is explicitly superseded; its file is only a compatibility pointer. Product documentation should link to the product architecture documents above, not to unrelated repository-governance material.
