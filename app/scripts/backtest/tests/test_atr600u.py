"""ATR600U - signals._a_u / _c_u and the capped ATR stop (atr_stop.plan). Backtest only.

On ALPHA (R1 1,022.92 confirmed at 1,020; seed EMA 1,000, or 1,030 to put the EMA over the level):

  - the definition: -ATR600's levels + uEntry (zone 0.15%), SL = full ATR capped Rs 1,000 a lot,
    ATR600's ladder; A and C in a book of their own
  - way 1: back under the level -> the pullback must close within 0.15% of the 21 EMA (or through
    it) -> the first 1-minute close above the level is the entry. A pullback that only reaches the
    ADR zone (-ATR600's, Rs 3) but not 0.15% is no entry
  - way 2: never back under the level -> the first 1-minute close at or below the 21 EMA; a close
    inside 0.15% but still above the EMA is not one
  - no kill; nothing after 13:00; the trade records its path
  - C: every case above mirrored (prices 2,000 - p) gives the same entries
  - SL: ATR in premium points; over Rs 1,000 at the lot -> 1,000 / qty rounded down to the step

    py -3.12 tests/test_atr600u.py
"""
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fake_archive import FakeArchive, Stock, at
from settings import GATE_FLOORS
from backtest import atr_stop
from backtest import strategies as S
from backtest.ledger import scale_risk
from backtest.runner import replay_session
from backtest.strategies import selection

DAY = dt.date(2026, 10, 15)
passed, failed = 0, []


def check(name, got, want):
    global passed
    if got == want:
        passed += 1
    else:
        failed.append(f"{name}\n      got  {got}\n      want {want}")


UL, US, BL = S.BREAKOUT_RETRACE_21EMA_U, S.BREAKDOWN_RETRACE_21EMA_U, S.BREAKOUT_RETRACE_21EMA_ATR600
check("setups, sides, book", (UL["setups"], US["setups"], UL["sides"], US["sides"], UL["book"], US["book"]),
      (["A-ATR600U"], ["C-ATR600U"], {"A-ATR600U": "LONG"}, {"C-ATR600U": "SHORT"}, "atr600-u", "atr600-u"))
check("levels and everything else as -ATR600, plus uEntry / 0.15%",
      ({k: v for k, v in UL["params"].items() if k not in ("uEntry", "uZonePct")} == BL["params"],
       UL["params"]["uEntry"], UL["params"]["uZonePct"], US["params"] == UL["params"],
       UL["params"]["entryCutoffIst"]),
      (True, True, 0.15, True, "13:00"))
check("risk: -ATR600's with the full ATR and a Rs 1,000 cap; ladder Rs 600, cost at +900",
      ({k: v for k, v in UL["risk"].items() if k not in ("atrStopDivisor", "atrMaxRiskRupees")} ==
       {k: v for k, v in BL["risk"].items() if k != "atrStopDivisor"},
       UL["risk"]["atrStopDivisor"], UL["risk"]["atrMaxRiskRupees"], UL["risk"]["rupeesPerTrade"],
       UL["risk"]["ladderBasis"], UL["risk"]["breakevenAtR"], US["risk"] == UL["risk"]),
      (True, 1, 1000, 600, "fixed", 1.5, True))
check("A and C together", len(selection(["A-ATR600U", "C-ATR600U"])[0]), 2)


def refused(setups):
    try:
        selection(setups)
        return False
    except SystemExit:
        return True


# 2026-12-13: ATR600U's A and C may run with ATR600's B - one version of each leg.
check("A-ATR600U + C-ATR600U + B-ATR600 in one run",
      selection(["A-ATR600U", "C-ATR600U", "B-ATR600"])[1],
      {"breakout-retrace-21ema-atr600u": {"A-ATR600U"}, "breakdown-retrace-21ema-atr600u": {"C-ATR600U"},
       "breakout-retrace-21ema-atr600": {"B-ATR600"}})
check("the same leg in both versions is refused",
      (refused(["A-ATR600U", "A-ATR600"]), refused(["C-ATR600U", "C-ATR600", "B-ATR600"])), (True, True))
check("ATR600U with the desk's own legs or NIFTY's is still refused",
      (refused(["A-ATR600U", "B"]), refused(["C-ATR600U", "B-NATR2"])), (True, True))
