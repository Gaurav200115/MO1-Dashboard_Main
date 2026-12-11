"""Realistic costs (costs.py) and fixed capital - 2026-12-06, after the backtest-vs-live audit.

What this file pins down:

  - spread 0: every trade exactly as before (the old runs stay comparable)
  - spread N: N ticks over the last price paid on entry, N under it got on exit, once per position,
    in the contract's own tick; P&L falls by 2 x N x tick x qty; recorded on the trade
  - a cash short pays it on the real (un-mirrored) prices too
  - the desk's step-cost gate applies to every option rule in a realistic run, on the trade's own risk
  - fixed capital: trades may use the starting capital at most, however high the balance has run
  - the run id gains |spread=N / |fixed only when set (key.ts pins the same id)
  - costs are reset after a run, so one run never leaks into the next

    py -3.12 tests/test_costs.py
"""
import datetime as dt
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fake_archive import FakeArchive, Stock, at
from settings import GATE_FLOORS
from backtest import cash, costs
from backtest import strategies as S
from backtest.ledger import Ledger
from backtest.position import Position, close_position
from backtest.runner import replay_session, run_key
from backtest.strategies import selection

DAY = dt.date(2026, 10, 15)
passed, failed = 0, []


def check(name, got, want):
    global passed
    if got == want:
        passed += 1
    else:
        failed.append(f"{name}\n      got  {got}\n      want {want}")


def pos(entry=100.0, qty=250, context=None):
    return Position(symbol="X", setup="A", trading_date=str(DAY), strategy_id="s", strategy_version=1,
                    option_type="CE", expiry=DAY, strike=100.0, qty=qty, entry=entry, entry_at=at(DAY, 9, 30),
                    risk_per_unit=2.0, risk_capped=False, stop=98.0, target=104.0, context=context or {})


# ---------------- the spread on one position ----------------
costs.configure(0)
p0 = close_position(pos(), 103.0, at(DAY, 10, 0), "trail-stop")
check("spread 0: untouched", (p0.entry, p0.exit_price, round(p0.profit, 6), "spread" in p0.context),
      (100.0, 103.0, 750.0, False))
costs.configure(1)
p1 = close_position(pos(), 103.0, at(DAY, 10, 0), "trail-stop")
check("spread 1: entry +0.05, exit -0.05, P&L -2 x 0.05 x 250 = -25",
      (round(p1.entry, 4), round(p1.exit_price, 4), round(p1.profit, 6)), (100.05, 102.95, 725.0))
check("recorded on the trade", p1.context["spread"], {"ticks": 1, "tick": 0.05, "entryLast": 100.0, "exitLast": 103.0})
again = close_position(p1, p1.exit_price, at(DAY, 10, 1), "eod-flatten")
check("applied once only", (round(again.entry, 4), round(again.exit_price, 4)), (100.05, 102.95))
costs.configure(2)
p2 = close_position(pos(), 103.0, at(DAY, 10, 0), "stop")
check("spread 2: -2 x 2 x 0.05 x 250 = -50", round(p2.profit, 6), 700.0)
p3 = close_position(pos(entry=1.2, qty=5000, context={"tick": 0.01}), 1.25, at(DAY, 10, 0), "stop")
check("a one-paisa contract pays in its own tick: 2 x 2 x 0.01 x 5000 = 200 off a 250 gain",
      (round(p3.entry, 4), round(p3.exit_price, 4), round(p3.profit, 6)), (1.22, 1.23, 50.0))
p4 = close_position(pos(entry=0.1), 0.05, at(DAY, 10, 0), "stop")
check("an exit never goes under the floor", round(p4.exit_price, 4), 0.05)
costs.configure(0)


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


ALPHA = prices([(9, 15, 19, 1000), (9, 20, 24, 1024), (9, 25, 25, 1005.5), (9, 26, 26, 1008),
                (9, 27, 27, 1004.5), (9, 28, 59, 1006.5)])
SHORT = prices([(9, 15, 19, 978), (9, 20, 20, 972), (9, 21, 24, 970), (9, 25, 25, 974), (9, 26, 59, 971)])
FLAT = premium([(9, 15, 59, 25, 25, 25, 25)])


def alpha(seed_range=6.0):
    return Stock(symbol="ALPHA", ohlc=(1030.0, 970.0, 1000.0), chain=chain_dict(), prices=ALPHA, seed=1000.0,
                 atm=1020.0, premium=FLAT, history=((1010.0, 990.0, 1000.0),) * 14, seed_range=seed_range,
                 skew_per_strike=0.0)


def shorty():
    return Stock(symbol="SHORTY", ohlc=(1030.0, 970.0, 1000.0), chain=chain_dict(), prices=SHORT, seed=975.0,
                 atm=970.0, premium=FLAT, history=((1010.0, 990.0, 1000.0),) * 14, seed_range=6.0,
                 skew_per_strike=0.0)


