"""Setup A, the re-break version (A-RB) - signals._a_rebreak. Backtest only.

What this file pins down, on ALPHA (R1 1,022.92 confirmed at 1,020; ADR 2% = Rs 20, zone Rs 3):

  - the definition: -ATR600's params + aRebreak, its risk; A only
  - pullback under the level: no entry on the bounce (where A-ATR600 enters) - only on the first
    1-minute close back above the level, after the retrace to the EMA zone
  - pullback that stays above the level: price must touch the 21 EMA itself, then the first
    5-minute close above the EMA is the entry (at the next minute)
  - touching the EMA above the level and then going under it switches to the re-break
  - no kill: a 5-minute close well under the EMA does not end the setup
  - nothing after the 13:00 cutoff
  - the trade records which path it took

    py -3.12 tests/test_a_rebreak.py
"""
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fake_archive import FakeArchive, Stock, at
from settings import GATE_FLOORS
from backtest import strategies as S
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


RB, BASE = S.BREAKOUT_RETRACE_21EMA_RB, S.BREAKOUT_RETRACE_21EMA_ATR600
check("A only, -ATR600's params + aRebreak, its risk",
      (RB["setups"], {k: v for k, v in RB["params"].items() if k != "aRebreak"} == BASE["params"],
       RB["params"]["aRebreak"], RB["risk"] == BASE["risk"], RB["book"]),
      (["A-RB"], True, True, True, "atr600-a-rebreak"))
try:
    selection(["A-RB", "B-ATR600"])
    mixed = False
except SystemExit:
    mixed = True
check("its own book", (selection(["A-RB"])[0], mixed), (["breakout-retrace-21ema-atr600-rb"], True))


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


def stock(spec, seed=1000.0):
    return Stock(symbol="ALPHA", ohlc=(1030.0, 970.0, 1000.0), chain=chain_dict(), prices=prices(spec), seed=seed,
                 atm=1020.0, premium=PREM, history=((1010.0, 990.0, 1000.0),) * 14, seed_range=6.0,
                 skew_per_strike=0.0)


def run(spec, setups, seed=1000.0):
    ids, chosen = selection(setups)
    trades, _ = replay_session(FakeArchive(DAY, [stock(spec, seed)]), DAY, [S.STRATEGIES[s] for s in ids],
                               GATE_FLOORS, setups=chosen)
    return [(p.setup, p.entry_at.strftime("%H:%M"), (p.context.get("retracement") or {}).get("path"))
            for p in trades]


# ---- the pullback goes under the level ----
OPEN = [(9, 15, 19, 1000), (9, 20, 24, 1024), (9, 25, 25, 1005.5), (9, 26, 26, 1008), (9, 27, 27, 1004.5)]
NO_RECLAIM = OPEN + [(9, 28, 59, 1006.5)]
check("A-ATR600 enters on the bounce at 09:28 (1,006.5, under the level)", run(NO_RECLAIM, ["A-ATR600"]),
      [("A-ATR600", "09:28", None)])
check("A-RB: no 1-min close back above 1,022.92 - no trade", run(NO_RECLAIM, ["A-RB"]), [])
RECLAIM = OPEN + [(9, 28, 39, 1006.5), (9, 40, 59, 1025)]
check("A-RB: the first 1-min close above the level (09:40, 1,025) is the entry, path re-break",
      run(RECLAIM, ["A-RB"]), [("A-RB", "09:40", "re-break")])
EXACT = OPEN + [(9, 28, 39, 1006.5), (9, 40, 59, 1022.92)]
check("a close exactly on the level is not above it", run(EXACT, ["A-RB"]), [])
NEVER_RETRACED = [(9, 15, 19, 1000), (9, 20, 24, 1024), (9, 25, 29, 1015), (9, 30, 59, 1025)]
check("under the level but never down to the EMA zone (1,015 vs EMA ~1,002): the reclaim is no entry",
      run(NEVER_RETRACED, ["A-RB"]), [])

