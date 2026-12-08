#!/usr/bin/env bash
# codex-vizual.sh <ID>: vizuální kontrola bloku včetně designu (Codex Luna, Honza 8. 12.) na jrc-t (předtím jrct-blok.sh <ID>).
# Jen čte kód; výsledek zapíše do sekce 3 bloku. Vypíše PID. Stálý úvod promptu (cache) + ID na konci.
set -euo pipefail
id=$1; KB=/home/honza/jarvis/knowledge/projects/jr-content
cd /home/honza/jr-content
nohup timeout 7200 /home/honza/.local/bin/codex exec -m gpt-6-luna -c 'model_reasoning_effort="high"' -s workspace-write \
  -c 'mcp_servers.playwright.enabled=false' -c 'mcp_servers.jrc_playwright.command="docker"' \
  -c 'mcp_servers.jrc_playwright.args=["run","--rm","-i","--pull","never","--network","host","--user","1000:1000","-v","/home/honza/jr-content-wt/TEST:/workspace","-w","/workspace","jrc-dev:jrc-t","jrc-playwright-mcp"]' \
  -c 'mcp_servers.jrc_playwright.default_tools_approval_mode="approve"' -c sandbox_workspace_write.network_access=true \
  --skip-git-repo-check -C /home/honza/jr-content-wt/TEST --add-dir "$KB" --add-dir /home/honza/jr-content-import \
  -o "ops/logs/$id-vizual-posledni.txt" "Jsi vizuální kontrolor projektu JR Content. Pravidla: $KB/vyvoj/pravidla-kodera.md (sekce Vizuální kontrola a design) – přečti je první a drž se jich. Zadání a průběh bloku: $KB/vyvoj/bloky/<ID>.md (AK v sekci 1, snímky Honzy podle hlavičky bloku). Kód neměň. Blok: $id" \
  < /dev/null > "ops/logs/$id-vizual-run-$(date +%H%M).log" 2>&1 &
echo $!
