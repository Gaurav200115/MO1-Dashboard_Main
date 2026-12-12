"""The live desk's long v14 / short v10 (2026-12-10): ATR600U's wick rule (uWickClear).

A candle that closes past the level while its wick still touches it is not a break (POWERINDIA and
SBIN on 10 Dec: closes 0.01% over R2, lows through it). For A the break of the major resistance and
way 1's re-break need the 1-minute candle's low above the level as well as its close; for C, the
high below the support. Way 2 (the close at the EMA) and setup B do not read it.

  - the definition: v13's params plus uWickClear; registry.ts says the same, and drift is caught
  - the state machine: a wicky close is not the break, a low exactly on the level is not clear of it,
    the next whole candle is; way 1 waits for a whole candle; no low given = the close alone
  - whole sessions through the runner (so the runner hands the bar's low / high over): A and C
    enter a minute later than v13 when the re-break candle has a wick; a break made only of wicky
    candles never arms; way 2 and B are unchanged

    py -3.12 tests/test_desk_v14.py
"""
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fake_archive import DEFAULT_ADR_PCT, FakeArchive, Stock, at, flat_premium
from settings import GATE_FLOORS
from backtest import strategies as S
from backtest.levels import ConfirmedLevel, SymbolPlan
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

# ---------------- the definition ----------------
check("live is long v14 / short v10", (LONG["version"], SHORT["version"]), (14, 10))
check("the entry table gains uWickClear", S.U_ENTRY_PARAMS,
      {"uEntry": True, "uZonePct": 0.15, "uPullbackFirst": True, "uWickClear": True})
check("both rules carry it", (LONG["params"]["uWickClear"], SHORT["params"]["uWickClear"]), (True, True))
check("v13 frozen: the same params without it",
      ({k: v for k, v in LONG["params"].items() if k != "uWickClear"} == S.DESK_V13_LONG["params"],
       "uWickClear" in S.DESK_V13_LONG["params"], S.DESK_V13_LONG["version"], S.DESK_V13_SHORT["version"]),
      (True, False, 13, 9))
check("the frozen rules are never selectable", any(r is S.DESK_V13_LONG or r is S.DESK_V13_SHORT
                                                   for r in S.ALL_STRATEGIES), False)
check("backtest-only A-ATR600U keeps the close-only break", "uWickClear" in S.U_PARAMS, False)
check("NIFTY A/B/C-NATR2 do not read it", "uWickClear" in S.NIFTY_BREAKOUT_RETRACE_21EMA_NATR2["params"], False)
check("the mirror matches registry.ts", S.check_against_registry(), [])
S.U_ENTRY_PARAMS["uWickClear"] = False
drift = S.check_against_registry()
S.U_ENTRY_PARAMS["uWickClear"] = True
check("a dropped wick rule is caught", any("uWickClear" in d for d in drift), True)
saved = S.U_ENTRY_PARAMS.pop("uWickClear")
drift = S.check_against_registry()
S.U_ENTRY_PARAMS["uWickClear"] = saved
check("a mirror without the key is caught too", any("uWickClear" in d for d in drift), True)


# ---------------- the state machine ----------------
RES = ConfirmedLevel("R2", 1000.0, "resistance", 1000.0, 500.0, 100.0, 0.0, 1.0)
SUP = ConfirmedLevel("S2", 1000.0, "support", 1000.0, 100.0, 600.0, 0.0, 1.0)


def plan(close, resistance=None, support=None):
    return SymbolPlan(symbol="TEST", close=close, lot_size=250, strike_step=10.0,
                      major_resistance=resistance, major_support=support,
                      marked=[x for x in (resistance, support) if x is not None], adr_pct=DEFAULT_ADR_PCT)


def feed(rule, leg, close, ema, candles):
    """candles: (close, low, high); low / high None = left out. -> [(phase, path or None, note)]."""
    p = plan(close, resistance=RES if leg == "A" else None, support=SUP if leg == "C" else None)
    state = initial_state(p)
    out = []
    for i, (c, lo, hi) in enumerate(candles):
        sig = evaluate_symbol(p, state, rule["params"], c, ema, ema, at(DAY, 9, 20 + i), True, {leg},
                              low=lo, high=hi)
        phase = state.phase_a if leg == "A" else state.phase_c
        out.append((phase, sig.retracement["path"] if sig else None, state.note))
    return out


