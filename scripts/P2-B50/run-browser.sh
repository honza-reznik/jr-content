#!/bin/sh
# Spustit po rozběhnutí jrc-p2b50 a aktualizaci svazku editoru i převodu textů.
set -eu
[ "${JRC_PROJECT:-}" = jrc-p2b50 ] || { echo 'Vyžadován JRC_PROJECT=jrc-p2b50' >&2; exit 2; }
cd "$(dirname "$0")/../.."
fixture_dir=$(mktemp -d)
trap 'rm -rf "$fixture_dir"' EXIT
trap 'exit 1' HUP INT TERM
umask 077

docker compose --project-name "$JRC_PROJECT" --env-file .env exec -T -e JRC_FF_SYNC_EMAIL= jrc-bb-web \
  timeout -k 5s 40s python manage.py shell < scripts/P2-B50/seed.py > "$fixture_dir/seed.log"
tail -n 1 "$fixture_dir/seed.log" > "$fixture_dir/fixture.json"

mkdir -p ops/screenshoty/kolo4/P2-B50
timeout -k 10s 520s docker run --rm --name jrc-p2b50-browser --pull never --network jrc-p2b50_internal \
  --memory=2g --memory-swap=2g --cpus=2 --pids-limit=256 --shm-size=256m \
  --user "$(id -u):$(id -g)" --init --env LANG=C.UTF-8 \
  --volume "$PWD:/workspace:ro" --volume "$fixture_dir:/fixture:ro" \
  --volume "$PWD/ops/screenshoty/kolo4/P2-B50:/shots" --workdir /workspace \
  jrc-dev:jrc-p2b50 timeout -k 5s 510s node --max-old-space-size=2048 scripts/P2-B50/browser.cjs
