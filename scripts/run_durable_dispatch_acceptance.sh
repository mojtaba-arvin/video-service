#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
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

SOURCE_SHA="${DURABLE_SOURCE_SHA:-$(git rev-parse HEAD)}"
CHECKOUT_SHA="${GITHUB_SHA:-$SOURCE_SHA}"
PR_HEAD_SHA="${DURABLE_PR_HEAD_SHA:-}"
RUN_ID="${GITHUB_RUN_ID:-local-$(date -u +%Y%m%dT%H%M%SZ)}"
RUN_ATTEMPT="${GITHUB_RUN_ATTEMPT:-1}"
RUN_KEY="$(printf '%s-%s' "$RUN_ID" "$RUN_ATTEMPT" | tr -c 'A-Za-z0-9._-' '-')"
EVIDENCE_ROOT="$ROOT/artifacts/durable-dispatch"
PROJECT="video-durable-dispatch-$(id -u)-$$"
DURABLE_ACCEPTANCE_IMAGE="video-service-durable-dispatch-acceptance:$PROJECT"
DURABLE_ACCEPTANCE_IMAGE_PY312="video-service-durable-dispatch-acceptance-py312:$PROJECT"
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
export DURABLE_ACCEPTANCE_IMAGE_PY312

compose=(docker compose --project-directory "$ROOT" --project-name "$PROJECT" -f docker-compose.durable-dispatch.yml)

