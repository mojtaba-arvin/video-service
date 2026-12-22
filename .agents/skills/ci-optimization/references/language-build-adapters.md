# Layer 2 — language and build-system adapters

## Selection contract

Inspect the repository before selecting an adapter: identify languages, package managers, lockfiles, workspace/monorepo structure, compiler/runtime versions, generated code, native dependencies, test runners, supported OS/architectures, and actual build/test dependency graph.

Load only the applicable sections below. Existing native caches and incremental build features are the default. Do not install a new build system, compiler cache, remote cache, paid runner, or hosted service without measured benefit and an explicit security/operational cost review.

Every adapter follows the same contract:
1. **Applicability:** evidence that the ecosystem/tool is actually used.
2. **Inputs:** every source, lockfile, toolchain, OS/architecture, feature/flag, and environment dimension affecting cached output.
3. **Optimization:** native dependency/build/test cache first; more advanced tools only when justified.
4. **Safe fallback:** cache miss, eviction, or cache outage runs the ordinary reproducible command.
5. **Verification:** prove cache restore/save and correct invalidation after changing a relevant input; compare cold and warm runs.
6. **Limitations:** preserve integration, contract, platform, and release validation not covered by incremental selection.

## Python

**Applicability:** `pyproject.toml`, `uv.lock`, `poetry.lock`, `requirements*.txt`, tox/nox configuration, pytest, mypy/ruff, or Python package/workspace metadata.

- Detect the actual package manager and Python versions; do not introduce uv into a pip/Poetry project without a migration decision.
- Cache uv's download/cache directory or pip's wheel/http cache, keyed by OS, architecture where relevant, Python version, package-manager version, and every applicable lock/requirements/constraints input.
- Prefer frozen/locked dependency installation (for example, uv lock enforcement or pip hash/constraints policy already used by the project). Cache must never replace lockfile resolution or integrity checks.
- Use pytest selection only when the dependency graph and changed-path mapping are tested; preserve conftest, shared fixtures, plugins, test configuration, generated code, and integration dependencies. Unknown impact selects the full suite.
- Cache tool-specific incremental state (for example, mypy/ruff) only when supported and keyed to tool/config/dependency versions. Do not treat a cached lint/type result as a substitute for the canonical CI command.
- Verify with the repository's locked install, targeted tests plus full-suite scenario, and lint/type checks. Typical commands include `uv sync --locked`, `uv run pytest`, or the existing project scripts; use only commands the repository actually defines.
- Limitation: Python import-time discovery, dynamic plugins, shared fixtures, and runtime imports can make simplistic path-to-test mapping unsafe.

## Go

**Applicability:** `go.mod`, `go.sum`, Go workspace files, Go source/tests, generated Go, or CGO/native build inputs.

- Preserve Go's native build/test cache (`GOCACHE`) and module download cache (`GOMODCACHE`); avoid deleting them between jobs without evidence.
- Key caches by OS, architecture, Go toolchain version, relevant build tags/flags, CGO/compiler identity where used, and `go.mod`/`go.sum` plus workspace/module inputs.
- Keep module verification and download semantics intact. Cache is not a replacement for `go mod verify` or the repository's dependency policy.
- Use package-aware targeted `go test` only when imports, generated files, build tags, integration dependencies, and affected package closure are accounted for. Unknown/shared changes run the full relevant suite.
- Preserve race, vet, coverage, cross-compilation, and supported platform checks required by the repository.
- Verify cache hit/miss behavior and invalidation after module, toolchain, tag, and source changes. Typical commands include `go test ./...`, `go vet ./...`, and `go test -race ./...` only when the repository requires them.
- Limitation: Go test caching depends on test command/environment semantics; tests with external state, time, network, or nondeterministic behavior may not be safely reusable.

## TypeScript and JavaScript

**Applicability:** `package.json`, lockfiles, npm/pnpm/yarn workspace metadata, TypeScript config, test/build scripts, or JS/TS source.

- Detect package manager from repository metadata and lockfile; use the repository's frozen/immutable install mode. Do not rewrite lockfiles as a CI optimization.
- Cache the package manager's content-addressed store (for example pnpm store) using OS/architecture as required, runtime/package-manager versions, lockfile(s), workspace config, and cache schema.
- In monorepos, prefer existing workspace-aware task graphs (Nx, Turborepo, Lage, or package-manager workspaces) only if already adopted or a measured migration is approved. Run affected tasks only when the graph includes transitive dependencies and shared configuration.
- Enable incremental TypeScript/build caches only with correct compiler/config/dependency inputs; generated declarations and build outputs must not become stale.
- Separate lint, typecheck, unit, integration, and package build tasks according to real dependencies. Preserve root scripts and cross-package contract tests.
- Verify frozen installation, task selection for leaf/shared/root config changes, and cache invalidation after lockfile, runtime, compiler, and shared package changes.
- Limitation: lifecycle scripts, postinstall hooks, workspace hoisting, and dynamic imports can make package-level path filters unsafe.

