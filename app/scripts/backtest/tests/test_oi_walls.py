"""Stronger OI walls - A/B/C-WALL3 and A/B/C-WALL5 (levels.top_oi_walls, params wallRatio / wallTopOi).

The desk's A, B and C with one change: a wall needs one side at least 3x (5x) the other AND that side's
OI among the 3 highest of its side. Backtest only.

  - the definition: everything but the two wall params is the desk's; two books, never one run
  - the walls: Gaurav's example table; exact 3.00x; ties; supports ranked on put OI, not call OI
  - a real overnight plan: weak or small strikes stop confirming; the major's own 5x bar stays
  - replays: with strong walls A, B and C trade exactly as the desk's; with weak ones they do not
  - setups.ts lists the same six legs

    py -3.12 tests/test_oi_walls.py
"""
import datetime as dt
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fake_archive import FakeArchive, Stock, at, flat_premium
from settings import GATE_FLOORS
from backtest import strategies as S
from backtest.levels import oi_levels, plan_for_stock, top_oi_walls
from backtest.runner import replay_session

DAY = dt.date(2026, 10, 15)
passed, failed = 0, []


def check(name, got, want):
    global passed
    if got == want:
        passed += 1
    else:
        failed.append(f"{name}\n      got  {got}\n      want {want}")


def refused(setups):
    try:
        S.selection(setups)
    except SystemExit:
        return True
    return False


# ---------------- the definition ----------------

DESK_L, DESK_S = S.BREAKOUT_RETRACE_21EMA, S.BREAKDOWN_RETRACE_21EMA
# The variants copy the desk's rule. When the desk's version moves, this fails on purpose: decide then
# whether the walls follow (a new version of them) or freeze.
check("built on the desk's long v14 / short v10", (DESK_L["version"], DESK_S["version"]), (14, 10))
for ratio, long_, short_ in ((3, S.WALL3_LONG, S.WALL3_SHORT), (5, S.WALL5_LONG, S.WALL5_SHORT)):
    for mine, desk in ((long_, DESK_L), (short_, DESK_S)):
        extra = {k: v for k, v in mine["params"].items() if k not in desk["params"]}
        check(f"{mine['id']}: only the wall params are new", extra, {"wallRatio": ratio, "wallTopOi": 3})
        check(f"{mine['id']}: every desk param, stop and ladder unchanged",
              ({k: mine["params"][k] for k in desk["params"]}, mine["risk"], mine["legRisk"]),
              (desk["params"], desk["risk"], desk["legRisk"]))
        for setup in mine["setups"]:
            check(f"{setup} trades leg {setup[0]}'s risk", S.risk_of(mine, setup), S.risk_of(desk, setup[0]))
check("the desk's own rules carry no wall params",
      [k for k in ("wallRatio", "wallTopOi") if k in DESK_L["params"] or k in DESK_S["params"]], [])
check("registry.ts still matches the mirror", S.check_against_registry(), [])
check("each leg runs alone", [refused([f"{leg}-WALL{r}"]) for r in (3, 5) for leg in "ABC"], [False] * 6)
check("or with its own book", (refused(["A-WALL3", "B-WALL3", "C-WALL3"]), refused(["A-WALL5", "B-WALL5", "C-WALL5"])),
      (False, False))
check("never 3x with 5x, nor with the desk", (refused(["A-WALL3", "B-WALL5"]), refused(["A", "B-WALL3"])), (True, True))


# ---------------- the walls ----------------

def walls(chain, ratio, top=3):
    return [(k, kind) for k, kind, _, _ in top_oi_walls(chain, oi_levels(chain, ratio), top)]


EXAMPLE = [(1000.0, 5000, 4800), (1020.0, 9000, 2500), (1030.0, 3000, 800), (1040.0, 7500, 1500), (1060.0, 600, 100)]
check("the example at 3x: 1020 and 1040; 1030 is 4th, 1060 has 600 lots",
      walls(EXAMPLE, 3), [(1020.0, "resistance"), (1040.0, "resistance")])
check("at 5x: only 1040, at exactly 5.0x", walls(EXAMPLE, 5), [(1040.0, "resistance")])
check("exactly 3.00x is a wall, just under is not",
      walls([(1.0, 300, 100), (2.0, 299, 100)], 3), [(1.0, "resistance")])
check("a tie for 3rd place shares it",
      walls([(1.0, 900, 1), (2.0, 800, 1), (3.0, 700, 1), (4.0, 700, 1), (5.0, 600, 1)], 3),
      [(k, "resistance") for k in (1.0, 2.0, 3.0, 4.0)])
mirror = [(k, put, call) for k, call, put in EXAMPLE]
check("supports: the mirror, ranked on put OI", walls(mirror, 3), [(1020.0, "support"), (1040.0, "support")])
check("no put OI at all is still a wall when the calls are big", walls([(1.0, 500, 0)], 3), [(1.0, "resistance")])


# ---------------- a real overnight plan ----------------
# Previous session 1030 / 970 / 1000: R1 1022.92 (strike 1020), R2 1037.08 (1040), S1 977.08 (980).

SESSION = (1030.0, 970.0, 1000.0)


def chain(special):
    return [(float(k), *special.get(k, (500.0, 500.0))) for k in range(920, 1081, 10)]


def plan(params, special):
    p = plan_for_stock("TEST", SESSION, chain(special), 250, 10.0, params)
    if p is None:
        return None
    name = lambda lv: lv.pivot if lv else None
    return name(p.major_resistance), name(p.major_support), sorted(lv.pivot for lv in p.marked)


