---
name: versioning-and-release-engineering
description: Define, validate, publish, and maintain product versions and releases. Use when selecting a versioning scheme, deciding the next version, preparing a release, publishing tags or artifacts, or managing compatibility, deprecation, and support windows.
---

# Versioning and Release Engineering

## Purpose

Own the product's version identity and the engineering of each release. Produce a deliberate, reproducible mapping from a version to reviewed source, release metadata, and (when applicable) distributable artifacts.

This Skill does not own repository bootstrap, roadmap/backlog, branch or PR lifecycle, general engineering acceptance, CI design, or deployment operations. Reuse those existing capabilities when needed; do not recreate their procedures here.

## Trigger

Load this Skill when:
- choosing or changing a product's versioning scheme;
- deciding whether a change is MAJOR, MINOR, PATCH, or a pre-release;
- preparing, validating, publishing, or correcting a release;
- defining artifact destinations, release channels, compatibility, deprecation, or support policy.

Do not invoke it for routine feature implementation, ordinary branch cleanup, generic CI repair, or deployment-only changes that do not create a product version.

## Required outcome

For each project, establish and maintain:
1. a documented versioning and compatibility policy;
2. one authoritative version identity and a mapping to package/build metadata;
3. a release record with exact source commit, tag, notes, and artifact references;
4. explicit publication destinations for each deliverable type;
5. reproducible validation and publication steps;
6. correction, rollback, deprecation, and support rules.

If the repository already has coherent policies, workflows, or release automation, audit and extend them; do not create competing files or duplicate documentation.

## 1. Discover the product and its distribution model

Inspect the repository's existing release/version documents, manifest, package metadata, build workflows, tags, GitHub Releases, registries, and deployment configuration.

Classify the deliverables independently:
- source repository or source archive;
- library/package consumed by another project;
- executable/CLI or desktop/mobile application;
- container image or other deployable artifact;
- hosted service deployment;
- documentation;
- supporting evidence such as SBOM, signatures, and provenance.

Do not assume every project has every deliverable. A hosted deployment is not automatically a source release; a GitHub Release is not automatically a package-registry publication.

## 2. Choose and document version semantics

Prefer Semantic Versioning 2.0.0 for a public API, library, CLI, or product with a meaningful compatibility contract:
- MAJOR: incompatible public API, behavior, data, configuration, or protocol change;
- MINOR: backward-compatible capability addition;
- PATCH: backward-compatible correction;
- pre-release: candidate/testing build that is not a stable release.

Use a different scheme only when product constraints justify it (for example, date-based versions for time-bound data, calendar releases, or platform-native application build numbers). Document why, ordering rules, compatibility meaning, and migration from any prior scheme.

For SemVer:
- use stable tags vMAJOR.MINOR.PATCH;
- use explicit pre-release identifiers such as -dev.N, -alpha.N, -beta.N, and -rc.N;
- never treat a pre-release as stable;
- do not infer a breaking change from commit type alone; assess the actual public contract and downstream impact.

Record the version decision and rationale before release metadata is finalized. If the change's compatibility impact is unknown, stop and resolve it rather than guessing PATCH.

## 3. Establish one version source of truth

Choose one canonical version marker appropriate to the ecosystem (for example VERSION, package metadata, or a generated version module). Other copies must be generated or validated against it.

Define:
- canonical version file/field;
- package/build metadata fields that must match;
- tag format and normalization (including or excluding the leading v);
- runtime/build-time version exposure;
- schema/protocol versions when they are independent of product version;
- immutable source commit associated with the version.

Never conflate product version, package version, API version, database schema version, protocol version, or independent component version streams. Keep independent release streams independent.

## 4. Changelog and compatibility contract

Maintain a human-readable changelog in the repository (commonly CHANGELOG.md) with dated, versioned sections. Categorize relevant changes (Added, Changed, Fixed, Deprecated, Removed, Security) and identify:
- breaking changes and affected consumers;
- migration steps and compatibility windows;
- configuration, data, API, protocol, and dependency impacts;
- known limitations and security corrections.