check("-ATR600 alone and ATR600U alone are unchanged",
      (refused(["A-ATR600", "B-ATR600", "C-ATR600"]), refused(["A-ATR600U", "C-ATR600U"])), (False, False))

# ---------------- the stop, on its own ----------------
r = UL["risk"]
p = atr_stop.plan(12.0, 300, r)
check("ATR 12 x lot 300 = Rs 3,600 > 1,000: 1,000 / 300 = 3.33 -> 3.30 (Rs 990)",
      (p["points"], round(p["rupees"], 2), p["capped"], p["atrPoints"]), (3.3, 990.0, True, 12.0))
p = atr_stop.plan(12.0, 300, r, tick=0.01)
check("a 0.01-step contract: 3.33 (Rs 999)", (p["points"], round(p["rupees"], 2)), (3.33, 999.0))
p = atr_stop.plan(3.0, 300, r)
check("ATR 3 x 300 = Rs 900: under the cap, the ATR itself", (p["points"], p["rupees"], p["capped"]), (3.0, 900.0, False))
p = atr_stop.plan(4.0, 250, r)
check("exactly Rs 1,000: not capped", (p["points"], p["rupees"], p["capped"]), (4.0, 1000.0, False))
p = atr_stop.plan(12.0, 600, scale_risk(r, 2))
check("2 lots (lots grow): Rs 1,000 a lot -> Rs 2,000, the same 3.30 points",
      (p["points"], round(p["rupees"], 2)), (3.3, 1980.0))
check("the ladder stays Rs 600 whatever the cap", atr_stop.plan(12.0, 300, r)["ladderRupees"], 600)


# ---------------- the entries ----------------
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


def stock(spec, seed, short, lot):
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


A, C = ["A-ATR600U"], ["C-ATR600U"]
BREAK = [(9, 15, 19, 1000), (9, 20, 24, 1024)]
# way 1: back under 1,022.92 and down to 1,000 (through the ~1,002 EMA), back over at 09:40.
WAY1 = BREAK + [(9, 25, 39, 1000), (9, 40, 59, 1025)]
check("way 1: retraced through the EMA, under the level - the 09:40 close above 1,022.92 enters, re-break",
      run(WAY1, A), [("A-ATR600U", "09:40", "re-break")])
check("with C-ATR600U and B-ATR600 in the same run, A-ATR600U trades as alone",
      [x for x in run(WAY1, ["A-ATR600U", "C-ATR600U", "B-ATR600"]) if x[0] == "A-ATR600U"],
      [("A-ATR600U", "09:40", "re-break")])
# -ATR600's ADR zone (Rs 3) is reached at 1,004.5 - but that is 0.25% over the ~1,002 EMA.
ADR_ONLY = BREAK + [(9, 25, 39, 1004.5), (9, 40, 59, 1025)]
check("only within -ATR600's ADR zone, not 0.15% of the EMA: no entry", run(ADR_ONLY, A), [])
EXACT = BREAK + [(9, 25, 39, 1000), (9, 40, 59, 1022.92)]
check("a close exactly on the level is not above it", run(EXACT, A), [])
NEVER = BREAK + [(9, 25, 29, 1015), (9, 30, 59, 1025)]
check("under the level but nowhere near the EMA: the re-break is no entry", run(NEVER, A), [])
DEEP = BREAK + [(9, 25, 34, 1000), (9, 35, 44, 985), (9, 45, 49, 1000), (9, 50, 59, 1025)]
check("no kill: 985 well under the EMA, then the 09:50 close over the level enters",
      run(DEEP, A), [("A-ATR600U", "09:50", "re-break")])
check("-ATR600 on the same prices: killed by the 985 close", run(DEEP, ["A-ATR600"]), [])

# way 2 (EMA seeded at 1,030 - over the level; ~1,029.4 by 09:30)
WAY2 = [(9, 15, 19, 1000), (9, 20, 29, 1040), (9, 30, 30, 1028), (9, 31, 59, 1033)]
check("way 2: never under the level - the first 1-min close at/below the EMA (09:30, 1,028) enters",
      run(WAY2, A, seed=1030.0), [("A-ATR600U", "09:30", "ema-close")])
