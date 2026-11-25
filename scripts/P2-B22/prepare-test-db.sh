#!/bin/sh
# A fresh schema with migration data, reused only as a template for empty per-batch databases.
set -eu
[ "${JRC_PROJECT:-}" = jrc-p2b22 ] || exit 2
cd "$(dirname "$0")/../.."
if docker compose --project-name jrc-p2b22 --env-file .env exec -T jrc-postgres sh -ec \
  'test "$(psql -U "$POSTGRES_USER" -d postgres -Atc "select count(*) from pg_database where datname='"'"'brightbean_p2b22_template'"'"'")" = 1'; then
  exit 0
fi
docker compose --project-name jrc-p2b22 --env-file .env exec -T jrc-postgres sh -ec \
  'createdb -U "$POSTGRES_USER" -T template0 brightbean_p2b22_template'
docker compose --project-name jrc-p2b22 --env-file .env exec -T \
  -e PYTHONPATH=/jrc-scripts/P2-B22 -e JRC_BB_TEST_BATCH=template \
  jrc-bb-web timeout 580s python manage.py migrate --settings=batch_settings --noinput --verbosity 0
