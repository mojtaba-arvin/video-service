---
name: prebuilt-image-external-acceptance
description: Design and validate self-contained, digest-pinned Docker/OCI deliverables and external-host acceptance. Invoke only when an external host or non-CI runtime claim is part of the deliverable.
---

# Prebuilt Image and External-Host Acceptance

## Invocation and applicability

**Category:** Build, Packaging & External Acceptance.  
**Trigger:** When a deliverable must be a self-contained Docker/OCI image for another host, or CI cannot establish a required external-host acceptance claim.  
**Do not invoke:** Ordinary Dockerfile maintenance, CI-only container tests, or projects with no container deliverable or external-host acceptance requirement.

## Mission

Turn an experiment that currently depends on a developer workstation or CI runner into a reproducible, source-pinned container that a separate host can execute immediately after `docker pull`.

The expected host experience is:

1. The user has Docker installed and running.
2. The user runs one copy/paste command that fetches a reviewed launcher with `curl`.
3. The launcher authenticates only when needed, pulls one immutable image digest, and starts it.
4. The image starts the experiment directly. It does not install packages, compile code, clone source, build itself, or pull secondary images at runtime.
5. The experiment emits useful live logs, returns a truthful exit code, and publishes a durable evidence bundle to the repository's agreed GitHub location.

The skill is target-agnostic. It is a method, not a preselected Dockerfile, image registry, token scope, platform, release strategy, or test framework. Inspect the target repository's actual build, security, CI, branch, and release contracts before adapting it.

## Non-negotiable invariants

- **Build-time completeness:** every runtime executable, library, test binary, fixture, migration, model, script, CA bundle, and other required resource must be present in the final image. Dependency installation belongs in image build layers, never in the container's normal startup path.
- **No runtime preparation:** after pull, the entrypoint runs the experiment. No `apt install`, `pip install`, `cargo build`, `go install`, `npm install`, source checkout, compiler invocation, or secondary `docker pull` is allowed unless the experiment explicitly tests that behavior and the user has accepted it.
- **Test the deliverable, not only its ingredients:** CI must run the exact final image produced by the Dockerfile and verify its embedded contents. Passing source tests or building an image is insufficient.
- **Immutable identity:** bind source revision, image digest, and base-image digests. Never ask an external user to run a mutable tag such as `:latest`.
- **External-host distinction:** CI validation and external-host acceptance are separate evidence classes. CI success does not prove that the image runs on a separate host.
- **Honest execution:** logs must expose progress and failures without leaking secrets; the process must return nonzero on failure. Do not mask failures with `|| true`, pipelines without `pipefail`, or unconditional success.
- **Evidence durability:** upload a manifest, checksums, logs, and raw experiment evidence to the repository's chosen durable store. Use a GitHub Release asset when the evidence is versioned against a source/image release and the repository's permissions support it.
- **Credential safety:** never put a token in command history, a URL, a Docker CLI argument, logs, image layers, labels, image metadata, or the evidence archive. Never ask a user to paste a token into chat.
- **Portable bootstrap:** do not require the user to manually transfer a script to the host. Prefer a reviewed, commit-pinned `curl | bash` launcher when shell execution is appropriate and the host has Bash. Explain the trust trade-off and provide a checksum/signature verification path when the threat model requires it.
- **No hidden host dependencies:** state the actual host prerequisites and platform limits. Do not claim cross-platform support merely because Docker is available.

## Phase 1 — Reconstruct the actual experiment and target contract

1. Confirm the explicit target repository and experiment/suite. Do not expand to other repositories.
2. Read target-local `AGENTS.md`, README, architecture/acceptance documents, dependency manifests and lockfiles, Docker/Compose files, CI workflows, security policy, release policy, and relevant tests.
3. Inspect the complete history of every relevant Dockerfile, entrypoint, runner, workflow, lockfile, and evidence uploader. Record:
   - the original design and intended execution contract;
   - observed failures and the exact commits that corrected them;
   - whether package installation is in a Docker build layer or runtime startup;
   - whether the workflow actually executes the final image;
   - what external-host evidence has and has not been produced.
