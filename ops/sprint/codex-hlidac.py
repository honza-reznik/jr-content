#!/usr/bin/env python3
"""Hlídač tempa 5h okna Codexu (kolo 5, pravidlo Honzy 6. 12.).

Cíl: okno vyčerpat nejdřív 55 min před obnovou (později smí). Vždy běží jen jeden agent – hlídač ho jen zpomaluje.
Každou minutu zjistí stav a počítá „běhové minuty“ (Codex běží a není zmrazený). Každých 30 min (první rozhodnutí
po 10 běhových minutách) spočítá tempo = přírůstek % / běhové minuty za poslední úsek a střídu f = dovolené běhové
minuty do cíle / zbývající minuty do cíle. Při f < 1 střídá v 10min cyklech běh (10·f min) a pauzu (10·(1−f) min):
zmrazí proces Codexu (SIGSTOP), pak ho rozmrazí (SIGCONT). Pauza je vždy kratší než 55 min. Po cílovém čase nebrzdí.
Log: ops/logs/codex-hlidac.log. Spouští jen PM.
"""
import glob, json, os, signal, subprocess, sys, time

LOG = "/home/honza/jr-content/ops/logs/codex-hlidac.log"
CYCLE = 10 * 60
RECALC = 30 * 60
TEST = "--test" in sys.argv  # jednorázový test: zmrazit 90 s a rozmrazit


def log(msg):
    with open(LOG, "a") as f:
        f.write(time.strftime("%d.%m %H:%M:%S ") + msg + "\n")


def find(o):
    if isinstance(o, dict):
        if o.get("rate_limits"):
            return o["rate_limits"]
        for v in o.values():
            r = find(v)
            if r:
                return r
    if isinstance(o, list):
        for v in o:
            r = find(v)
            if r:
                return r


def limits():
    fs = sorted(glob.glob(os.path.expanduser("~/.codex/sessions/**/*.jsonl"), recursive=True), key=os.path.getmtime, reverse=True)[:4]
    for f in fs:
        best = None
        for line in open(f, errors="ignore"):
            if '"rate_limits"' in line:
                try:
                    r = find(json.loads(line))
                except Exception:
                    continue
                if r and r.get("primary"):
                    best = r
        if best:
            return best["primary"]["used_percent"], best["primary"]["resets_at"]
    return None, None


def pids():
    out = subprocess.run(["pgrep", "-f", "^/home/honza/.local/bin/codex exec"], capture_output=True, text=True).stdout
    return [int(p) for p in out.split()]


def sig(ps, s):
    for p in ps:
        try:
            os.kill(p, s)
        except ProcessLookupError:
            pass


if TEST:
    ps = pids()
    log(f"TEST zmrazení {ps} na 90 s")
    sig(ps, signal.SIGSTOP)
    time.sleep(90)
    sig(ps, signal.SIGCONT)
    log("TEST rozmrazeno")
    sys.exit(0)

def _konec(*_):  # při ukončení hlídače nikdy nenechat Codex zmrazený
    sig(pids(), signal.SIGCONT)
    log("hlídač ukončen, Codex rozmrazen")
    sys.exit(0)


signal.signal(signal.SIGTERM, _konec)
signal.signal(signal.SIGINT, _konec)
run_min = 0.0            # běhové minuty od posledního přepočtu
mark_used, mark_t = None, time.time()
duty = 1.0
cycle_start = time.time()
frozen = False
first_done = False
log("start hlídače")
while True:
    now = time.time()
    used, reset = limits()
    ps = pids()
    if used is None or reset is None:
        time.sleep(60)
        continue
    if now > reset:  # okno se obnovilo, data ještě stará
        duty, mark_used, run_min, first_done = 1.0, None, 0.0, False
    target = reset - 55 * 60
    if mark_used is None or used < mark_used:
        mark_used, mark_t, run_min = used, now, 0.0
    # přepočet střídy: po 10 běhových minutách v prvním úseku, jinak každých 30 min
    if (not first_done and run_min >= 10) or now - mark_t >= RECALC:
        first_done = True
        if run_min > 0 and used > mark_used:
            rate = (used - mark_used) / run_min          # % za běhovou minutu
            left_min = max(0.0, (target - now) / 60)
            allowed_run = (100 - used) / rate            # běhových minut do vyčerpání
            duty = 1.0 if left_min <= 0 else max(0.1, min(1.0, allowed_run / left_min))
            log(f"přepočet: použito {used}% tempo {rate:.2f}%/běh.min, do cíle {left_min:.0f} min, střída {duty:.2f}")
        mark_used, mark_t, run_min = used, now, 0.0
    if now >= target:
        duty = 1.0
    # fáze cyklu
    pos = (now - cycle_start) % CYCLE
    should_run = pos < CYCLE * duty
    if ps and not should_run:
        sig(ps, signal.SIGSTOP)  # i nově spuštěný běh během pauzy
        if not frozen:
            log(f"pauza (zmrazeno {ps}), použito {used}%")
        frozen = True
    elif frozen:
        sig(ps, signal.SIGCONT)
        frozen = False
        log(f"pokračuje (rozmrazeno {ps}), použito {used}%")
    if ps and not frozen:
        run_min += 1
    time.sleep(60)
