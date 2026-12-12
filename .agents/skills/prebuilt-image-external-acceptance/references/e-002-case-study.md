# Reusable E-002 Case Study

Load only when the acceptance scenario resembles the documented E-002 pattern.

## Reference case: reusable E-002 decisions

The historical E-002 implementation in `mojtaba-arvin/agent-native` is context, not a template. Re-read the live source before relying on target-specific details.

| Observed design issue | Durable rule |
|---|---|
| Runtime packages were installed in Docker build layers | Build-time installation is acceptable; post-pull package installation is not. |
| Shared test contracts and the correct Rust harness were initially omitted/ambiguous | Execute the exact final image; include all shared inputs and select test binaries explicitly. |
| Source tests passed without proving packaged behavior | Run the final image and its real entrypoint in CI, including runner and integration tests. |
| Base tags and image identity were insufficiently immutable | Pin base digests; bind source SHA, platform manifest, image digest, SBOM/provenance, and release evidence. |
| Package visibility could not be changed with the available workflow token | Preserve private visibility; document required external-host package-read authentication. |
| Launcher behavior differed under the external SSH shell | Test the exact copy/paste launcher in the actual host shell; preserve quoting, exit status, and diagnostics. |
| Evidence publication needed API/content-type corrections | Verify uploaded assets by reading them back; retain manifest, checksums, logs, and raw evidence. |

These lessons do not prove any current target's image is correct or externally accepted.
