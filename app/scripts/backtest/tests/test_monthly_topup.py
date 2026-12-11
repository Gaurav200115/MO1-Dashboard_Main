"""The monthly top-up on A/B/C-ATRF and A/C-RBF (backtest/ledger.py, 2026-12-07).

  - ATRF carries Rs 35,000 a month; no other rule does
  - the run starts with its capital; Rs 35,000 is paid in on the first trading day of each later
    month, before that day's trades, and recorded on that day's row
  - lots grown off the balance count it; fixed capital may use everything paid in so far
  - a top-up is not profit: peak moves with it, the deepest fall and days below a high are trading
    only, and the report gives paid in and profit = final - paid in
  - run_range wires it for ATRF runs with a capital, and only those

    py -3.12 tests/test_monthly_topup.py
"""
import datetime as dt
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fake_archive import FakeArchive, Stock, at
from settings import GATE_FLOORS
from backtest import charges
from backtest import strategies as S
from backtest.ledger import Ledger
from backtest.runner import run_range

passed, failed = 0, []


def check(name, got, want):
    global passed
    if got == want:
        passed += 1
    else:
        failed.append(f"{name}\n      got  {got}\n      want {want}")


def pos(profit):
    return types.SimpleNamespace(entry=10.0, exit_price=10.0 + profit / 100, qty=100, profit=float(profit), context={})


check("ATRF (A, B and C) carry Rs 35,000 a month",
      (S.BREAKOUT_RETRACE_21EMA_ATRF["risk"].get("monthlyTopUpRupees"),
       S.BREAKDOWN_RETRACE_21EMA_ATRF["risk"].get("monthlyTopUpRupees")), (35000, 35000))
check("no other rule does (besides the full-ATR re-break pair, A-RBF / C-RBF, which take ATRF's risk)",
      sorted(s["id"] for s in S.ALL_STRATEGIES if s["risk"].get("monthlyTopUpRupees")),
      sorted([S.BREAKOUT_RETRACE_21EMA_ATRF["id"], S.BREAKDOWN_RETRACE_21EMA_ATRF["id"],
              S.BREAKOUT_RETRACE_21EMA_RBF["id"], S.BREAKDOWN_RETRACE_21EMA_RBF["id"]]))

# ---------------- the arithmetic ----------------
lg = Ledger(35000, top_up=35000)
lg.start_day(dt.date(2026, 1, 28))
check("the first month starts with the capital only", (lg.balance, lg.days, lg._day["deposit"]), (35000.0, [], 0.0))
loss = pos(-2000)
lg.close(loss)
lg.end_day()
after_loss = 35000 - 2000 - charges.of_position(loss)
lg.start_day(dt.date(2026, 1, 29))
check("another day in the same month: nothing paid in", round(lg.balance, 2), round(after_loss, 2))
lg.end_day()
lg.start_day(dt.date(2026, 2, 2))
check("first trading day of the next month: +35,000 before its trades",
      (round(lg.balance, 2), lg._day["open"], lg._day["deposit"]),
      (round(after_loss + 35000, 2), round(after_loss + 35000, 2), 35000.0))
check("the peak moves up with it (a deposit is not a new high from trading)", round(lg.peak, 2), 70000.0)
lg.end_day()
lg.start_day(dt.date(2026, 2, 3))
check("only once a month", lg._day["deposit"], 0.0)
lg.end_day()
lg.start_day(dt.date(2026, 4, 1))          # March had no trading days in this run
check("a month with no days: no deposit for it - one on the next trading day",
      (lg.deposited, lg._day["deposit"]), (70000.0, 35000.0))
lg.end_day()
rep = lg.report()
check("report: top-up, paid in, profit = final - paid in",
      (rep["monthlyTopUpRupees"], rep["deposited"], rep["paidIn"], rep["profit"]),
      (35000.0, 70000.0, 105000.0, round(after_loss - 35000, 2)))
check("deepest fall is the trading loss, not hidden by the deposits",
      round(rep["maxDrawdown"], 2), round(after_loss - 35000, 2))
check("days below a high counted on trading (balance less deposits): all 5", rep["longestUnderwaterDays"], 5)

# Growing lots: Rs 1,40,000 after the second month's deposit = 2 lots (1 per Rs 35,000 of the usable half).
grow = Ledger(70000, lot_step=35000, top_up=70000)
grow.start_day(dt.date(2026, 1, 30))
check("1 lot in the first month", grow.lots_now(), 1)
grow.end_day()
grow.start_day(dt.date(2026, 2, 2))
check("2 lots once 1,40,000 is in", grow.lots_now(), 2)

# Fixed capital: what trades may use is everything paid in, never the profits.
fx = Ledger(35000, fixed=True, top_up=35000)
fx.start_day(dt.date(2026, 1, 30))
fx.close(pos(10000))
check("fixed, first month: half of 35,000 usable despite the profit", fx.trading_capital(), 17500.0)
fx.end_day()
fx.start_day(dt.date(2026, 2, 2))
check("fixed, second month: half of 70,000 usable", fx.trading_capital(), 35000.0)

plain = Ledger(35000)
plain.start_day(dt.date(2026, 1, 30)); plain.end_day(); plain.start_day(dt.date(2026, 2, 2))
check("without a top-up nothing is paid in, no deposit field, report unchanged",
      (plain.balance, "deposit" in plain._day, "paidIn" in plain.report()), (35000.0, False, False))

# ---------------- wired in run_range ----------------
DAY = dt.date(2026, 10, 15)


def chain_dict():
    return {float(k): (1000.0, 100.0) if k == 1020 else (100.0, 1000.0) if k == 980 else (500.0, 500.0)
            for k in range(900, 1121, 10)}


FLAT = {at(DAY, 9, m): (25.0, 25.0, 25.0, 25.0) for m in range(15, 60)}
SPOT = {at(DAY, 9, m): 1000.0 for m in range(15, 60)}
STOCKS = [Stock(symbol="ALPHA", ohlc=(1030.0, 970.0, 1000.0), chain=chain_dict(), prices=SPOT, seed=1000.0,
                atm=1020.0, premium=FLAT, history=((1010.0, 990.0, 1000.0),) * 14, seed_range=6.0,
                skew_per_strike=0.0)]
_, r = run_range(FakeArchive(DAY, STOCKS), ["A-ATRF", "B-ATRF", "C-ATRF"], DAY, DAY, GATE_FLOORS, capital=35000)
check("an ATRF run with a capital reports the top-up",
      (r["ledger"]["monthlyTopUpRupees"], r["ledger"]["paidIn"]), (35000.0, 35000.0))
_, r = run_range(FakeArchive(DAY, STOCKS), ["A-ATR600", "B-ATR600", "C-ATR600"], DAY, DAY, GATE_FLOORS,
                 capital=35000)
check("an ATR600 run does not", "monthlyTopUpRupees" in r["ledger"], False)
_, r = run_range(FakeArchive(DAY, STOCKS), ["A-ATRF"], DAY, DAY, GATE_FLOORS)
check("an ATRF run without a capital has no ledger to top up", r["ledger"], None)

print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL  " + f)
sys.exit(1 if failed else 0)
