"""B on the ATR stop, A-BATR / B-BATR / C-BATR (2026-12-30, Gaurav: "test B also on the ATR basis").

  - the definition: the desk's long v14 / short v10 exactly, with B's risk = U_STOP_RISK (A's and C's)
  - A-BATR and C-BATR trade exactly as the desk's A and C; B-BATR takes the desk's B trade with the
    capped 5-min ATR stop and the Rs 600 ladder instead of the 550
  - the three run together, B-BATR runs alone, and the set never mixes with the desk or another variant
  - setups.ts lists the same three legs; the live desk's mirror is untouched

    py -3.12 tests/test_b_atr.py
"""
import datetime as dt
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fake_archive import FakeArchive, Stock, at, flat_premium
from settings import GATE_FLOORS
from backtest import atr_stop
from backtest import strategies as S
from backtest.runner import replay_session
from backtest.strategies import risk_of, selection

DAY = dt.date(2026, 10, 15)
passed, failed = 0, []


def check(name, got, want):
    global passed
    if got == want:
        passed += 1
    else:
        failed.append(f"{name}\n      got  {got}\n      want {want}")


LONG, SHORT = S.BREAKOUT_RETRACE_21EMA, S.BREAKDOWN_RETRACE_21EMA
BL, BS = S.B_ATR_LONG, S.B_ATR_SHORT

# ---------------- the definition ----------------
check("setups, legs, book, version", (BL["setups"], BS["setups"], BL["legs"], BS["legs"], BL["book"], BS["book"],
                                      BL["version"], BS["version"], BL["backtestOnly"]),
      (["A-BATR", "B-BATR"], ["C-BATR"], {"A-BATR": "A", "B-BATR": "B"}, {"C-BATR": "C"}, "desk-b-atr",
       "desk-b-atr", 1, 1, True))
check("entry params are the desk's live ones", (BL["params"], BS["params"]), (LONG["params"], SHORT["params"]))
check("B: the desk's risk with A's and C's stop on top", risk_of(BL, "B-BATR"), dict(S.SHARED_RISK, **S.U_STOP_RISK))
check("... the capped 5-min ATR, cost at +900, the Rs 600 ladder",
      {k: risk_of(BL, "B-BATR")[k] for k in ("stopBasis", "atrStopDivisor", "atrMaxRiskRupees", "breakevenAtR",
                                              "rupeesPerTrade", "ladderBasis")},
      {"stopBasis": "atr", "atrStopDivisor": 1, "atrMaxRiskRupees": 1000, "breakevenAtR": 1.5,
       "rupeesPerTrade": 600, "ladderBasis": "fixed"})
check("A and C: exactly the desk's", (risk_of(BL, "A-BATR"), risk_of(BS, "C-BATR")),
      (risk_of(LONG, "A"), risk_of(SHORT, "C")))
check("the ATR stop applies to B-BATR; the desk's B stays on the 550",
      (atr_stop.applies(BL, "B-BATR"), atr_stop.applies(LONG, "B")), (True, False))
check("the desk itself is unchanged", (LONG["version"], SHORT["version"], risk_of(LONG, "B")), (14, 10, S.SHARED_RISK))
check("the live desk's registry mirror is untouched", S.check_against_registry(), [])


def refused(ids):
    try:
        selection(ids)
    except SystemExit:
        return True
    return False


check("A-BATR B-BATR C-BATR run together", selection(["A-BATR", "B-BATR", "C-BATR"])[0],
      ["breakdown-retrace-21ema-batr", "breakout-retrace-21ema-batr"])
check("B-BATR runs alone", selection(["B-BATR"])[1], {"breakout-retrace-21ema-batr": {"B-BATR"}})
check("never with the desk's legs", refused(["A", "B-BATR", "C"]), True)
check("nor with ATR600U / ATR600", (refused(["A-ATR600U", "B-BATR"]), refused(["B-BATR", "C-ATR600"])), (True, True))

ts = (Path(__file__).resolve().parents[3] / "src" / "lib" / "backtest" / "setups.ts").read_text(encoding="utf-8")
block = ts[ts.index("B on the ATR stop (2026-12-30"):ts.index("B on the ATR stop, on NIFTY (2026-12-31")]
rows = re.findall(r'\["([ABC])", "([\w-]+)", "[^"]*", "(LONG|SHORT)"\]', block)
check("setups.ts lists the same three legs, strategies and sides",
      sorted((f"{leg}-BATR", f"{sid}-batr", side) for leg, sid, side in rows),
      sorted((s, m["strategy"], m["side"]) for s, m in S.SETUPS.items() if s.endswith("-BATR")))