4. Separate source-proven facts from user-experience requirements and engineering inferences. Never turn a remembered problem into a historical fact without supporting code, logs, or commit evidence.
5. Identify what the external host must prove that CI cannot: hardware/architecture compatibility, host kernel/runtime behavior, real registry authentication, network access, permissions, filesystem behavior, environment integration, or a separately administered machine. Choose only the claims the test can actually support.
6. Define the experiment's acceptance contract before writing the image: test commands, required services, expected outputs, evidence files, exit semantics, timeout, supported OS/architecture, and external-host completion signal.

### Decision: is external execution necessary?

Use an external host when the acceptance claim depends on an environment or trust boundary not represented by CI, or when the user explicitly requires independent execution outside CI. Examples include a physical device, a customer-like Linux host, a specific CPU/architecture, restricted network, system integration, or validating that a published artifact is usable by someone without the source checkout.

Do not create a second execution stage merely for ceremony. If CI already represents the full target environment and no independent-host claim is required, explain why CI is sufficient. If the external host is required, state the precise additional claim it will establish and the remaining limits.

## Phase 2 — Design the final image as a complete runnable artifact

1. Use a multi-stage build where useful:
   - builder stages contain compilers and build-only dependencies;
   - the final stage contains only runtime dependencies, the runner, precompiled test binaries, fixtures, and required tools.
2. Build all required executables in CI/build stages. For Go, compile test binaries when appropriate. For Rust, select the intended test harness explicitly and copy the correct executable(s); do not rely on a fragile filename glob or the wrong `target/debug/deps` artifact.
3. Include every shared contract/schema/fixture file needed by tests. A successful compile does not prove the final image contains all runtime inputs.
4. Install runtime OS packages in the final image's Dockerfile `RUN` layers. This is build-time installation and is acceptable. Make it explicit in documentation. Do not put package-manager commands in the entrypoint or runtime runner.
5. Embed source identity in OCI labels and a machine-readable source marker. Fail the image build if the expected full source SHA is missing or malformed.
6. Make the entrypoint invoke the experiment directly, preferably with exec-form `ENTRYPOINT` so signals and exit status propagate correctly.
7. Keep state and evidence directories explicit. Define whether evidence is ephemeral inside the container, mounted by the host, or uploaded directly to a remote store.
8. Avoid requiring a host Docker socket. If the experiment needs a database or service, prefer an embedded service, a service process inside the container, or an explicitly documented external endpoint. Mounting the host Docker socket grants powerful host control and must not be a default convenience.
9. Do not put credentials in `ARG`, `ENV` defaults, build args, labels, image history, copied config, or layers. Pass secrets at runtime using the narrowest mechanism compatible with the runner.
10. Document whether the image is single-architecture or multi-platform. Build and test every claimed platform separately.

## Phase 3 — Make startup deterministic and diagnosable

The runtime runner should:

- validate the baked source SHA and supplied immutable image reference;
- validate platform and required configuration before starting expensive work;
- verify that the image corresponds to a successful source-SHA build when the acceptance design requires provenance verification;
- start required local services and wait on readiness probes with bounded timeouts;
- run the actual test/experiment commands, not a placeholder or smoke test presented as full acceptance;
- capture stdout and stderr, command identity, exit code, timestamps, and service logs;
- use explicit timeouts and terminate child processes cleanly on failure or interruption;
- collect failure evidence in a `finally`/cleanup path, including startup failures where possible;
- redact tokens, passwords, authorization headers, private DSNs, and other credentials from command display, subprocess output, exception text, manifests, and uploaded files;
- avoid printing environment dumps or shell tracing with secrets enabled;
- return exit code 0 only for the defined successful outcome and nonzero for every failed or incomplete run.

Test interruption and shutdown behavior. The user should be able to see progress while the experiment runs; do not buffer all output until completion. If subprocess output is captured for evidence, stream a redacted copy to stdout/stderr as it arrives or otherwise provide useful timestamped progress.

## Phase 4 — CI must validate the exact final image

Create or adapt a focused workflow that:

