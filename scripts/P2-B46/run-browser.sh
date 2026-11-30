#!/bin/sh
# P2-B46: spuštěný jrc-p2b46 s vlastními testovacími daty a místním obrazem jrc-dev.
# Použití: JRC_PROJECT=jrc-p2b46 sh scripts/P2-B46/run-browser.sh
set -eu
[ "${JRC_PROJECT:-}" = jrc-p2b46 ] || { echo 'Vyžadován JRC_PROJECT=jrc-p2b46' >&2; exit 2; }
cd "$(dirname "$0")/../.."
fixture_dir=$(mktemp -d)
trap 'rm -rf "$fixture_dir"' EXIT
trap 'exit 1' HUP INT TERM

docker compose --project-name jrc-p2b46 --env-file .env -f docker-compose.yml exec -T jrc-bb-web \
  timeout --kill-after=5s 40s python manage.py shell < scripts/P2-B46/seed.py > "$fixture_dir/seed.log"
tail -n 1 "$fixture_dir/seed.log" > "$fixture_dir/fixture.json"

timeout --kill-after=10s 530s docker run --rm --pull never --network host \
  --memory=3g --memory-swap=3g --cpus=2 --pids-limit=256 --shm-size=256m \
  --user "$(id -u):$(id -g)" --env LANG=C.UTF-8 \
  --volume "$PWD:/workspace" --volume "$fixture_dir:/fixture" --workdir /workspace \
  jrc-dev:jrc-p2b46 timeout --kill-after=5s 520s node --max-old-space-size=2048 \
  scripts/P2-B46/browser.cjs /fixture/fixture.json