# A on R2 = 1,000, EMA 990 (zone: a close at 991.485 or under).
A_BREAK = [(995, 995, 995),            # under the level
           (1003, 999, 1004),          # closes over it, low through it: not the break
           (1004, 1000, 1005),         # low exactly on the level: still touching
           (1005, 1001, 1006)]         # the whole candle over it: the break
phases = [x[0] for x in feed(LONG, "A", 990, 990, A_BREAK)]
check("A: the break waits for a whole candle over the level", phases, ["below", "below", "below", "crossed"])
check("v13 broke on the first close over it", [x[0] for x in feed(S.DESK_V13_LONG, "A", 990, 990, A_BREAK)],
      ["below", "crossed", "crossed", "crossed"])
check("no low given: the candle is its close alone",
      [x[0] for x in feed(LONG, "A", 990, 990, [(995, None, None), (1003, None, None)])], ["below", "crossed"])

A_WAY1 = A_BREAK + [(991, 990, 992),   # back under, into the EMA zone
                    (1002, 999, 1003),     # closes over the level, wick through it: wait
                    (1002, 1000, 1003),    # low on the level: wait
                    (1002, 1000.5, 1003)]  # whole candle over: entry, way 1
got = feed(LONG, "A", 990, 990, A_WAY1)
check("A way 1: the re-break waits for a whole candle", [x[1] for x in got[4:]],
      [None, None, None, "re-break"])
check("and says why", got[5][2], "closed above 1000.00 but the candle's low touched it - waiting for a whole candle above")
check("v13 re-broke on the wicky close", [x[1] for x in feed(S.DESK_V13_LONG, "A", 990, 990, A_WAY1)][4:6],
      [None, "re-break"])

# Way 2 never reads the wick: break clean at 1,005 (EMA 1,003 -> over it), close at the EMA with a low
# far through the level.
A_WAY2 = [(995, 995, 995), (1010, 1006, 1011), (1003, 990, 1004)]
check("A way 2: a wick through the level does not matter",
      [x[1] for x in feed(LONG, "A", 990, 1003, A_WAY2)], [None, None, "ema-close"])

# C on S2 = 1,000, EMA 1,010 (zone: a close at 1,008.485 or over): the mirror.
C_BREAK = [(1005, 1005, 1005), (997, 996, 1001), (996, 995, 1000), (995, 994, 999)]
check("C: the break waits for a whole candle under the level",
      [x[0] for x in feed(SHORT, "C", 1010, 1010, C_BREAK)], ["above", "above", "above", "broken"])
check("v9 broke on the first close under it", [x[0] for x in feed(S.DESK_V13_SHORT, "C", 1010, 1010, C_BREAK)],
      ["above", "broken", "broken", "broken"])
C_WAY1 = C_BREAK + [(1009, 1008, 1010), (998, 997, 1001), (998, 997, 1000), (998, 997, 999.5)]
got = feed(SHORT, "C", 1010, 1010, C_WAY1)
check("C way 1: the re-break waits for a whole candle under", [x[1] for x in got[4:]], [None, None, None, "re-break"])
check("and says why", got[5][2], "closed below 1000.00 but the candle's high touched it - waiting for a whole candle below")
C_WAY2 = [(1005, 1005, 1005), (990, 989, 994), (997, 996, 1010)]
check("C way 2: a wick through the level does not matter",
      [x[1] for x in feed(SHORT, "C", 1010, 997, C_WAY2)], [None, None, "ema-close"])


# ---------------- whole sessions, through the runner ----------------
# ALPHA: R1 1,022.92 confirmed at 1,020, S1 977.08 at 980 (test_desk_v13.py's stock).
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


def stock(spec, wicks, seed, short=False):
    return Stock(symbol="SHORTY" if short else "ALPHA", ohlc=(1030.0, 970.0, 1000.0), chain=chain_dict(),
                 prices=prices(spec), seed=seed, atm=980.0 if short else 1020.0, premium=PREM,
                 history=((1010.0, 990.0, 1000.0),) * 14, seed_range=6.0, skew_per_strike=0.0,
                 wicks={at(DAY, h, m): hl for (h, m), hl in wicks.items()})


def run(spec, wicks, setups, rules=None, seed=1000.0, short=False):
    """wicks: {(h, m): (high, low)} for the long's prices; the short gets the mirror (2,000 - p)."""
    if short:
        spec = [(h, a, b, round(2000 - x, 2)) for h, a, b, x in spec]
        wicks = {k: (round(2000 - lo, 2), round(2000 - hi, 2)) for k, (hi, lo) in wicks.items()}
        seed = 2000 - seed
    ids, chosen = selection(setups)
    rules = rules or [S.STRATEGIES[s] for s in ids]
    out, _ = replay_session(FakeArchive(DAY, [stock(spec, wicks, seed, short)]), DAY, rules, GATE_FLOORS,
                            setups=chosen)
    return [(p.setup, p.entry_at.strftime("%H:%M"), (p.context.get("retracement") or {}).get("path"),
             p.strategy_version) for p in out]