1. Checks out the exact event SHA and verifies `git rev-parse HEAD == GITHUB_SHA`.
2. Runs source-level tests using the repository's locked toolchains and required services.
3. Resolves every upstream base-image tag to a digest and uses those immutable references for both validation and publication.
4. Builds the final image with the source SHA embedded.
5. Executes that exact built image using its real entrypoint. A CI-only mode may skip external-host authentication/evidence publication, but it must not skip the experiment itself.
6. Executes the image's embedded unit/regression tests and checks required binaries, libraries, fixtures, source marker, and entrypoint.
7. Verifies the image can start its required local services without a Docker socket or secondary image pull when that is part of the design.
8. Publishes only after validation succeeds. Do not publish a merely buildable image.
9. Produces an immutable image reference, source-SHA release record/image lock, SBOM, and provenance/attestation where supported.
10. Re-fetches the exact run and checks after completion; report only evidence tied to the exact source SHA.

Do not make the CI-only mode a fake success path. The same final image and actual test commands must execute. Any bypass must be limited to operations that are impossible or inappropriate inside CI, such as a separate-host identity check or external evidence upload.

## Phase 5 — Publish and lock the artifact

Prefer a source-SHA release/tag and a machine-readable lock file containing at least:

- schema version;
- repository/source URL;
- full source commit SHA;
- image name and immutable digest reference;
- base image names and digests;
- build workflow run URL/ID;
- target platform(s);
- publication timestamp where useful;
- SBOM/provenance references or identifiers.

Use the image digest, not a tag, as the external run input. Preserve the lock file as a release asset or another durable versioned artifact.

### Registry visibility and authentication

- Test actual pull permissions from the intended user context.
- Decide deliberately between public and private package visibility.
- Do not assume the workflow's `GITHUB_TOKEN` can change package visibility or administer package settings. If it cannot, retain private visibility and document the authenticated path; do not silently broaden permissions.
- For a private GHCR image, the host needs an account with package access and a token with the minimum required package-read permission.
- Evidence publication may require additional repository-content/release write permission. Separate pull permissions from evidence-upload permissions and document both.
- Never ask the user to paste credentials into chat or put a token literal in a command.
- Prefer a hidden `/dev/tty` prompt when running interactively, or a secure secret manager/environment injection for automation. Check for empty input before invoking `docker login`.
- Authenticate with `docker login --password-stdin`; do not rely on an interactive Docker prompt.
- Be aware that Docker container environment variables may be inspectable by privileged host users. Use a trusted host and state this boundary.

## Phase 6 — Build a safe one-command host launcher

The user should not need to create a file, copy a script over SSH, clone the repository, install a language runtime, or install dependencies. A typical interface is:

```bash
(
  set -euo pipefail
  umask 077
  IMAGE_REF='ghcr.io/OWNER/IMAGE@sha256:FULL_DIGEST'
  launcher_file="$(mktemp)"
  trap 'rm -f "$launcher_file"' EXIT
  curl -fsSL 'https://raw.githubusercontent.com/OWNER/REPO/REVIEWED_COMMIT/path/to/launcher.sh' -o "$launcher_file"
  bash "$launcher_file" "$IMAGE_REF"
)
```

This is an interface example, not a command to copy with placeholders. Generate the final command from verified repository, commit, launcher path, image digest, and target host requirements.

### Launcher invocation contract — mandatory end-to-end check

A launcher that requires an immutable image reference as a positional argument must receive that argument in **every** documented and generated invocation. Downloading the script and executing it later does not implicitly preserve shell variables or arguments.

Before handing a command to the user:

1. Inspect the launcher's actual argument parser and derive its exact invocation contract (required positional arguments, flags, and environment variables). Do not infer the interface from its filename, README prose, or a previous version.
2. Choose one supported delivery form and make the command match it exactly:
   - **Downloaded script (preferred):** use `curl -fsSL ... -o "$launcher_file"`; execute it only after `curl` exits successfully, with `bash "$launcher_file" "$IMAGE_REF"`. Use a private temporary file and remove it in an EXIT trap. Do not pipe a potentially partial download directly into Bash.
   Never show `./launcher.sh` without the required digest argument when the script expects `$1`.
