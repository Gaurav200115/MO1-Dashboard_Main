"""A-U05 / C-U05 (2026-12-12): the desk's ATR600U A and C with the 0.8% band made 0.5%.

  - the definition: the desk's long v14 / short v10 A and C (no B), frozen at v1, plus
    levelBandPct 0.5 and nearLevelPct 0.5 - nothing else differs; the desk itself is unchanged
  - levels: a strike 0.6% from its pivot confirms it at 0.8% (the desk) and not at 0.5%
  - Current Special at 0.5%: a candle more than 0.5% past the level is not the break; the first
    later candle trading back within 0.5% (and still clear of the level) is; a normal break is as before
  - whole sessions through the runner: same entry as the desk on a tight level and a normal break;
    no trade on a level only the 0.8% band confirms; a gap far past the level waits to come back

    py -3.12 tests/test_u05.py
"""
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fake_archive import DEFAULT_ADR_PCT, FakeArchive, Stock, at
from settings import GATE_FLOORS
from backtest import strategies as S
from backtest.levels import BAND_MAX_PCT, ConfirmedLevel, SymbolPlan, confirm_levels, plan_for_stock
from backtest.runner import replay_session
from backtest.signals import evaluate_symbol, initial_state
from backtest.strategies import selection

DAY = dt.date(2026, 10, 15)
passed, failed = 0, []


def check(name, got, want):
    global passed
    if got == want:
        passed += 1
    else:
        failed.append(f"{name}\n      got  {got}\n      want {want}")


LONG, SHORT = S.BREAKOUT_RETRACE_21EMA, S.BREAKDOWN_RETRACE_21EMA
A05, C05 = S.STRATEGIES["breakout-retrace-21ema-u05"], S.STRATEGIES["breakdown-retrace-21ema-u05"]

# ---------------- the definition ----------------
check("two legs, A and C, no B", (A05["setups"], C05["setups"]), (["A-U05"], ["C-U05"]))
check("each runs the desk's own leg", (A05["legs"], C05["legs"]), ({"A-U05": "A"}, {"C-U05": "C"}))
check("their own book, backtest only, v1",
      (S.book_of(A05), S.book_of(C05), A05["backtestOnly"], A05["version"], C05["version"]),
      ("desk-u05", "desk-u05", True, 1, 1))
check("params: the desk's plus the two bands, nothing else",
      ({k: v for k, v in A05["params"].items() if k not in S.U05_BAND} == LONG["params"],
       {k: v for k, v in C05["params"].items() if k not in S.U05_BAND} == SHORT["params"],
       A05["params"]["levelBandPct"], A05["params"]["nearLevelPct"]),
      (True, True, 0.5, 0.5))
check("the latest ATR600U entry: wick rule and real pullback first",
      (A05["params"]["uEntry"], A05["params"]["uWickClear"], A05["params"]["uPullbackFirst"]), (True, True, True))
check("risk: the desk's A / C - ATR stop capped Rs 1,000, Rs 600 ladder",
      (S.risk_of(A05, "A-U05") == S.risk_of(LONG, "A"), S.risk_of(C05, "C-U05") == S.risk_of(SHORT, "C"),
       S.risk_of(A05, "A-U05")["atrMaxRiskRupees"], S.risk_of(A05, "A-U05")["stopBasis"]),
      (True, True, 1000, "atr"))
check("the desk is untouched: no band keys, 0.8 in the scan",
      ("levelBandPct" in LONG["params"], "nearLevelPct" in SHORT["params"], BAND_MAX_PCT), (False, False, 0.8))
check("the mirror still matches registry.ts", S.check_against_registry(), [])
check("not mixable with the desk's legs", S.book_of(A05) != S.book_of(LONG), True)

# ---------------- levels: the night scan at 0.5% ----------------
PIVOTS = [("R1", 1000.0, "resistance")]
OI = [(1006.0, "resistance", 900.0, 100.0)]          # 0.6% from the pivot
check("a strike 0.6% away confirms the level at 0.8%", len(confirm_levels(PIVOTS, OI, 990.0)), 1)
check("and not at 0.5%", confirm_levels(PIVOTS, OI, 990.0, 0.5), [])
check("0.4% away confirms at 0.5%", len(confirm_levels(PIVOTS, [(1004.0, "resistance", 900.0, 100.0)], 990.0, 0.5)), 1)

# ---------------- Current Special at 0.5%: the break ----------------
RES = ConfirmedLevel("R2", 1000.0, "resistance", 1000.0, 500.0, 100.0, 0.0, 1.0)
SUP = ConfirmedLevel("S2", 1000.0, "support", 1000.0, 100.0, 600.0, 0.0, 1.0)


def plan(close, resistance=None, support=None):
    return SymbolPlan(symbol="TEST", close=close, lot_size=250, strike_step=10.0,
                      major_resistance=resistance, major_support=support,
                      marked=[x for x in (resistance, support) if x is not None], adr_pct=DEFAULT_ADR_PCT)


