#!/bin/sh
set -eu

COMPOSE_FILE="${TEMPORAL_COMPOSE_FILE:-compose.temporal.yaml}"
PROJECT="${COMPOSE_PROJECT_NAME:-}"
BACKUP_DIR="${TEMPORAL_BACKUP_DIR:?A verified backup is required before schema upgrade.}"
if [ "$COMPOSE_FILE" != "compose.temporal.yaml" ]; then
  echo "Refusing schema upgrade with an unapproved Compose file." >&2
  exit 1
fi
case "$PROJECT" in
  video-service-temporal-ci|video-service-temporal-local|video-service-temporal-local-test) ;;
  *) echo "Refusing schema upgrade for unexpected Compose project: $PROJECT" >&2; exit 1 ;;
esac
if [ "${TEMPORAL_SCHEMA_UPGRADE_APPROVED:-0}" != "1" ]; then
  echo "Set TEMPORAL_SCHEMA_UPGRADE_APPROVED=1 after reviewing the target version." >&2
  exit 1
fi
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

# Update only the temporal-schema image to the target admin-tools version
# before running this script. Keep the server stopped until its image is
# updated to the same target version.
compose stop temporal
compose run --rm --no-deps --entrypoint /bin/sh temporal-schema -ec '
  export SQL_PASSWORD="$POSTGRES_PWD"
  temporal-sql-tool --plugin postgres12 --ep "$POSTGRES_SEEDS" \
    -u "$POSTGRES_USER" -p "$DB_PORT" --db temporal \
    update-schema -d /etc/temporal/schema/postgresql/v12/temporal/versioned
  temporal-sql-tool --plugin postgres12 --ep "$POSTGRES_SEEDS" \
    -u "$POSTGRES_USER" -p "$DB_PORT" --db temporal_visibility \
    update-schema -d /etc/temporal/schema/postgresql/v12/visibility/versioned
'
echo "Schema updated. Keep Temporal stopped until the server image matches the admin-tools version."
