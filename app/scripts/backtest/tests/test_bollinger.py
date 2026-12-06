"""ATR600 + a Bollinger middle-band check - A/B/C-BB5, A/B/C-BB15. Backtest only.

What this file pins down:

  - the definition: -ATR600's legs exactly + bollinger {21, EMA, 5 or 15 min, wait 60, 1-min cross}
  - on the right side of the middle band at the signal: taken at once, the -ATR600 trade exactly
  - on the wrong side: the signal waits; the first 1-minute bar that trades through the band takes
    it at that minute; no cross within 60 minutes -> dropped, counted
  - shorts the other way round
  - the trade records the band, when the signal came and how long it waited

    py -3.12 tests/test_bollinger.py
"""
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fake_archive import FakeArchive, Stock, at
from settings import GATE_FLOORS
from backtest import runner
from backtest import strategies as S
from backtest.runner import replay_session
from backtest.strategies import selection

DAY = dt.date(2026, 10, 15)
passed, failed = 0, []


def check(name, got, want):
    global passed
    if got == want:
        passed += 1
    else:
        failed.append(f"{name}\n      got  {got}\n      want {want}")


L5, S5, L15, S15 = (S.BREAKOUT_RETRACE_21EMA_BB5, S.BREAKDOWN_RETRACE_21EMA_BB5,
                    S.BREAKOUT_RETRACE_21EMA_BB15, S.BREAKDOWN_RETRACE_21EMA_BB15)
BASE_L, BASE_S = S.BREAKOUT_RETRACE_21EMA_ATR600, S.BREAKDOWN_RETRACE_21EMA_ATR600

# ---------------- the definition ----------------
for rule, base, tf in ((L5, BASE_L, 5), (S5, BASE_S, 5), (L15, BASE_L, 15), (S15, BASE_S, 15)):
    check(f"{rule['id']}: -ATR600's params + the Bollinger check, risk unchanged",
          ({k: v for k, v in rule["params"].items() if k != "bollinger"} == base["params"], rule["risk"] == base["risk"],
           rule["params"]["bollinger"]),
          (True, True, {"period": 21, "intervalMinutes": tf, "basis": "ema", "waitMinutes": 60,
                        "cross": "1-minute bar trades through"}))
check("setups and books", ([L5["setups"], S5["setups"], L15["setups"], S15["setups"]], [L5["book"], L15["book"]]),
      ([["A-BB5", "B-BB5"], ["C-BB5"], ["A-BB15", "B-BB15"], ["C-BB15"]], ["atr600-bb5", "atr600-bb15"]))


def refused(setups):
    try:
        selection(setups)
    except SystemExit:
        return True
    return False


check("one book per run", (refused(["A-BB5", "B-BB5", "C-BB5"]), refused(["A-BB5", "A-BB15"]),
                           refused(["A-BB15", "A-ATR600"])), (False, True, True))


# ---------------- whole sessions ----------------
def chain_dict():
    return {float(k): (1000.0, 100.0) if k == 1020 else (100.0, 1000.0) if k == 980 else (500.0, 500.0)
            for k in range(900, 1121, 10)}


def prices(spec):
    out = {}
    for h, first, last, price in spec:
        for m in range(first, last + 1):
            out[at(DAY, h, m)] = float(price)
    return out


def premium(spec):
    out = {}
    for h, first, last, *bar in spec:
        for m in range(first, last + 1):
            out[at(DAY, h, m)] = tuple(float(x) for x in bar)
    return out


FLAT = premium([(9, 15, 59, 25, 25, 25, 25), (10, 0, 59, 25, 25, 25, 25)])
A_OPEN = [(9, 15, 19, 1000), (9, 20, 24, 1024), (9, 25, 25, 1005.5), (9, 26, 26, 1008), (9, 27, 27, 1004.5)]
C_OPEN = [(9, 15, 19, 978), (9, 20, 20, 972), (9, 21, 24, 970), (9, 25, 25, 974)]


def alpha(tail):
    return Stock(symbol="ALPHA", ohlc=(1030.0, 970.0, 1000.0), chain=chain_dict(), prices=prices(A_OPEN + tail),
                 seed=1000.0, atm=1020.0, premium=FLAT, history=((1010.0, 990.0, 1000.0),) * 14, seed_range=6.0,
                 skew_per_strike=0.0)


