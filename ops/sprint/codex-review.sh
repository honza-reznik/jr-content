#!/usr/bin/env bash
# codex-review.sh <ID> [model]: Codex zkontroluje větev blok/<ID> proti zadání (jen čte, nic nemění). Vypíše PID.
# Výstup: ops/logs/<ID>-review-posledni.txt (verdikt merge ANO/NE + nálezy). Kontrola vždy jiným poskytovatelem než kodér.
set -euo pipefail
id=$1; m=${2:-gpt-6.2-sol}; KB=/home/honza/jarvis/knowledge/projects/jr-content; WT=/home/honza/jr-content-wt/$id
cd /home/honza/jr-content
nohup /home/honza/.local/bin/codex exec -m "$m" -c 'model_reasoning_effort="high"' -s read-only --skip-git-repo-check -C "$WT" -o "ops/logs/$id-review-posledni.txt" "Jsi reviewer kódu projektu JR Content (kód napsal jiný poskytovatel). Přečti /home/honza/jr-content/AGENTS.md, $KB/vyvoj/tickety-kolo4-2026-11-29.md (odpovědi Honzy a pravidla kola 4), $KB/vyvoj/tickety-kolo2-2026-11-25.md (pravidla kola 2) a zadání včetně průběhu $KB/vyvoj/bloky/$id.md. Zkontroluj změny větve blok/$id proti main (git diff main...HEAD ve $WT): splnění každého AK, správnost, bezpečnost (oprávnění, izolace organizací, XSS/CSRF, tajemství), regrese, opravy příčin místo záplat, kvalita a pokrytí testů, přístupnost a vzhled podle zadání, zbytečné soubory v diffu. Nic neměň. Výstup česky: první řádek 'Verdikt: merge ANO' nebo 'Verdikt: merge NE', pak nálezy seřazené podle závažnosti (VYSOKÁ/STŘEDNÍ/NÍZKÁ) se souborem:řádkem a konkrétní opravou." > "ops/logs/$id-review-run-$(date +%H%M).log" 2>&1 &
echo $!
