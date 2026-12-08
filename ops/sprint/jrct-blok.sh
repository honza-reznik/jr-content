#!/usr/bin/env bash
# jrct-blok.sh <ID>: přepne testovací kopii jrc-t na větev blok/<ID> kvůli vizuální kontrole (kolo 6). Sestaví jen obraz bb
# pro jrc-t (CSS a editor z větve; hlídač stahování), up bez stahování, restart. Zpět na main: ops/sprint/jrct-refresh.sh.
# Data jrc-t zůstávají. Spouští jen PM.
set -euo pipefail
id=$1; T=/home/honza/jr-content-wt/TEST
git -C "$T" checkout -q --detach "blok/$id"
cd "$T"
JRC_PROJECT=jrc-t make --no-print-directory build-bb
JRC_PROJECT=jrc-t docker compose --project-name jrc-t --file docker-compose.yml --env-file .env up --detach --no-build --pull never --wait --wait-timeout 300 2>&1 | tail -2
rm -rf "$T/brightbean/staticfiles"
docker restart jrc-t-jrc-bb-web-1 jrc-t-jrc-bb-worker-1 >/dev/null; sleep 25
for u in /jrc/accounts/login/ /jrc/static/jrc_video/upload.js; do echo "$u $(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:13603$u)"; done
echo "jrc-t = blok/$id $(git -C "$T" rev-parse --short HEAD)"
