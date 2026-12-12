"""The ADR-measured retrace - the desk's A/C entry ruler since long v9 / short v5.

The live rules arm when price comes within 0.4% of the 21 EMA and enter on a
0.2% turn off the pullback's extreme. The ADR variant measures both in the
stock's own 14-session average daily range instead (0.15 ADR and 0.075 ADR).
What this file pins down:

  - the ADR arithmetic, and that it refuses to invent an ADR from short history
  - the calibration: a stock on the measured median ADR behaves like the live rule
  - the worked examples, live vs ADR, on the same price path:
      a wild stock's real pullback the live rule misses, and the ADR rule takes
      a wild stock's noise the live rule enters on, and the ADR rule waits out
      a calm stock the live rule arms on too early, and the ADR rule arms closer in
      the closed-bar kill line, and the short's mirror of all of it
  - that the frozen desk entry (long v12 / short v8) and the ATR600 variants measure
    the retrace exactly this way (backtested as A/B/C-ADR, since deleted; live as
    v9 / v5 on 2026-11-15; v10 / v6 changed only the skew bar - test_pivot_skew.py)

    py -3.12 tests/test_adr.py
"""
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fake_archive import at
from backtest import strategies as S
from backtest.adr import AdrRuler, adr_pct, daily_range_pct
from backtest.levels import ConfirmedLevel, SymbolPlan
from backtest.signals import evaluate_symbol, initial_state

DAY = dt.date(2026, 10, 15)
# The desk's rule up to long v12 / short v8 (frozen in strategies.DESK_V12_*): from v13 / v9 the
# desk's A and C enter the ATR600U way (tests/test_desk_v13.py), so this file's controls - built
# on the v12 entry - replay the frozen copy.
LIVE_LONG, LIVE_SHORT = S.DESK_V12_LONG, S.DESK_V12_SHORT
# The ADR ruler's params, as the ATR600 variants carry them (frozen at their v1).
ADR_PARAMS = S.PIVOT_SKEW_PARAMS

# The percent rule the ADR rule replaced - long v8 / short v4, frozen here
# because the live mirror is the ADR rule now (long v9 / short v5). Everything
# but the entry ruler is the same.
ENTRY_KEYS_ADR = {"entryBasis", "adrPeriod", "adrZoneMultiple", "adrTurnMultiple"}
PCT = {**{k: v for k, v in ADR_PARAMS.items() if k not in ENTRY_KEYS_ADR},
       "emaZonePct": 0.4, "entryReboundPct": 0.2}

passed, failed = 0, []


def check(name, got, want):
    global passed
    if got == want:
        passed += 1
    else:
        failed.append(f"{name}\n      got  {got}\n      want {want}")


def close_to(a, b, tol=1e-9):
    return a is not None and b is not None and abs(a - b) <= tol


# ---------------- the arithmetic ----------------

check("a day's range is a percent of its close", daily_range_pct(1030, 970, 1000), 6.0)
check("a row with high under low is not a range", daily_range_pct(970, 1030, 1000), None)
check("nor is one with no close", daily_range_pct(1030, 970, 0), None)

d0 = dt.date(2026, 9, 1)
flat = [(d0 + dt.timedelta(days=i), 1010.0, 990.0, 1000.0) for i in range(14)]
check("14 sessions of a 2% range is an ADR of 2%", close_to(adr_pct(flat, 14), 2.0), True)
check("13 sessions is no ADR at all", adr_pct(flat[:13], 14), None)

# Twenty sessions: six old wide ones, then fourteen narrow ones. Only the last
# fourteen count, and order in the input does not matter.
old = [(d0 - dt.timedelta(days=10 - i), 1100.0, 900.0, 1000.0) for i in range(6)]
check("only the last 14 sessions count", close_to(adr_pct(list(reversed(old + flat)), 14), 2.0), True)

# A bad row is skipped rather than averaged in - and if that leaves fewer than
# 14, there is no ADR.
bad = flat[:13] + [(d0 + dt.timedelta(days=13), 990.0, 1010.0, 1000.0)]
check("a bad row is not averaged in", adr_pct(bad, 14), None)


# ---------------- the calibration ----------------
# Measured 2026-11-13: the median 14-session ADR across the desk's 186 stocks is
# 2.716% of price. A stock sitting exactly there must behave like the live rule.

