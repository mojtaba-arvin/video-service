# Registry Blob Delivery Diagnostics

Load only after an external host has a reproducible image-pull failure and ordinary pull-failure checks do not isolate the cause.

## Phase 9A — Diagnose registry blob delivery from the external host

A successful `docker login` and an HTTP response from `https://ghcr.io/v2/` prove neither that image layers can be downloaded nor that the registry's redirected blob/CDN path is reachable. Treat registry control-plane access and layer data-plane delivery as separate paths.

### Evidence model

For every pull failure, record the exact stage and distinguish:

- DNS resolution of `ghcr.io` from DNS resolution of each blob redirect/CDN hostname;
- TCP connection, TLS handshake, first-byte latency, transfer duration, HTTP status, bytes received, and curl/Docker exit status;
- IPv4 versus IPv6 behavior where both are available;
- registry authentication/authorization from transport failures after authorization;
- Docker daemon storage exhaustion, inode exhaustion, filesystem quota, daemon restart, and network interruption;
- a failure before any bytes arrive from a transfer that starts and then truncates.

Do not infer that the user's general internet connection is weak from `unexpected EOF`. It only establishes that the response/stream ended before the client received a complete object. A fast `ghcr.io/v2/` probe is not a blob-path test.

### Safe diagnostic sequence

1. **Capture host and daemon facts before changing anything.** Record OS/release, architecture, Docker client/server versions, daemon operating system, storage driver/root, available bytes and inodes for the Docker data root, Docker storage usage, configured HTTP(S) proxy presence (boolean only), and whether a VPN/proxy is in use only when the user explicitly supplies that fact. Never dump the environment or print proxy URLs, credentials, Docker config, or daemon configuration containing secrets.
2. **Resolve the registry endpoint.** Record A/AAAA answers and resolver errors for `ghcr.io`; probe TCP/TLS and HTTP response timing. Treat an unauthenticated 401 from `/v2/` as an expected authentication challenge, not as a failure.
3. **Obtain the exact manifest and layer metadata using the same authorized package identity as the pull.** Resolve the immutable image digest to its platform-specific manifest and record media type, config digest, layer digests, and compressed sizes. Do not assume a manifest-list digest is itself a layer manifest. Compare the target platform manifest with the launcher platform.
4. **Discover the real blob data path.** For a selected layer, issue an authenticated Registry API blob request and follow its redirect without printing or persisting signed redirect URLs in ordinary logs. Capture only the redirect hostname, resolved IP, HTTP status, timing, bytes received, and transfer result. If response headers or redirect URLs must be retained for diagnosis, place them in a mode-0600 temporary file, redact the full `Location` value before display, and reliably remove the file.
5. **Probe the redirected host independently.** Resolve the blob/CDN hostname and measure TCP/TLS/HTTP behavior. Test IPv4 and IPv6 separately when supported. A registry endpoint probe alone must never be reported as proof of CDN reachability.
6. **Run a bounded, low-impact transfer test.** Prefer a small byte range from a representative layer or a bounded sample; verify the returned `Content-Range`, status, and byte count. If a full transfer is necessary to reproduce the fault, make it opt-in, explain its bandwidth/disk cost, stream to a disposable file, enforce a strict size/time limit, and delete it afterward. Do not repeatedly download hundreds of megabytes merely to collect diagnostics.
7. **Correlate with Docker's actual pull.** Record each attempt's elapsed time, layer progress, final Docker error, and daemon events/logs when the host permits access. If daemon logs are inaccessible, say so; do not imply that client output contains daemon-side root cause.
8. **Compare the same immutable digest from a second network only when available and authorized.** A successful pull elsewhere narrows the issue to a host/network/path difference but does not, by itself, prove which component is faulty. Never route credentials through an untrusted diagnostic relay.
9. **Produce a redacted diagnostic report.** Include a stage timeline, hostname-level DNS/TLS/transfer measurements, platform manifest and layer metadata, storage facts, retries, and a cautious conclusion with confidence. Exclude tokens, authorization headers, signed query strings, cookies, private IPs where sensitive, and raw environment/config dumps.

### Credential and privacy rules for blob probes

- Never place PATs, bearer tokens, Docker credentials, or signed blob URLs in command-line arguments, logs, artifacts, issue comments, telemetry, or chat.
- Do not use shell tracing (`set -x`) around authentication or signed URLs.
- Prefer a short-lived in-memory credential exchange or a private mode-0600 curl config/header file with a cleanup trap; ensure diagnostics never print that file.
- Do not use `curl -v`, `--trace`, or verbose HTTP debug output in a user-facing log unless the output is captured privately and scrubbed before any display or upload.
- Keep diagnostic probes read-only. Do not alter DNS, firewall, MTU, proxy, Docker daemon, or host network settings automatically.
- Ask for user approval before any bandwidth-heavy full-layer test or any change to a user's network configuration.
- If the package is private, use only the existing narrowly scoped package-read credential. Do not make a package public to simplify diagnosis.

### Interpret results without overclaiming

- Registry DNS/TLS succeeds but blob-host DNS fails: likely resolver/filtering issue on the redirected data path; capture the hostname and resolver error, then recommend a narrowly scoped DNS/network remedy rather than changing the whole host.
- Registry succeeds but blob-host TCP/TLS times out or resets: likely network path, proxy, firewall, VPN, or CDN edge reachability; compare address families and a second trusted network before attributing blame.
- Blob host connects and starts transferring but bytes stop early: likely interrupted data transfer or intermediary timeout/reset; compare repeated bounded measurements and daemon logs.
- Blob transfer completes and checksum matches but Docker fails: investigate Docker daemon storage, extraction/unpacking, filesystem quota/inodes, daemon restarts, and architecture/manifest selection.
- `no space left on device`, quota, or inode exhaustion: classify as local storage, not internet.
- 401/403 or denied responses: investigate package visibility, account access, token scope/expiry, and exact repository/package identity; do not classify as a network interruption.
- Different IPv4/IPv6 outcomes: report the measured difference. Do not globally disable an address family automatically.
- All direct probes pass but Docker still fails: preserve Docker and daemon evidence; the probe may not reproduce Docker's concurrent/ranged transfer behavior or its proxy configuration.

The final diagnosis must state what was observed, what remains unproven, and the next least-invasive discriminating test. Never present a likely cause as confirmed without a reproducible measurement.
