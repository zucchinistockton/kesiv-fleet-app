#!/bin/bash
# migrate.sh <database>: bring its tables to the version of this release.
# Runs as the postgres system user, who may act as the schema owner; the app itself cannot.
set -euo pipefail
cd "$(dirname "$0")/.."
runuser -u postgres -- env FLEET_MIGRATE_DATABASE_URL="postgresql+asyncpg://postgres@/$1?host=/var/run/postgresql" \
  venv/bin/alembic upgrade head
