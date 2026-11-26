#!/bin/sh
# P2-B23: trvalý test nástěnky v Chromiu. Jen v připraveném ověřovacím Docker projektu jrc-<blok> (nikdy jrc, jrc-t).
# Použití:  JRC_PROJECT=jrc-<blok> [BOARD_PORT=<APP port>] [BOARD_MODE=before|after] sh scripts/board/run-browser.sh
# Nejdřív vytvoří vymyšlená data (scripts/board/seed.py), pak spustí scripts/board/browser.cjs s limity paměti a času.
set -eu
case "${JRC_PROJECT:-}" in jrc-t|jrc) echo 'Use JRC_PROJECT=jrc-<test project>, never jrc or jrc-t.' >&2; exit 2 ;; jrc-?*) ;; *) echo 'Use JRC_PROJECT=jrc-<test project>.' >&2; exit 2 ;; esac
cd "$(dirname "$0")/../.."
port=${BOARD_PORT:-$(sed -n 's/^JRC_APP_PORT=//p' .env | head -n 1)}
shots=${BOARD_SCREENSHOTS:-ops/screenshoty/board}
mkdir -p .cache "$shots"
fixture=.cache/board-fixture.log
# BOARD_MODE=before measures an older checkout on the data seeded last (its code may not run seed.py).
if [ "${BOARD_MODE:-after}" != before ] || [ ! -s "$fixture" ]; then
  docker exec -i -e JRC_BOARD_PROJECT="$JRC_PROJECT" "$JRC_PROJECT-jrc-bb-web-1" timeout 120s python manage.py shell < scripts/board/seed.py > "$fixture"
fi
container_name="$JRC_PROJECT-board-browser"
trap 'docker rm -f "$container_name" >/dev/null 2>&1 || true' EXIT HUP INT TERM
timeout --signal=TERM --kill-after=5s 590s docker run --rm --name "$container_name" --pull never \
  --network "${JRC_PROJECT}_internal" --memory=2g --memory-swap=2g --cpus=2 --pids-limit=256 --shm-size=256m \
  --user "$(id -u):$(id -g)" --env LANG=C.UTF-8 --env LC_ALL=C.UTF-8 \
  --env BOARD_FIXTURE="$fixture" --env BOARD_PORT="$port" --env BOARD_MODE="${BOARD_MODE:-after}" --env BOARD_SCREENSHOTS="$shots" \
  --volume "$PWD:/workspace" --workdir /workspace "jrc-dev:$JRC_PROJECT" \
  timeout --signal=TERM --kill-after=5s 580s node --max-old-space-size=2048 scripts/board/browser.cjs
