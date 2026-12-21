# Cache security and correctness

Load this reference before adding/changing local, Actions, compiler, Docker, or remote caches.

## Correctness invariants

- Cache is disposable acceleration, never an authoritative source of dependencies, build outputs, test results, or release artifacts.
- A cache miss, eviction, corruption, timeout, or backend outage must fall back to the canonical locked install/build/test path. It must not skip validation or change the result.
- Verify restored outputs with the ecosystem's normal integrity checks. Never skip lockfile verification, checksum validation, signature verification, or compiler/build checks because a cache hit occurred.
- Cache keys must include all inputs that can affect the cached result: OS, architecture/target, runtime/compiler/toolchain, package manager, lockfiles, workspace/build config, feature flags, build arguments, relevant environment, and cache schema. Add only dimensions that actually affect the output; document any intentionally omitted input.
- Restore prefixes may reuse compatible older caches only when the tool's cache format and correctness contract support it. A broad prefix must not allow incompatible dependencies or outputs to be treated as valid.
- Cache writes should be atomic where possible. Do not consume partially written or unverified cache state.

## Trust boundaries

- Treat caches produced by fork PRs, untrusted contributors, and untrusted workflow code as attacker-controlled input.
- Do not let untrusted PR workflows write cache namespaces later restored by trusted default-branch, release, signing, or deployment workflows.
- Scope cache keys/namespaces by trust level and repository/ref as required. Do not rely on a key collision being unlikely as a security boundary.
- Never store credentials, tokens, private keys, production data, private package contents beyond the repository's authorization boundary, or secret-derived outputs in cache.
- Do not expose secrets to cache save steps or execute untrusted cached executables/scripts with elevated permissions.
- Prefer read-only cache access for untrusted PR validation. Trusted cache writers must be explicit and narrowly scoped.
- For remote caches, verify authentication, tenant/repository isolation, writer authorization, retention, auditability, encryption, and deletion behavior before adoption.

## Verification procedure

1. Enumerate cache producers and consumers, including branch/ref/event permissions and reusable workflows.
2. Document key dimensions and prove every output-affecting input is represented or deliberately handled.
3. Test cold-cache execution, warm-cache execution, miss/outage fallback, and invalidation after changing each important input dimension.
4. Test fork/untrusted PR access and confirm it cannot poison trusted cache state or retrieve secrets.
5. Inspect cache contents and logs for secret-bearing data; do not print secret values.
6. Compare cache restore/save time with the work saved. Remove a cache if its overhead exceeds its measured benefit.
7. Confirm exact validation jobs still execute on a cache miss and all required gates remain intact.

## Failure behavior

If trust boundaries, writer permissions, cache key completeness, or backend behavior cannot be established, do not share that cache across the uncertain boundary. Use isolated/no cache and preserve the canonical build/test path. Report the exact uncertainty; do not weaken validation to obtain a cache hit.
