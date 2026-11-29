#!/bin/sh
# wt-test.sh <worktree-id> <timeout> pytest args… : BB testy worktree v síti jrc-t, vlastní testovací DB na worktree
# (test_brightbean_<id>); data jrc-t beze změny. Prostředí (s tajemstvími) jen v ignorované .cache/jrc-sprint (režim 600).
set -eu
C=/home/honza/jr-content/.cache/jrc-sprint
if [ ! -s "$C/jrct-bb.env" ]; then
  mkdir -p "$C/plug"; umask 077
  docker inspect jrc-t-jrc-bb-web-1 --format '{{range .Config.Env}}{{println .}}{{end}}' | grep -v '^PATH=\|^$' > "$C/jrct-bb.env"
  printf '%s\n' 'import os' '' 'from config.settings.jrc_test import *  # noqa' '' \
    '# Každý worktree má vlastní testovací databázi, aby souběžní agenti nesdíleli test_<name>.' \
    'DATABASES["default"]["NAME"] = "brightbean_" + os.environ.get("WT_DB", "wt")  # noqa: F405' > "$C/plug/wt_settings.py"
  chmod 644 "$C/plug/wt_settings.py"; chmod 755 "$C/plug"
fi
id=$1; t=$2; shift 2
db=$(echo "$id" | tr 'A-Z-' 'a-z_')
# Serverový převod textů (/opt/jrc-texts) bere z worktree, ne z obrazu (P2-B47/B50: jinak testy běží proti starému mostu).
E=/home/honza/jr-content-wt/$id/brightbean/apps/jrc_texts/editor; M=""
for f in "$E"/*.mjs; do [ -f "$f" ] && M="$M -v $f:/opt/jrc-texts/$(basename "$f"):ro"; done
# shellcheck disable=SC2086
docker run --rm $M --network jrc-t_internal --env-file "$C/jrct-bb.env" -v "$C/plug:/plug" -e PYTHONPATH=/plug -e WT_DB="$db" \
  -v /home/honza/jr-content-wt/$id/brightbean:/app -w /app --user 1000:1000 jrc-bb:jrc-t \
  timeout "$t" pytest -p no:cacheprovider -o addopts="" -q --tb=short --ds=wt_settings "$@"