D, W3, W5 = DESK_L["params"], S.WALL3_LONG["params"], S.WALL5_LONG["params"]
strong = {1020: (6000.0, 600.0), 1040: (4000.0, 1000.0), 980: (600.0, 6000.0)}
check("strong walls, R2 at 4x and closest: desk and 3x agree",
      (plan(D, strong), plan(W3, strong)), (("R2", "S1", ["R1", "R2", "S1"]),) * 2)
check("5x drops the 4x R2, so R1 becomes the major", plan(W5, strong), ("R1", "S1", ["R1", "S1"]))
weak = dict(strong)
weak[1040] = (2000.0, 1000.0)
check("R2 at 2x: marked by the desk, gone at 3x", (plan(D, weak)[2], plan(W3, weak)[2]),
      (["R1", "R2", "S1"], ["R1", "S1"]))
small = dict(strong)
small[1040] = (400.0, 100.0)
check("R2 at 4x on 400 lots: marked by the desk, too small here", (plan(D, small)[2], plan(W3, small)[2]),
      (["R1", "R2", "S1"], ["R1", "S1"]))
r1_4x = {1020: (6000.0, 1500.0), 980: (600.0, 6000.0)}
check("the major's own 5x bar stays: R1 at 4x is marked at 3x but is no major", plan(W3, r1_4x),
      (None, "S1", ["R1", "S1"]))


# ---------------- replays ----------------

def prices(spec):
    return {at(DAY, 9, m): float(p) for first, last, p in spec for m in range(first, last + 1)}


def stock(symbol, special, spec, seed):
    full = {float(k): special.get(k, (500.0, 500.0)) for k in range(900, 1121, 10)}
    return Stock(symbol=symbol, ohlc=SESSION, chain=full, prices=prices(spec), seed=seed, atm=1000.0,
                 premium=flat_premium(DAY, 30.0))


def replay(setups, stocks):
    ids, chosen = S.selection(setups)
    positions, _ = replay_session(FakeArchive(DAY, stocks), DAY, [S.STRATEGIES[i] for i in ids], GATE_FLOORS,
                                  setups=chosen)
    return [(p.symbol, p.setup[0], p.option_type, p.entry_at.strftime("%H:%M"), p.context["pivot"],
             round(p.profit)) for p in positions]


# A: over R1, back under it to the EMA, over it again. C: its mirror on S1. B: holds S1, crosses R1.
A_PATH = [(15, 19, 1015), (20, 22, 1026), (23, 25, 1010), (26, 59, 1026)]
C_PATH = [(15, 19, 985), (20, 22, 974), (23, 25, 990), (26, 59, 974)]
B_PATH = [(15, 19, 1000), (20, 59, 1025)]


def book(special):
    return {"A": stock("AA", special, A_PATH, 1010.0), "B": stock("BB", special, B_PATH, 1000.0),
            "C": stock("CC", special, C_PATH, 990.0)}


# Every wall under test is 10x and the biggest of its side.
big = book({1020: (6000.0, 600.0), 980: (600.0, 6000.0)})
# The same 10x, but four bigger strikes on each side: a ratio with no size.
thin_chain = {1020: (1000.0, 100.0), 980: (100.0, 1000.0)}
thin_chain.update({k: (5000.0, 5000.0) for k in (900, 910, 1110, 1120, 930, 1070, 950, 1050)})
thin = book(thin_chain)
for leg in "ABC":
    desk = replay([leg], [big[leg]])
    check(f"desk {leg} trades it", len(desk), 1)
    for r in (3, 5):
        check(f"{leg}-WALL{r} takes the desk's trade, same minute and result", replay([f"{leg}-WALL{r}"], [big[leg]]), desk)
        check(f"{leg}-WALL{r} skips the thin wall the desk takes",
              (len(replay([leg], [thin[leg]])), replay([f"{leg}-WALL{r}"], [thin[leg]])), (1, []))
# B's cross of a 4x R1: the desk and 3x take it, 5x does not. Basis S1 is 10x throughout.
four = book({1020: (6000.0, 1500.0), 980: (600.0, 6000.0)})["B"]
check("B crossing a 4x wall: desk and 3x yes, 5x no",
      (len(replay(["B"], [four])), len(replay(["B-WALL3"], [four])), len(replay(["B-WALL5"], [four]))), (1, 1, 0))
two = book({1020: (6000.0, 3000.0), 980: (600.0, 6000.0)})["B"]
check("B crossing a 2x wall: desk only",
      (len(replay(["B"], [two])), len(replay(["B-WALL3"], [two])), len(replay(["B-WALL5"], [two]))), (1, 0, 0))


# ---------------- setups.ts ----------------

ts = (Path(__file__).resolve().parents[3] / "src" / "lib" / "backtest" / "setups.ts").read_text(encoding="utf-8")
block = ts[ts.index("...([3, 5] as const).flatMap((ratio) =>"):]
block = block[:block.index("export function listSetups")]
rows = re.findall(r'\["([ABC])", "([\w-]+)", "[^"]*", "(LONG|SHORT)"\]', block)
check("setups.ts lists the same six legs, strategies and sides",
      sorted((f"{leg}-WALL{r}", f"{sid}-wall{r}", side) for r in (3, 5) for leg, sid, side in rows),
      sorted((s, m["strategy"], m["side"]) for s, m in S.SETUPS.items() if "-WALL" in s))
check("same book names and version",
      ("book: `wall-${ratio}x`" in block, "version: 1," in block,
       {S.book_of(s) for s in S.ALL_STRATEGIES if "wallRatio" in s["params"]},
       {s["version"] for s in S.ALL_STRATEGIES if "wallRatio" in s["params"]}),
      (True, True, {"wall-3x", "wall-5x"}, {1}))


print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL  " + f)
sys.exit(1 if failed else 0)
