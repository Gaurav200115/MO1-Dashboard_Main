"""The live desk's long v13 / short v9 (2026-12-10): ATR600U for setups A and C, B unchanged.

The backtest's A / B / C are the desk's rule, so a run of them is a backtest of what goes live:

  - the definition: v12's params plus U_ENTRY_PARAMS (uEntry, 0.15%, real pullback first); A's and
    C's legRisk = U_STOP_RISK (full 5-min ATR, cap Rs 1,000, Rs 600 ladder, cost at +900); B on the
    plain 550 - and registry.ts says exactly the same (the drift check, and that it catches drift)
  - way 1 and the capped ATR stop on A, exactly as A-ATR600U
  - way 2 only after a close above the EMA since the break: a stock that breaks the level but is
    under the EMA is not bought on its next close (A-ATR600U v1 bought it), and is bought once it
    has closed over the EMA and come back to it
  - C: the mirror
  - B: the same trade as v12, on the 550

Long v14 / short v10 (same day) keep all of it and add the wick rule (uWickClear), tested in
test_desk_v14.py. These fixtures' candles are flat (no wicks), so the rules here read the same on both.

    py -3.12 tests/test_desk_v13.py
"""
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fake_archive import FakeArchive, Stock, at, flat_premium
from settings import GATE_FLOORS
from backtest import atr_stop
from backtest import strategies as S
from backtest.ledger import scale_strategy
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

# ---------------- the definition ----------------
check("live is long v14 / short v10", (LONG["version"], SHORT["version"]), (14, 10))
check("params: v12's plus the ATR600U entry, nothing else",
      ({k: v for k, v in LONG["params"].items() if k not in S.U_ENTRY_PARAMS} == S.DESK_V12_LONG["params"],
       {k: LONG["params"][k] for k in S.U_ENTRY_PARAMS}, SHORT["params"] == LONG["params"]),
      (True, {"uEntry": True, "uZonePct": 0.15, "uPullbackFirst": True, "uWickClear": True}, True))
check("the stop table", S.U_STOP_RISK,
      {"rupeesPerTrade": 600, "breakevenAtR": 1.5, "stopBasis": "atr", "atrPeriod": 14, "atrIntervalMinutes": 5,
       "atrStopDivisor": 1, "atrMaxRiskRupees": 1000, "ladderBasis": "fixed"})
check("the same as A-ATR600U's stop", {k: S.U_RISK[k] for k in S.U_STOP_RISK}, S.U_STOP_RISK)
check("A and C on it, B not", (LONG["legRisk"], SHORT["legRisk"]), ({"A": S.U_STOP_RISK}, {"C": S.U_STOP_RISK}))
check("B: the plain 550, unchanged", risk_of(LONG, "B"), S.SHARED_RISK)
check("the strategy's own risk is still the 550", (LONG["risk"], SHORT["risk"]), (S.SHARED_RISK, S.SHARED_RISK))
check("A: the 550's shape with the ATR stop on top", risk_of(LONG, "A"), dict(S.SHARED_RISK, **S.U_STOP_RISK))
check("C the same", risk_of(SHORT, "C"), risk_of(LONG, "A"))
check("the ATR stop applies to A and C, never B",
      (atr_stop.applies(LONG, "A"), atr_stop.applies(LONG, "B"), atr_stop.applies(SHORT, "C"),
       atr_stop.applies(LONG), atr_stop.applies(S.DESK_V12_LONG)), (True, False, True, True, False))
check("so a run of the desk reads the 5-min ATR(14)", atr_stop.in_run([LONG]), (14, 5))
check("the frozen v12 control has no ATR anywhere", atr_stop.in_run([S.DESK_V12_LONG, S.DESK_V12_SHORT]), None)
two = scale_strategy(LONG, 2)
check("2 lots: A's ladder and cap per lot (1,200 / 2,000), B's 550 too",
      (risk_of(two, "A")["rupeesPerTrade"], risk_of(two, "A")["atrMaxRiskRupees"], risk_of(two, "B")["rupeesPerTrade"],
       risk_of(two, "A")["lots"]), (1200, 2000, 1100, 2))
check("scaling never touches the registry's copy", LONG["legRisk"]["A"]["rupeesPerTrade"], 600)
check("NIFTY A/B/C-NATR2 keep the v12 entry", any(k in S.NIFTY_BREAKOUT_RETRACE_21EMA_NATR2["params"] for k in S.U_ENTRY_PARAMS),
      False)

# ---------------- registry.ts says the same ----------------
check("the mirror matches registry.ts", S.check_against_registry(), [])
saved = S.U_STOP_RISK["atrMaxRiskRupees"]
S.U_STOP_RISK["atrMaxRiskRupees"] = 900
drift = S.check_against_registry()
S.U_STOP_RISK["atrMaxRiskRupees"] = saved
check("a changed cap is caught", any("atrMaxRiskRupees" in d for d in drift), True)
S.U_ENTRY_PARAMS["uPullbackFirst"] = False
drift = S.check_against_registry()
S.U_ENTRY_PARAMS["uPullbackFirst"] = True
check("a dropped pullback rule is caught", any("uPullbackFirst" in d for d in drift), True)
saved_legs = LONG.pop("legRisk")
drift = S.check_against_registry()
LONG["legRisk"] = saved_legs
check("a long without A's legRisk is caught", any("legRisk" in d for d in drift), True)


# ---------------- whole sessions ----------------
# ALPHA: R1 1,022.92 confirmed at 1,020, S1 977.08 at 980 (test_atr600u.py's stock).
def chain_dict():
    return {float(k): (1000.0, 100.0) if k == 1020 else (100.0, 1000.0) if k == 980 else (500.0, 500.0)
            for k in range(900, 1121, 10)}


