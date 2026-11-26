#!/bin/bash
# Celá BB sada, dávky po jedné přes předepsaný spouštěč s vlastní testovací DB bloku.
set -eu
cd "$(dirname "$0")/../.."
out=ops/test-output/P2-B27
mkdir -p "$out"
if [ "$#" -eq 0 ] || [ ! -s "$out/bb-batches.json" ]; then
  /home/honza/jr-content/ops/sprint/wt-test.sh P2-B27 120 --collect-only > "$out/bb-collect.log" 2>&1
  docker run --rm --network none --pull never --memory 256m --user "$(id -u):$(id -g)" \
    -v "$PWD:/workspace" -w /workspace jrc-dev:jrc-p2b27 \
    timeout 30s python3 scripts/P2-B27/plan-batches.py
fi
failed=0
batches=("$@")
if [ ${#batches[@]} -eq 0 ]; then batches=(0 1 2 3 4 5 6 7 8 9 10 11); fi
for batch in "${batches[@]}"; do
  case "$batch" in 0|1|2|3|4|5|6|7|8|9|10|11) ;; *) echo 'Neplatná dávka' >&2; exit 2 ;; esac
  mapfile -t files < <(python3 -c 'import json,sys; print("\n".join(json.load(open(sys.argv[1]))["files"][int(sys.argv[2])]))' "$out/bb-batches.json" "$batch")
  [ "${#files[@]}" -gt 0 ] || { echo 'Prázdná dávka' >&2; exit 2; }
  if /home/honza/jr-content/ops/sprint/wt-test.sh P2-B27 590 --create-db "${files[@]}" > "$out/bb-$batch.log" 2>&1; then
    printf 'Dávka %s: ' "$batch"
  else
    failed=1
    printf 'CHYBA dávky %s: ' "$batch"
  fi
  tail -1 "$out/bb-$batch.log"
done
exit "$failed"