def shorty(tail):
    return Stock(symbol="SHORTY", ohlc=(1030.0, 970.0, 1000.0), chain=chain_dict(), prices=prices(C_OPEN + tail),
                 seed=975.0, atm=970.0, premium=FLAT, history=((1010.0, 990.0, 1000.0),) * 14, seed_range=6.0,
                 skew_per_strike=0.0)


real_seed = runner._seed_closes


def with_band(level):
    """The 15-minute band's seeds put the middle band at `level`; every other clock is untouched."""
    def seed(conn, day, prev, symbols, period, interval):
        if interval == 15:
            return {s: [level] * period * 4 for s in symbols}
        return real_seed(conn, day, prev, symbols, period, interval)
    return seed


def run(stocks, setups, band=None):
    runner._seed_closes = with_band(band) if band is not None else real_seed
    try:
        ids, chosen = selection(setups)
        return replay_session(FakeArchive(DAY, stocks), DAY, [S.STRATEGIES[s] for s in ids], GATE_FLOORS,
                              setups=chosen)
    finally:
        runner._seed_closes = real_seed


HOLD = [(9, 28, 59, 1006.5), (10, 0, 59, 1006.5)]
base, _ = run([alpha(HOLD)], ["A-ATR600"])
bb5, _ = run([alpha(HOLD)], ["A-BB5"])
check("-BB5 on the right side (A turns up over the 5-min EMA): the -ATR600 trade exactly, entered at the signal",
      [(p.entry_at, round(p.entry, 4), p.exit_reason, p.context["bollinger"]["entered"]) for p in bb5],
      [(p.entry_at, round(p.entry, 4), p.exit_reason, "at the signal") for p in base])

right, _ = run([alpha(HOLD)], ["A-BB15"], band=990.0)
check("-BB15, the 15-min band at 990 under the stock: taken at the signal",
      [(p.entry_at, p.context["bollinger"]["waitedMinutes"]) for p in right], [(base[0].entry_at, 0)])

CROSS = [(9, 28, 39, 1006.5), (9, 40, 59, 1012), (10, 0, 59, 1012)]
wait, wn = run([alpha(CROSS)], ["A-BB15"], band=1010.0)
check("-BB15, band ~1,010 over the stock (1,006.5) at the signal: waits, enters at 09:40 when 1,012 trades over it",
      [(p.entry_at, p.context["bollinger"]["entered"], p.context["bollinger"]["waitedMinutes"],
        p.context["bollinger"]["band"] < 1012) for p in wait],
      [(at(DAY, 9, 40), "on the cross", (at(DAY, 9, 40) - base[0].entry_at).seconds // 60, True)])
check("the wait is counted", wn["skipped"].get("signals that waited for the middle band (not a skip)"), 1)
check("the waited trade's entry is the option at the cross minute", wait[0].entry, 25.0)

never, nn = run([alpha(HOLD)], ["A-BB15"], band=1010.0)
check("no cross within 60 minutes: no trade, counted",
      (never, nn["rejected"].get("no middle-band cross within 60 min")), ([], 1))

sh_hold, _ = run([shorty([(9, 26, 59, 971), (10, 0, 59, 971)])], ["C-ATR600"])
sh_wait, _ = run([shorty([(9, 26, 44, 971), (9, 45, 59, 955), (10, 0, 59, 955)])], ["C-BB15"], band=960.0)
check("short, band ~960 under the stock (971): waits, enters at 09:45 when 955 trades under it",
      [(p.setup, p.entry_at, p.context["bollinger"]["entered"]) for p in sh_wait],
      [("C-BB15", at(DAY, 9, 45), "on the cross")])
check("short on the right side (band 990 over 971): at the signal, as C-ATR600",
      [p.entry_at for p in run([shorty([(9, 26, 59, 971), (10, 0, 59, 971)])], ["C-BB15"], band=990.0)[0]],
      [p.entry_at for p in sh_hold])

# ---------------- the dashboard lists the same legs ----------------
text = (Path(__file__).resolve().parents[3] / "src" / "lib" / "backtest" / "setups.ts").read_text(encoding="utf-8")
for strategy in (L5, S5, L15, S15):
    for setup in strategy["setups"]:
        body = text.split(f'setup: "{setup}"', 1)
        body = body[1].split("}", 1)[0] if len(body) == 2 else ""
        check(f"setups.ts lists {setup} under {strategy['id']} v1",
              (f'strategy: "{strategy["id"]}"' in body, "version: 1," in body, f'book: "{strategy["book"]}"' in body),
              (True, True, True))

print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL  " + f)
sys.exit(1 if failed else 0)
