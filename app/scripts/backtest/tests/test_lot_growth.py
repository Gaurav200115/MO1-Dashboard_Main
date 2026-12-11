"""Lots that grow with the capital ledger's balance (2026-11-29). Backtest only.

What this file pins down:

  - the count: 1 lot per Rs 35,000 of balance (35,000 = 1, 70,000 = 2, ...), read
    at each entry, never coming down after a loss; without a lot step, 1 always
  - the size: rupees per trade (and the pullback floor/cap) scale with the lots,
    so stop, target and ladder sit at the same premium points as at 1 lot - the
    Rs 600 ladder is Rs 600 a lot, R 650 is Rs 650 a lot
  - a trade whose premium at that size does not fit is skipped, never shrunk
  - the run id: the lot step joins it only when set (key.ts pins the same id)

    py -3.12 tests/test_lot_growth.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fake_nifty import DAY, NiftyArchive, path
from settings import GATE_FLOORS
from backtest import strategies as S
from backtest.ledger import LOT_STEP_RUPEES, Ledger, scale_risk, scale_strategy
from backtest.runner import replay_session, run_key
from backtest.strategies import selection

passed, failed = 0, []


def check(name, got, want):
    global passed
    if got == want:
        passed += 1
    else:
        failed.append(f"{name}\n      got  {got}\n      want {want}")


class Closed:
    """Just enough of a closed position for Ledger.close."""

    def __init__(self, profit, qty=65, entry=100.0, exit_price=None):
        self.profit = profit
        self.qty = qty
        self.entry = entry
        self.exit_price = exit_price if exit_price is not None else entry + profit / qty
        self.context = {}
        self.option_type = "CE"
        self.symbol = "NIFTY"


# ---------------- the count ----------------
check("the lot step is Rs 35,000", LOT_STEP_RUPEES, 35000)
check("1 lot per Rs 35,000 of the usable half = per Rs 70,000 in the account",
      [Ledger(c, 35000).lots_now() for c in (70000, 100000, 139999, 140000, 209999, 210000)],
      [1, 1, 1, 2, 2, 3])
check("never under 1 lot, even below Rs 70,000", Ledger(20000, 35000).lots_now(), 1)
check("without a lot step: 1 lot whatever the balance",
      [Ledger(c).lots_now() for c in (35000, 70000, 350000)], [1, 1, 1])

lg = Ledger(70000, 35000)
lg.start_day(DAY)
lg.balance = 141000           # profit booked
check("Rs 1,41,000 of balance: 2 lots", lg.lots_now(), 2)
lg.balance = 104000           # then a loss
check("a loss back to Rs 1,04,000 keeps 2 lots (never down)", lg.lots_now(), 2)
lg.balance = 212000
check("Rs 2,12,000: 3 lots", lg.lots_now(), 3)
lg.end_day()
rep = lg.report()
check("the day row and the report carry the lots",
      (lg.days[0]["lots"], rep["lots"], rep["lotStepRupees"]), (3, 3, 35000.0))
check("a ledger without a lot step reports none", (Ledger(35000).report()["lotStepRupees"],
                                                   Ledger(35000).report()["lots"]), (None, 1))

# ---------------- the size ----------------
r = dict(S.ATR600_RISK)
check("1 lot: the risk unchanged, the same object", scale_risk(r, 1) is r, True)
r2 = scale_risk(r, 2)
check("2 lots: lots and the Rs 600 ladder unit double",
      (r2["lots"], r2["rupeesPerTrade"]), (2, 1200))
check("2 lots: nothing else moves",
      {k: v for k, v in r2.items() if k not in ("lots", "rupeesPerTrade")},
      {k: v for k, v in r.items() if k not in ("lots", "rupeesPerTrade")})
pb = scale_risk(S.PULLBACK_STOP_RISK, 3)
check("the pullback stop's floor and cap scale too",
      (pb["minRiskRupees"], pb["maxRiskRupees"]),
      (S.PULLBACK_STOP_RISK["minRiskRupees"] * 3, S.PULLBACK_STOP_RISK["maxRiskRupees"] * 3))
check("the rule itself is never changed",
      (S.ATR600_RISK["lots"], S.ATR600_RISK["rupeesPerTrade"]), (1, 600))
st = scale_strategy(S.NIFTY_BREAKOUT_RETRACE_21EMA_NATR2, 2)
check("scale_strategy: only the risk", ({k: v for k, v in st.items() if k != "risk"},
                                        st["risk"]["lots"]),
      ({k: v for k, v in S.NIFTY_BREAKOUT_RETRACE_21EMA_NATR2.items() if k != "risk"}, 2))


# ---------------- whole sessions ----------------
TWICE = path([(15, 19, 24000), (20, 24, 24260), (25, 25, 24050), (26, 26, 24075),
              (27, 29, 24075), (30, 34, 24260), (35, 35, 24080), (36, 59, 24105)])


def run(setups, ledger=None, **kw):
    strategy_ids, chosen = selection(list(setups))
    trades, notes = replay_session(NiftyArchive(TWICE, **kw), DAY, [S.STRATEGIES[s] for s in strategy_ids],
                                   GATE_FLOORS, setups=chosen, ledger=ledger)
    return trades, notes


def opening(t):
    stop = t.context.get("atrStop")
    return (round(t.entry - stop["stop"], 6), round(stop["target"] - t.entry, 6)) if stop else None


one, _ = run(("A-NATR2",))
two_ledger = Ledger(140000, 35000)
two, _ = run(("A-NATR2",), ledger=two_ledger)
check("no ledger: 1 lot (65)", [t.qty for t in one], [65, 65])
check("Rs 1,40,000 with lots growing: 2 lots (130) a trade", [t.qty for t in two], [130, 130])
check("the trades record their lots", [t.context.get("lots") for t in two], [2, 2])
check("same entries, same opening stop and target in premium points",
      [(t.entry_at, t.entry, opening(t)) for t in two], [(t.entry_at, t.entry, opening(t)) for t in one])
check("the Rs 600 ladder is Rs 600 a lot: Rs 1,200 at 2 lots",
      [t.context["atrStop"]["ladderRupees"] for t in two], [1200, 1200])
check("R in rupees doubles with the lots",
      [round(t.context["atrStop"]["rupees"], 6) for t in two],
      [round(2 * t.context["atrStop"]["rupees"], 6) for t in one])
check("same exits, profit doubles",
      [(t.exit_at, t.exit_price, t.exit_reason, round(t.profit, 6)) for t in two],
      [(t.exit_at, t.exit_price, t.exit_reason, round(2 * t.profit, 6)) for t in one])

flat, _ = run(("A-NATR2",), ledger=Ledger(140000))
check("Rs 1,40,000 without lots growing: still 1 lot", [t.qty for t in flat], [65, 65])

fixed_one, _ = run(("A-NIFTY",))
fixed_two, _ = run(("A-NIFTY",), ledger=Ledger(140000, 35000))
check("R 650 rule: Rs 650 a lot - 2 lots risk Rs 1,300, stop still 10 points",
      [(t.qty, round(t.risk_per_unit, 6), round(t.risk_per_unit * t.qty, 2)) for t in fixed_two],
      [(130, 10.0, 1300.0)])
check("R 650 rule: same exit as at 1 lot",
      [(t.exit_at, t.exit_reason) for t in fixed_two], [(t.exit_at, t.exit_reason) for t in fixed_one])

dear, notes_d = run(("A-NATR2",), ledger=Ledger(140000, 35000), premium=600.0)
check("premium 600 x 130 = Rs 78,000 does not fit the usable Rs 70,000: skipped, not taken at 1 lot",
      (dear, dict(notes_d["rejected"]).get("not enough capital (ledger)")), ([], 2))


# ---------------- the run id ----------------
legs = ["C-ATR600", "A-ATR600", "B-ATR600"]
check("without a lot step: the id is the capital-only id (unchanged)",
      run_key(legs, "2025-10-23", "2026-11-12", 35000), "95f5d65b743a32a7")
check("with the Rs 35,000 lot step: its own id (key.ts pins the same)",
      run_key(legs, "2025-10-23", "2026-11-12", 35000, 35000), "57530115f08b2164")


print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL  " + f)
sys.exit(1 if failed else 0)
