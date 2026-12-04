#!/usr/bin/env bash
# codex-review.sh <ID> [model]: Codex zkontroluje větev blok/<ID> proti main (jen čte). Vypíše PID.
# Výstup: ops/logs/<ID>-review-posledni.txt. Kolo 5: stálý úvod promptu (cache) + ID na konci.
set -euo pipefail
id=$1; m=${2:-gpt-6.2-sol}; KB=/home/honza/jarvis/knowledge/projects/jr-content; WT=/home/honza/jr-content-wt/$id
cd /home/honza/jr-content
nohup /home/honza/.local/bin/codex exec -m "$m" -c 'model_reasoning_effort="high"' -s read-only --skip-git-repo-check -C "$WT" -o "ops/logs/$id-review-posledni.txt" "Jsi reviewer kódu projektu JR Content. Pravidla: $KB/vyvoj/pravidla-kodera.md (sekce Kontrola kódu). Zkontroluj změny větve proti main (git diff main...HEAD ve worktree) podle zadání a průběhu bloku v $KB/vyvoj/bloky/<ID>.md. Nic neměň. Blok: $id" > "ops/logs/$id-review-run-$(date +%H%M).log" 2>&1 &
echo $!
