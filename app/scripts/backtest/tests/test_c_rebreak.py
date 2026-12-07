"""Setup C, the re-break version (C-RB) - signals._c_rebreak - and the full-ATR pair A-RBF / C-RBF.
Backtest only.

C-RB is A-RB's mirror, so this file replays tests/test_a_rebreak.py's cases turned upside down
around 1,000 (every price p -> 2,000 - p) on a stock whose major support is S1 977.08 (confirmed at
980; ADR 2% = Rs 20, zone Rs 3), and expects the same entries at the same minutes:

  - the definition: -ATR600's short params + cRebreak, its risk; C only; A-RB's book
  - rally back above the level: no entry on the roll-over (where C-ATR600 enters) - only on the
    first 1-minute close back below the level, after the rally to the EMA zone
  - rally that stays below the level: price must touch the 21 EMA itself, then the first
    5-minute close below the EMA is the entry (at the next minute)
  - touching the EMA below the level and then going above it switches to the re-break
  - no kill; nothing after 13:00; the trade records which path it took
  - A-RB + C-RB run together; A-RBF / C-RBF = the same entries, ATRF's risk and monthly top-up

    py -3.12 tests/test_c_rebreak.py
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


CRB, BASE, ARB = S.BREAKDOWN_RETRACE_21EMA_RB, S.BREAKDOWN_RETRACE_21EMA_ATR600, S.BREAKOUT_RETRACE_21EMA_RB
check("C only, -ATR600's short params + cRebreak, its risk, A-RB's book",
      (CRB["setups"], CRB["sides"], {k: v for k, v in CRB["params"].items() if k != "cRebreak"} == BASE["params"],
       CRB["params"]["cRebreak"], CRB["risk"] == BASE["risk"], CRB["book"]),
      (["C-RB"], {"C-RB": "SHORT"}, True, True, True, ARB["book"]))
check("A-RB + C-RB run together", selection(["A-RB", "C-RB"])[0],
      ["breakdown-retrace-21ema-atr600-rb", "breakout-retrace-21ema-atr600-rb"])
try:
    selection(["C-RB", "C-ATR600"])
    mixed = False
except SystemExit:
    mixed = True
check("not with another book", mixed, True)

FA, FC = S.BREAKOUT_RETRACE_21EMA_RBF, S.BREAKDOWN_RETRACE_21EMA_RBF
check("A-RBF / C-RBF: A-RB / C-RB's params, ATRF's risk (full ATR + Rs 35k a month), a book of their own",
      (FA["params"] == ARB["params"], FC["params"] == CRB["params"],
       FA["risk"] == S.ATRF_RISK, FC["risk"] == S.ATRF_RISK, FA["risk"]["atrStopDivisor"],
       FA["risk"]["monthlyTopUpRupees"], FA["book"], FC["book"]),
      (True, True, True, True, 1, 35000, "atr600-rebreak-full", "atr600-rebreak-full"))
check("A-RBF + C-RBF run together", len(selection(["A-RBF", "C-RBF"])[0]), 2)
try:
    selection(["A-RB", "C-RBF"])
    mixed = False
except SystemExit:
    mixed = True
check("A-RB with C-RBF refused", mixed, True)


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
    return Stock(symbol="SHORTY", ohlc=(1030.0, 970.0, 1000.0), chain=chain_dict(), prices=prices(spec), seed=seed,
                 atm=980.0, premium=PREM, history=((1010.0, 990.0, 1000.0),) * 14, seed_range=6.0,
                 skew_per_strike=0.0)


def flip(spec):
    """A-RB's long case, upside down around 1,000."""
    return [(h, a, b, round(2000 - p, 2)) for h, a, b, p in spec]


def run(spec, setups, seed=1000.0):
    ids, chosen = selection(setups)
    trades, _ = replay_session(FakeArchive(DAY, [stock(flip(spec), 2000 - seed)]), DAY,
                               [S.STRATEGIES[s] for s in ids], GATE_FLOORS, setups=chosen)
    return [(p.setup, p.entry_at.strftime("%H:%M"), (p.context.get("retracement") or {}).get("path"))
            for p in trades]


# ---- the rally goes back above the level (A-RB's long prices, flipped) ----
OPEN = [(9, 15, 19, 1000), (9, 20, 24, 1024), (9, 25, 25, 1005.5), (9, 26, 26, 1008), (9, 27, 27, 1004.5)]
NO_RECLAIM = OPEN + [(9, 28, 59, 1006.5)]
check("C-ATR600 enters on the roll-over at 09:28 (993.5, above the level)", run(NO_RECLAIM, ["C-ATR600"]),
      [("C-ATR600", "09:28", None)])
check("C-RB: no 1-min close back below 977.08 - no trade", run(NO_RECLAIM, ["C-RB"]), [])
RECLAIM = OPEN + [(9, 28, 39, 1006.5), (9, 40, 59, 1025)]
check("C-RB: the first 1-min close below the level (09:40, 975) is the entry, path re-break",
      run(RECLAIM, ["C-RB"]), [("C-RB", "09:40", "re-break")])
