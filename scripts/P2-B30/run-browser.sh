#!/bin/sh
# P2-B30: živý průchod jen ve vlastním projektu jrc-p2b30 (bez sestavení a stahování); Chromium z obrazu jrc-dev.
# Použití: JRC_PROJECT=jrc-p2b30 scripts/P2-B30/run-browser.sh <složka s creds.json a fixture.json>
# creds.json (vymyšlené účty, náhodná hesla) leží mimo Git; skript ho jen čte.
set -eu
[ "${JRC_PROJECT:-}" = jrc-p2b30 ] || { echo 'Vyžadován JRC_PROJECT=jrc-p2b30' >&2; exit 2; }
live=$1
cd "$(dirname "$0")/../.."
trap 'docker rm -f jrc-p2b30-browser >/dev/null 2>&1 || true' EXIT HUP INT TERM
timeout --signal=TERM --kill-after=10s 600s docker run --rm --name jrc-p2b30-browser --pull never \
  --network host --memory=3g --memory-swap=3g --cpus=2 --pids-limit=256 --shm-size=256m \
  --user "$(id -u):$(id -g)" --env JRC_PROJECT=jrc-p2b30 \
  --volume "$PWD:/workspace" --volume "$live:/live:ro" --workdir /workspace jrc-dev:jrc-p2b30 \
  timeout --signal=TERM --kill-after=5s 580s node --max-old-space-size=2048 scripts/P2-B30/browser.cjs
