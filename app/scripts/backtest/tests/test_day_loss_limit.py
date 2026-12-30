"""The daily loss limit (run_range / replay_session `day_loss_limit`) - 2026-12-30. Backtest only.

What this file pins down, on the desk's own long rule:

  - the day's net: after charges, wins offset losses, open trades do not count
  - two losses reach the limit: a later signal is refused, a trade already open runs on to its own exit
  - an open trade that then wins the day back does not start new trades again
  - a loss in a signal's own minute counts, as it does for the position slots
  - a limit that is not reached, and no limit at all, change nothing
  - the run id gains |daylimit=N only when set (key.ts pins the same id)
  - the engines that hold for days refuse it instead of ignoring it

    py -3.12 tests/test_day_loss_limit.py
"""
import datetime as dt
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fake_archive import FakeArchive, Stock, at
from settings import GATE_FLOORS
from backtest import charges
from backtest import strategies as S
from backtest.runner import DAY_LIMIT_DAYS, DAY_LIMIT_REFUSED, day_net, replay_session, run_key, run_range
from backtest.strategies import selection

DAY = dt.date(2026, 10, 15)
passed, failed = 0, []


def check(name, got, want):
    global passed
    if got == want:
        passed += 1
    else:
        failed.append(f"{name}\n      got  {got}\n      want {want}")


# ---------------- the day's net ----------------

def closed(profit, entry=30.0, exit_price=30.0):
    return SimpleNamespace(profit=profit, entry=entry, exit_price=exit_price, qty=250, context={})


one = charges.of_position(closed(0))
check("a trade costs its charges", one > 0, True)
check("wins offset losses, each after its charges", round(day_net([closed(1100), closed(-600), closed(-900)]), 6),
      round(-400 - 3 * one, 6))
check("a trade with no exit yet counts nothing", round(day_net([closed(-900), closed(None)]), 6), round(-900 - one, 6))
check("an empty day is 0", day_net([]), 0)


# ---------------- whole sessions ----------------
# The stand-in of test_costs.py: R1 1022.92 breaks at 09:20, the stock comes back to its EMA and the
# leg enters at 09:28. DELTA does the same thirty minutes later. ALPHA and BRAVO are stopped at 09:40.

CHAIN = {float(k): (1000.0, 100.0) if k == 1020 else (100.0, 1000.0) if k == 980 else (500.0, 500.0)
         for k in range(900, 1121, 10)}


