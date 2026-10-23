#!/bin/sh
set -e

# Optionally apply migrations on start-up (convenient for single-instance deployments).
# With several replicas, run `python manage.py migrate` once as a release step instead.
if [ "${DJANGO_MIGRATE_ON_START:-false}" = "true" ]; then
    python manage.py migrate --noinput
fi

exec "$@"
