# Edge preprocessing pilot (Issue #83)

## Decision and workload

This is a bounded experiment, not an Edge fleet or production routing feature.
The target workload is VOD intake preview: inspect media metadata and produce a
small, bounded set of JPEG keyframes for an operator/preview workflow. Final
transcoding, durable Workflow state, Artifact registration and publication
remain in the cloud.

The first permitted public workload is the 52-second, 1920x1080 Sintel trailer
published by the Blender Foundation and hosted by Wikimedia Commons:

- Source page (pinned Commons revision): https://commons.wikimedia.org/w/index.php?title=File:Sintel_trailer-1080p.ogv&oldid=1212980014
- Direct media: https://upload.wikimedia.org/wikipedia/commons/0/06/Sintel_trailer-1080p.ogv
- Rights: Creative Commons Attribution 3.0 Unported (CC BY 3.0).
- Required credit: © copyright Blender Foundation | www.sintel.org
- Changes: keyframes are extracted; source media is not modified.

The pinned source-page revision reports a 52-second, 1920x1080, 42.39 MB file
and identifies the Durian Open Movie project as author and CC BY 3.0 as its
license. The harness rejects source ID, page URL, license identifier or
attribution values that differ from this fixed workload. It also pins the
canonical media bytes to SHA-256
`771882048f062ab5668d34a2f1383a9d59b3bd87ee9247e5da6dd2d68f1f3236`, captured
from the canonical HTTPS download in the original CI run, and rejects any
input with a different digest. This identifies the exact permitted file but
is not a Wikimedia-signed attestation. This one animated
trailer is a real, permitted pilot input, but it is not representative of
sports, user-generated content, long-form VOD, live media, other codecs or
edge hardware.

## Compared paths

Both paths use the same source hash, FFprobe inspection, sampling policy
(keyframes-v1), frame-count bound, width cap, FFmpeg/FFprobe versions and
complete recorded parameter fingerprint. The report fails if source, output
frame hashes, toolchain versions or parameter fingerprints differ.

1. Cloud-only reference: the complete source is transferred to the cloud
   boundary; FFprobe and sampled-keyframe extraction run in the cloud.
2. Edge preprocessing prototype: FFprobe and bounded keyframe extraction run
   at the source-side boundary; only the provenance manifest and sampled JPEGs
   are transferred to the cloud boundary. Cloud remains responsible for
   accepting the hand-off, durable state, transcoding and publication.

The prototype does not introduce a network listener, remote worker, arbitrary
command interface, lease, or control-plane mutation. The benchmark models
transfer bytes as the exact payload size at the boundary. It does not measure
network transfer time, provider egress billing, cloud storage cost or separately
provisioned edge hardware. Time-to-first-result and completion latency are
local process timings, not end-to-end network SLOs.

## Reproduction

Requires Python 3.9+, FFmpeg, FFprobe and the already-pinned psutil dependency.
The workflow runs on a GitHub-hosted Ubuntu runner and stores raw JSON evidence
as a workflow artifact.

```sh
curl -fL --retry 3 \
  'https://upload.wikimedia.org/wikipedia/commons/0/06/Sintel_trailer-1080p.ogv' \
  -o /tmp/sintel-trailer-1080p.ogv
echo '771882048f062ab5668d34a2f1383a9d59b3bd87ee9247e5da6dd2d68f1f3236  /tmp/sintel-trailer-1080p.ogv' | sha256sum --check

python scripts/benchmark_edge_preprocessing.py \
  --input /tmp/sintel-trailer-1080p.ogv \
  --output-dir /tmp/edge-pilot-results \
  --source-url 'https://commons.wikimedia.org/w/index.php?title=File:Sintel_trailer-1080p.ogv&oldid=1212980014' \
  --license 'CC-BY-3.0' \
  --attribution '© copyright Blender Foundation | www.sintel.org' \
  --repetitions 3 \
  --exercise-disconnection
```