def plan_with(adr, close=1000.0, resistance=None, support=None, marked=None):
    return SymbolPlan(symbol="TEST", close=close, lot_size=250, strike_step=10.0,
                      major_resistance=resistance, major_support=support,
                      marked=marked if marked is not None else
                      [lv for lv in (resistance, support) if lv is not None],
                      adr_pct=adr)


median = AdrRuler(plan_with(2.716), ADR_PARAMS)
check("the median stock's zone is the old 0.4%",
      abs(median.zone / 1000 * 100 - PCT["emaZonePct"]) < 0.01, True)
check("and its turn the old 0.2%",
      abs(median.turn / 1000 * 100 - PCT["entryReboundPct"]) < 0.005, True)

wild = AdrRuler(plan_with(3.5, close=1200.0), ADR_PARAMS)
check("a wild stock (3.5% ADR at 1200) gets a 6.30 zone", round(wild.zone, 4), 6.3)
check("and a 3.15 turn", round(wild.turn, 4), 3.15)
calm = AdrRuler(plan_with(1.0, close=1200.0), ADR_PARAMS)
check("a calm stock (1% ADR at 1200) gets a 1.80 zone", round(calm.zone, 4), 1.8)
check("and a 0.90 turn", round(calm.turn, 4), 0.9)


# ---------------- the worked examples, old percent rule vs ADR ----------------
# EMA held at 1200. The percent rule's zone is 0.4% of it - 4.80 - for every
# stock. "live" below means that rule, v8 / v4, as it was before the change.

def level(pivot, value, kind):
    return ConfirmedLevel(pivot, value, kind, value, 1000.0, 100.0, 0.1, 0.5)


RES = level("R1", 1205.0, "resistance")
SUP = level("S1", 1150.0, "support")


def drive(plan, params, path, setups, ema=1200.0):
    """Feeds a price path to one stock. Each step is a price, or (price, closed bar).

    Returns (signal, step it fired on, final state).
    """
    state = initial_state(plan)
    for i, step in enumerate(path):
        ltp, bar = step if isinstance(step, tuple) else (step, None)
        signal = evaluate_symbol(plan, state, params, ltp, ema, bar, at(DAY, 10, i),
                                 True, setups)
        if signal is not None:
            return signal, i, state
    return None, None, state


def long_plan(adr):
    # Closed below the resistance, so the first print above it is the break.
    return plan_with(adr, close=1200.0, resistance=RES, support=SUP)


LIVE, ADR = PCT, ADR_PARAMS

# Wild stock, a real pullback: breaks 1205, runs to 1240, comes back to 1205.50
# (5.50 off the EMA), then rallies.
path = [1210, 1240, 1205.5, 1212, 1230]
sig, _, state = drive(long_plan(None), LIVE, path, {"A"})
check("live: 5.50 off the EMA is outside 4.80, so the move is missed", sig, None)
check("live: still waiting for a retrace", state.note, "waiting for retrace")
sig, i, _ = drive(long_plan(3.5), ADR, path, {"A"})
check("ADR wild: 5.50 is inside its 6.30 zone, so it arms and enters", i, 3)
check("ADR wild: off the 1205.50 low", sig.retracement["extreme"] if sig else None, 1205.5)
check("ADR wild: the trade records its band",
      (round(sig.adr["zone"], 4), round(sig.adr["turn"], 4)) if sig else None, (6.3, 3.15))

# Wild stock, noise: pulls back to 1204, wiggles 2.50 up, then keeps falling.
path = [1210, 1240, 1204, 1206.5, 1203, 1201]
sig, i, _ = drive(long_plan(None), LIVE, path, {"A"})
check("live: enters on the 2.50 wiggle (needs 0.2% = 2.41)", (i, sig.spot if sig else None),
      (3, 1206.5))
sig, _, state = drive(long_plan(3.5), ADR, path, {"A"})
check("ADR wild: a 2.50 wiggle is not its 3.15 turn - no trade", sig, None)
check("ADR wild: still armed, off the deepening low", round(state.zone_low, 2), 1201.0)