Release notes may be derived from the changelog, but must be reviewed and tailored to the actual release. Do not silently publish an empty, stale, or misleading release note.

For public contracts, define supported and unsupported version combinations explicitly. Keep machine-readable compatibility matrices only where consumers or automation need them; do not create one for a single-component project with no compatibility matrix requirement.

## 5. Release readiness and immutable source binding

Use the repository's existing engineering-evidence and CI capabilities for acceptance evidence. This Skill defines release-specific checks, not a second general test policy.

Before publication, require:
- intended version and channel are explicit;
- version markers and package metadata agree;
- changelog section exists and matches the candidate;
- compatibility/migration notes are complete;
- exact release candidate commit and reviewed PR head are identified;
- required tests, security checks, builds, and validators pass on the exact candidate;
- distributable artifacts can be tied to the exact source commit;
- no unreviewed functional changes occur after the source snapshot.

Resolve the final release commit after merge. If the merge strategy rewrites history (for example squash), verify the final commit tree equals the reviewed PR-head tree; do not incorrectly require source-commit ancestry after a squash merge.

Create a version tag only for the exact final release commit. Protect release tags against update and deletion where the platform supports it. Never move, overwrite, reuse, or force-update a published tag. A failed or incorrect release is corrected with a new version, not by rewriting published history.

## 6. Where each release output is published

Choose destinations per deliverable and record them in the repository's release policy. GitHub is not a universal destination for every artifact.

| Output | Canonical publication location | Rules |
|---|---|---|
| Version tag | Git repository, e.g. GitHub refs/tags/vX.Y.Z | Immutable pointer to the exact release commit. |
| Source code | Repository at the version tag; source archives may be linked from the GitHub Release | The tag is the canonical source identity. |
| Release announcement and human-readable notes | GitHub Releases page for the repository | One Release per published tag; notes match the committed changelog. |
| Binary/archive deliverables | GitHub Release assets when they are project downloads | Upload only built, checksummed artifacts for that version; link source commit and build provenance. |
| Language packages | Ecosystem registry used by actual consumers (e.g. PyPI, npm, Maven Central, NuGet, crates.io) | Publish only if the project is a package for that ecosystem. GitHub Release does not replace the registry. |
| Container images | OCI registry selected by the project (often GHCR for GitHub-native projects) | Publish immutable version tags and preferably digest references; never rely only on latest. |
| Mobile/desktop application | Relevant platform distribution channel (e.g. App Store, Play, signed installer/download channel) | Follow platform signing, review, and staged rollout rules; link the source release where appropriate. |
| Hosted service | The project's deployment platform/environment | This is a deployment, not a GitHub Release. Record deployed version, source SHA, rollout and rollback evidence separately. |
| Documentation | Canonical docs site if the project operates one; source docs remain in the repository | Version docs when consumers need version-specific instructions. Do not invent a docs hosting platform. |
| SBOM, signatures, attestations, provenance | Attach to GitHub Release assets or publish through the relevant artifact/OCI attestation mechanism | Bind evidence to artifact digest and source/build identity; do not claim provenance that was not generated and verified. |

### Destination selection rules

1. Publish the Git tag and GitHub Release in the same source repository that owns the product version, unless the product explicitly uses a separate release repository.
2. Publish packages only to the registry that matches the actual package ecosystem and declared distribution contract.
3. Publish container images only to the selected OCI registry. A GitHub Release is not a container registry.
4. Publish app binaries to GitHub Release assets only when that is an intended download channel; platform stores may be additional required destinations.
5. Keep deployment promotion separate from artifact publication. A successful deployment does not prove a release was published, and a GitHub Release does not prove production deployment.
6. If a deliverable has no registry/package/deployment channel, do not create one merely for symmetry. State that GitHub tag + Release + source archive are the complete publication surface.
7. Record the exact canonical URL, version/tag, artifact digest, and publication status for every required destination. Mark optional destinations as not applicable, not as failed.

### Bootstrap-specific distribution example