EXACT = OPEN + [(9, 28, 39, 1006.5), (9, 40, 59, 1022.92)]
check("a close exactly on the level is not below it", run(EXACT, ["C-RB"]), [])
NEVER = [(9, 15, 19, 1000), (9, 20, 24, 1024), (9, 25, 29, 1015), (9, 30, 59, 1025)]
check("above the level but never up to the EMA zone (985 vs EMA ~998): the re-break is no entry",
      run(NEVER, ["C-RB"]), [])

# ---- no kill ----
DEEP = [(9, 15, 19, 1000), (9, 20, 24, 1024), (9, 25, 34, 1003), (9, 35, 44, 990), (9, 45, 49, 1003),
        (9, 50, 59, 1025)]
check("C-ATR600: the 1,010 close kills the setup - no trade", run(DEEP, ["C-ATR600"]), [])
check("C-RB: no kill - the 09:50 close below the level enters", run(DEEP, ["C-RB"]),
      [("C-RB", "09:50", "re-break")])

# ---- the rally stays below the level (EMA seeded at 970, under the 977.08 level) ----
ABOVE = [(9, 15, 19, 1000), (9, 20, 29, 1040), (9, 30, 30, 1028), (9, 31, 34, 1032), (9, 35, 59, 1033)]
check("C-RB: touched the EMA below the level, entered when the 5-min bar closed below it (09:35, ema-close)",
      run(ABOVE, ["C-RB"], seed=1030.0), [("C-RB", "09:35", "ema-close")])
NO_TOUCH = [(9, 15, 19, 1000), (9, 20, 29, 1040), (9, 30, 34, 1031), (9, 35, 59, 1033)]
check("below the level but never touching the EMA: no entry - no buffer",
      run(NO_TOUCH, ["C-RB"], seed=1030.0), [])
UNDER_BAR = [(9, 15, 19, 1000), (9, 20, 29, 1040), (9, 30, 30, 1028), (9, 31, 34, 1027), (9, 35, 39, 1027),
             (9, 40, 59, 1035)]
check("the touch bar closes above the EMA: wait - the 09:40-09:44 bar closes under it -> entry 09:45",
      run(UNDER_BAR, ["C-RB"], seed=1030.0), [("C-RB", "09:45", "ema-close")])
SWITCH = [(9, 15, 19, 1000), (9, 20, 29, 1040), (9, 30, 30, 1028), (9, 31, 34, 1020), (9, 35, 39, 1021),
          (9, 40, 59, 1024)]
check("touched below the level, then above it (980): now needs the re-break - 09:40's 976",
      run(SWITCH, ["C-RB"], seed=1030.0), [("C-RB", "09:40", "re-break")])

# ---- the cutoff ----
LATE = OPEN + [(9, 28, 59, 1006.5)] + [(h, 0, 59, 1006.5) for h in (10, 11, 12)] + [(13, 0, 30, 1025)]
check("a re-break only after 13:00: no trade", run(LATE, ["C-RB"]), [])
LATE_OK = OPEN + [(9, 28, 59, 1006.5)] + [(h, 0, 59, 1006.5) for h in (10, 11)] + [(12, 0, 59, 1025)]
check("the same at 12:00: taken", run(LATE_OK, ["C-RB"]), [("C-RB", "12:00", "re-break")])

# ---- run together with A-RB: C's case fires, A has nothing to do on a falling stock ----
check("A-RB + C-RB: the same C entry", run(RECLAIM, ["A-RB", "C-RB"]), [("C-RB", "09:40", "re-break")])

# ---- the full-ATR pair: same entries, 3x the stop ----
check("C-RBF: the same entry as C-RB", run(RECLAIM, ["C-RBF"]), [("C-RBF", "09:40", "re-break")])
ids, chosen = selection(["C-RBF"])
rbf, _ = replay_session(FakeArchive(DAY, [stock(flip(RECLAIM))]), DAY, [S.STRATEGIES[s] for s in ids],
                        GATE_FLOORS, setups=chosen)
ids, chosen = selection(["C-RB"])
rb, _ = replay_session(FakeArchive(DAY, [stock(flip(RECLAIM))]), DAY, [S.STRATEGIES[s] for s in ids],
                       GATE_FLOORS, setups=chosen)
f, b = rbf[0].context["atrStop"], rb[0].context["atrStop"]
check("C-RBF: SL = the full ATR (3 x C-RB's distance); ladder Rs 600",
      (f["divisor"], round((rbf[0].entry - f["stop"]) / (rb[0].entry - b["stop"]), 6), f["ladderRupees"]),
      (1, 3.0, 600))

# ---------------- the dashboard lists them ----------------
text = (Path(__file__).resolve().parents[3] / "src" / "lib" / "backtest" / "setups.ts").read_text(encoding="utf-8")
for setup, strategy in (("C-RB", CRB), ("A-RBF", FA), ("C-RBF", FC)):
    body = text.split(f'setup: "{setup}"', 1)
    body = body[1].split("}", 1)[0] if len(body) == 2 else ""
    check(f"setups.ts lists {setup}", (f'strategy: "{strategy["id"]}"' in body, "version: 1," in body,
                                       f'book: "{strategy["book"]}"' in body), (True, True, True))

print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL  " + f)
sys.exit(1 if failed else 0)