def prices(spec):
    out = {}
    for h, first, last, price in spec:
        for m in range(first, last + 1):
            out[at(DAY, h, m)] = float(price)
    return out


PREM = {at(DAY, h, m): (25.0, 25.0, 25.0, 25.0) for h in (9, 10, 11, 12, 13) for m in range(60)
        if not (h == 9 and m < 15)}


def stock(spec, seed, short=False, lot=250):
    return Stock(symbol="SHORTY" if short else "ALPHA", ohlc=(1030.0, 970.0, 1000.0), chain=chain_dict(),
                 prices=prices(spec), seed=seed, atm=980.0 if short else 1020.0, premium=PREM,
                 history=((1010.0, 990.0, 1000.0),) * 14, seed_range=6.0, skew_per_strike=0.0, lot=lot)


def trades(spec, setups, seed=1000.0, short=False, lot=250):
    if short:
        spec, seed = [(h, a, b, round(2000 - x, 2)) for h, a, b, x in spec], 2000 - seed
    ids, chosen = selection(setups)
    out, _ = replay_session(FakeArchive(DAY, [stock(spec, seed, short, lot)]), DAY,
                            [S.STRATEGIES[s] for s in ids], GATE_FLOORS, setups=chosen)
    return out


def run(spec, setups, seed=1000.0, short=False):
    return [(p.setup, p.entry_at.strftime("%H:%M"), (p.context.get("retracement") or {}).get("path"))
            for p in trades(spec, setups, seed, short)]


BREAK = [(9, 15, 19, 1000), (9, 20, 24, 1024)]
WAY1 = BREAK + [(9, 25, 39, 1000), (9, 40, 59, 1025)]
check("A way 1: the 09:40 re-break, as A-ATR600U", run(WAY1, ["A"]), [("A", "09:40", "re-break")])
check("A-ATR600U on the same prices", run(WAY1, ["A-ATR600U"]), [("A-ATR600U", "09:40", "re-break")])
t = trades(WAY1, ["A"])[0]
s = t.context["atrStop"]
check("A's trade: v14, ATR ~6 x 250 capped to 1,000 / 250 = 4.00 points, ladder 600",
      (t.strategy_version, s["capped"], s["points"], round(t.entry - t.stop, 6), round(t.risk_per_unit, 6),
       s["ladderRupees"], round((t.target - t.entry) * t.qty, 6)),
      (14, True, 4.0, 4.0, 4.0, 600, 1200.0))

# Way 2. The EMA seeded at 1,030 sits over the level (1,022.92).
WAY2 = [(9, 15, 19, 1000), (9, 20, 29, 1040), (9, 30, 30, 1028), (9, 31, 59, 1033)]
check("A way 2: broke at 1,040, over the EMA - the 09:30 close at 1,028 enters",
      run(WAY2, ["A"], seed=1030.0), [("A", "09:30", "ema-close")])
# The BEL / ONGC case: the break lands between the level and the EMA and stays there.
UNDER = [(9, 15, 19, 1000), (9, 20, 59, 1025)]
check("A-ATR600U v1 buys the first close after such a break", run(UNDER, ["A-ATR600U"], seed=1030.0),
      [("A-ATR600U", "09:21", "ema-close")])
check("v13 does not: no close above the EMA since the break", run(UNDER, ["A"], seed=1030.0), [])
LATER = [(9, 15, 19, 1000), (9, 20, 29, 1025), (9, 30, 44, 1045), (9, 45, 59, 1026)]
check("once it has closed over the EMA, the close back at it enters (09:45)",
      run(LATER, ["A"], seed=1030.0), [("A", "09:45", "ema-close")])

# C: the mirror (prices 2,000 - p).
for name, spec, seed, want in (("way 1", WAY1, 1000.0, [("C", "09:40", "re-break")]),
                               ("way 2", WAY2, 1030.0, [("C", "09:30", "ema-close")]),
                               ("no close below the EMA since the break", UNDER, 1030.0, []),
                               ("after a close below it", LATER, 1030.0, [("C", "09:45", "ema-close")])):
    check(f"C mirror - {name}", run(spec, ["C"], seed, short=True), want)
c = trades(WAY1, ["C"], short=True)[0]
check("C's trade: v10, the same capped stop on the put",
      (c.strategy_version, c.option_type, c.context["atrStop"]["points"], c.context["atrStop"]["ladderRupees"]),
      (10, "PE", 4.0, 600))


# ---------------- B: unchanged ----------------
def b_stock():
    # Holds above S1 and crosses R1 from below while over the EMA (test_strategies.py's setup B).
    return Stock(symbol="LONGY", ohlc=(1030.0, 970.0, 1000.0), chain=chain_dict(),
                 prices=prices([(9, 15, 19, 1000), (9, 20, 59, 1025)]), seed=1000.0, atm=1020.0,
                 premium=flat_premium(DAY, 30.0), history=((1010.0, 990.0, 1000.0),) * 14, seed_range=6.0)


def b_trades(rules):
    ids, chosen = selection(["B"])
    return replay_session(FakeArchive(DAY, [b_stock()]), DAY, rules, GATE_FLOORS, setups=chosen)[0]


v13, v12 = b_trades([LONG]), b_trades([S.DESK_V12_LONG])
check("B takes the same trade as under v12",
      [(p.setup, p.entry_at, p.entry, p.stop, p.target, p.exit_at, p.exit_price) for p in v13],
      [(p.setup, p.entry_at, p.entry, p.stop, p.target, p.exit_at, p.exit_price) for p in v12])
check("on the 550 over the lot, no ATR stop",
      [(p.strategy_version, round(p.risk_per_unit * p.qty, 6), "atrStop" in p.context) for p in v13],
      [(14, 550.0, False)])

print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL  " + f)
sys.exit(1 if failed else 0)