BREAK = [(9, 15, 19, 1000), (9, 20, 24, 1024)]
WAY1 = BREAK + [(9, 25, 39, 1000), (9, 40, 59, 1025)]
RE_WICK = {(9, 40): (1026, 1022)}            # the 09:40 re-break closes 1,025 with its low under R1
check("A way 1, flat candles: 09:40, as under v13", run(WAY1, {}, ["A"]), [("A", "09:40", "re-break", 14)])
check("A way 1, the 09:40 candle's low on R1's far side: 09:41 instead",
      run(WAY1, RE_WICK, ["A"]), [("A", "09:41", "re-break", 14)])
check("v13 on the same candles: 09:40", run(WAY1, RE_WICK, ["A"], [S.DESK_V13_LONG]),
      [("A", "09:40", "re-break", 13)])
check("a low of 1,022.95 clears R1 (1,022.92): 09:40",
      run(WAY1, {(9, 40): (1026, 1022.95)}, ["A"]), [("A", "09:40", "re-break", 14)])

# The 09:20-09:24 break was all wicks: no break, so the 09:40 candle is the first break, not a re-break
# - and with no close back at the EMA after it, nothing by 13:00.
ALL_WICK = {(9, m): (1025, 1020) for m in range(20, 25)}
check("A: a break made only of wicky candles never arms; 09:40 is the break itself",
      run(WAY1, ALL_WICK, ["A"]), [])
check("v13 took it as the break and re-broke at 09:40", run(WAY1, ALL_WICK, ["A"], [S.DESK_V13_LONG]),
      [("A", "09:40", "re-break", 13)])

WAY2 = [(9, 15, 19, 1000), (9, 20, 29, 1040), (9, 30, 30, 1028), (9, 31, 59, 1033)]
check("A way 2: the 09:30 close at the EMA enters whatever its wick",
      run(WAY2, {(9, 30): (1041, 1020)}, ["A"], seed=1030.0), [("A", "09:30", "ema-close", 14)])

check("C way 1, flat: 09:40", run(WAY1, {}, ["C"], short=True), [("C", "09:40", "re-break", 10)])
check("C way 1, the 09:40 candle's high back over S1: 09:41",
      run(WAY1, RE_WICK, ["C"], short=True), [("C", "09:41", "re-break", 10)])
check("v9 on the same candles: 09:40", run(WAY1, RE_WICK, ["C"], [S.DESK_V13_SHORT], short=True),
      [("C", "09:40", "re-break", 9)])
check("C: a breakdown made only of wicky candles never arms", run(WAY1, ALL_WICK, ["C"], short=True), [])
check("C way 2: unchanged", run(WAY2, {(9, 30): (1041, 1020)}, ["C"], seed=1030.0, short=True),
      [("C", "09:30", "ema-close", 10)])


# ---------------- B: unchanged ----------------
def b_trades(rules, wicks):
    s = Stock(symbol="LONGY", ohlc=(1030.0, 970.0, 1000.0), chain=chain_dict(),
              prices=prices([(9, 15, 19, 1000), (9, 20, 59, 1025)]), seed=1000.0, atm=1020.0,
              premium=flat_premium(DAY, 30.0), history=((1010.0, 990.0, 1000.0),) * 14, seed_range=6.0,
              wicks={at(DAY, h, m): hl for (h, m), hl in wicks.items()})
    ids, chosen = selection(["B"])
    return [(p.setup, p.entry_at, p.entry, p.stop, p.exit_at, p.exit_price)
            for p in replay_session(FakeArchive(DAY, [s]), DAY, rules, GATE_FLOORS, setups=chosen)[0]]


B_WICK = {(9, 20): (1026, 1020)}             # B's crossing candle with its low back under R1
b14 = b_trades([LONG], B_WICK)
check("B: a wick on its crossing candle changes nothing", (len(b14), b14 == b_trades([S.DESK_V13_LONG], B_WICK),
                                                           b14 == b_trades([LONG], {})), (1, True, True))

print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL  " + f)
sys.exit(1 if failed else 0)