def phases(rule, leg, close, ema, candles):
    p = plan(close, resistance=RES if leg == "A" else None, support=SUP if leg == "C" else None)
    state = initial_state(p)
    out = []
    for i, (c, lo, hi) in enumerate(candles):
        evaluate_symbol(p, state, rule["params"], c, ema, ema, at(DAY, 9, 15 + i), True, {leg}, low=lo, high=hi)
        out.append(state.phase_a if leg == "A" else state.phase_c)
    return out


# A on R2 = 1,000; band to 1,005. Closed under it yesterday, opens 1.5% over it.
GAP_A = [(1015, 1012, 1016),       # whole candle over, but nothing within 0.5%: not the break
         (1010, 1006, 1011),       # still over 1,005
         (1004, 1002, 1008)]       # trades back to 1,002 (within 0.5%), clear of the level: the break
check("A: a gap 1.5% past the level waits for price back within 0.5%",
      phases(A05, "A", 990, 990, GAP_A), ["below", "below", "crossed"])
check("the desk takes the gap as the break at once", phases(LONG, "A", 990, 990, GAP_A),
      ["crossed", "crossed", "crossed"])
NORMAL_A = [(995, 994, 996), (1003, 1001, 1004)]
check("A: a normal break (low within 0.5%) breaks as the desk", phases(A05, "A", 990, 990, NORMAL_A),
      phases(LONG, "A", 990, 990, NORMAL_A))
check("a low exactly at +0.5% counts", phases(A05, "A", 990, 990, [(1008, 1005, 1009)]), ["crossed"])
check("no low given: the close alone", phases(A05, "A", 990, 990, [(1008, None, None), (1004, None, None)]),
      ["below", "crossed"])
check("the wick rule still applies inside the band", phases(A05, "A", 990, 990, [(1003, 999, 1004)]), ["below"])

GAP_C = [(985, 984, 988), (990, 989, 994), (996, 992, 998)]   # S2 = 1,000; band down to 995
check("C: the mirror - a gap 1.5% under waits for price back within 0.5%",
      phases(C05, "C", 1010, 1010, GAP_C), ["above", "above", "broken"])
check("the desk breaks at once", phases(SHORT, "C", 1010, 1010, GAP_C), ["broken", "broken", "broken"])


# ---------------- whole sessions, through the runner ----------------
# ALPHA: R1 1,022.92. The desk's chain confirms it with call OI at 1,020 (0.29% away - inside both
# bands); WIDE moves that OI to 1,030 (0.69% away - inside 0.8%, outside 0.5%).
def chain_dict(res_strike=1020):
    return {float(k): (1000.0, 100.0) if k == res_strike else (100.0, 1000.0) if k == 980 else (500.0, 500.0)
            for k in range(900, 1121, 10)}


def prices(spec):
    out = {}
    for h, first, last, price in spec:
        for m in range(first, last + 1):
            out[at(DAY, h, m)] = float(price)
    return out


PREM = {at(DAY, h, m): (25.0, 25.0, 25.0, 25.0) for h in (9, 10, 11, 12, 13) for m in range(60)
        if not (h == 9 and m < 15)}


def run(spec, setups, res_strike=1020, seed=1000.0):
    ids, chosen = selection(setups)
    rules = [S.STRATEGIES[s] for s in ids]
    stock = Stock(symbol="ALPHA", ohlc=(1030.0, 970.0, 1000.0), chain=chain_dict(res_strike),
                  prices=prices(spec), seed=seed, atm=1020.0, premium=PREM,
                  history=((1010.0, 990.0, 1000.0),) * 14, seed_range=6.0, skew_per_strike=0.0)
    out, _ = replay_session(FakeArchive(DAY, [stock]), DAY, rules, GATE_FLOORS, setups=chosen)
    return [(p.setup, p.entry_at.strftime("%H:%M"), (p.context.get("retracement") or {}).get("path"))
            for p in out]


WAY1 = [(9, 15, 19, 1000), (9, 20, 24, 1024), (9, 25, 39, 1000), (9, 40, 59, 1025)]
check("a tight level and a normal break: the same trade as the desk's A",
      (run(WAY1, ["A-U05"]), run(WAY1, ["A"])), ([("A-U05", "09:40", "re-break")], [("A", "09:40", "re-break")]))
# The night scan on its own: OI at 1,030 sits 0.68% from R2 (1,037.08) - the desk's major
# resistance; at 0.5% there is no resistance level at all, so A-U05 has nothing to break.
WIDE = [(float(k), *chain_dict(1030)[float(k)]) for k in range(900, 1121, 10)]
desk_plan = plan_for_stock("ALPHA", (1030.0, 970.0, 1000.0), WIDE, 250, 10.0, LONG["params"])
u05_plan = plan_for_stock("ALPHA", (1030.0, 970.0, 1000.0), WIDE, 250, 10.0, A05["params"])
check("a level only the 0.8% band confirms: the desk has it, -U05 does not",
      (desk_plan.major_resistance.pivot, round(desk_plan.major_resistance.gap_pct, 2),
       u05_plan.major_resistance if u05_plan else None),
      ("R2", 0.68, None))
check("and the runner trades accordingly: no A-U05 trade on that chain", run(WAY1, ["A-U05"], res_strike=1030), [])

print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL  " + f)
sys.exit(1 if failed else 0)