## Rust

**Applicability:** `Cargo.toml`, `Cargo.lock`, Cargo workspace, Rust source/tests, build scripts, native dependencies, or cross-target builds.

- Preserve Cargo registry and Git source caches and the appropriate build target cache. Use sccache only when compiler-cache support and backend security are understood.
- Key caches by OS, architecture, Rust toolchain/channel, target triple, features, profile, relevant linker/CC identity, Cargo config, `Cargo.lock`, and workspace manifests.
- Include `build.rs`, proc-macro, generated source, environment variables, and native system library inputs in invalidation analysis.
- Use package/crate selection only with workspace dependency closure; shared crates and feature unification may require downstream tests.
- Preserve formatting, clippy, unit/integration/doc tests, cross-target and feature-matrix coverage required by the project.
- Verify locked dependency resolution and cache invalidation after toolchain, feature, target, linker, build-script, and lockfile changes.
- Limitation: Cargo feature resolution and build scripts can make apparently local changes affect a wider workspace.

## Swift and Xcode

**Applicability:** `Package.swift`, `Package.resolved`, `.xcodeproj`, `.xcworkspace`, Xcode schemes, Swift sources, simulator tests, or Apple-platform archive workflows.

- Identify exact Xcode/Swift versions, destination platform, simulator/device runtime, scheme, configuration, signing mode, and supported Apple targets.
- Cache SwiftPM package downloads and DerivedData/module artifacts only with Xcode/Swift version, destination/architecture, configuration, relevant project/workspace/scheme settings, package resolution files, and cache schema in the key.
- Treat DerivedData as disposable acceleration, not source of truth. Rebuild when project generation, build settings, compiler, SDK, entitlements, resources, or package graph changes.
- Separate Swift package tests from app/simulator/archive checks only when the shared package dependency graph is known. A shared package change may require both package tests and app-level simulator tests.
- Preserve required simulator/device matrix, unsigned/signed archive boundaries, entitlements, resources, and release acceptance.
- Verify cache invalidation across Xcode/SDK/destination and project settings; use the repository's actual `xcodebuild` or SwiftPM commands.
- Limitation: Apple runner availability/queueing and simulator boot time can dominate; caching cannot replace platform-specific execution.

## C and C++

**Applicability:** CMake/Meson/Bazel/Make projects, compiler toolchains, source/header files, generated code, native dependencies, or cross-compilation.

- Identify compiler family/version, linker, build system, target triple, sysroot/SDK, flags, feature defines, dependency graph, and generated inputs.
- Use compiler caches such as ccache only when the compiler wrapper and remote backend are explicitly supported and cache trust is controlled.
- Cache keys/namespace must account for compiler identity, flags, target, sysroot, environment affecting output, and dependency/build configuration. Avoid sharing cache entries across incompatible toolchains or trust domains.
- Preserve dependency scanning and header/transitive include invalidation. Build-system incremental state is not safe if generated inputs or undeclared dependencies are omitted.
- Use target-specific builds/tests only when dependency metadata is reliable; unknown generated/header impacts select conservative validation.
- Verify with clean and warm builds, compiler-cache statistics, changed-header invalidation, toolchain changes, and supported target tests.
- Limitation: undeclared dependencies and non-hermetic build scripts make stale object reuse a correctness risk.

## Docker and OCI artifacts

**Applicability:** Dockerfiles, Compose builds, Buildx/BuildKit, OCI image publication, containerized tests, or registry artifacts.

- Use BuildKit layer cache and registry-backed cache only when cache scope, registry permissions, and trusted writer boundaries are explicit.
- Order Dockerfile instructions to keep stable dependency layers reusable while ensuring every byte-affecting input (Dockerfile, build context, .dockerignore, lockfiles, build args, generated files, and transitive helper scripts) invalidates the appropriate layer.
- Keep secrets out of build args, image layers, cache exports, logs, and artifacts; use the project's approved BuildKit secret mechanism.
- Distinguish baked image inputs from runtime-fetched scripts/configuration. Runtime-only changes may require bounded preflight against an existing immutable image rather than rebuilding it.
- Build/publish from the protected path and pass immutable digest/SHA to downstream acceptance. Never consume a mutable `latest` tag as the identity of the artifact under test.
- Verify producer triggers for baked-input, runtime-only, unrelated, and workflow-only changes, plus post-publish acceptance against the exact digest.
- Limitation: registry cache is an optimization and may be evicted; image build and acceptance must remain reproducible without it.

## Cross-adapter rule

A polyglot repository may select multiple adapters. Combine their checks as a union and include shared build configuration, root lockfiles, generated code, cross-language interfaces, and container packaging. Never let one adapter's selective plan suppress another adapter's required checks.
