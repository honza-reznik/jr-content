#!/usr/bin/env bash
# deploy-int.sh <blok> <obrazy…>: záloha (ověřená) → merge blok/<blok> do main → přestavba jen uvedených obrazů (hlídač stahování)
# → up bez sestavení → restart služeb s připojeným kódem → celá sada (make test). Push PM zvlášť (git -C …) jen při zelené. Spouští jen PM.
set -u; cd /home/honza/jr-content; export JRC_PROJECT=jrc
br=$1; shift
[ -z "$(git status --porcelain)" ] || { echo "MAIN NENÍ ČISTÝ"; exit 1; }
make backup && b=$(ls -1d backups/jrc/2* | tail -1) && make backup-verify BACKUP="$b" && echo "ZÁLOHA OK $b" || { echo "ZÁLOHA SELHALA"; exit 1; }
git merge -q --no-ff blok/$br -m "$br: merge

Agent: PM (Claude Opus 5.5)

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
Claude-Session: https://claude.ai/code/session_013GSXPUXGdTaPiq8T6s8zrT" || { echo "MERGE SELHAL"; git merge --abort; exit 1; }
export JRC_SOURCE_VERSION=$(git rev-parse --short HEAD); echo "MERGE $JRC_SOURCE_VERSION"
for img in "$@"; do
  if [ "$img" = bb ]; then make build-bb || { echo "BUILD bb SELHAL"; exit 1; }
  else bash scripts/build/download-guard.sh bash scripts/build/images.sh "$img" || { echo "BUILD $img SELHAL"; exit 1; }; fi
done
docker compose --project-name jrc --file docker-compose.yml --env-file .env up --detach --no-build --pull never --wait --wait-timeout 300 2>&1 | tail -2
for c in $(docker ps --filter "label=com.docker.compose.project=jrc" --format '{{.Names}}'); do
  docker inspect -f '{{range .Mounts}}{{.Source}} {{end}}' "$c" | grep -qE '/home/honza/jr-content/(brightbean|freeframe)' && docker restart "$c" >/dev/null && echo "restart $c"
done; sleep 20
for u in /jrc/accounts/login/ /jrc/video/login; do echo "$u $(curl -s -o /dev/null -w '%{http_code}' -H 'X-Forwarded-Proto: https' http://127.0.0.1:13000$u)"; done
echo "$(date +%H:%M) make test"; L=ops/logs/deploy-$br-test.log; make test > $L 2>&1; t=$?
grep -E "^VÝSLEDEK|[0-9]+ (passed|failed)" $L | cut -c1-120; echo "make test kód $t"
[ $t = 0 ] && echo "$(date +%H:%M) TESTY OK – push dělá PM: git -C /home/honza/jr-content push origin main" || echo "TESTY NEPROŠLY – push neprovádět"
