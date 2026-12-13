# Product and OCI release contract

**Status:** repository-owned contract proposal for Issue #430  
**Current product version:** `0.0.0-dev` (unreleased sentinel; not a published release)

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
- `0.0.0-dev` means that no product release has been selected or published. It is not a deployable release version. The first release version requires an explicit maintainer decision and a reviewed change to `VERSION`.
- A Git tag `vX.Y.Z` is created only for a release and must resolve to the exact source commit recorded in the release manifest.
- Release notes summarize user-visible changes and compatibility/migration implications; they do not replace the version policy or source identity.

## OCI image contract

The product image is built from `.docker-compose/video-streaming/Dockerfile`. The build must receive `PRODUCT_VERSION` from `VERSION` and `VCS_REF` from the exact checked-out commit. The image carries these OCI annotations:

- `org.opencontainers.image.title`
- `org.opencontainers.image.source`
- `org.opencontainers.image.version`
- `org.opencontainers.image.revision`

The CI runtime build supplies both arguments and inspects the final image labels. A local development build may omit release identity; it must not be published as a release candidate.

The OCI version tag is derived by replacing SemVer build-metadata separator `+` with `_` (for example, `1.2.3+build.4` maps to `v1.2.3_build.4`). This mapping is injective for valid SemVer values and keeps the full SemVer unchanged in `product_version`. OCI tags must match `[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}`; values that exceed 128 characters after mapping are rejected. The OCI tag set for a release is the mapped version tag plus `sha-<full-source-commit>`. Both are lookup aliases. Deployment, staging evidence and rollback use only the immutable manifest digest returned by the registry.

## Release manifest

The machine-readable contract is `schemas/release-manifest-v1.schema.json`. A release manifest records:

- schema version and product version;
- exact source commit;
- OCI registry/repository, version tag, source-SHA tag and immutable digest;
- provenance reference, subject digest and source commit;
- GitHub Release tag and target commit.

The semantic validator rejects missing source identity or digest, provenance that names a different digest or source commit, and a release tag/target that does not match the product version/source commit. Schema validity alone does not verify a cryptographic signature.

## Publication sequence (not enabled yet)

1. Select and verify the OCI registry, package owner, visibility and retention policy. These are maintainer/operator decisions and are intentionally not guessed in this change.
2. Build once from an exact protected source revision after its required checks pass.
3. Test the exact final image (runtime imports, FFmpeg/FFprobe, migrations/compatibility as applicable) before publication.
4. Publish the tested image, read back the registry-returned manifest digest, and write the release manifest.
5. Generate provenance for the exact digest and source commit; independently verify its signature, issuer, builder identity, materials and subject.
6. Create the GitHub Release only for the matching `vX.Y.Z` tag and source commit. Attach/link the release manifest and provenance; include the immutable image digest.
7. Verify the published image by digest on the target runtime. Do not infer deployment acceptance from CI publication.

No registry has been selected, so this change deliberately does not add a push-capable workflow, create a package, create a tag, or publish a release. The registry/visibility decision is the remaining owner input before that workflow can be safely enabled.

## Rollback

Rollback references the previous immutable OCI digest, never `latest`, a version tag or a branch. Roll back application components only when the image is compatible with every persisted workflow plan and database state. Preserve durable PostgreSQL history and use forward recovery where a downgrade would destroy state. Record before/after image digests, migration revisions and acceptance evidence.

## Security and verification boundaries

- Never place credentials, signed URLs, customer media or production endpoints in the manifest or provenance.
- Do not use a mutable tag as deployment identity.
- Do not claim provenance is verified merely because an attestation file exists.
- Do not publish from an unprotected branch or before exact-source required checks pass.
- A green build is not proof that the registry digest, signature, release target or deployed runtime was verified.