def prices(shift=0):
    spec = [(15, 19 + shift, 1000), (20 + shift, 24 + shift, 1024), (25 + shift, 25 + shift, 1005.5),
            (26 + shift, 26 + shift, 1008), (27 + shift, 27 + shift, 1004.5), (28 + shift, 75, 1006.5)]
    return {at(DAY, 9 + m // 60, m % 60): float(p) for a, b, p in spec for m in range(a, b + 1)}


def premium(*steps):
    """Flat at each step's price from its minute on; `steps` are (minute after 09:00, price)."""
    out = {}
    for m in range(15, 76):
        price = [p for start, p in steps if m >= start][-1]
        out[at(DAY, 9 + m // 60, m % 60)] = (price,) * 4
    return out


def stock(symbol, shift, prem):
    return Stock(symbol=symbol, ohlc=(1030.0, 970.0, 1000.0), chain=CHAIN, prices=prices(shift), seed=1000.0,
                 atm=1020.0, premium=prem, history=((1010.0, 990.0, 1000.0),) * 14, seed_range=6.0,
                 skew_per_strike=0.0)


def run(stocks, limit=None, setups=("A-ATR600",)):
    ids, chosen = selection(list(setups))
    return replay_session(FakeArchive(DAY, stocks), DAY, [S.STRATEGIES[s] for s in ids], GATE_FLOORS,
                          setups=chosen, day_loss_limit=limit)


def rows(trades):
    return sorted((p.symbol, p.entry_at.strftime("%H:%M"), p.exit_reason, round(p.profit)) for p in trades)


FLAT, FALLS = premium((15, 30.0)), premium((15, 30.0), (40, 20.0))
early = [stock("ALPHA", 0, FALLS), stock("BRAVO", 0, FALLS), stock("CHARLIE", 0, FLAT)]
stocks = early + [stock("DELTA", 30, FLAT)]
free, free_notes = run(stocks)
losses = [p for p in free if p.exit_reason == "stop"]
lost = -day_net(losses)
check("control: no limit, four trades, two of them stopped before DELTA's entry",
      ([r[0] for r in rows(free)], sorted(p.symbol for p in losses),
       max(p.exit_at for p in losses) < next(p for p in free if p.symbol == "DELTA").entry_at),
      (["ALPHA", "BRAVO", "CHARLIE", "DELTA"], ["ALPHA", "BRAVO"], True))
check("control: nothing counted against a limit",
      (DAY_LIMIT_REFUSED in free_notes["rejected"], DAY_LIMIT_DAYS in free_notes["skipped"]), (False, False))

held, notes = run(stocks, lost)
check("the losses reach the limit exactly: DELTA is refused, the three others are as they were",
      rows(held), [r for r in rows(free) if r[0] != "DELTA"])
check("one signal refused, one day counted, and not as a full book",
      (notes["rejected"][DAY_LIMIT_REFUSED], notes["skipped"][DAY_LIMIT_DAYS], "book full" in notes["rejected"]),
      (1, 1, False))
check("the signals are still counted", notes["signals"], free_notes["signals"])
check("a rupee more and it is not reached: every trade as without a limit",
      (rows(run(stocks, lost + 1)[0]), dict(run(stocks, lost + 1)[1]["skipped"])),
      (rows(free), dict(free_notes["skipped"])))
gross = -sum(p.profit for p in losses)
check("it is read after charges: the loss before charges alone would not have reached it", gross < lost, True)

# CHARLIE wins the day back (its trail is hit at 09:52) before DELTA's 09:58 signal.
back = early[:2] + [stock("CHARLIE", 0, premium((15, 30.0), (45, 60.0), (52, 55.0))), stock("DELTA", 30, FLAT)]
won, _ = run(back)
before = [p for p in won if p.exit_at < at(DAY, 9, 58)]
check("control: by 09:58 the day is up again, and without a limit DELTA is taken",
      (day_net(before) > 0, "DELTA" in [p.symbol for p in won]), (True, True))
check("the day stays stopped once the limit was reached", "DELTA" in [p.symbol for p in run(back, lost)[0]], False)

# BRAVO's stop is hit in the very minute DELTA signals: exits are read first.
same = [stock("ALPHA", 0, FALLS), stock("BRAVO", 0, premium((15, 30.0), (58, 20.0))), stock("DELTA", 30, FLAT)]
entry = next(p for p in run(same)[0] if p.symbol == "DELTA").entry_at
bravo = next(p for p in run(same)[0] if p.symbol == "BRAVO").exit_at
check("a loss in the signal's own minute counts", (bravo == entry, "DELTA" in [p.symbol for p in run(same, lost)[0]]),
      (True, False))


# ---------------- the run ----------------
legs = ["C-ATR600", "A-ATR600", "B-ATR600"]
check("no limit: the id is unchanged",
      run_key(legs, "2025-10-23", "2026-11-12", 35000, None, 1, True, None), "53b0c9b66fae9e3b")
check("a limit: its own id (key.ts pins the same)",
      run_key(legs, "2025-10-23", "2026-11-12", 35000, None, 1, True, 2500), "04eb98cff1796997")


def takes_limit(setup):
    try:
        run_range(None, [setup], DAY, DAY, GATE_FLOORS, day_loss_limit=2500)
    except SystemExit as exc:
        return "daily loss limit" not in str(exc)
    except Exception:                                   # past the check: there is no archive here to read
        return True
    return True


check("the desk's day trades take it, every other rule refuses it (test-risk.mjs pins the same list)",
      sorted(s for s in S.SETUPS if takes_limit(s)),
      sorted(f"{leg}{v}" for leg in "ABC" for v in ("", "-ATR600", "-ATR600U", "-WALL3", "-WALL5") if leg + v != "B-ATR600U"))

print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL  " + f)
sys.exit(1 if failed else 0)
