#!/bin/sh
set -eu

: "${POSTGRES_SEEDS:?POSTGRES_SEEDS is required}"
: "${POSTGRES_USER:?POSTGRES_USER is required}"
: "${POSTGRES_PWD:?POSTGRES_PWD is required}"
DB_PORT="${DB_PORT:-5432}"
export SQL_PASSWORD="$POSTGRES_PWD"

# The official admin-tools image includes netcat and temporal-sql-tool.
nc -z -w 10 "$POSTGRES_SEEDS" "$DB_PORT"

for database in temporal temporal_visibility; do
  # setup-schema may report that the schema already exists on a persistent
  # local volume. update-schema below is authoritative and fails on corruption.
  temporal-sql-tool --plugin postgres12 --ep "$POSTGRES_SEEDS" \
    -u "$POSTGRES_USER" -p "$DB_PORT" --db "$database" setup-schema -v 0.0 || true

  if [ "$database" = "temporal" ]; then
    schema_dir="/etc/temporal/schema/postgresql/v12/temporal/versioned"
  else
    schema_dir="/etc/temporal/schema/postgresql/v12/visibility/versioned"
  fi
  temporal-sql-tool --plugin postgres12 --ep "$POSTGRES_SEEDS" \
    -u "$POSTGRES_USER" -p "$DB_PORT" --db "$database" \
    update-schema -d "$schema_dir"
done
