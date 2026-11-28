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
EVIDENCE_DIR="$ROOT/artifacts/durable-dispatch/$RUN_KEY"
PROJECT="video-durable-dispatch-$(id -u)-$$"

mkdir -p "$EVIDENCE_DIR"
export DURABLE_SOURCE_SHA="$SOURCE_SHA"
export DURABLE_CHECKOUT_SHA="$CHECKOUT_SHA"
export DURABLE_PR_HEAD_SHA="$PR_HEAD_SHA"
export DURABLE_RUN_ID="$RUN_ID"
export DURABLE_RUN_ATTEMPT="$RUN_ATTEMPT"
export DURABLE_EVIDENCE_DIR="$EVIDENCE_DIR"

compose=(docker compose --project-directory "$ROOT" --project-name "$PROJECT" -f docker-compose.durable-dispatch.yml)

cleanup() {
  "${compose[@]}" down --volumes --remove-orphans >/dev/null 2>&1 || true
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

"${compose[@]}" pull postgres redis

image_id() {
  docker image inspect --format '{{.Id}}' "$1"
}
POSTGRES_IMAGE="postgres@sha256:f9cf3e1f0066f0eb0c48707d864f0ac5941e9ff454a072077d97a4d278d07d73"
REDIS_IMAGE="redis@sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe"
export DURABLE_POSTGRES_IMAGE_ID="$(image_id "$POSTGRES_IMAGE")"
export DURABLE_POSTGRES_IMAGE_DIGEST="$POSTGRES_IMAGE"
export DURABLE_REDIS_IMAGE_ID="$(image_id "$REDIS_IMAGE")"
export DURABLE_REDIS_IMAGE_DIGEST="$REDIS_IMAGE"

"${compose[@]}" build --pull acceptance
export DURABLE_ACCEPTANCE_IMAGE_ID="$(image_id video-service-durable-dispatch-acceptance:local)"

echo "Running AWS-free durable dispatch acceptance."
echo "Source SHA: $SOURCE_SHA"
echo "Evidence directory: $EVIDENCE_DIR"

set +e
"${compose[@]}" up --no-build --abort-on-container-exit --exit-code-from acceptance
status=$?
set -e

if [[ -f "$EVIDENCE_DIR/manifest.json" ]]; then
  echo "Evidence manifest: $EVIDENCE_DIR/manifest.json"
  if command -v sha256sum >/dev/null 2>&1; then
    (cd "$EVIDENCE_DIR" && find . -type f ! -name SHA256SUMS -print0 | xargs -0 sha256sum > SHA256SUMS)
  elif command -v shasum >/dev/null 2>&1; then
    (cd "$EVIDENCE_DIR" && find . -type f ! -name SHA256SUMS -print0 | xargs -0 shasum -a 256 > SHA256SUMS)
  else
    echo "sha256sum or shasum is required to seal the evidence bundle." >&2
    status=1
  fi
else
  echo "Acceptance container did not produce an evidence manifest." >&2
  status=1
fi

exit "$status"
