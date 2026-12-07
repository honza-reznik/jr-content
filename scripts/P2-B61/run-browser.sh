#!/bin/sh
# Run after starting jrc-proxy in the block's project with no build or pull.
set -eu
[ "${JRC_PROJECT:-}" = jrc-p2b61 ] || { echo 'Set JRC_PROJECT=jrc-p2b61' >&2; exit 2; }
cd "$(dirname "$0")/../.."
umask 077
fixture_dir=$(mktemp -d)
trap 'for file in "$fixture_dir/seed.log" "$fixture_dir/fixture.json"; do [ ! -f "$file" ] || unlink "$file"; done; rmdir "$fixture_dir"' EXIT

docker compose --project-name "$JRC_PROJECT" --env-file .env exec -T jrc-bb-web \
  timeout 40s python manage.py shell < scripts/P2-B61/seed.py > "$fixture_dir/seed.log"
tail -n 1 "$fixture_dir/seed.log" > "$fixture_dir/fixture.json"

mkdir -p ops/screenshoty/kolo5/P2-B61
docker run --rm --name jrc-p2b61-review-browser --pull never --network jrc-p2b61_internal \
  --memory 3g --shm-size 256m --user "$(id -u):$(id -g)" --init -e B61_SHOTS=/shots \
  -v "$PWD:/workspace:ro" -v "$fixture_dir:/fixture:ro" \
  -v "$PWD/ops/screenshoty/kolo5/P2-B61:/shots" -w /workspace \
  jrc-dev:jrc-p2b61 timeout 140s node --max-old-space-size=2048 scripts/P2-B61/browser.cjs /fixture/fixture.json
