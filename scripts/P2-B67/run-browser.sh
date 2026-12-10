#!/bin/sh
# Run after starting jrc-proxy in the block project.
set -eu
[ "${JRC_PROJECT:-}" = jrc-p2b67 ] || { echo 'Set JRC_PROJECT=jrc-p2b67' >&2; exit 2; }
cd "$(dirname "$0")/../.."
umask 077
fixture_dir=$(mktemp -d)
trap 'rm -f "$fixture_dir/seed.log" "$fixture_dir/fixture.json"; rmdir "$fixture_dir"' EXIT

docker compose --project-name "$JRC_PROJECT" --env-file .env exec -T jrc-bb-web \
    timeout 45s python manage.py shell < scripts/P2-B67/seed.py > "$fixture_dir/seed.log"
tail -n 1 "$fixture_dir/seed.log" > "$fixture_dir/fixture.json"

shots="$PWD/ops/screenshoty/kolo6/P2-B67"
mkdir -p "$shots"
docker run --rm --name jrc-p2b67-browser --network jrc-p2b67_internal --pull never \
    --memory 3g --shm-size 256m --user "$(id -u):$(id -g)" --init \
    -v "$PWD:/workspace:ro" -v "$fixture_dir:/fixture:ro" -v "$shots:/shots" -w /workspace \
    jrc-dev:jrc-p2b67 timeout 220s node --max-old-space-size=2048 scripts/P2-B67/browser.cjs /fixture/fixture.json