def run(stocks, setups, ticks=0):
    costs.configure(ticks)
    try:
        ids, chosen = selection(setups)
        return replay_session(FakeArchive(DAY, stocks), DAY, [S.STRATEGIES[s] for s in ids], GATE_FLOORS,
                              setups=chosen)
    finally:
        costs.configure(0)


free, _ = run([alpha()], ["A-ATR600"], 0)
paid, _ = run([alpha()], ["A-ATR600"], 1)
check("an ATR600 session: the same trade, P&L lower by 2 x 0.05 x qty",
      [(p.entry_at, p.exit_reason, round(p.profit, 6)) for p in paid],
      [(p.entry_at, p.exit_reason, round(f.profit - 2 * 0.05 * f.qty, 6)) for p, f in zip(free, free)])
check("its tick was read off the contract", paid[0].context["tick"], 0.05)

eq_free, _ = run([shorty()], ["C-EQ"], 0)
eq_paid, _ = run([shorty()], ["C-EQ"], 1)
ps = eq_paid[0]
check("a cash short: sold 0.05 lower, bought back 0.05 higher (real prices), P&L -0.10 x shares",
      (round(cash.real_price(ps, ps.entry), 4), round(cash.real_price(ps, ps.exit_price), 4), round(ps.profit, 6)),
      (round(cash.real_price(eq_free[0], eq_free[0].entry) - 0.05, 4),
       round(cash.real_price(eq_free[0], eq_free[0].exit_price) + 0.05, 4),
       round(eq_free[0].profit - 0.10 * eq_free[0].qty, 6)))

# The stand-in's ATR stop costs ~Rs 172 on a 250 lot; one tick across the lot is 12.50 = 7%. Under
# the desk's 20% that passes; with the gate's cap set to 5% for this check it must be refused - and
# only in a realistic run (the cost-free run never applies the gate to an ATR rule).
cap = costs.STEP_CAP_PCT
costs.STEP_CAP_PCT = 5
try:
    tight_free, _ = run([alpha(seed_range=0.4)], ["A-ATR600"], 0)
    tight_paid, tn = run([alpha(seed_range=0.4)], ["A-ATR600"], 1)
finally:
    costs.STEP_CAP_PCT = cap
r = tight_free[0].context["atrStop"]["rupees"]
check("the step-cost gate on an ATR rule, on its own ATR risk: off cost-free, on when realistic",
      (len(tight_free), round(0.05 * 250 / r * 100, 1), tight_paid, tn["rejected"].get("step-too-costly")),
      (1, 7.3, [], 1))
check("at the desk's 20% the same trade passes in a realistic run", len(paid), 1)

# ---------------- fixed capital (and the 2x account rule: trades use half) ----------------
lg = Ledger(35000, fixed=True)
lg.balance = 90000
check("fixed: a balance of 90k still trades with half of 35k", (lg.trading_capital(), lg.free([])), (17500.0, 17500.0))
lg.balance = 20000
check("fixed: after losses half the smaller balance", lg.trading_capital(), 10000.0)
grow = Ledger(35000)
grow.balance = 90000
check("not fixed: half the whole balance", grow.trading_capital(), 45000.0)
check("the ledger report says so", (Ledger(35000, fixed=True).report()["fixedCapital"],
                                    Ledger(35000).report()["fixedCapital"]), (True, False))
held = SimpleNamespace(entry=100.0, qty=300, context={})          # Rs 30,000 of premium
rich = Ledger(70000, fixed=True)
rich.balance = 150000
check("fixed: 30k fits in half of 70k at a 150k balance; with 10k already open it does not",
      (rich.fits([], held), rich.fits([SimpleNamespace(entry=100.0, qty=100, context={})], held)), (True, False))

# ---------------- the run id ----------------
legs = ["C-ATR600", "A-ATR600", "B-ATR600"]
check("no spread, not fixed: the capital-only id", (run_key(legs, "2025-10-23", "2026-11-12", 35000),
                                                     run_key(legs, "2025-10-23", "2026-11-12", 35000, None, 0, False)),
      ("95f5d65b743a32a7", "95f5d65b743a32a7"))
check("spread 1 + fixed: its own id (key.ts pins the same)",
      run_key(legs, "2025-10-23", "2026-11-12", 35000, None, 1, True), "53b0c9b66fae9e3b")
check("fixed without a capital means nothing", run_key(legs, "2025-10-23", "2026-11-12", None, None, 0, True),
      run_key(legs, "2025-10-23", "2026-11-12"))
check("costs are off after each run", costs.spread_ticks(), 0)

print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL  " + f)
sys.exit(1 if failed else 0)
