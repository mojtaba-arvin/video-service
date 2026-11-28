#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(cd "$(dirname "\${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

command -v docker >/dev/null 2>&1 || {
  echo "Docker Engine is required. Install Docker Desktop or Docker Engine." >&2
  exit 2
}
docker compose version >/dev/null 2>&1 || {
  echo "Docker Compose v2 is required (docker compose)." >&2
  exit 2
}
command -v git >/dev/null 2>&1 || {
  echo "Git is required to record the exact source revision." >&2
  exit 2
}
command -v python3 >/dev/null 2>&1 || {
  echo "Python 3 is required to seal the evidence bundle." >&2
  exit 2
}

if [[ -n "$(git status --porcelain --untracked-files=normal)" ]]; then
  echo "Refusing to run with a dirty worktree; commit or stash changes first." >&2
  exit 2
fi

SOURCE_SHA="\${DURABLE_SOURCE_SHA:-$(git rev-parse HEAD)}"
CHECKOUT_SHA="\${GITHUB_SHA:-$SOURCE_SHA}"
PR_HEAD_SHA="\${DURABLE_PR_HEAD_SHA:-}"
RUN_ID="\${GITHUB_RUN_ID:-local-$(date -u +%Y%m%dT%H%M%SZ)}"
RUN_ATTEMPT="\${GITHUB_RUN_ATTEMPT:-1}"
RUN_KEY="$(printf '%s-%s' "$RUN_ID" "$RUN_ATTEMPT" | tr -c 'A-Za-z0-9._-' '-')"
EVIDENCE_ROOT="$ROOT/artifacts/durable-dispatch"
PROJECT="video-durable-dispatch-$(id -u)-$$"
DURABLE_ACCEPTANCE_IMAGE="video-service-durable-dispatch-acceptance:$PROJECT"
FAILED_PHASE="preflight"

mkdir -p "$EVIDENCE_ROOT"
EVIDENCE_DIR="$(mktemp -d "$EVIDENCE_ROOT/$RUN_KEY.XXXXXX")"

export DURABLE_SOURCE_SHA="$SOURCE_SHA"
export DURABLE_CHECKOUT_SHA="$CHECKOUT_SHA"
export DURABLE_PR_HEAD_SHA="$PR_HEAD_SHA"
export DURABLE_RUN_ID="$RUN_ID"
export DURABLE_RUN_ATTEMPT="$RUN_ATTEMPT"
export DURABLE_EVIDENCE_DIR="$EVIDENCE_DIR"
export DURABLE_ACCEPTANCE_IMAGE

compose=(docker compose --project-directory "$ROOT" --project-name "$PROJECT" -f docker-compose.durable-dispatch.yml)

cleanup() {
  "\${compose[@]}" down --volumes --remove-orphans >/dev/null 2>&1 || true
}

write_host_failure_manifest() {
  local phase="$1"
  local exit_status="$2"
  python3 - "$EVIDENCE_DIR/manifest.json" "$phase" "$exit_status" <<'PY'
import json
import os
import sys
from datetime import datetime, timezone

path, phase, exit_status = sys.argv[1:]
manifest = {
    "classification": "AWS_FREE_EPHEMERAL_INTEGRATION_NOT_STAGING",
    "result": "failed",
    "started_at_utc": datetime.now(timezone.utc).isoformat(),
    "finished_at_utc": datetime.now(timezone.utc).isoformat(),
    "repository": os.environ.get("GITHUB_REPOSITORY", "local"),
    "source_sha": os.environ.get("DURABLE_SOURCE_SHA", "unknown"),
    "checkout_sha": os.environ.get("DURABLE_CHECKOUT_SHA", "unknown"),
    "pull_request_head_sha": os.environ.get("DURABLE_PR_HEAD_SHA") or None,
    "run_id": os.environ.get("DURABLE_RUN_ID", "local"),
    "run_attempt": os.environ.get("DURABLE_RUN_ATTEMPT", "1"),
    "failed_phase": phase,
    "exit_code": int(exit_status),
    "feature_gate_environment": "false",
    "aws_account_required": False,
    "aws_credentials_used": False,
    "test_suites": [],
    "commands": [],
    "failures": [{"type": "HostRunnerFailure", "phase": phase, "exit_code": int(exit_status)}],
    "not_proven": [
        "deployed staging or production topology",
        "AWS IAM, STS, KMS, S3, or cloud workload identity",
        "external operator approval or sign-off",
        "production readiness",
        "exactly-once delivery",
    ],
}
with open(path, "w", encoding="utf-8") as stream:
    json.dump(manifest, stream, indent=2, sort_keys=True)
    stream.write("\n")
PY
}

