#!/usr/bin/env bash
# codex-coder.sh <ID> [model]: Codex kodér na blok (navazuje na worktree). Vypíše PID. Model: gpt-6.2-sol (výchozí,
# kde musí přemýšlet) nebo gpt-6-luna (malé jasně zadané úkoly). Kolo 5: krátký stálý úvod promptu (cache) + ID na konci.
set -euo pipefail
id=$1; m=${2:-gpt-6.2-sol}; KB=/home/honza/jarvis/knowledge/projects/jr-content; WT=/home/honza/jr-content-wt/$id
cd /home/honza/jr-content
nohup /home/honza/.local/bin/codex exec -m "$m" -c 'model_reasoning_effort="high"' -s workspace-write -c sandbox_workspace_write.network_access=true --skip-git-repo-check -C "$WT" --add-dir "$KB" -o "ops/logs/$id-B-posledni.txt" "Jsi kodér B projektu JR Content. Pravidla jsou jen v $KB/vyvoj/pravidla-kodera.md – přečti je první a drž se jich; jiné dokumenty čti jen podle zadání. Pracuj ve worktree bloku. Zadání a průběh bloku: $KB/vyvoj/bloky/$id.md (navaž na rozpracovanou práci podle sekce 2 a stavu worktree). Blok: $id" > "ops/logs/$id-B-run-$(date +%H%M).log" 2>&1 &
echo $!