NEAR = [(9, 15, 19, 1000), (9, 20, 29, 1040), (9, 30, 34, 1030.5), (9, 35, 59, 1033)]
check("way 2: 1,030.5 is within 0.15% of the EMA but above it - no entry", run(NEAR, A, seed=1030.0), [])
SWITCH = [(9, 15, 19, 1000), (9, 20, 29, 1040), (9, 30, 30, 1030.5), (9, 31, 34, 1020), (9, 35, 39, 1021),
          (9, 40, 59, 1024)]
check("within 0.15% above the level, then under it: the 09:40 close over the level enters (re-break)",
      run(SWITCH, A, seed=1030.0), [("A-ATR600U", "09:40", "re-break")])

LATE = BREAK + [(9, 25, 59, 1000)] + [(h, 0, 59, 1000) for h in (10, 11, 12)] + [(13, 0, 30, 1025)]
check("a re-break only after 13:00: no trade", run(LATE, A), [])
LATE_OK = BREAK + [(9, 25, 59, 1000)] + [(h, 0, 59, 1000) for h in (10, 11)] + [(12, 0, 59, 1025)]
check("the same at 12:00: taken", run(LATE_OK, A), [("A-ATR600U", "12:00", "re-break")])

# ---------------- C: the mirror ----------------
for name, spec, seed, want in (("way 1", WAY1, 1000.0, [("C-ATR600U", "09:40", "re-break")]),
                               ("ADR zone only", ADR_ONLY, 1000.0, []),
                               ("on the level", EXACT, 1000.0, []),
                               ("never near the EMA", NEVER, 1000.0, []),
                               ("no kill", DEEP, 1000.0, [("C-ATR600U", "09:50", "re-break")]),
                               ("way 2", WAY2, 1030.0, [("C-ATR600U", "09:30", "ema-close")]),
                               ("within 0.15% but past the EMA's wrong side", NEAR, 1030.0, []),
                               ("switch", SWITCH, 1030.0, [("C-ATR600U", "09:40", "re-break")]),
                               ("after 13:00", LATE, 1000.0, []),
                               ("12:00", LATE_OK, 1000.0, [("C-ATR600U", "12:00", "re-break")])):
    check(f"C mirror - {name}", run(spec, C, seed, short=True), want)
check("A + C together: C's entry on the falling stock", run(WAY1, A + C, short=True),
      [("C-ATR600U", "09:40", "re-break")])

# ---------------- the stop on a trade ----------------
t = trades(WAY1, A, lot=250)[0]
s = t.context["atrStop"]
check("lot 250, ATR ~6 (Rs ~1,500): capped - 1,000 / 250 = 4.00 points under the fill",
      (s["capped"], s["points"], round(t.entry - s["stop"], 6), round(s["rupees"], 2), s["ladderRupees"]),
      (True, 4.0, 4.0, 1000.0, 600))
check("the ATR it would have been is kept on the trade", round(s["atrPoints"], 6), round(s["atr"], 6))
t = trades(WAY1, A, lot=100)[0]
s = t.context["atrStop"]
check("lot 100 (Rs ~600): under the cap - the SL is the full ATR",
      (s["capped"], round(t.entry - s["stop"], 6), round(s["rupees"], 6)),
      (False, round(s["atr"], 6), round(s["atr"] * 100, 6)))
t = trades(WAY1, A, lot=300)[0]
check("lot 300: 3.30 points (Rs 990, never over 1,000)",
      (t.context["atrStop"]["points"], round(t.context["atrStop"]["rupees"], 2)), (3.3, 990.0))

# ---------------- the dashboard lists them ----------------
text = (Path(__file__).resolve().parents[3] / "src" / "lib" / "backtest" / "setups.ts").read_text(encoding="utf-8")
for setup, strategy in (("A-ATR600U", UL), ("C-ATR600U", US)):
    body = text.split(f'setup: "{setup}"', 1)
    body = body[1].split("}", 1)[0] if len(body) == 2 else ""
    check(f"setups.ts lists {setup}", (f'strategy: "{strategy["id"]}"' in body, "version: 1," in body,
                                       'book: "atr600-u"' in body), (True, True, True))

print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL  " + f)
sys.exit(1 if failed else 0)