# Calm stock: pulls back only to 1203.50, then turns.
path = [1210, 1240, 1203.5, 1206.5]
sig, i, _ = drive(long_plan(None), LIVE, path, {"A"})
check("live: 3.50 off the EMA arms it, entry 1206.50", (i, sig.spot if sig else None), (3, 1206.5))
sig, _, state = drive(long_plan(1.0), ADR, path, {"A"})
check("ADR calm: 3.50 is outside its 1.80 zone - not a retrace yet", sig, None)
sig, i, _ = drive(long_plan(1.0), ADR, path + [1201.5, 1202.5], {"A"})
check("ADR calm: arms at 1201.50 and enters 0.90 up, closer to the EMA",
      (i, sig.spot if sig else None, sig.retracement["extreme"] if sig else None),
      (5, 1202.5, 1201.5))

# The kill line: a 5-minute bar closes at 1194, 6.00 under the EMA.
path = [1210, 1240, (1196, 1194)]
_, _, state = drive(long_plan(None), LIVE, path, {"A"})
check("live: a close 6.00 under the EMA is past 4.80 - setup dead", state.phase_a, "below")
_, _, state = drive(long_plan(3.5), ADR, path, {"A"})
check("ADR wild: inside its 6.30 - the setup lives, and arms", state.phase_a, "retraced")

# No ADR history: the retrace leg cannot arm, and says why.
sig, _, state = drive(long_plan(None), ADR, [1210, 1240, 1205.5, 1212], {"A"})
check("no ADR: setup A cannot arm", sig, None)
check("no ADR: and the note says why", state.note, "no ADR history")
# ...but setup B has no retrace to measure, so it is unaffected.
b_plan = plan_with(None, close=1200.0, resistance=RES, support=SUP, marked=[RES, SUP])
sig, _, _ = drive(b_plan, ADR, [1210], {"B"})
check("no ADR: setup B still trades", sig.setup if sig else None, "B")


# --- the short, mirrored -------------------------------------------------
SHORT_SUP = level("S1", 1195.0, "support")


def short_plan(adr):
    # Closed above the support, so the first print below it is the break.
    return plan_with(adr, close=1200.0, support=SHORT_SUP, marked=[SHORT_SUP])


path = [1190, 1160, 1194.5, 1188]
sig, _, _ = drive(short_plan(None), PCT, path, {"C"})
check("live short: a rally to 5.50 under the EMA is outside 4.80 - missed", sig, None)
sig, i, _ = drive(short_plan(3.5), ADR_PARAMS, path, {"C"})
check("ADR short: inside 6.30, arms off the 1194.50 high and rolls over",
      (i, sig.setup if sig else None, sig.retracement["extreme"] if sig else None),
      (3, "C", 1194.5))

# The short's kill line: a bar closing 6.00 back above the EMA.
_, _, state = drive(short_plan(None), PCT, [1190, 1160, (1204, 1206)], {"C"})
check("live short: a close 6.00 over the EMA kills it", state.phase_c, "above")
_, _, state = drive(short_plan(3.5), ADR_PARAMS, [1190, 1160, (1204, 1206)], {"C"})
check("ADR short: inside 6.30 it survives and arms", state.phase_c, "retraced")


# ---------------- the desk still measures the retrace this way ----------------
# Long v9 / short v5 went live as the ADR rule, unchanged. Long v10 / short v6 kept
# that entry and moved only the major-level skew bar (per pivot - test_pivot_skew.py
# pins that half). So the frozen v12 entry must still be exactly the ADR ruler's.

# Not the entry: the skew bar (v10 / v6) and the step-cost gate (v11 / v7).
SKEW_KEYS = {"resistanceSkew", "supportSkew", "pivotMinSkew", "maxStepCostOfRiskPct"}
for live_rule in (LIVE_LONG, LIVE_SHORT):
    check(f"{live_rule['id']} v{live_rule['version']} entry params are exactly the ADR ruler's",
          {k: v for k, v in live_rule["params"].items() if k not in SKEW_KEYS},
          {k: v for k, v in ADR_PARAMS.items() if k not in SKEW_KEYS})
check("live long is v12", LIVE_LONG["version"], 12)
check("live short is v8", LIVE_SHORT["version"], 8)


print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL  " + f)
sys.exit(1 if failed else 0)
