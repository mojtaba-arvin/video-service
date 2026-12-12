# External-Host Acceptance Plan

> Copy this file into the target repository or attach a completed version to its Issue/PR. Replace every bracketed value. Do not leave an acceptance claim undefined.

## 1. Experiment identity

- Repository: [owner/repo]
- Experiment/suite: [name]
- Tracking Issue: [#]
- Target source branch: [branch]
- Source SHA policy: [full commit SHA]
- Acceptance owner: [role/team]

## 2. Why an external host is required

- Claim CI can establish: [specific claims]
- Additional claim external host must establish: [specific claims]
- Why CI cannot represent it: [hardware, kernel, network, permissions, trust boundary, or user requirement]
- What this run does not establish: [explicit limits]

## 3. Host contract

- Supported OS: [exact OS/distribution]
- Supported architecture: [e.g. linux/amd64]
- Docker Engine/CLI minimum: [version]
- Bash requirement: [version]
- Network endpoints: [registry, GitHub API, other]
- Required privileges/devices: [none or exact list]
- Host-side project packages/build tools required: **none** / [explicit exception]
- Docker socket mount: **not required** / [justification]

## 4. Image build contract

- Dockerfile path: [path]
- Multi-stage build plan: [builder/final stages]
- Runtime dependencies baked into final image: [list]
- Precompiled test/experiment artifacts: [list]
- Entrypoint: [exact executable]
- Runtime network/package install: **forbidden**
- Runtime source checkout/build/secondary image pull: **forbidden**
- Source SHA embedded at: [label/file/env]
- Supported platforms: [matrix]

## 5. Immutable publication contract

- Registry/image: [ghcr.io/...]
- Image digest: [sha256:...]
- Image lock asset: [URL/path]
- Base image digests: [list]
- SBOM: [location]
- Provenance/attestation: [location/verification command]
- Build workflow run: [URL and exact SHA]
- Package visibility/authentication: [public/private, exact access prerequisites]

## 6. Host launcher contract

- Launcher path: [path]
- Launcher commit SHA: [full SHA]
- One-command invocation: [copy-ready command]
- Credentials source: [hidden terminal prompt/secret manager]
- Minimum token scopes/permissions: [separate pull and evidence-upload permissions]
- Mutable image tags rejected: [yes/no]
- Login uses stdin: [yes/no]
- Logout/cleanup behavior: [description]
- Parent shell/SSH session preserved on failure: [test/evidence]

## 7. Runtime behavior

- Startup readiness checks: [service and timeout]
- Experiment commands: [exact command IDs]
- Logging: [timestamp/progress/output]
- Timeout and signal behavior: [description]
- Exit code contract: [0 success, nonzero failure]
- Failure evidence: [what is retained]
- Secret redaction: [rules and tests]

## 8. Evidence contract

- Run ID format: [unique]
- Evidence directory: [path]
- Required raw files: [list]
- Manifest schema: [path/version]
- Checksums: [algorithm]
- Durable upload target: [GitHub Release asset/artifact/approved store]
- Post-upload verification: [asset status/size/retrieval]
- Evidence must exclude: [tokens, credentials, private DSNs, personal data]

## 9. CI validation matrix

| Check | Exact final image? | Exact source SHA? | Required result |
|---|---:|---:|---|
| Source tests | [yes/no] | [yes/no] | [pass criteria] |
| Image build | yes | yes | [pass criteria] |
| Final-image runtime | yes | yes | [pass criteria] |
| Embedded artifact checks | yes | yes | [pass criteria] |
| Launcher mock tests | n/a | [launcher SHA] | [pass criteria] |
| SBOM/provenance | published image | yes | [pass criteria] |

## 10. External-host acceptance record

- Host identity label (non-sensitive): [label]
- OS/kernel/architecture: [values]
- Docker version: [version]
- Image digest actually run: [digest]
- Start/end UTC: [timestamps]
- Experiment status: [completed/failed/incomplete]
- Evidence Release/asset: [URL]
- Manifest/checksum verification: [result]
- Remaining limitations: [list]

## 11. Completion gate

Mark external acceptance complete only when:
- [ ] The final image is source-pinned and published by digest.
- [ ] All runtime dependencies are baked in; no runtime installation/build/checkout/secondary pull occurs.
- [ ] CI executed the exact final image successfully.
- [ ] The external host pulled and ran the exact published digest.
- [ ] The defined experiment completed with an explicit `PASS` result and every required assertion/acceptance criterion passed; `completed`, a matching exit code, or uploaded failure evidence alone is not a pass.
- [ ] Logs and exit status match the observed result.
- [ ] Evidence archive, manifest, and checksums were uploaded and verified.
- [ ] Secrets are absent from logs and evidence.
- [ ] The report distinguishes CI proof from external-host proof.
