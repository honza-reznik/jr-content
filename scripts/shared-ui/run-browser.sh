#!/bin/sh
# Repeatable shared-control regression test. Use an isolated, already prepared Docker project.
# Optional JRC_UI_FIXTURE: JSON with synthetic login and workspace routes for a live app pass.
set -eu
case "${JRC_PROJECT:-}" in jrc-?*) ;; *) echo 'Use JRC_PROJECT=jrc-<test project>, never jrc.' >&2; exit 2 ;; esac
cd "$(dirname "$0")/../.."
container_name="$JRC_PROJECT-ui-browser"
trap 'docker rm -f "$container_name" >/dev/null 2>&1 || true' EXIT HUP INT TERM
timeout --signal=TERM --kill-after=5s 590s docker run --rm --name "$container_name" --pull never \
  --network "${JRC_PROJECT}_internal" --memory=2g --memory-swap=2g --cpus=2 --pids-limit=256 --shm-size=256m \
  --user "$(id -u):$(id -g)" --env LANG=C.UTF-8 --env LC_ALL=C.UTF-8 \
  --env "JRC_UI_PORT=${JRC_UI_PORT:-13922}" --env "JRC_UI_FIXTURE=${JRC_UI_FIXTURE:-}" --env "JRC_UI_SCREENSHOTS=${JRC_UI_SCREENSHOTS:-ops/screenshoty/shared-ui}" \
  --volume "$PWD:/workspace" --workdir /workspace "jrc-dev:$JRC_PROJECT" \
  timeout --signal=TERM --kill-after=5s 580s node --max-old-space-size=2048 scripts/shared-ui/browser.cjs
