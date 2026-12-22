# Product and OCI release contract

## Current published release

- GitHub Release: [v0.2.0](https://github.com/mojtaba-arvin/video-service/releases/tag/v0.2.0)
- Source commit: `44af097dbdd0f719b5f054c9333557801bfff2e7`; exact-source CI [#51167680923](https://github.com/mojtaba-arvin/video-service/actions/runs/51167680923) passed Quality gates.
- Immutable image: `ghcr.io/mojtaba-arvin/video-service@sha256:963d599e569097eff1b753265009b6179d3e2dc53b5bf8dcc85e948d9e00a307`.
- Release workflow [#51170532223](https://github.com/mojtaba-arvin/video-service/actions/runs/51170532223) succeeded, including pre-push and post-push digest smoke tests, signed Sigstore provenance verification, and release-manifest validation/publication.
- Anonymous public pull [#51172721882](https://github.com/mojtaba-arvin/video-service/actions/runs/51172721882) succeeded with credentials removed and verified the exact digest plus OCI version/source labels.
- Package retention remains unresolved by owner decision in [Issue #430](https://github.com/mojtaba-arvin/video-service/issues/430); no automated expiry/deletion is configured.


**Status:** stable `v0.2.0` published; immutable digest, signed provenance, release manifest and anonymous public pull verified  
**Current product version:** `0.2.0` (published as `v0.2.0` from protected-main source `44af097dbdd0f719b5f054c9333557801bfff2e7`)

## Identity model

These identities are related but are not interchangeable:

| Artifact | Canonical identity | Meaning |
|---|---|---|
| Product version | `VERSION` | SemVer product compatibility and change identity |
| Source revision | Full 40-character Git commit SHA | Exact source tree used to build |
| OCI tag | OCI-safe mapped `v<product-version>` and `sha-<source-sha>` | Human/discovery aliases only; mutable registry references |
| OCI digest | Registry-returned `sha256:<64 lowercase hex>` manifest digest | Immutable image identity used for deployment and rollback |
| Build provenance | Signed attestation whose subject is the OCI digest | Verifiable statement binding image, source and build process |
| GitHub Release | Release object for tag `v<product-version>` | Human-facing notes and links; not the image or provenance |

A tag, product version, source SHA, image digest, provenance statement and GitHub Release must never be substituted for one another.

## Product version policy

- `VERSION` is the single source of truth. Do not infer a product version from a Docker tag, Git tag, commit count, image digest or build timestamp.
- Use Semantic Versioning 2.0.0. Increment MAJOR for incompatible public contract changes, MINOR for backward-compatible product capabilities, and PATCH for backward-compatible fixes.
- Use prerelease identifiers (for example `-rc.1`) for candidates. Build metadata may identify a build but does not affect precedence.
- `0.0.0-dev` means that no product release has been selected or published. It is not a deployable release version. Every stable version selection requires a reviewed change to `VERSION`.
- A Git tag `vX.Y.Z` is created only for a release and must resolve to the exact source commit recorded in the release manifest.
- CHANGELOG.md is the cumulative, dated, versioned change history. The matching docs/release/vX.Y.Z.md file is the curated GitHub Release body; both must describe the same version and compatibility/migration implications.

## OCI image contract

The product image is built from `.docker-compose/video-streaming/Dockerfile`. The build must receive `PRODUCT_VERSION` from `VERSION` and `VCS_REF` from the exact checked-out commit. The image carries these OCI annotations:

- `org.opencontainers.image.title`
- `org.opencontainers.image.source`
- `org.opencontainers.image.version`
- `org.opencontainers.image.revision`

The CI runtime build supplies both arguments and inspects the final image labels. A local development build may omit release identity; it must not be published as a release candidate.

The OCI version tag is derived by replacing SemVer build-metadata separator `+` with `_` (for example, `1.2.3+build.4` maps to `v1.2.3_build.4`). This mapping is injective for valid SemVer values and keeps the full SemVer unchanged in `product_version`. OCI tags must match `[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}`; values that exceed 128 characters after mapping are rejected. The OCI tag set for a release is the mapped version tag plus `sha-<full-source-commit>`. Both are lookup aliases. Deployment, staging evidence and rollback use only the immutable manifest digest returned by the registry. The release workflow currently targets `linux/amd64`; it makes no ARM64 or multi-platform support claim.

## Release manifest

The machine-readable contract is `schemas/release-manifest-v1.schema.json`. A release manifest records:

- schema version and product version;
- exact source commit;
- OCI registry/repository, version tag, source-SHA tag and immutable digest;
- provenance reference, subject digest and source commit;
- GitHub Release tag and target commit.

The semantic validator rejects missing source identity or digest, provenance that names a different digest or source commit, and a release tag/target that does not match the product version/source commit. Schema validity alone does not verify a cryptographic signature.

## Selected registry and package contract

**Registry selected:** GitHub Container Registry (GHCR).

- Registry host: `ghcr.io`
- Canonical image repository: `ghcr.io/mojtaba-arvin/video-service`
- Package owner: `mojtaba-arvin` (same owner as the source repository)
- Desired package visibility: **public**, matching this public self-hosted product repository.
- Release tags: the OCI-safe mapped `v<product-version>` and `sha-<full-source-sha>`; deployment identity remains the registry-returned digest.
- Retention: no automated deletion or expiry of published version tags/digests is configured. The retention period, legal-hold, and cleanup policy remain an explicit owner decision; until approved, preserve all published release versions. Unreferenced build cache is outside this package contract.

GHCR is selected because the source, Actions identity, release notes, and provenance all live in the same GitHub owner boundary. This avoids introducing a second registry account or long-lived registry credential. The release workflow uses the repository-scoped `GITHUB_TOKEN` with `packages:write`.

The package must be verified as public in GitHub Packages before calling the product image publicly consumable; the workflow does not claim that a public source repository automatically makes the container package public. Package visibility and retention are read-back/owner-policy concerns and must not be inferred from a successful image push.

## Publication sequence

1. The selected registry/package is `ghcr.io/mojtaba-arvin/video-service`; verify the package owner, linked source repository and public visibility after publication.
2. Build once from a version tag that points to a commit reachable from protected `main`, after that exact commit's main CI run succeeds.
3. Smoke-test the exact locally built image before pushing. Push the same tested image under the mapped product-version and full-source-SHA tags.
4. Read the registry-returned immutable manifest digest, pull and smoke-test the exact image by digest.
5. Generate a signed GitHub/Sigstore provenance attestation whose subject is that digest and verify it independently with GitHub CLI.
6. Generate and validate the release manifest, create a draft GitHub Release for the matching `v<product-version>` tag/commit, mark SemVer prereleases (for example `-rc.1`) as GitHub prereleases, attach the manifest, and publish the Release.
7. Verify package visibility and the release/tag target. Deployment and rollback use only the immutable digest.

The workflow is tag-triggered and refuses the unreleased `0.0.0-dev` sentinel. `VERSION=0.2.0` has been published as `v0.2.0` from the exact protected-main commit recorded above. The workflow does not publish on pull requests, mutable branches, or an arbitrary workflow-dispatch input. Existing version/source aliases are checked before build and are never overwritten; a partial publication requires explicit reconciliation rather than blind replay. For every subsequent release, require exact-main CI success for that exact commit before creating its version tag. After publication, verify the release/tag target, immutable image digest, signed provenance, manifest, and anonymous GHCR pull before claiming public image availability.

## Rollback

Rollback references the previous immutable OCI digest, never `latest`, a version tag or a branch. Roll back application components only when the image is compatible with every persisted workflow plan and database state. Preserve durable PostgreSQL history and use forward recovery where a downgrade would destroy state. Record before/after image digests, migration revisions and acceptance evidence.

## Security and verification boundaries

- Never place credentials, signed URLs, customer media or production endpoints in the manifest or provenance.
- Do not use a mutable tag as deployment identity.
- Do not claim provenance is verified merely because an attestation file exists.
- Do not publish from an unprotected branch or before exact-source required checks pass.
- A green build is not proof that the registry digest, signature, release target or deployed runtime was verified.