GitHub Repository Bootstrap is distributed as source: its version tag and GitHub Release live in mojtaba-arvin/github-repository-bootstrap. The tag identifies the immutable source commit; the GitHub Release carries release notes and source links. It is a repository template and maintenance tool, not a PyPI package, so no PyPI publication is implied. Its manifest and consumer updater pin immutable commit SHAs. Do not confuse Bootstrap's own release with a consumer repository's application release or with Gateway's independent release stream.

## 7. Publish and verify

Use the repository's documented, authorized release workflow or Gateway operation. Do not invent a parallel publisher or bypass repository governance.

For GitHub Repository Bootstrap, the normal publication path is one Gateway GH-008 `rest.releases.publish_from_workflow` request after the release PR is merged. That one request creates/verifies the immutable tag, waits for the exact tag-bound `.github/workflows/release-distribution.yml` run, verifies the `bootstrap-VERSION-distribution` artifact, uploads and checksums all assets, and publishes/read-backs the Release. Gateway derives the idempotency key. Do not split this into separate tag, workflow-dispatch, draft-release, or per-asset requests. Reuse the same Gateway request identity for a safe retry.

For each required destination:
1. publish from the immutable release commit/tag, not a moving branch;
2. for a GitHub Release, set `name` exactly equal to `tag_name` (no product-name prefix, suffix, or decoration); validate the intended JSON payload with `make release-metadata-validate RELEASE_JSON=/path/to/release.json` before the publication operation;
3. read the published Release back and require exact `name == tag_name`; a mismatch is a publication failure;
4. capture the returned canonical URL and publication identifier;
5. read the destination back;
6. verify version, tag target, prerelease/stable status, Release title/tag equality, notes, asset names, and artifact digests;
7. verify registry metadata or OCI digest where applicable;
8. record any destination that is optional, skipped, blocked, or failed.

A successful API response or workflow dispatch is not publication evidence. For immutable historical Releases with a title/tag mismatch, retain the original record; do not attempt to edit or recreate the Release or move its tag. The final report distinguishes CREATED, PUBLISHED, VERIFIED, FAILED, and NOT_APPLICABLE.

## 8. Recovery, deprecation, and support

- Never overwrite an existing version or published tag.
- If source or metadata is wrong, publish a corrected new version and explain the superseded release.
- If an artifact is wrong, withdraw/yank it only when the registry supports that operation and policy permits it; retain an audit trail and publish a corrected version.
- Roll back deployments to a previously verified artifact/digest; do not rewrite Git history.
- Define supported release lines, security-fix policy, deprecation notice, migration guidance, and end-of-life date/criteria.
- Use an explicit deprecation window appropriate to consumer risk and ecosystem norms; document exceptions for urgent security fixes.
- Keep support status visible in release notes or a maintained support policy.

## 9. Required release record

For each release, record at minimum:
- product/component and version/channel;
- version decision and compatibility impact;
- source snapshot SHA, reviewed PR head SHA, final release commit SHA, and tag;
- changelog/release notes reference;
- exact-head validation evidence;
- each required publication destination, URL/identifier, status, and artifact digest;
- provenance/SBOM/signature references when applicable;
- known issues, migration/rollback notes, and support status.

Do not claim a release is complete while any required destination or verification step remains unresolved.

## Outputs

Produce or update only the artifacts the project needs:
- versioning policy (canonical location in the repository);
- changelog entry;
- release workflow/configuration when absent or incorrect;
- release assets and registry publications when applicable;
- release record/evidence with exact immutable identities.

Prefer the existing repository documents. For GitHub Repository Bootstrap, follow:
- [Component versioning and compatibility policy](references/versioning-policy.md)
- [Release lifecycle](references/release-lifecycle.md)

## Consumer customization

Before target-specific work, load agent-customizations/skills/versioning-and-release-engineering.md if present, following the [Consumer Skill Customization Contract](../../../docs/architecture/skill-customization.md). Customization may add product-specific registries, platforms, gates, support windows, and owners; it must not weaken immutability, provenance, or verification requirements.
