#!/bin/sh
set -eu

COMPOSE_FILE="${TEMPORAL_COMPOSE_FILE:-compose.temporal.yaml}"
PROJECT="${COMPOSE_PROJECT_NAME:-}"
BACKUP_DIR="${TEMPORAL_BACKUP_DIR:?TEMPORAL_BACKUP_DIR is required}"

if [ "$COMPOSE_FILE" != "compose.temporal.yaml" ]; then
  echo "Refusing restore with an unapproved Compose file: $COMPOSE_FILE" >&2
  exit 1
fi
if [ "${TEMPORAL_ENVIRONMENT:-}" != "ci" ] && [ "${TEMPORAL_ENVIRONMENT:-}" != "local" ]; then
  echo "Restore is allowed only for explicitly named local/CI environments." >&2
  exit 1
fi
if [ "${TEMPORAL_ALLOW_DESTRUCTIVE_RESTORE:-0}" != "1" ]; then
  echo "Set TEMPORAL_ALLOW_DESTRUCTIVE_RESTORE=1 to confirm destructive restore." >&2
  exit 1
fi
case "$PROJECT" in
  video-service-temporal-ci|video-service-temporal-local|video-service-temporal-local-test) ;;
  *) echo "Refusing restore for unexpected Compose project: $PROJECT" >&2; exit 1 ;;
esac
if [ ! -f "$BACKUP_DIR/SHA256SUMS" ]; then
  echo "Backup checksum manifest is missing." >&2
  exit 1
fi
for database in temporal temporal_visibility; do
  if [ ! -s "$BACKUP_DIR/$database.dump" ]; then
    echo "Backup for $database is missing or empty." >&2
    exit 1
  fi
  if ! grep -Eq "^[0-9a-f]{64}  $database.dump$" "$BACKUP_DIR/SHA256SUMS"; then
    echo "Backup checksum manifest does not cover $database.dump." >&2
    exit 1
  fi
done
(
  cd "$BACKUP_DIR"
  sha256sum -c SHA256SUMS
)

compose() {
  docker compose --project-name "$PROJECT" --file "$COMPOSE_FILE" "$@"
}

compose stop temporal
for database in temporal_visibility temporal; do
  compose exec -T temporal-db sh -ec '
    export PGPASSWORD="$POSTGRES_PASSWORD"
    dropdb -h 127.0.0.1 -U "$POSTGRES_USER" --if-exists "$1"
    createdb -h 127.0.0.1 -U "$POSTGRES_USER" "$1"
    pg_restore -h 127.0.0.1 -U "$POSTGRES_USER" --no-owner --exit-on-error --dbname="$1"
  ' sh "$database" < "$BACKUP_DIR/$database.dump"
done

compose start temporal
echo "Temporal databases restored from: $BACKUP_DIR"