check("... at version 1 in book desk-b-atr", ('book: "desk-b-atr"' in block, "version: 1," in block), (True, True))


# ---------------- whole sessions ----------------
# The desk's own fixtures (test_desk_v13.py): ALPHA breaks R1 1,022.92 and re-breaks at 09:40 (A way 1);
# LONGY holds S1 and crosses R1 while over the EMA (B).
def chain_dict():
    return {float(k): (1000.0, 100.0) if k == 1020 else (100.0, 1000.0) if k == 980 else (500.0, 500.0)
            for k in range(900, 1121, 10)}


def prices(spec):
    return {at(DAY, h, m): float(price) for h, first, last, price in spec for m in range(first, last + 1)}


def b_stock():
    return Stock(symbol="LONGY", ohlc=(1030.0, 970.0, 1000.0), chain=chain_dict(),
                 prices=prices([(9, 15, 19, 1000), (9, 20, 59, 1025)]), seed=1000.0, atm=1020.0,
                 premium=flat_premium(DAY, 30.0), history=((1010.0, 990.0, 1000.0),) * 14, seed_range=6.0)


def a_stock(short=False):
    spec = [(9, 15, 19, 1000), (9, 20, 24, 1024), (9, 25, 39, 1000), (9, 40, 59, 1025)]
    seed = 1000.0
    if short:
        spec, seed = [(h, a, b, round(2000 - x, 2)) for h, a, b, x in spec], 2000 - seed
    prem = {at(DAY, h, m): (25.0, 25.0, 25.0, 25.0) for h in (9, 10, 11, 12, 13) for m in range(60)
            if not (h == 9 and m < 15)}
    return Stock(symbol="SHORTY" if short else "ALPHA", ohlc=(1030.0, 970.0, 1000.0), chain=chain_dict(),
                 prices=prices(spec), seed=seed, atm=980.0 if short else 1020.0, premium=prem,
                 history=((1010.0, 990.0, 1000.0),) * 14, seed_range=6.0, skew_per_strike=0.0)


def trades(stock, setups):
    ids, chosen = selection(setups)
    return replay_session(FakeArchive(DAY, [stock]), DAY, [S.STRATEGIES[s] for s in ids], GATE_FLOORS,
                          setups=chosen)[0]


def shape(p):
    return (p.entry_at, p.entry, p.stop, p.target, p.exit_at, p.exit_price, p.exit_reason)


desk_b, atr_b = trades(b_stock(), ["B"]), trades(b_stock(), ["B-BATR"])
check("B-BATR enters where the desk's B does", [(p.entry_at, p.entry) for p in atr_b],
      [(p.entry_at, p.entry) for p in desk_b])
check("the desk's B: the 550, no ATR stop",
      [(round(p.risk_per_unit * p.qty, 6), "atrStop" in p.context) for p in desk_b], [(550.0, False)])
s = atr_b[0].context["atrStop"]
check("B-BATR: the 5-min ATR stop, capped at Rs 1,000 a lot, the Rs 600 ladder",
      (atr_b[0].setup, round(atr_b[0].risk_per_unit * atr_b[0].qty, 6) <= 1000.0, s["ladderRupees"],
       round((atr_b[0].target - atr_b[0].entry) * atr_b[0].qty, 6)),
      ("B-BATR", True, 600, 1200.0))
check("... a different stop from the desk's B", atr_b[0].stop != desk_b[0].stop, True)

check("one A and one C trade on these prices", (len(trades(a_stock(), ["A"])), len(trades(a_stock(True), ["C"]))),
      (1, 1))
check("A-BATR takes the desk's A trade, the same stop and exit",
      [shape(p) for p in trades(a_stock(), ["A-BATR"])], [shape(p) for p in trades(a_stock(), ["A"])])
check("C-BATR takes the desk's C trade, the same stop and exit",
      [shape(p) for p in trades(a_stock(short=True), ["C-BATR"])],
      [shape(p) for p in trades(a_stock(short=True), ["C"])])

print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL  " + f)
sys.exit(1 if failed else 0)
