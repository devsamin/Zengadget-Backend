#!/bin/sh
set -e

# Optionally apply migrations on start-up (convenient for single-instance deployments).
# With several replicas, run `python manage.py migrate` once as a release step instead.
if [ "${DJANGO_MIGRATE_ON_START:-false}" = "true" ]; then
    # Neon recommends its direct (non "-pooler") address for migrations; optional.
    DATABASE_URL="${MIGRATION_DATABASE_URL:-$DATABASE_URL}" python manage.py migrate --noinput
fi

exec "$@"
