# Image Transfer Optimization

Load only when measured compressed transfer size is an operational problem. Optimization never replaces exact-digest CI or external-host acceptance.

## Phase 9B — Reduce image transfer size without weakening the artifact

Image size is an operational reliability concern: fewer compressed bytes reduce transfer time and the window in which an unstable connection can interrupt a pull. Optimize only after recording a baseline for the exact published platform digest.

### Measure before editing

1. Record total compressed image size from the platform manifest and the size of every compressed layer. Keep manifest-list/index size separate from platform image size.
2. Record uncompressed layer sizes and image history where available; identify which Dockerfile instruction created each large layer. Remember that deleting a file in a later layer does not remove its bytes from an earlier layer.
3. Inventory final-image contents by purpose: runtime libraries, Python/site-packages or other dependencies, native shared libraries, models/data, benchmark fixtures, caches, compilers, package managers, documentation, tests, and build intermediates.
4. Distinguish files required by the external experiment from files merely present in the build context. Never remove fixtures, test binaries, CA certificates, shared libraries, or metadata required by the real entrypoint.
5. Save a reproducible before-measurement tied to source SHA, Dockerfile, platform, base-image digests, and image digest.

### Safe optimization order

1. **Build context:** use a reviewed `.dockerignore` to exclude VCS history, local virtual environments, caches, generated reports, local evidence, credentials, and unrelated datasets. Verify that every required source/fixture remains included.
2. **Multi-stage boundary:** keep compilers, headers, package build tools, test-only build dependencies, and intermediate artifacts in builder stages. Copy only runtime executables, runtime libraries, required metadata, and the explicit experiment assets into the final stage.
3. **Runtime dependency closure:** derive the actual runtime dependency set from the final entrypoint and test suite. Remove build/test extras only when the experiment does not import or execute them at runtime. Validate imports and dynamic shared-library resolution inside the final image.
4. **Base image:** compare supported slim/minimal bases using the same pinned digest policy. A smaller base is acceptable only if CA certificates, timezone/data needs, libc compatibility, native libraries, security updates, and all real tests remain correct.
5. **Package-manager residue:** install runtime OS packages in build layers and remove package indexes/cache in the same layer. Do not install packages after pull. Do not delete files in a later layer and claim the earlier layer became smaller.
6. **Python and other language artifacts:** use locked, reproducible runtime dependency sets; avoid copying caches, bytecode where not useful, editable installs, test-only extras, and duplicate package metadata. Do not replace locked dependencies with unpinned versions just to reduce bytes.
7. **Layer design:** combine cleanup with the install instruction that creates the removable files; order stable dependency layers before frequently changing source layers. Layer reordering can improve cache reuse but does not by itself reduce the bytes a fresh host must download.
8. **Compression and publication:** use a supported OCI compression format/level consistently across validation and publication. Measure the actual compressed layer bytes for the target runtime; do not assume a different compressor is smaller or universally compatible.
9. **Optional assets:** move large optional datasets/models out of the default image only if the experiment contract can operate without runtime downloads. If an asset is mandatory, bake it in or publish it as a separately digest-pinned artifact with an explicitly accepted fetch stage; never silently add a secondary pull/download.
10. **Architecture:** publish only the platform(s) actually built and tested. Do not claim multi-architecture support or add emulation as a shortcut to image-size optimization.

### Release gates after optimization

- Build the image from the exact source SHA and pinned base digests.
- Execute the exact final image and its real entrypoint in CI; run all embedded and integration tests.
- Verify required binaries, Python imports/native libraries, CA trust, fixtures, source marker, image lock, SBOM, provenance, and evidence uploader.
- Compare before/after compressed bytes per platform and per layer; report absolute and percentage change. Do not use uncompressed virtual size as a substitute for network transfer size.
- Pull the exact optimized digest from a clean Docker cache and execute it; an already cached image is not a valid pull-size or transfer test.
- Verify external-host launcher compatibility and evidence publication after the new digest is published.
- Preserve the prior known-good digest until the optimized digest passes all required gates. Never overwrite or mutate an immutable artifact.
- If a smaller image requires weaker tests, omitted runtime assets, mutable dependencies, a public package visibility change, or a new unapproved runtime download, reject that optimization.

### Required output for an image-transfer incident

The incident report and follow-up PR must include:
- the failed stage and exact observed Docker error;
- whether registry and blob/CDN paths were separately tested;
- DNS/TLS/transfer observations for each relevant hostname and address family;
- Docker storage/daemon findings;
- exact image digest, platform manifest, and largest compressed layers;
- measured before/after compressed image size;
- what was changed and why it preserves the experiment contract;
- exact-SHA CI evidence and a clean-cache pull result;
- what still requires the user's external host.

Do not close external acceptance based on a successful diagnostic probe or a smaller image. Only the exact external run and its required durable evidence can satisfy external-host acceptance.
