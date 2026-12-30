#!/bin/sh
set -eu
umask 077

COMPOSE_FILE="${TEMPORAL_COMPOSE_FILE:-compose.temporal.yaml}"
PROJECT="${COMPOSE_PROJECT_NAME:-video-service-temporal-local}"
BACKUP_DIR="${TEMPORAL_BACKUP_DIR:?TEMPORAL_BACKUP_DIR is required}"
LEAVE_STOPPED="${TEMPORAL_BACKUP_LEAVE_STOPPED:-0}"
STAGING_DIR=""
SERVER_MAY_BE_STOPPED=0
TEMPORAL_WAS_RUNNING=0

if [ "$COMPOSE_FILE" != "compose.temporal.yaml" ]; then
  echo "Refusing backup with an unapproved Compose file: $COMPOSE_FILE" >&2
  exit 1
fi
case "$PROJECT" in
  video-service-temporal-ci|video-service-temporal-local|video-service-temporal-local-test) ;;
  *) echo "Refusing backup for unexpected Compose project: $PROJECT" >&2; exit 1 ;;
esac
if [ "$LEAVE_STOPPED" != "0" ] && [ "$LEAVE_STOPPED" != "1" ]; then
  echo "TEMPORAL_BACKUP_LEAVE_STOPPED must be 0 or 1." >&2
  exit 1
fi
if [ "${TEMPORAL_STOP_SERVER_FOR_BACKUP:-0}" != "1" ]; then
  echo "Set TEMPORAL_STOP_SERVER_FOR_BACKUP=1 to take a consistent offline backup." >&2
  exit 1
fi

compose() {
  docker compose --project-name "$PROJECT" --file "$COMPOSE_FILE" "$@"
}

cleanup() {
  status=$?
  trap - EXIT HUP INT TERM
  if [ -n "$STAGING_DIR" ] && [ -d "$STAGING_DIR" ]; then
    rm -rf "$STAGING_DIR"
  fi
  if [ "$SERVER_MAY_BE_STOPPED" = "1" ] && [ "$TEMPORAL_WAS_RUNNING" = "1" ] && [ "$LEAVE_STOPPED" != "1" ]; then
    compose start temporal >/dev/null 2>&1 || status=1
  fi
  exit "$status"
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

if compose ps --status running --services | grep -qx temporal; then
  TEMPORAL_WAS_RUNNING=1
fi

BACKUP_PARENT=$(dirname "$BACKUP_DIR")
mkdir -p "$BACKUP_PARENT"
if [ -e "$BACKUP_DIR" ]; then
  if [ ! -d "$BACKUP_DIR" ] || [ -n "$(ls -A "$BACKUP_DIR")" ]; then
    echo "Backup destination already exists and is not empty; refusing to overwrite: $BACKUP_DIR" >&2
    exit 1
  fi
  rmdir "$BACKUP_DIR"
fi
STAGING_DIR=$(mktemp -d "${BACKUP_DIR}.staging.XXXXXX")

SERVER_MAY_BE_STOPPED=1
compose stop temporal

for database in temporal temporal_visibility; do
  compose exec -T temporal-db sh -ec '
    export PGPASSWORD="$POSTGRES_PASSWORD"
    pg_dump -h 127.0.0.1 -U "$POSTGRES_USER" --format=custom --no-owner "$1"
  ' sh "$database" > "$STAGING_DIR/$database.dump"
  if [ ! -s "$STAGING_DIR/$database.dump" ]; then
    echo "Backup dump for $database is empty." >&2
    exit 1
  fi
done

images=$(compose config --format json | python3 -c '
import json
import sys
services = json.load(sys.stdin)["services"]
for name in ("temporal", "temporal-schema", "temporal-db"):
    image = services.get(name, {}).get("image")
    if not isinstance(image, str) or not image:
        raise SystemExit("missing resolved image for Compose service " + name)
    print(image)
')
TEMPORAL_SERVER_IMAGE=$(printf '%s\n' "$images" | sed -n '1p')
TEMPORAL_ADMIN_TOOLS_IMAGE=$(printf '%s\n' "$images" | sed -n '2p')
POSTGRES_IMAGE=$(printf '%s\n' "$images" | sed -n '3p')

{
  printf 'temporal_server_image=%s\n' "$TEMPORAL_SERVER_IMAGE"
  printf 'temporal_admin_tools_image=%s\n' "$TEMPORAL_ADMIN_TOOLS_IMAGE"
  printf 'postgres_image=%s\n' "$POSTGRES_IMAGE"
  printf 'history_shards=%s\n' "${TEMPORAL_NUM_HISTORY_SHARDS:-512}"
  date -u '+backup_created_utc=%Y-%m-%dT%H:%M:%SZ'
} > "$STAGING_DIR/metadata.txt"

(
  cd "$STAGING_DIR"
  sha256sum temporal.dump temporal_visibility.dump metadata.txt > SHA256SUMS
  sha256sum -c SHA256SUMS
)

if [ -e "$BACKUP_DIR" ]; then
  echo "Backup destination appeared during backup; refusing to replace it: $BACKUP_DIR" >&2
  exit 1
fi
mv "$STAGING_DIR" "$BACKUP_DIR"
STAGING_DIR=""
echo "Temporal offline backup completed: $BACKUP_DIR"