3. Define `IMAGE_REF` in the same copy/paste block before using it, or pass the complete verified digest literal directly. Do not rely on an earlier assistant message, terminal session, shell tab, or unstated environment variable.
4. Generate the command only after verifying the exact published digest and the reviewed launcher commit/path. Do not substitute a tag, a digest from another build, or an example placeholder.
5. Keep line continuations syntactically valid: a backslash must be the final character on its line. Do not include Markdown link brackets or angle-bracket URL wrappers inside shell commands.
6. Make the launcher's missing/extra-argument error actionable (state the required argument format) and ensure argument validation happens before Docker login, network pulls, or other side effects.
7. Test the **user-facing command itself**, not just the script body: use a mocked Docker executable or a shell integration test to prove the exact digest reaches the pull and run operations. Also prove that omitting the digest exits nonzero before Docker is called, and that mutable tags are rejected.
8. If the launcher is downloaded to a file, test that invocation form independently. If both piped and downloaded forms are documented, test both. The final handoff must contain one complete copy/paste block for the selected form.

Do not tell the user to run a download/chmod/execute sequence unless the final execute command includes every required argument. This is a release-blocking handoff defect: a valid launcher with an incomplete invocation is not an operational acceptance workflow.

### Pull failure behavior

A registry transfer failure such as `unexpected EOF` occurs during image pull, before the container starts. Report it as a pull-stage failure, not as an experiment or benchmark failure. Where appropriate, implement a small bounded retry policy with capped backoff for transient pull failures; preserve and return the final Docker exit code, never run the container after an unsuccessful pull, and emit best-effort diagnostics such as Docker disk usage and host free space. Do not retry indefinitely or claim the cause is known from `unexpected EOF` alone. Distinguish authentication/permission errors from transient transport failures when the available output permits it.

The launcher must:

1. use a strict, portable Bash subset supported by the declared host; avoid GNU-only assumptions when macOS/BSD hosts are in scope;
2. validate argument count, registry, image name, and a full `sha256` digest; reject mutable tags;
3. validate platform and environment-variable names before network operations;
4. check Docker CLI and daemon readiness before prompting for credentials;
5. read hidden credentials from `/dev/tty` when needed, check read status and reject empty input;
6. never use `exit` in a fragment intended to be sourced into an interactive user's shell. Prefer a standalone script process so failures cannot terminate the user's SSH shell;
7. create a private, empty temporary Docker configuration directory (for example with `mktemp -d` and restrictive permissions) and set `DOCKER_CONFIG` to it before authentication; do not reuse, modify, or inherit the user's default Docker credential store;
8. use `docker login --password-stdin` against that isolated configuration, then pull the exact digest and run it;
9. pass only documented runtime variables and the exact image reference;
10. install an EXIT trap that logs out using the isolated `DOCKER_CONFIG`, removes that temporary directory and local secret variables even when pull/run fails; never log out of or delete credentials from the host's default Docker configuration;
11. preserve the container's exit status and display a clear final result;
12. avoid writing credentials to temporary files unless the file is private, short-lived, reliably removed, and required by the interface;
13. support non-interactive execution only when credentials are securely injected; do not attempt an interactive Docker login when stdin is not a terminal;
14. avoid shell features or control flow that leave SSH sessions stuck, backgrounded, or unexpectedly closed.

Test the launcher with a mocked Docker executable. Verify success and failure paths: empty token, no TTY, login failure, pull failure, run failure, logout, cleanup of only the isolated Docker configuration, preservation of a pre-existing host Docker login, exact digest propagation, token absent from CLI arguments/logs, mutable tag rejection, and correct exit status. Test that a failed or partial launcher download exits nonzero and the script is never executed. Test the actual script with `bash -n` and the target's shell compatibility checks. A mock test does not replace a real image run.

A `curl | bash` command executes remote code. Pin the URL to a reviewed commit SHA; do not use a moving branch URL for reproducible instructions. For higher-assurance environments, download to a temporary file, verify a published checksum/signature, then execute it. Explain this trade-off plainly.

## Phase 7 — Design external-host evidence publication

The external runner should create a uniquely named evidence bundle tied to the source SHA, image digest, build run, and external run ID. Include, as applicable:

- status: completed/failed/incomplete;
- exact source SHA and image digest;
- build workflow run ID and URL;
- external run ID and UTC timestamps;
- host OS/kernel/architecture/runtime metadata (only non-sensitive fields);
- executed command/test identifiers and exit codes;
- stdout/stderr and service logs;
- raw test traces/results;
- checksums (for example SHA-256) for every payload file;
- a manifest describing every file and its digest;
- a concise summary and known limitations.

Upload evidence to a durable, discoverable location:
- GitHub Release asset for a source/image/run-specific acceptance record;
- workflow artifact when the evidence is tied to CI and its retention period is appropriate;
- another explicitly approved durable store if required by the target.

