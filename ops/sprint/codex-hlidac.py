#!/usr/bin/env python3
"""Hlídač tempa 5h okna Codexu (kolo 5, pravidla Honzy 6. 12.).

Cíl: okno vyčerpat nejdřív 55 min před obnovou (později smí), pauza nikdy přes 55 min, vždy jen jeden agent.
Verze 2 (6. 12. 22:40): místo odhadu tempa á 30 min (reagoval pozdě – těžký blok B58 čerpal 2,2 %/min a okno
došlo v 22:32) jede podle plánové čáry. Každou minutu: plán(t) = lineárně 0 % (začátek okna) → 100 % (obnova − 55 min).
Je-li spotřeba nad plánem + 2 %, Codex zmrazí (SIGSTOP); jakmile plán dožene spotřebu, rozmrazí (SIGCONT).
Pauza trvá nejvýš 50 min, pak Codex aspoň 1 min běží (cache). Po cílovém čase nebrzdí. Každých 30 min zapíše
výkon (tempo % za minutu běhu). Při ukončení Codex vždy rozmrazí. Log: ops/logs/codex-hlidac.log. Spouští jen PM.
"""
import glob, json, os, signal, subprocess, sys, time

LOG = "/home/honza/jr-content/ops/logs/codex-hlidac.log"
MARGIN = 1.0
MAX_PAUSE = 50 * 60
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


def _konec(*_):  # při ukončení hlídače nikdy nenechat Codex zmrazený
    sig(pids(), signal.SIGCONT)
    log("hlídač ukončen, Codex rozmrazen")
    sys.exit(0)


if TEST:
    ps = pids()
    log(f"TEST zmrazení {ps} na 90 s")
    sig(ps, signal.SIGSTOP)
    time.sleep(90)
    sig(ps, signal.SIGCONT)
    log("TEST rozmrazeno")
    sys.exit(0)

signal.signal(signal.SIGTERM, _konec)
signal.signal(signal.SIGINT, _konec)
frozen, pause_since, force_run_until = False, None, 0
rep_t, rep_used, rep_run = time.time(), None, 0
log("start hlídače v2 (plánová čára)")
while True:
    now = time.time()
    used, reset = limits()
    ps = pids()
    if used is None:
        time.sleep(60)
        continue
    start, target = reset - 300 * 60, reset - 52 * 60  # 3 min rezerva k limitu 55 min
    stale = now > reset  # okno se obnovilo, data čekají na první událost Codexu
    plan = 100.0 if (stale or now >= target) else max(0.0, min(100.0, 100 * (now - start) / (target - start)))
    should_run = stale or now >= target or used < plan + MARGIN or now < force_run_until
    if not should_run and pause_since and now - pause_since >= MAX_PAUSE:
        force_run_until = now + 60
        should_run = True
        log(f"pauza dosáhla 50 min – 1 min běh kvůli cache (použito {used}%, plán {plan:.0f}%)")
    if ps and not should_run:
        sig(ps, signal.SIGSTOP)  # i nově spuštěný běh během pauzy
        if not frozen:
            pause_since = now
            log(f"pauza: použito {used}% > plán {plan:.0f}% (zmrazeno {ps})")
        frozen = True
    elif frozen:
        sig(ps, signal.SIGCONT)
        log(f"pokračuje: použito {used}%, plán {plan:.0f}%, pauza {(now - (pause_since or now)) / 60:.0f} min")
        frozen, pause_since = False, None
    if ps and not frozen:
        rep_run += 1
    if rep_used is None or used < rep_used:
        rep_t, rep_used, rep_run = now, used, 0
    elif now - rep_t >= 30 * 60:
        rate = (used - rep_used) / rep_run if rep_run else 0.0
        log(f"výkon za 30 min: +{used - rep_used:.0f}% za {rep_run} min běhu = {rate:.2f}%/min; použito {used}%, plán {plan:.0f}%")
        rep_t, rep_used, rep_run = now, used, 0
    time.sleep(60)
