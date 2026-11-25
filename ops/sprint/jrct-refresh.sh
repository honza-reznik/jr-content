#!/usr/bin/env bash
# jrct-refresh.sh: přepne testovací kopii jrc-t na aktuální main (obrazy :jrc → :jrc-t, checkout, up, statické soubory, restart).
# Postup z KB vyvoj/testy/prostredi-jrc-t.md (7. 11. a 14. 11.). Data jrc-t zůstávají, nic se nestahuje ani nesestavuje.
set -euo pipefail
T=/home/honza/jr-content-wt/TEST
for i in $(docker images --format '{{.Repository}}:{{.Tag}}' | grep -E '^jrc-[a-z0-9-]+:jrc$'); do docker tag "$i" "${i%:jrc}:jrc-t"; done
git -C "$T" checkout -q --detach main
cd "$T"
JRC_PROJECT=jrc-t docker compose --project-name jrc-t --file docker-compose.yml --env-file .env up --detach --no-build --pull never --wait --wait-timeout 300 2>&1 | tail -2
docker run --rm --network none --pull never --user 1000:1000 --volume "$T/brightbean:/source" jrc-bb:jrc-t sh -c \
  'mkdir -p /source/theme/static/css/dist /source/apps/jrc_texts/static/jrc_texts/dist && cp /app/theme/static/css/dist/styles.css /source/theme/static/css/dist/styles.css && cp /opt/jrc-texts/script.js /source/apps/jrc_texts/static/jrc_texts/dist/script.js'
rm -rf "$T/brightbean/staticfiles"
docker restart jrc-t-jrc-bb-web-1 jrc-t-jrc-bb-worker-1 >/dev/null; sleep 25
for u in /jrc/accounts/login/ /jrc/static/jrc_video/upload.js; do echo "$u $(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:13603$u)"; done
echo "jrc-t = $(git -C "$T" rev-parse --short HEAD)"
