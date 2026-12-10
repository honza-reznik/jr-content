#!/bin/sh
# Run after starting jrc-bb-web, jrc-redis and jrc-proxy in the block project.
set -eu
[ "${JRC_PROJECT:-}" = jrc-p2b68 ] || { echo 'Set JRC_PROJECT=jrc-p2b68' >&2; exit 2; }
cd "$(dirname "$0")/../.."
umask 077
fixture_dir=$(mktemp -d)
trap 'rm -f "$fixture_dir/seed.log" "$fixture_dir/fixture.json"; rmdir "$fixture_dir"' EXIT

docker compose --project-name "$JRC_PROJECT" --env-file .env exec -T jrc-bb-web \
    timeout 40s python manage.py shell < scripts/P2-B68/seed.py > "$fixture_dir/seed.log"
tail -n 1 "$fixture_dir/seed.log" > "$fixture_dir/fixture.json"

mkdir -p ops/screenshoty/kolo6/P2-B68
docker run --rm --name jrc-p2b68-regression-browser --pull never --network jrc-p2b68_internal \
    --memory 3g --shm-size 256m --user "$(id -u):$(id -g)" --init -e B68_SHOTS=/shots \
    -v "$PWD:/workspace:ro" -v "$fixture_dir:/fixture:ro" \
    -v "$PWD/ops/screenshoty/kolo6/P2-B68:/shots" -w /workspace \
    jrc-dev:jrc-p2b68 timeout 180s node --max-old-space-size=2048 scripts/P2-B68/browser.cjs /fixture/fixture.json