write_runner_failure() {
  local phase="$1"
  local exit_status="$2"
  python3 - "$EVIDENCE_DIR/runner-failure.json" "$phase" "$exit_status" <<'PY'
import json
import os
import sys
from datetime import datetime, timezone

path, phase, exit_status = sys.argv[1:]
record = {
    "recorded_at_utc": datetime.now(timezone.utc).isoformat(),
    "run_id": os.environ.get("DURABLE_RUN_ID", "local"),
    "run_attempt": os.environ.get("DURABLE_RUN_ATTEMPT", "1"),
    "source_sha": os.environ.get("DURABLE_SOURCE_SHA", "unknown"),
    "checkout_sha": os.environ.get("DURABLE_CHECKOUT_SHA", "unknown"),
    "failed_phase": phase,
    "exit_code": int(exit_status),
}
with open(path, "w", encoding="utf-8") as stream:
    json.dump(record, stream, indent=2, sort_keys=True)
    stream.write("\n")
PY
}

seal_evidence() {
  python3 - "$EVIDENCE_DIR" <<'PY'
import hashlib
import sys
from pathlib import Path

root = Path(sys.argv[1])
files = sorted(
    path for path in root.rglob("*")
    if path.is_file() and path.name != "SHA256SUMS"
)
lines = []
for path in files:
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    lines.append("{}  {}".format(digest, path.relative_to(root).as_posix()))
(root / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8")
PY
}

on_exit() {
  local exit_status=$?
  trap - EXIT
  cleanup

  if [[ ! -f "$EVIDENCE_DIR/manifest.json" ]]; then
    if [[ "$exit_status" -eq 0 ]]; then
      exit_status=1
    fi
    write_host_failure_manifest "$FAILED_PHASE" "$exit_status"
  fi
  if [[ "$exit_status" -ne 0 ]]; then
    write_runner_failure "$FAILED_PHASE" "$exit_status"
  fi
  if ! seal_evidence; then
    echo "Failed to seal the acceptance evidence bundle." >&2
    exit_status=1
  fi
  echo "Evidence directory: $EVIDENCE_DIR"
  echo "Evidence manifest: $EVIDENCE_DIR/manifest.json"
  echo "Evidence checksums: $EVIDENCE_DIR/SHA256SUMS"
  exit "$exit_status"
}

trap on_exit EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

FAILED_PHASE="pull"
"\${compose[@]}" pull postgres redis

image_id() {
  docker image inspect --format '{{.Id}}' "$1"
}

POSTGRES_IMAGE="postgres@sha256:f9cf3e1f0066f0eb0c48707d864f0ac5941e9ff454a072077d97a4d278d07d73"
REDIS_IMAGE="redis@sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe"

FAILED_PHASE="inspect_postgres_image"
POSTGRES_IMAGE_ID="$(image_id "$POSTGRES_IMAGE")"
[[ -n "$POSTGRES_IMAGE_ID" ]] || {
  echo "PostgreSQL image inspection returned an empty image ID." >&2
  exit 1
}
export DURABLE_POSTGRES_IMAGE_ID="$POSTGRES_IMAGE_ID"
export DURABLE_POSTGRES_IMAGE_DIGEST="$POSTGRES_IMAGE"

FAILED_PHASE="inspect_redis_image"
REDIS_IMAGE_ID="$(image_id "$REDIS_IMAGE")"
[[ -n "$REDIS_IMAGE_ID" ]] || {
  echo "Redis image inspection returned an empty image ID." >&2
  exit 1
}
export DURABLE_REDIS_IMAGE_ID="$REDIS_IMAGE_ID"
export DURABLE_REDIS_IMAGE_DIGEST="$REDIS_IMAGE"

FAILED_PHASE="build_acceptance_image"
"\${compose[@]}" build --pull acceptance
FAILED_PHASE="inspect_acceptance_image"
DURABLE_ACCEPTANCE_IMAGE_ID="$(image_id "$DURABLE_ACCEPTANCE_IMAGE")"
[[ -n "$DURABLE_ACCEPTANCE_IMAGE_ID" ]] || {
  echo "Acceptance image inspection returned an empty image ID." >&2
  exit 1
}
export DURABLE_ACCEPTANCE_IMAGE_ID

echo "Running AWS-free durable dispatch acceptance."
echo "Source SHA: $SOURCE_SHA"
echo "Evidence directory: $EVIDENCE_DIR"

FAILED_PHASE="compose_acceptance"
set +e
"\${compose[@]}" up --no-build --abort-on-container-exit --exit-code-from acceptance
status=$?
set -e
exit "$status"
