#!/bin/sh
set -eu
umask 077

COMPOSE_FILE="${TEMPORAL_COMPOSE_FILE:-compose.temporal.yaml}"
PROJECT="${COMPOSE_PROJECT_NAME:-video-service-temporal-local}"
BACKUP_DIR="${TEMPORAL_BACKUP_DIR:?TEMPORAL_BACKUP_DIR is required}"

if [ "$COMPOSE_FILE" != "compose.temporal.yaml" ]; then
  echo "Refusing backup with an unapproved Compose file: $COMPOSE_FILE" >&2
  exit 1
fi
case "$PROJECT" in
  video-service-temporal-ci|video-service-temporal-local|video-service-temporal-local-test) ;;
  *) echo "Refusing backup for unexpected Compose project: $PROJECT" >&2; exit 1 ;;
esac
if [ "${TEMPORAL_STOP_SERVER_FOR_BACKUP:-0}" != "1" ]; then
  echo "Set TEMPORAL_STOP_SERVER_FOR_BACKUP=1 to take a consistent offline backup." >&2
  exit 1
fi

compose() {
  docker compose --project-name "$PROJECT" --file "$COMPOSE_FILE" "$@"
}

mkdir -p "$BACKUP_DIR"
compose stop temporal
restart_temporal() {
  compose start temporal >/dev/null 2>&1 || true
}
trap restart_temporal EXIT HUP INT TERM

for database in temporal temporal_visibility; do
  compose exec -T temporal-db sh -ec '
    export PGPASSWORD="$POSTGRES_PASSWORD"
    pg_dump -h 127.0.0.1 -U "$POSTGRES_USER" --format=custom --no-owner "$1"
  ' sh "$database" > "$BACKUP_DIR/$database.dump"
done

{
  printf 'temporal_server_image=temporalio/server:1.33.0\n'
  printf 'temporal_admin_tools_image=temporalio/admin-tools:1.33.0\n'
  printf 'postgres_image=postgres:16.16-alpine3.25\n'
  printf 'history_shards=%s\n' "${TEMPORAL_NUM_HISTORY_SHARDS:-512}"
  date -u '+backup_created_utc=%Y-%m-%dT%H:%M:%SZ'
} > "$BACKUP_DIR/metadata.txt"

(
  cd "$BACKUP_DIR"
  sha256sum temporal.dump temporal_visibility.dump metadata.txt > SHA256SUMS
)

compose start temporal
trap - EXIT HUP INT TERM
echo "Temporal offline backup completed: $BACKUP_DIR"