cleanup() {
  "${compose[@]}" down --volumes --remove-orphans >/dev/null 2>&1 || true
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
    "acceptance_scope": os.environ.get("DURABLE_ACCEPTANCE_SCOPE", "full"),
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

write_combined_manifest() {
  python3 - "$EVIDENCE_DIR/manifest.json" "$EVIDENCE_DIR/py39/manifest.json" "$EVIDENCE_DIR/py312/manifest.json" <<'PY'
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

output, py39_path, py312_path = sys.argv[1:]
lanes = {}
scopes = set()
failures = []
test_suites = []
commands = []
for name, filename in (("python-3.9", py39_path), ("python-3.12", py312_path)):
    path = Path(filename)
    if not path.is_file():
        lanes[name] = {"result": "not_run"}
        failures.append({"lane": name, "type": "MissingLaneManifest"})
        continue
    manifest = json.loads(path.read_text(encoding="utf-8"))
    scope = manifest.get("acceptance_scope", "unknown")
    scopes.add(scope)
    lanes[name] = {
      "acceptance_scope": scope,
        "result": manifest.get("result", "unknown"),
        "python": manifest.get("runtime", {}).get("python"),
        "acceptance_image_id": manifest.get("runtime", {}).get("acceptance_image_id"),
        "test_suites": len(manifest.get("test_suites", [])),
        "failed_suites": manifest.get("failed_suites", 0),
        "failed_commands": manifest.get("failed_commands", 0),
    }
    for suite in manifest.get("test_suites", []):
        test_suites.append(dict(suite, python_lane=name))
    for command in manifest.get("commands", []):
        commands.append(dict(command, python_lane=name))
    for failure in manifest.get("failures", []):
        failures.append(dict(failure, python_lane=name))
    if manifest.get("result") != "passed":
        failures.append({"lane": name, "type": "LaneAcceptanceFailed"})

passed = len(lanes) == 2 and len(scopes) == 1 and all(item.get("result") == "passed" for item in lanes.values())
combined = {
    "classification": "AWS_FREE_EPHEMERAL_INTEGRATION_NOT_STAGING",
    "result": "passed" if passed else "failed",
    "started_at_utc": datetime.now(timezone.utc).isoformat(),
    "finished_at_utc": datetime.now(timezone.utc).isoformat(),
    "repository": __import__("os").environ.get("GITHUB_REPOSITORY", "local"),
    "source_sha": __import__("os").environ.get("DURABLE_SOURCE_SHA", "unknown"),
    "checkout_sha": __import__("os").environ.get("DURABLE_CHECKOUT_SHA", "unknown"),
    "pull_request_head_sha": __import__("os").environ.get("DURABLE_PR_HEAD_SHA") or None,
    "run_id": __import__("os").environ.get("DURABLE_RUN_ID", "local"),
    "run_attempt": __import__("os").environ.get("DURABLE_RUN_ATTEMPT", "1"),
    "feature_gate_environment": "false",
    "acceptance_scope": next(iter(scopes)) if len(scopes) == 1 else "mixed" if scopes else "unknown",
    "aws_account_required": False,
    "aws_credentials_used": False,
    "python_lanes": lanes,
    "test_suites": test_suites,
    "commands": commands,
    "failed_suites": sum(1 for item in test_suites if item.get("result") != "passed"),
    "failed_commands": sum(1 for item in commands if item.get("result") != "passed"),
    "failures": failures,
    "not_proven": [
        "deployed staging or production topology",
        "AWS IAM, STS, KMS, S3, or cloud workload identity",
        "external operator approval or sign-off",
        "production readiness",
        "exactly-once delivery",
    ],
}
Path(output).write_text(json.dumps(combined, indent=2, sort_keys=True) + "\n", encoding="utf-8")
print(json.dumps({"result": combined["result"], "python_lanes": lanes}, sort_keys=True))
sys.exit(0 if passed else 1)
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
    "acceptance_scope": os.environ.get("DURABLE_ACCEPTANCE_SCOPE", "full"),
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
    if [[ -f "$EVIDENCE_DIR/py39/manifest.json" || -f "$EVIDENCE_DIR/py312/manifest.json" ]]; then
      write_combined_manifest || true
    else
      if [[ "$exit_status" -eq 0 ]]; then
        exit_status=1
      fi
      write_host_failure_manifest "$FAILED_PHASE" "$exit_status"
    fi
  fi
  if [[ ! -f "$EVIDENCE_DIR/manifest.json" ]]; then
    exit_status=1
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
"${compose[@]}" pull postgres redis postgres-py312 redis-py312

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

FAILED_PHASE="build_acceptance_images"
"${compose[@]}" --parallel 2 build --pull acceptance acceptance-py312

FAILED_PHASE="inspect_python39_acceptance_image"
PY39_ACCEPTANCE_IMAGE_ID="$(image_id "$DURABLE_ACCEPTANCE_IMAGE")"
[[ -n "$PY39_ACCEPTANCE_IMAGE_ID" ]] || {
  echo "Python 3.9 acceptance image inspection returned an empty image ID." >&2
  exit 1
}

FAILED_PHASE="inspect_python312_acceptance_image"
PY312_ACCEPTANCE_IMAGE_ID="$(image_id "$DURABLE_ACCEPTANCE_IMAGE_PY312")"
[[ -n "$PY312_ACCEPTANCE_IMAGE_ID" ]] || {
  echo "Python 3.12 acceptance image inspection returned an empty image ID." >&2
  exit 1
}

mkdir -p "$EVIDENCE_DIR/py39" "$EVIDENCE_DIR/py312"
echo "Running AWS-free durable dispatch acceptance on Python 3.9 and 3.12."
echo "Source SHA: $SOURCE_SHA"
echo "Evidence directory: $EVIDENCE_DIR"

FAILED_PHASE="start_isolated_runtime_dependencies"
"${compose[@]}" up -d --wait postgres redis postgres-py312 redis-py312

mkdir -p "$EVIDENCE_DIR/py39" "$EVIDENCE_DIR/py312"
echo "Starting isolated Python 3.9 and Python 3.12 acceptance lanes concurrently."

FAILED_PHASE="python39_acceptance"
DURABLE_EVIDENCE_DIR="$EVIDENCE_DIR/py39" \
DURABLE_ACCEPTANCE_IMAGE_ID="$PY39_ACCEPTANCE_IMAGE_ID" \
  "${compose[@]}" run --rm --no-deps acceptance >"$EVIDENCE_DIR/py39/compose.log" 2>&1 &
PY39_PID=$!

FAILED_PHASE="python312_acceptance"
DURABLE_EVIDENCE_DIR="$EVIDENCE_DIR/py312" \
DURABLE_ACCEPTANCE_IMAGE_ID="$PY312_ACCEPTANCE_IMAGE_ID" \
  "${compose[@]}" run --rm --no-deps acceptance-py312 >"$EVIDENCE_DIR/py312/compose.log" 2>&1 &
PY312_PID=$!

set +e
wait "$PY39_PID"
PY39_STATUS=$?
wait "$PY312_PID"
PY312_STATUS=$?
set -e

if [[ "$PY39_STATUS" -ne 0 || "$PY312_STATUS" -ne 0 ]]; then
  echo "Python 3.9 acceptance exit code: $PY39_STATUS"
  echo "Python 3.12 acceptance exit code: $PY312_STATUS"
  echo "Python 3.9 log: $EVIDENCE_DIR/py39/compose.log"
  echo "Python 3.12 log: $EVIDENCE_DIR/py312/compose.log"
  tail -n 100 "$EVIDENCE_DIR/py39/compose.log" || true
  tail -n 100 "$EVIDENCE_DIR/py312/compose.log" || true
  exit 1
fi

echo "Python 3.9 and Python 3.12 acceptance lanes passed."
echo "Python 3.9 log: $EVIDENCE_DIR/py39/compose.log"
echo "Python 3.12 log: $EVIDENCE_DIR/py312/compose.log"

FAILED_PHASE="aggregate_python_lane_evidence"
write_combined_manifest