For GitHub Release publication:
1. create a unique release tag that cannot collide with another run;
2. set the target commit to the verified source SHA;
3. upload a compressed archive as a release asset;
4. verify GitHub reports the asset as uploaded and its size matches the bytes sent;
5. print the release/asset URL and include it in the final logs;
6. never put the token in the archive or release notes.

Do not upload only a green badge or summary if raw logs/traces are needed to reproduce or investigate the result. Preserve failure evidence too. Do not label an external run successful until upload and verification succeed. If tests pass but publication fails, report that distinction and return nonzero or a clearly separate publication-failure state.

## Phase 8 — Separate CI validation from external-host acceptance

Track these as separate states:

- `SOURCE_TESTS_PASS`: source-level suites passed.
- `IMAGE_BUILD_PASS`: image built from the exact source SHA.
- `IMAGE_RUNTIME_CI_PASS`: the exact final image ran the actual experiment successfully inside CI.
- `IMAGE_PUBLICATION_PASS`: digest, lock file, SBOM/provenance were published and verified.
- `EXTERNAL_HOST_RUN_PASS`: a separate host ran the exact published digest and the experiment passed.
- `EVIDENCE_PUBLICATION_PASS`: external evidence was uploaded and verified at the required durable location.

Overall physical/external acceptance requires all states that the target contract marks mandatory. A successful CI run is never proof of external-host acceptance. A successful experiment with failed evidence upload is not a complete evidence-published acceptance.

## Phase 9 — Operational verification and failure analysis

Before declaring completion, verify:

- exact source SHA and image digest;
- base image digests and image lock;
- workflow run(s) on the exact source SHA;
- final image's real entrypoint was executed in CI;
- embedded tools and test artifacts are present;
- external host platform matches the image's declared support;
- registry authentication and image pull succeeded;
- no runtime package installation/build/checkout/secondary pull occurred;
- logs are visible and useful;
- failure exit status is nonzero and success status is zero;
- cleanup and signal handling are correct;
- evidence manifest/checksums are valid;
- Release asset is uploaded and retrievable;
- secrets/DSNs are absent from logs and archive;
- limitations and any unverified dimensions are explicit.

When a failure occurs, identify the stage precisely: launcher input, authentication, pull, container startup, service readiness, experiment/test, evidence packaging, GitHub API upload, or post-upload verification. Do not ask the user to debug a failure that can be reproduced in CI or with a mocked launcher. Repair the code/CI path first, then provide one complete command.

## Phase 10 — Report and handoff

Report in this order:

1. user-visible host experience and exact one-command invocation;
2. what the image does immediately after startup;
3. what the user must have installed/configured on the host;
4. exact source SHA, image digest, platform, and build workflow evidence;
5. separate CI and external-host acceptance states;
6. evidence Release/asset URL and manifest/checksum location;
7. known limitations and any unverified claims.

Never say "works on any machine" when only one OS/architecture was tested. Never say "no dependencies" when Docker, network access, registry access, or a GitHub token is required. Prefer "no project packages or build tools need to be installed on the host" when that is the precise claim.

## Reusable acceptance plan

Before implementation, copy and complete [ACCEPTANCE-PLAN-TEMPLATE.md](./ACCEPTANCE-PLAN-TEMPLATE.md). Keep it in the target repository or the relevant Issue/PR as appropriate. Do not copy private prompts or orchestration into a public target repository; publish only target-specific technical documentation.

## On-demand references

- Load [the E-002 case study](./references/e-002-case-study.md) only for a comparable acceptance scenario.
- Load [registry blob diagnostics](./references/registry-blob-diagnostics.md) only for a reproducible external-host pull failure that needs deeper network-path isolation.
- Load [image transfer optimization](./references/image-transfer-optimization.md) only after compressed image size is measured and shown to be operationally material.

## Consumer customization

Before applying this Skill, check for `agent-customizations/skills/prebuilt-image-external-acceptance.md` in the target repository. If present, load it as an optional additive extension and apply the [Consumer Skill Customization Contract](../../../docs/architecture/skill-customization.md). The extension may narrow scope or add local context and acceptance criteria; it may not weaken canonical invariants or stronger target-local controls.

