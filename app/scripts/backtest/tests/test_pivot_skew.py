"""The skew threshold per pivot - the desk's major-level pick since long v10 / short v6.

The pick used to be the closest-gap confirmed level whose skew clears 4x
(resistance) or 5x (support). Per pivot: R1, R3, S1, S3 need 5x or more; R2, S2,
P qualify at any skew. Closest gap still wins among those that qualify. Backtested
first as A/B/C-SK (since deleted), then taken live unchanged. What this file pins down:

  - the definition: the desk's table, shared by both rules and the backtest variants
  - the pick: an R1 under 5x loses to an R2 at 2x; exactly 5.00x passes; S2 and P
    qualify at any skew; a lone R3 under 5x leaves no major at all
  - a real overnight plan: only the majors move, setup B's levels do not

    py -3.12 tests/test_pivot_skew.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backtest import strategies as S
from backtest.levels import ConfirmedLevel, pick_major, pick_major_per_pivot, plan_for_stock

TABLE = S.PIVOT_MIN_SKEW
LIVE = S.BREAKOUT_RETRACE_21EMA["params"]
# The 4x / 5x pick (long v9 / short v5), for comparison: the frozen entry params with the per-side
# bars in place of the table.
OLD = dict({k: v for k, v in S.PIVOT_SKEW_PARAMS.items() if k != "pivotMinSkew"},
           resistanceSkew=4, supportSkew=5)

passed, failed = 0, []


def check(name, got, want):
    global passed
    if got == want:
        passed += 1
    else:
        failed.append(f"{name}\n      got  {got}\n      want {want}")


# ---------------- the definition ----------------

check("5x for R1, R3, S1, S3; any skew for R2, S2, P", TABLE,
      {"R1": 5, "R3": 5, "S1": 5, "S3": 5, "R2": 0, "S2": 0, "P": 0})
check("the long and the short read it", (LIVE["pivotMinSkew"], S.BREAKDOWN_RETRACE_21EMA["params"]["pivotMinSkew"]),
      (TABLE, TABLE))
check("the per-side 4x / 5x bars are not carried",
      ("resistanceSkew" in LIVE, "supportSkew" in LIVE), (False, False))
check("the frozen v12 desk and the ATR600 variants read the same table",
      (S.DESK_V12_LONG["params"]["pivotMinSkew"], S.PIVOT_SKEW_PARAMS["pivotMinSkew"]), (TABLE, TABLE))


# ---------------- the pick ----------------

def res(pivot, skew, gap):
    """A resistance with the given call/put skew and strike gap."""
    put = 100.0
    return ConfirmedLevel(pivot, 1000.0, "resistance", 1000.0, skew * put, put, gap, 1.0)


def sup(pivot, skew, gap):
    call = 100.0
    return ConfirmedLevel(pivot, 1000.0, "support", 1000.0, call, skew * call, gap, 1.0)


def picked(level):
    return level.pivot if level is not None else None


levels = [res("R1", 4.5, 0.10), res("R2", 2.0, 0.30)]
check("live: R1 at 4.5x clears 4x and wins on gap", picked(pick_major(levels, "resistance", 4)), "R1")
check("per pivot: R1 at 4.5x is out, R2 at 2x takes it",
      picked(pick_major_per_pivot(levels, "resistance", TABLE)), "R2")

levels = [res("R1", 6.0, 0.20), res("R2", 2.0, 0.10)]
check("per pivot: both qualify, so the closer R2 wins",
      picked(pick_major_per_pivot(levels, "resistance", TABLE)), "R2")
check("live: R2 at 2x could not compete", picked(pick_major(levels, "resistance", 4)), "R1")

check("a lone R3 at 4.5x leaves no major resistance",
      picked(pick_major_per_pivot([res("R3", 4.5, 0.1)], "resistance", TABLE)), None)
check("exactly 5.00x passes, as 'above 4x' does live",
      picked(pick_major_per_pivot([res("R1", 5.0, 0.1)], "resistance", TABLE)), "R1")
check("4.99x does not", picked(pick_major_per_pivot([res("R1", 4.99, 0.1)], "resistance", TABLE)), None)

one_sided = ConfirmedLevel("R3", 1000.0, "resistance", 1000.0, 500.0, 0.0, 0.2, 1.0)
check("a one-sided strike is infinite skew and qualifies",
      picked(pick_major_per_pivot([one_sided], "resistance", TABLE)), "R3")

levels = [sup("S2", 3.0, 0.10), sup("S1", 6.0, 0.30)]
check("live support: S2 at 3x is under 5x, so S1", picked(pick_major(levels, "support", 5)), "S1")
check("per pivot: S2 qualifies at any skew and is closer",
      picked(pick_major_per_pivot(levels, "support", TABLE)), "S2")
check("P as a support qualifies at 2x",
      picked(pick_major_per_pivot([sup("P", 2.0, 0.1)], "support", TABLE)), "P")
check("S3 at 4.9x does not",
      picked(pick_major_per_pivot([sup("S3", 4.9, 0.1)], "support", TABLE)), None)
check("a pivot missing from the table never qualifies",
      picked(pick_major_per_pivot([res("R1", 50.0, 0.1)], "resistance", {"R2": 0})), None)
check("a support is never picked as a resistance",
      picked(pick_major_per_pivot([sup("S2", 9.0, 0.1)], "resistance", TABLE)), None)


# ---------------- a real overnight plan ----------------
# Previous session 1030 / 970 / 1000: P 1000 (a support - the close is on it),
# R1 1022.92, R2 1037.08, S1 977.08. Strike 1020 confirms R1, 1040 confirms R2,
# 980 confirms S1; everything else is balanced and confirms nothing.

def chain(call_put):
    out = []
    for k in range(960, 1061, 10):
        call, put = call_put.get(k, (500.0, 500.0))
        out.append((float(k), call, put))
    return out


SESSION = (1030.0, 970.0, 1000.0)
two_resistances = chain({1020: (450.0, 100.0), 1040: (250.0, 100.0), 980: (100.0, 1000.0)})
old = plan_for_stock("TEST", SESSION, two_resistances, 250, 10.0, OLD)
sk = plan_for_stock("TEST", SESSION, two_resistances, 250, 10.0, LIVE)
check("4x / 5x plan (v9): R1 at 4.5x is the major resistance", picked(old.major_resistance), "R1")
check("per-pivot plan: R1 is out, R2 at 2.5x is the major resistance", picked(sk.major_resistance), "R2")
check("S1 at 10x is the major support in both", (picked(old.major_support), picked(sk.major_support)),
      ("S1", "S1"))
check("setup B's levels are the same in both plans",
      [lv.pivot for lv in sk.marked], [lv.pivot for lv in old.marked])

weak_r1_only = chain({1020: (450.0, 100.0), 980: (100.0, 1000.0)})
sk = plan_for_stock("TEST", SESSION, weak_r1_only, 250, 10.0, LIVE)
check("R1 at 4.5x alone: no major resistance, the support still stands",
      (picked(sk.major_resistance), picked(sk.major_support)), (None, "S1"))


print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL  " + f)
sys.exit(1 if failed else 0)