The report contains paired cloud and edge runs per repetition, alternating
execution order to reduce order/cache bias, plus a disconnection/fallback
exercise. Each preprocessing manifest records source SHA-256 and size,
license/attribution, metadata, sampling policy/version, parameters,
FFmpeg/FFprobe versions and every output frame SHA-256. The report records
transfer bytes, time-to-first-frame, completion latency, FFprobe/FFmpeg CPU seconds,
peak RSS, output parity and explicit unknown dimensions. Successful reports show
zero failures among completed paired attempts; any path failure aborts the run
and fails CI, while the injected disconnect/fallback is counted separately.

## Dedicated hardware evidence (manual, opt-in)

The cloud-hosted workflow above remains a synthetic boundary experiment. A
separate [Dedicated edge hardware pilot workflow](../../.github/workflows/edge-hardware-pilot.yml)
can be dispatched only on a repository self-hosted runner carrying the labels
`self-hosted`, `linux`, and `edge-pilot`. It does not install packages on
that runner: Python, FFmpeg, FFprobe and psutil must already be present. The
workflow downloads the same pinned CC BY 3.0 source, verifies its SHA-256,
runs the same bounded benchmark and retains raw manifests/results for 90 days.

The hardware report records a non-identifying host profile (CPU model, logical
and physical core counts when available, memory size, kernel, CPU governor and
cgroup-v2 availability). It deliberately omits hostname, IP address, MAC
address and serial numbers. `edge_hardware_separately_provisioned` is set only
by the workflow's explicit runner declaration; it is not a signed hardware
attestation. A successful run therefore establishes measurements on one
declared self-hosted host, not a representative fleet.

If no runner with the required labels is registered, the job remains queued;
there is no cloud-runner fallback and no fabricated hardware result. The
hardware workflow still measures local process paths only: network transfer
time, provider egress, cloud queueing and end-to-end remote execution remain
unknown. The report explicitly keeps `measured_network_savings` and
`generalized_savings_claim_permitted` false.

The source SHA is computed from the downloaded Commons file and retained in
the report rather than guessed in source control. Comparisons are invalid if
the source SHA, FFmpeg build, runner hardware or parameters differ.

## Failure and recovery

- FFprobe and FFmpeg use the repository's shared process-tree supervisor with hard timeouts, process-group termination and cumulative CPU/RSS sampling. A small argv-only wrapper applies OS resource limits before exec; it does not invoke a shell.
- Sampling is capped by both interval and a hard maximum of eight frames; output width is capped at 640 pixels. Inputs are capped at 100 MiB and ten minutes. Each FFprobe/FFmpeg process has OS-enforced 1 GiB address-space, 180 CPU-second and 2 MiB per-output-file limits. The manifest is capped at 2 MiB, keeping each path's hand-off below 18 MiB; the complete benchmark output is capped at 256 MiB. Repetitions are capped at five. FFmpeg decoder/filter concurrency is capped at two threads, and runs are sequential (one media subprocess at a time).
- Existing output directories are never overwritten.
- Simulated edge disconnection after preprocessing causes the caller to discard
  the edge hand-off and rerun from the original source through the cloud path.
  The source SHA is checked again; edge processing commits no durable workflow
  state or public artifact.
- Non-disconnection errors fail closed. They do not silently become cloud
  fallback, hiding corrupt input or a broken FFmpeg installation.
- This harness has no Workflow executor, remote agent or durable state mutation.
  It therefore does not prove end-to-end Workflow state preservation across an
  edge-agent loss; that Issue #83 acceptance criterion remains open until an
  integration test exercises the durable execution path.
- Unit tests cover disconnect fallback and unrelated failures.

## Evidence and Go/No-Go

A positive result is only a same-host, single-workload preprocessing signal.
It is not evidence that real edge execution is faster, cheaper or more reliable.
A Go decision requires a separately approved representative corpus and
controlled edge host/network, repeated paired runs, measured upload and cloud
queue time, actual resource/energy metering, downstream preview quality/utility,
failure/recovery rates, security review, and comparison of coordination and
support overhead against measured benefit.

Do not add leases until an experiment requires independently scheduled remote
edge agents. Do not change production routing or enable any feature flag from
this pilot.