# ---- no kill ----
# Break at 09:20; pulls back to 1,003 (in the zone, never turning up 1.5 off it - no A-ATR600 entry);
# the 09:35 bar closes at 990, well under the EMA; then 1,003; 1,025 at 09:50.
DEEP = [(9, 15, 19, 1000), (9, 20, 24, 1024), (9, 25, 34, 1003), (9, 35, 44, 990), (9, 45, 49, 1003),
        (9, 50, 59, 1025)]
check("A-ATR600: the 990 close kills the setup - the 09:50 reclaim is a fresh break with no retrace: no trade",
      run(DEEP, ["A-ATR600"]), [])
check("A-RB: no kill - the 09:50 close above the level enters", run(DEEP, ["A-RB"]),
      [("A-RB", "09:50", "re-break")])

# ---- the pullback stays above the level (EMA seeded at 1,030, over the 1,022.92 level) ----
# EMA ~1,029.4 by 09:30; 09:30 dips to 1,028 (a touch, still over the level); the 09:30-09:34 bar
# closes 1,032 over the EMA -> entry at 09:35.
ABOVE = [(9, 15, 19, 1000), (9, 20, 29, 1040), (9, 30, 30, 1028), (9, 31, 34, 1032), (9, 35, 59, 1033)]
check("A-RB: touched the EMA above the level, entered when the 5-min bar closed above it (09:35, ema-close)",
      run(ABOVE, ["A-RB"], seed=1030.0), [("A-RB", "09:35", "ema-close")])
NO_TOUCH = [(9, 15, 19, 1000), (9, 20, 29, 1040), (9, 30, 34, 1031), (9, 35, 59, 1033)]
check("above the level but never touching the EMA (1,031 > ~1,029.4): no entry - no buffer",
      run(NO_TOUCH, ["A-RB"], seed=1030.0), [])
UNDER_BAR = [(9, 15, 19, 1000), (9, 20, 29, 1040), (9, 30, 30, 1028), (9, 31, 34, 1027), (9, 35, 39, 1027),
             (9, 40, 59, 1035)]
check("the touch bar closes under the EMA: wait - the 09:40-09:44 bar closes over it -> entry 09:45",
      run(UNDER_BAR, ["A-RB"], seed=1030.0), [("A-RB", "09:45", "ema-close")])
SWITCH = [(9, 15, 19, 1000), (9, 20, 29, 1040), (9, 30, 30, 1028), (9, 31, 34, 1020), (9, 35, 39, 1021),
          (9, 40, 59, 1024)]
check("touched above the level, then under it (1,020): now needs the re-break - 09:40's 1,024",
      run(SWITCH, ["A-RB"], seed=1030.0), [("A-RB", "09:40", "re-break")])

# ---- the cutoff ----
LATE = OPEN + [(9, 28, 59, 1006.5)] + [(h, 0, 59, 1006.5) for h in (10, 11, 12)] + [(13, 0, 30, 1025)]
check("a re-break only after 13:00: no trade", run(LATE, ["A-RB"]), [])
LATE_OK = OPEN + [(9, 28, 59, 1006.5)] + [(h, 0, 59, 1006.5) for h in (10, 11)] + [(12, 0, 59, 1025)]
check("the same at 12:00: taken", run(LATE_OK, ["A-RB"]), [("A-RB", "12:00", "re-break")])

# ---------------- the dashboard lists it ----------------
text = (Path(__file__).resolve().parents[3] / "src" / "lib" / "backtest" / "setups.ts").read_text(encoding="utf-8")
body = text.split('setup: "A-RB"', 1)
body = body[1].split("}", 1)[0] if len(body) == 2 else ""
check("setups.ts lists A-RB", ('strategy: "breakout-retrace-21ema-atr600-rb"' in body, "version: 1," in body,
                               'book: "atr600-a-rebreak"' in body), (True, True, True))

print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL  " + f)
sys.exit(1 if failed else 0)
