#!/usr/bin/env bash
# chatgpt-apply.sh <ID> <review|code> [soubor-výstupu]: zpracuje odpověď ChatGPT (~/jrc-chatgpt/<ID>-<režim>-vystup.md).
# review: vypíše verdikt a nálezy. code (a review s diffem): vytáhne bloky ```diff a aplikuje je do worktree bloku
# (git apply --3way); nic necommituje, PM pak spustí testy a kontrolu jako u Codexu.
set -euo pipefail
id=$1; mode=$2; f=${3:-$HOME/jrc-chatgpt/$id-$mode-vystup.md}; WT=/home/honza/jr-content-wt/$id
[ -s "$f" ] || { echo "chybí $f"; exit 1; }
[ "$mode" = review ] && head -60 "$f"
p=$(mktemp --suffix=.patch)
awk '/^```diff/{on=1;next} /^```/{on=0} on' "$f" > "$p"
if [ -s "$p" ]; then
  echo "diff: $(grep -c '^+++ ' "$p") souborů"
  git -C "$WT" apply --check --3way "$p" && git -C "$WT" apply --3way --whitespace=fix "$p" && git -C "$WT" diff --stat | tail -3 \
    || { echo "DIFF NEJDE APLIKOVAT – $p"; exit 2; }
else echo "bez diffu"; fi
