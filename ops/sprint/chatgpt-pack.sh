#!/usr/bin/env bash
# chatgpt-pack.sh <ID> <review|code> [soubory…]: záloha přes ChatGPT web (Honza 28. a 29. 11.). Připraví JEDEN soubor
# ~/jrc-chatgpt/<ID>-<režim>-zadani.md, který Honza pošle do ChatGPT; odpověď uloží jako ~/jrc-chatgpt/<ID>-<režim>-vystup.md
# a PM ji zpracuje přes chatgpt-apply.sh. review = kontrola diffu větve blok/<ID> proti main; code = úprava kódu (předat
# soubory, které má ChatGPT vidět a měnit, cesty relativně ke kořeni repozitáře). Bez tajemství: .env a klíče se nikdy nepřikládají.
set -euo pipefail
id=$1; mode=$2; shift 2
KB=/home/honza/jarvis/knowledge/projects/jr-content; WT=/home/honza/jr-content-wt/$id; OUT=$HOME/jrc-chatgpt
mkdir -p "$OUT"; f=$OUT/$id-$mode-zadani.md
[ -d "$WT" ] || WT=/home/honza/jr-content
{
echo "# JR Content – $id – $mode"
echo
echo "Jsi senior vývojář (Django 5.1, HTMX, vanilla JS, Tailwind, PostgreSQL, django-background-tasks; FreeFrame je FastAPI + Next.js 14)."
echo "Projekt JR Content: Brightbean (správa obsahu pro sociální sítě) + FreeFrame (schvalování videí). Kód je v angličtině,"
echo "texty pro uživatele anglicky, odpověď piš česky. Opravuj příčiny, ne záplaty. Žádné tajné údaje, žádné placené služby."
echo
if [ "$mode" = review ]; then
cat <<'T'
## Úkol: kontrola kódu
Zkontroluj diff níže proti zadání bloku: splnění každého AK, správnost, bezpečnost (oprávnění, izolace organizací
a workspace, XSS/CSRF, tajemství), regrese, kvalitu a pokrytí testů, přístupnost a vzhled podle zadání.

## Formát odpovědi (dodrž přesně, odpověď ulož jako jeden soubor .md)
První řádek: `Verdikt: merge ANO` nebo `Verdikt: merge NE`. Pak nálezy seřazené VYSOKÁ / STŘEDNÍ / NÍZKÁ, každý se
`soubor:řádek`, popisem a konkrétní opravou. Volitelně na konci jeden blok ```diff s opravami (unified diff, cesty
`a/brightbean/...` a `b/brightbean/...` relativně ke kořeni repozitáře).
T
else
cat <<'T'
## Úkol: úprava kódu
Implementuj zadání bloku (nebo část uvedenou PM níže) v přiložených souborech. Když potřebuješ soubor, který tu není,
napiš ho do seznamu „Chybí soubory“ a pokračuj s tím, co máš. Přidej/uprav testy (pytest, Django TestCase/pytest-django).

## Formát odpovědi (dodrž přesně, odpověď ulož jako jeden soubor .md)
1. Krátké shrnutí česky (co a proč, rozbor příčiny).
2. Jeden blok ```diff s **unified diffem** všech změn (cesty `a/<cesta>` a `b/<cesta>` relativně ke kořeni repozitáře,
   jako v hlavičkách souborů níže; nové soubory `--- /dev/null`). Diff musí jít aplikovat `git apply`; nepoužívej „...“
   ani zkracování.
3. Seznam „Chybí soubory“ (pokud něco), „Jak ověřit“ (které testy spustit).
T
fi
if [ "$mode" = code ] && [ -s "$OUT/$id-review-vystup.md" ]; then
  echo
  echo "## Nálezy k opravě (tvoje předchozí kontrola)"
  echo
  echo "Oprav všechny nálezy **VYSOKÁ** a **STŘEDNÍ** (NÍZKÉ jen pokud jsou triviální). Ke každé VYSOKÉ/STŘEDNÍ přidej regresní test"
  echo "(pytest, nové testy klidně do nového souboru). Kde oprava vyžaduje rozhodnutí produktu, zvol bezpečnější variantu a napiš to"
  echo "do shrnutí. Přiložené soubory níže jsou aktuální verze z větve bloku (po předchozích změnách)."
  echo
  cat "$OUT/$id-review-vystup.md"
fi
echo
echo "## Zadání bloku"
echo
sed -n '/^## 1\./,/^## 3\./p' "$KB/vyvoj/bloky/$id.md"
echo
echo "## Odpovědi a pravidla kola"
echo
sed -n '/^## Odpovědi Honzy (29. 11./,/^## Bloky kola 4/p' "$KB/vyvoj/tickety-kolo4-2026-11-29.md"
if [ "$mode" = review ]; then
  echo; echo "## Diff větve blok/$id proti ${BASE:-main}"; echo; echo '```diff'
  git -C "$WT" diff -U12 "${BASE:-main}"...HEAD -- . ':!*.lock' ':!*package-lock.json' ':!*.png' ':!*.jpg' ':!*.webp' ':!*.mp4' ':!**/dist/**'
  git -C "$WT" diff -U12 -- . ':!*.lock' ':!**/dist/**'
  echo '```'
else
  echo; echo "## Přehled modulů (orientace)"; echo; echo '```'
  git -C "$WT" ls-files brightbean/apps | cut -d/ -f1-3 | sort -u | head -150
  echo '```'
  for p in "$@"; do
    case "$p" in *.env|*secret*|*.key|*.pem) echo "VYNECHÁNO $p" >&2; continue;; esac
    echo; echo "## Soubor \`$p\`"; echo; echo '````'; cat "$WT/$p"; echo '````'
  done
fi
} > "$f"
echo "$f ($(wc -c < "$f") B)"
grep -nE '(SECRET|PASSWORD|TOKEN|API_KEY)[A-Z_]*\s*=\s*["'"'"'][^"'"'"']{8,}' "$f" | head -3 && echo "POZOR: možné tajemství v souboru, zkontroluj" || true
