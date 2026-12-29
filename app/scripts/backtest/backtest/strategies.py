"""The strategy registry, mirrored from app/src/lib/strategy/registry.ts.

This file is a *mirror*, not a second source of truth. registry.ts is where a
rule is written and reviewed; this is the same numbers in Python so the replay
runs the rule the live desk ran. Two consequences worth stating plainly:

  - Every field here must match registry.ts exactly. `check_against_registry()`
    re-reads the TypeScript and fails loudly on any drift, and the runner calls
    it before a run starts. A backtest of a rule the desk is not running is
    worse than no backtest, because it looks like evidence.

  - Versions are immutable. Bumping a rule means a new version in registry.ts
    and a new entry here - never an edit in place. Stored backtest trades name
    the version they were produced under, exactly as live trades do.
"""
import copy
import re
from pathlib import Path

# app/src/lib/strategy/registry.ts, from app/scripts/backtest/backtest/
REGISTRY_TS = Path(__file__).resolve().parents[3] / "src" / "lib" / "strategy" / "registry.ts"

MAX_OPEN_POSITIONS = 3

SHARED_PARAMS = {
    "emaPeriod": 21,
    "emaIntervalMinutes": 5,
    # Long v9 / short v5 (2026-11-15): the retrace is measured in the stock's own
    # 14-session average daily range - zone 0.15 ADR, turn 0.075 ADR - instead of
    # the fixed 0.4% / 0.2% of v8 / v4. Backtested first as A-ADR / B-ADR / C-ADR
    # (below), and went live unchanged. adr.py has the definition.
    "entryBasis": "adr",
    "adrPeriod": 14,
    "adrZoneMultiple": 0.15,
    "adrTurnMultiple": 0.075,
    "entryCutoffIst": "13:00",
    "flattenIst": "15:15",
    "maxOpenTrades": MAX_OPEN_POSITIONS,
    "maxTradesPerDay": 15,
    "maxTradesPerSymbolPerDay": 1,
    "maxSpreadPct": 2.0,
    "maxSpreadOfRiskPct": 30,
    "maxAskOverLastPct": 2.0,
    "staleQuoteSec": 120,
    "minStrikeOiShare": 3,
    # Long v11 / short v7: skip a contract where one price step across the lot
    # costs more than 20% of the risk (110 of 550). The archive holds no tick
    # sizes, so gate.contract_tick reads the contract's step from its own prices.
    "maxStepCostOfRiskPct": 20,
}

SHARED_RISK = {
    "rupeesPerTrade": 550,
    "lots": 1,
    "moneyness": "ATM",
    "rewardMultiple": 2,
    # The stop first moves at 1:2, to +1R, then one checkpoint behind.
    "trailStartMultiple": 2,
    "trailLockMultiple": 1,
    "trail": "ladder",
}

# Long v10 / short v6 (2026-11-15): the major level's skew bar is per pivot -
# 5x for R1, R3, S1, S3; any skew for R2, S2, P - instead of 4x per resistance /
# 5x per support. Backtested first as A-SK / B-SK / C-SK (below) and went live
# unchanged. registry.ts holds it as PIVOT_MIN_SKEW, shared by both rules.
PIVOT_MIN_SKEW = {"R1": 5, "R3": 5, "S1": 5, "S3": 5, "R2": 0, "S2": 0, "P": 0}

# Long v13 / short v9 (2026-12-10): ATR600U goes live for setups A and C; B is unchanged. registry.ts
# holds the same as U_ENTRY_PARAMS (params) and U_STOP_RISK (A's and C's legRisk):
#   entry  way 1 - back past the level, a close within 0.15% of the 21 EMA (or through it), then the
#          first 1-minute close past the level; way 2 - never back past it: the first 1-minute close
#          at the EMA, once a close since the break has been on the far side of it (uPullbackFirst).
#          No kill; 13:00 cutoff as before. B never reads these.
#   wick   long v14 / short v10 (2026-12-10, uWickClear): the break of the level and way 1's re-break
#          need the whole 1-minute candle past it - close AND wick (A: low above L; C: high below L).
#          A candle closing past L with its wick still on L does not count. Way 2 unchanged.
#   stop   the 5-min ATR(14) in premium points, capped at Rs 1,000 a lot (points floored to the tick),
#          then ATR600's ladder: cost at +900, +600 locked at +1,200, every +600.
U_ENTRY_PARAMS = {"uEntry": True, "uZonePct": 0.15, "uPullbackFirst": True, "uWickClear": True}
U_STOP_RISK = {
    "rupeesPerTrade": 600,
    "breakevenAtR": 1.5,
    "stopBasis": "atr",
    "atrPeriod": 14,
    "atrIntervalMinutes": 5,
    "atrStopDivisor": 1,
    "atrMaxRiskRupees": 1000,
    "ladderBasis": "fixed",
}

BREAKOUT_RETRACE_21EMA = {
    "id": "breakout-retrace-21ema",
    # v12 (2026-12-06): the desk decides on closed 1-minute candles and trades the liquid top-100 only
    # - both what this backtest already does (1-minute closes; options for the monthly top-100), so
    # nothing in the replay changes; the version follows the desk's.
    # v13 (2026-12-10): A is ATR600U (above); B unchanged.
    # v14 (2026-12-10): A's break and re-break need the whole 1-minute candle above the level.
    "version": 14,
    "name": "Level Break -> 21 EMA Retrace",
    "setups": ["A", "B"],
    "setupLabels": {"A": "Break & retrace", "B": "Support hold & level cross"},
    "sides": {"A": "LONG", "B": "LONG"},
    "params": dict(SHARED_PARAMS, pivotMinSkew=dict(PIVOT_MIN_SKEW), **U_ENTRY_PARAMS),
    "risk": dict(SHARED_RISK),
    "legRisk": {"A": dict(U_STOP_RISK)},
}

BREAKDOWN_RETRACE_21EMA = {
    "id": "breakdown-retrace-21ema",
    "version": 10,                      # v9: C is ATR600U, as the long's v13; v10: the wick rule (v14)
    "name": "Support Break -> 21 EMA Retrace (Short)",
    "setups": ["C"],
    "setupLabels": {"C": "Breakdown & retrace"},
    "sides": {"C": "SHORT"},
    "params": dict(SHARED_PARAMS, pivotMinSkew=dict(PIVOT_MIN_SKEW), **U_ENTRY_PARAMS),
    "risk": dict(SHARED_RISK),
    "legRisk": {"C": dict(U_STOP_RISK)},
}

# The desk's rule as it stood at long v12 / short v8 (2026-12-06 to 2026-12-10): the ADR retrace and
# turn for A and C, the 550 for every setup. Frozen here for the tests built on that entry - the
# runner's own session tests keep it as their control. Not in ALL_STRATEGIES: never selectable in a run, never stored.
DESK_V12_LONG = dict(BREAKOUT_RETRACE_21EMA, version=12,
                     params=dict(SHARED_PARAMS, pivotMinSkew=dict(PIVOT_MIN_SKEW)), risk=dict(SHARED_RISK))
DESK_V12_LONG.pop("legRisk")
DESK_V12_SHORT = dict(BREAKDOWN_RETRACE_21EMA, version=8,
                      params=dict(SHARED_PARAMS, pivotMinSkew=dict(PIVOT_MIN_SKEW)), risk=dict(SHARED_RISK))
DESK_V12_SHORT.pop("legRisk")
DESK_V12 = {rule["id"]: rule for rule in (DESK_V12_LONG, DESK_V12_SHORT)}

# Long v13 / short v9 (live 2026-12-10, one session): ATR600U without the wick rule - the break and the
# re-break on the 1-minute close alone. Frozen as the control for the wick rule's tests; not in
# ALL_STRATEGIES either.
_V13_PARAMS = {k: v for k, v in BREAKOUT_RETRACE_21EMA["params"].items() if k != "uWickClear"}
DESK_V13_LONG = dict(BREAKOUT_RETRACE_21EMA, version=13, params=dict(_V13_PARAMS))
DESK_V13_SHORT = dict(BREAKDOWN_RETRACE_21EMA, version=9, params=dict(_V13_PARAMS))
DESK_V13 = {rule["id"]: rule for rule in (DESK_V13_LONG, DESK_V13_SHORT)}

# ---------------- backtest-only rules ----------------
#
# Not mirrored from registry.ts, because the live desk does not run them and
# must not: they exist here and nowhere else. `check_against_registry` names the
# two mirrored constants explicitly, so a rule here is never compared with - or
# confused for - one the desk trades.
#
# The entry params of the ATR600 and ATR600U variants (frozen at their version 1): the desk's ADR retrace
# (zone 0.15 ADR, turn 0.075 ADR - adr.py), 13:00 cutoff, 15 a day, 1 a stock, the option gate, and the
# per-pivot skew bar for the major level - 5x for R1, R3, S1, S3; any skew for R2, S2, P. Written out
# rather than derived from SHARED_PARAMS: a released version is frozen and must not move when the
# desk's rule does. No step-cost gate (that came later, with long v11 / short v7).
PIVOT_SKEW_PARAMS = {
    "emaPeriod": 21,
    "emaIntervalMinutes": 5,
    "entryBasis": "adr",
    "adrPeriod": 14,
    "adrZoneMultiple": 0.15,
    "adrTurnMultiple": 0.075,
    "entryCutoffIst": "13:00",
    "flattenIst": "15:15",
    "maxOpenTrades": MAX_OPEN_POSITIONS,
    "maxTradesPerDay": 15,
    "maxTradesPerSymbolPerDay": 1,
    "maxSpreadPct": 2.0,
    "maxSpreadOfRiskPct": 30,
    "maxAskOverLastPct": 2.0,
    "staleQuoteSec": 120,
    "minStrikeOiShare": 3,
    "pivotMinSkew": {"R1": 5, "R3": 5, "S1": 5, "S3": 5, "R2": 0, "S2": 0, "P": 0},
}

# Break-even (2026-11-23, as Gaurav specified it): once a trade is up 1.5R the
# stop moves to the entry price - cost to cost. Then 1:2 -> +1R as before.
# position.move_to_cost. Backtest only - the live desk does not do this.
BREAKEVEN_AT_R = 1.5

# The ATR600 exit (2026-11-25, as Gaurav specified it). Backtest only. A, B and C on the entry above.
#
#   - The stop is the stock's ATR(14) on 5-minute bars / 3, applied straight to the option premium in
#     points: ATR 14.40 puts it 4.80 under the fill. R is that x the lot quantity. No 550, no floor,
#     no ceiling. atr_stop.py has the ATR's exact definition.
#   - The ladder in fixed Rs 600 steps: cost at +900, +600 locked at +1,200, then every +600 -
#     whatever the ATR stop is.
#   - The archive holds no quotes (gate.py), and these params carry no step-cost gate, so nothing
#     else reads R before entry.
ATR600_TAG = "ATR/3 SL, ladder Rs 600"

ATR_STOP_RISK = {
    "lots": 1,
    "moneyness": "ATM",
    "rewardMultiple": 2,
    "trailStartMultiple": 2,
    "trailLockMultiple": 1,
    "trail": "ladder",
    "breakevenAtR": BREAKEVEN_AT_R,
    "stopBasis": "atr",
    "atrPeriod": 14,
    "atrIntervalMinutes": 5,
    "atrStopDivisor": 3,
    "ladderBasis": "own-r",
}

ATR600_RISK = dict(ATR_STOP_RISK, ladderBasis="fixed", rupeesPerTrade=600)

BREAKOUT_RETRACE_21EMA_ATR600 = {
    "id": "breakout-retrace-21ema-atr600",
    "version": 1,
    "name": f"Level Break -> 21 EMA Retrace [{ATR600_TAG}]",
    "backtestOnly": True,
    "book": "atr-stop-600",
    "setups": ["A-ATR600", "B-ATR600"],
    "setupLabels": {"A-ATR600": f"Break & retrace [{ATR600_TAG}]",
                    "B-ATR600": f"Support hold & level cross [{ATR600_TAG}]"},
    "sides": {"A-ATR600": "LONG", "B-ATR600": "LONG"},
    "legs": {"A-ATR600": "A", "B-ATR600": "B"},
    "params": dict(PIVOT_SKEW_PARAMS),
    "risk": dict(ATR600_RISK),
}

BREAKDOWN_RETRACE_21EMA_ATR600 = {
    "id": "breakdown-retrace-21ema-atr600",
    "version": 1,
    "name": f"Support Break -> 21 EMA Retrace (Short) [{ATR600_TAG}]",
    "backtestOnly": True,
    "book": "atr-stop-600",
    "setups": ["C-ATR600"],
    "setupLabels": {"C-ATR600": f"Breakdown & retrace [{ATR600_TAG}]"},
    "sides": {"C-ATR600": "SHORT"},
    "legs": {"C-ATR600": "C"},
    "params": dict(PIVOT_SKEW_PARAMS),
    "risk": dict(ATR600_RISK),
}

# ATR600U (2026-12-09, as Gaurav specified it and named it). Backtest only, A and C (book of its own,
# together or alone). Levels exactly as -ATR600 (previous session's pivots + OI, 5x skew). The entry,
# on 1-minute closes after the break of the major level L (signals._a_u / _c_u):
#   way 1  price closed back past L: the pullback must reach within 0.15% of the 21 EMA (or through
#          it), then the first 1-minute close back past L is the entry (ATM option, at that close);
#   way 2  price never closed back past L: the first 1-minute close at (or past) the 21 EMA.
# No kill; till 13:00. SL = the stock's 5-min ATR(14) at the entry, straight in premium points, but
# never more than Rs 1,000 a lot: over it, points = 1,000 / qty rounded down to the price step (lot
# 300: 3.30). Then ATR600's exit: cost at +900, +600 locked at +1,200, every +600 after.
U_TAG = "ATR600U: re-break / 1-min close at the EMA, zone 0.15%, SL 5-min ATR capped Rs 1,000"
U_PARAMS = dict(PIVOT_SKEW_PARAMS, uEntry=True, uZonePct=0.15)
U_RISK = dict(ATR600_RISK, atrStopDivisor=1, atrMaxRiskRupees=1000)
BREAKOUT_RETRACE_21EMA_U = {
    "id": "breakout-retrace-21ema-atr600u",
    "version": 1,
    "name": f"Level Break -> 21 EMA Retrace [{U_TAG}]",
    "backtestOnly": True,
    "book": "atr600-u",
    "setups": ["A-ATR600U"],
    "setupLabels": {"A-ATR600U": f"Break & retrace [{U_TAG}]"},
    "sides": {"A-ATR600U": "LONG"},
    "legs": {"A-ATR600U": "A"},
    "params": dict(U_PARAMS),
    "risk": dict(U_RISK),
}
BREAKDOWN_RETRACE_21EMA_U = {
    "id": "breakdown-retrace-21ema-atr600u",
    "version": 1,
    "name": f"Support Break -> 21 EMA Retrace (Short) [{U_TAG}]",
    "backtestOnly": True,
    "book": "atr600-u",
    "setups": ["C-ATR600U"],
    "setupLabels": {"C-ATR600U": f"Breakdown & retrace [{U_TAG}]"},
    "sides": {"C-ATR600U": "SHORT"},
    "legs": {"C-ATR600U": "C"},
    "params": dict(U_PARAMS),
    "risk": dict(U_RISK),
}

# ---------------- 1-hour swing (2026-12-24, as Gaurav specified it) ----------------
#
# The desk's A, B and C entries exactly as they run live (long v14 / short v10: A and C the ATR600U way
# with the real pullback first and the wick rule, B the support hold & level cross), moved to the
# 1-HOUR chart: the 55 EMA (not the 21) on 1-hour candles, and every check the desk makes on a 1-minute
# close - the break, the re-break, the close at the EMA, B's cross - made on a 1-hour close instead.
# Levels as the desk's: the previous session's pivots + OI. One a stock a day, 3 open. hour_swing.py
# replays it.
#
# Entries (v2, 2026-12-24, Gaurav: "allow entries till 15:14 instead of 13:00"): on any 1-hour close
# up to and including 15:14 - the 10:14, 11:14, 12:14, 13:14, 14:14 and 15:14 closes. v1 (13:00, the
# desk's cutoff) was never run.
#
# Held up to 3 sessions (the entry day is the first; out at 15:15 on the third) instead of flat by 15:15.
#   stop     the stock's 1-hour ATR(14) / 2 under the entry - the ATR read at the entry candle's close
#   ladder   once price is 1 ATR in our favour the stop goes to the entry (breakeven); every further
#            1 ATR it moves up 1 ATR - stop at +1 ATR when price reaches +2 ATR, +2 at +3, and on.
#
# Two separate books, never one run:
#   H1   the ATM option (A, B: call; C: put), 1 lot, the ATR in premium points straight (as ATR600U).
#        The archive keeps only the nearest monthly, so an option held into expiry day closes at 15:15
#        that day - there is no next-month contract to roll into.
#   H1EQ the stock itself, bought for delivery (no leverage) with a fixed Rs 35,000 a trade
#        (cashPerTradeRupees); the ATR on the stock's price. A and B only: a short sale in cash cannot
#        be held overnight, so C has no stock version.
H1_TAG = "1-hour, 55 EMA, SL 1h ATR/2, BE at +1 ATR then +1 ATR steps, hold 3 days"
H1_PARAMS = dict(SHARED_PARAMS, pivotMinSkew=dict(PIVOT_MIN_SKEW), **U_ENTRY_PARAMS,
                 emaPeriod=55, emaIntervalMinutes=60, entryCutoffIst="15:15",
                 hourSwing=True, signalBarMinutes=60, holdSessions=3)
H1_RISK = {
    "lots": 1,
    "moneyness": "ATM",
    "stopBasis": "atr-h1",
    "atrPeriod": 14,
    "atrIntervalMinutes": 60,
    "atrStopDivisor": 2,
    "breakevenAtAtr": 1,
    "ladderStepAtr": 1,
}
H1EQ_RISK = dict(H1_RISK, moneyness=None, instrument="EQ", product="CNC", cashPerTradeRupees=35000)

H1_LONG = {
    "id": "breakout-retrace-55ema-h1",
    "version": 2,
    "name": f"Level Break -> 55 EMA Retrace [{H1_TAG}]",
    "backtestOnly": True,
    "book": "h1-option",
    "setups": ["A-H1", "B-H1"],
    "setupLabels": {"A-H1": f"Break & retrace [{H1_TAG}]",
                    "B-H1": f"Support hold & level cross [{H1_TAG}]"},
    "sides": {"A-H1": "LONG", "B-H1": "LONG"},
    "legs": {"A-H1": "A", "B-H1": "B"},
    "params": dict(H1_PARAMS),
    "risk": dict(H1_RISK),
}
H1_SHORT = {
    "id": "breakdown-retrace-55ema-h1",
    "version": 2,
    "name": f"Support Break -> 55 EMA Retrace (Short) [{H1_TAG}]",
    "backtestOnly": True,
    "book": "h1-option",
    "setups": ["C-H1"],
    "setupLabels": {"C-H1": f"Breakdown & retrace [{H1_TAG}]"},
    "sides": {"C-H1": "SHORT"},
    "legs": {"C-H1": "C"},
    "params": dict(H1_PARAMS),
    "risk": dict(H1_RISK),
}
H1EQ_TAG = "stock, delivery, Rs 35,000 a trade, " + H1_TAG
H1EQ_LONG = {
    "id": "breakout-retrace-55ema-h1-stock",
    "version": 2,
    "name": f"Level Break -> 55 EMA Retrace [{H1EQ_TAG}]",
    "backtestOnly": True,
    "book": "h1-stock",
    "setups": ["A-H1EQ", "B-H1EQ"],
    "setupLabels": {"A-H1EQ": f"Break & retrace [{H1EQ_TAG}]",
                    "B-H1EQ": f"Support hold & level cross [{H1EQ_TAG}]"},
    "sides": {"A-H1EQ": "LONG", "B-H1EQ": "LONG"},
    "legs": {"A-H1EQ": "A", "B-H1EQ": "B"},
    "params": dict(H1_PARAMS),
    "risk": dict(H1EQ_RISK),
}

# ---------------- stronger OI walls (2026-12-24, as Gaurav specified it) ----------------
#
# The desk's A, B and C exactly as they run live (long v14 / short v10) - entries, stops, ladders, caps -
# with one change: what counts as an OI wall. The desk marks a strike where one side's OI is 1.8x the
# other's. Away from the money that is close to normal (the OTM side usually carries more), so here a
# wall needs both:
#   ratio  the dominant side at least 3x the other (-WALL3) or 5x (-WALL5) - wallRatio;
#   size   that side's OI among the 3 highest of its side in the ATM +-8 window - call OI for a
#          resistance, put OI for a support - wallTopOi, levels.top_oi_walls.
# It applies to every marked level: the majors and the levels B crosses. The per-pivot bar for the major
# (5x for R1, R3, S1, S3) stays as the desk has it, so under -WALL3 the 3x decides R2, S2, P and B's
# crosses; under -WALL5 every level is 5x. Two books, 3x and 5x, never one run.


def _wall_rules(ratio):
    tag = f"OI wall {ratio}x + top 3 OI"
    out = []
    for base in (BREAKOUT_RETRACE_21EMA, BREAKDOWN_RETRACE_21EMA):
        ids = {leg: f"{leg}-WALL{ratio}" for leg in base["setups"]}
        out.append({
            "id": f"{base['id']}-wall{ratio}",
            "version": 1,
            "name": f"{base['name']} [{tag}]",
            "backtestOnly": True,
            "book": f"wall-{ratio}x",
            "setups": list(ids.values()),
            "setupLabels": {ids[leg]: f"{base['setupLabels'][leg]} [{tag}]" for leg in ids},
            "sides": {ids[leg]: base["sides"][leg] for leg in ids},
            "legs": {setup: leg for leg, setup in ids.items()},
            "params": dict(copy.deepcopy(base["params"]), wallRatio=ratio, wallTopOi=3),
            "risk": copy.deepcopy(base["risk"]),
            "legRisk": copy.deepcopy(base["legRisk"]),
        })
    return out


WALL3_LONG, WALL3_SHORT = _wall_rules(3)
WALL5_LONG, WALL5_SHORT = _wall_rules(5)


# ---------------- the quant ideas (2026-12-25, reports/Quant ideas for NIFTY 200 stocks.pdf) ----------------
#
# Ideas 0, A1, B1, B2, B3 and C1 of that report, as Gaurav asked for them. Backtest only, each a book of
# its own (one idea a run). `engine` names what replays it:
#   edge      edge_test.py    a study, no trades: do the desk's A, B and C signals beat random entries?
#   daily     daily_ideas.py  A1, B1 - decided at the day's close, bought at the next open, delivery
#   intraday  stock_ideas.py  B2, B3, C1 - the desk's own B / C signals (long v14 / short v10 params,
#                             1-minute closes, till 13:00), traded in the stock instead of the option
# Every trade in the stock is Rs 35,000 (A1: Rs 600 of risk). One daily ATR everywhere: the mean true
# range of the 14 sessions before (hold_study.daily_atr_pct). idea_check.py writes the marks under a run.
#
# Where the report left a choice open, the choice is here and in the README ("The quant ideas").
IDEA_CASH = {"lots": 1, "moneyness": None, "instrument": "EQ", "product": "CNC", "cashPerTradeRupees": 35000,
             "atrSessions": 14}
IDEA_SIGNAL_PARAMS = dict(SHARED_PARAMS, pivotMinSkew=dict(PIVOT_MIN_SKEW), **U_ENTRY_PARAMS, engine="intraday")


def _idea(setup, sid, name, side, params, risk, legs=None):
    return {"id": sid, "version": 1, "name": name, "backtestOnly": True, "book": "idea-" + setup.lower(),
            "setups": [setup], "setupLabels": {setup: name}, "sides": {setup: side},
            "legs": legs or {}, "params": copy.deepcopy(params), "risk": copy.deepcopy(risk)}


# 0 - the edge test. Reads both rules' signals; trades nothing.
IDEA_0 = _idea("IDEA0", "idea-0-edge-test", "Idea 0: edge test of the A, B, C signals", "BOTH",
               dict(IDEA_SIGNAL_PARAMS, engine="edge", repeats=1000, levelSets=20, neighbourDays=10,
                    laterMinutes=60), {"lots": 1})

# A1 - today's close is the highest of 250 sessions -> buy the next open; trail 3 daily ATR under the
# highest close; out at the next open after a close under it. Size Rs 600 / the stop distance.
# A1-PB - the same, but first a pullback to the 21-day EMA and a fresh close over the level broken.
A1_PARAMS = {"engine": "daily", "daily": "breakout", "highSessions": 250, "pullbackEma": None,
             "maxOpenTrades": None}
A1_RISK = dict(IDEA_CASH, cashPerTradeRupees=None, riskRupees=600, trailAtr=3)
IDEA_A1 = _idea("A1", "idea-a1-breakout-52w", "Idea A1: 52-week-high breakout, 3 ATR trail (stock)", "LONG",
                A1_PARAMS, A1_RISK)
IDEA_A1_PB = _idea("A1-PB", "idea-a1-breakout-52w-pullback",
                   "Idea A1 v2: 52-week-high breakout after a 21-day EMA pullback (stock)", "LONG",
                   dict(A1_PARAMS, pullbackEma=21), A1_RISK)

# B1 - over the 200-day average and 6-month return in the top half; the 3 weakest over 3 days; buy the
# next open; out after a close over the 5-day average or 5 sessions; emergency stop 3 daily ATR.
# "Skip if results are due in 5 days" is NOT applied: the archive holds no results calendar.
IDEA_B1 = _idea("B1", "idea-b1-dip-in-uptrend", "Idea B1: 3-day dip in an uptrend (stock)", "LONG",
                {"engine": "daily", "daily": "dip", "trendAverage": 200, "strengthSessions": 126,
                 "dipSessions": 3, "picks": 3, "exitAverage": 5, "holdSessions": 5, "maxOpenTrades": 3},
                dict(IDEA_CASH, stopAtr=3))

# B2 - every B signal, bought in the stock, stop one daily ATR, out at 15:15 on day 2 (the main test,
# fixed before any run). -D1 and -D3 record days 1 and 3. holdSessions counts the entry day.
_B2_RISK = dict(IDEA_CASH, stopAtr=1)
IDEA_B2, IDEA_B2_D1, IDEA_B2_D3 = (
    _idea(setup, sid, f"Idea B2: B's signal held to day {days} (stock)", "LONG",
          dict(IDEA_SIGNAL_PARAMS, holdSessions=days + 1), _B2_RISK, {setup: "B"})
    for setup, sid, days in (("B2", "idea-b2-hold-day2", 2), ("B2-D1", "idea-b2-hold-day1", 1),
                             ("B2-D3", "idea-b2-hold-day3", 3)))

# B3 - B2, but only the signals a win-chance formula scores 50% or more. Five facts, chosen beforehand;
# the formula is refitted each month on B signals already finished, and takes nothing until it has 100.
IDEA_B3 = _idea("B3", "idea-b3-scored", "Idea B3: B2 with a win-chance score (stock)", "LONG",
                dict(IDEA_SIGNAL_PARAMS, holdSessions=3, score={
                    "facts": ["entryTime", "gapPct", "niftyMovePct", "emaGapPct", "daysToExpiry"],
                    "minChance": 0.5, "minTrained": 100, "ridge": 1.0}), _B2_RISK, {"B3": "B"})

# C1 - C's signals sold short in the stock, intraday, out 15:15, stop one daily ATR.
# C1-PUT - the ATM put instead, 1 lot, out when the STOCK reaches that same stop, or 15:15.
# C1-WARN - B2, but no buying in a stock whose C signal has fired earlier that day.
IDEA_C1 = _idea("C1", "idea-c1-short", "Idea C1: C's breakdown sold short, intraday (stock)", "SHORT",
                dict(IDEA_SIGNAL_PARAMS, holdSessions=1), dict(IDEA_CASH, product="MIS", stopAtr=1), {"C1": "C"})
IDEA_C1_PUT = _idea("C1-PUT", "idea-c1-put", "Idea C1: C's breakdown with a bought put", "SHORT",
                    dict(IDEA_SIGNAL_PARAMS, holdSessions=1),
                    {"lots": 1, "moneyness": "ATM", "atrSessions": 14, "stopAtr": 1, "stepCostRupees": 1000},
                    {"C1-PUT": "C"})
IDEA_C1_WARN = _idea("C1-WARN", "idea-c1-warning", "Idea C1: B2 with C as a do-not-buy warning (stock)", "LONG",
                     dict(IDEA_SIGNAL_PARAMS, holdSessions=3, skipAfterC=True), _B2_RISK, {"C1-WARN": "B"})

IDEAS = (IDEA_0, IDEA_A1, IDEA_A1_PB, IDEA_B1, IDEA_B2, IDEA_B2_D1, IDEA_B2_D3, IDEA_B3,
         IDEA_C1, IDEA_C1_PUT, IDEA_C1_WARN)


# ---------------- Gamma Blast on NIFTY's expiry days (2026-12-27) ----------------
#
# The expiry-day alerts of app/scripts/gamma_alert, traded over the archive: the score itself is that
# script's own code, `scoring` its own settings (tests/test_gamma_blast.py checks they are still its
# defaults). The entry, stop and exit are the backtest's - the alerts have none. gamma_blast.py.
#   GB4 every 4/4 alert    GB3 every 3/4 and 4/4 alert    GB1400 call + put at 14:00, the yardstick
GAMMA_PARAMS = {
    "engine": "gamma", "instrument": "NIFTY", "minScore": 4, "fixedPoll": None,
    "entryDelayMinutes": 1, "lastEntryPoll": "15:10", "exitAt": "15:20", "maxTradesPerDay": 2,
    "scoring": {"BASELINE_START": "09:20", "ALERT_START": "13:30", "ALERT_END": "15:20", "POLL_MINUTES": "5",
                "WALL_MAX_PCT": "1.0", "COMPRESSION_MINUTES": "30", "COMPRESSION_RATIO": "1.0",
                "MORNING_START": "09:15", "MORNING_END": "12:15", "IV_BOUNCE_PCT": "8", "BREAK_MINUTES": "15",
                "UNWIND_MIN_PCT": "2", "VOLUME_MULTIPLE": "1.5", "WATCH_COOLDOWN_MIN": "30",
                "BLAST_COOLDOWN_MIN": "30"},
}
GAMMA_RISK = {"lots": 1, "moneyness": "ATM", "stopPct": 50, "doubleAt": 2, "trailPct": 50}


def _gamma(setup, sid, name, **params):
    return {"id": sid, "version": 1, "name": name, "backtestOnly": True, "book": sid, "setups": [setup],
            "setupLabels": {setup: name}, "sides": {setup: "BOTH"}, "legs": {},
            "params": dict(copy.deepcopy(GAMMA_PARAMS), **params), "risk": dict(GAMMA_RISK)}


GAMMAS = (_gamma("GB4", "gamma-blast-4", "Gamma Blast: every 4/4 alert (NIFTY weekly, ATM)"),
          _gamma("GB3", "gamma-blast-3", "Gamma Blast: every 3/4 and 4/4 alert (NIFTY weekly, ATM)", minScore=3),
          _gamma("GB1400", "gamma-blast-1400", "Gamma Blast yardstick: call + put at 14:00 (NIFTY weekly, ATM)",
                 minScore=None, fixedPoll="14:00"))


# ---------------- the MTF swing (2026-12-29) ----------------
#
# Gaurav's rules, every open point answered by him before it was built; mtf_swing.py has them in one place.
# Stocks bought on Kotak Neo's Margin Trading Facility, long only, 5 years of 1-minute stock prices. The two
# differ in one number, how far back the sectors' return is measured: a month (the main one) or a quarter.
MTF_PARAMS = {
    "engine": "mtf", "topSectors": 3, "sectorSessions": 21,
    "candleMinutes": 15, "rangeSessionsMin": 5, "rangeSessionsMax": 10, "rangeLow": "S1", "rangeHigh": "R2",
    "emaFast": 55, "emaSlow": 144, "profileRows": 24, "orderSessions": 2, "maxOpenTrades": 5,
    "holdSessions": 10, "exitIst": "15:15",
}
MTF_RISK = {"lots": 1, "moneyness": None, "instrument": "EQ", "product": "MTF", "ownMoneyRupees": 10000,
            "leverage": 4, "budgetRupees": 60000, "stopPivotsBelow": 2,
            "trailStartR": 2, "trailGapR": 0.5, "trailStepR": 1}


def _mtf(setup, sid, name, sessions):
    return {"id": sid, "version": 1, "name": name, "backtestOnly": True, "book": sid, "setups": [setup],
            "setupLabels": {setup: name}, "sides": {setup: "LONG"}, "legs": {},
            "params": dict(MTF_PARAMS, sectorSessions=sessions), "risk": dict(MTF_RISK)}


MTFS = (_mtf("MTF-1M", "mtf-swing-1m", "MTF swing: top 3 sectors by 1-month return (stock, Kotak MTF)", 21),
        _mtf("MTF-3M", "mtf-swing-3m", "MTF swing: top 3 sectors by 3-month return (stock, Kotak MTF)", 63))


def engine_of(strategy):
    """Which engine replays a quant idea ("edge", "daily", "intraday"), a Gamma Blast rule ("gamma") or the
    MTF swing ("mtf"); None for every other rule."""
    return strategy["params"].get("engine")


def is_hour_swing(strategy):
    return bool(strategy["params"].get("hourSwing"))


def is_stock(strategy):
    return strategy["risk"].get("instrument") == "EQ"


def leg_of(strategy, setup):
    """The state-machine leg a setup runs: "A-ADR" is leg A measured with the ADR ruler."""
    return strategy.get("legs", {}).get(setup, setup)


# 2026-12-21 (Gaurav): S1-0930 / S1-0945, -P15 / -RV5 / -RV3, every -SEC1 / -SEC2 / -SEC6 and NIFTY's
# -NATR2 removed. Their code is kept on the branch archive/removed-strategies-2026-12-21.
ALL_STRATEGIES = (BREAKOUT_RETRACE_21EMA, BREAKDOWN_RETRACE_21EMA,
                  BREAKOUT_RETRACE_21EMA_ATR600, BREAKDOWN_RETRACE_21EMA_ATR600,
                  BREAKOUT_RETRACE_21EMA_U, BREAKDOWN_RETRACE_21EMA_U,
                  H1_LONG, H1_SHORT, H1EQ_LONG,
                  WALL3_LONG, WALL3_SHORT, WALL5_LONG, WALL5_SHORT) + IDEAS + GAMMAS + MTFS
STRATEGIES = {s["id"]: s for s in ALL_STRATEGIES}


def risk_of(strategy, setup):
    """The risk a setup trades under: the strategy's, with that leg's own
    overrides (`legRisk`) on top. A None override removes the key - e.g. no
    break-even for that leg. Every rule without `legRisk` is unchanged."""
    over = strategy.get("legRisk", {}).get(leg_of(strategy, setup))
    if not over:
        return strategy["risk"]
    risk = dict(strategy["risk"])
    for key, value in over.items():
        if value is None:
            risk.pop(key, None)
        else:
            risk[key] = value
    return risk


def setup_for_leg(strategy, leg):
    """The inverse of leg_of, within one strategy: leg "A" of the ADR rule is "A-ADR"."""
    for setup, mapped in strategy.get("legs", {}).items():
        if mapped == leg:
            return setup
    return leg


def book_of(strategy):
    """Which book a strategy trades on. A run holds exactly one.

    The desk's legs share one book. The ADR variant is a second version of that
    same book - mixing the two would have both versions watching the same stocks
    and competing for the same three slots, which measures neither.
    """
    if strategy.get("standalone"):
        return strategy["id"]
    return strategy.get("book", "desk")


# Books whose legs may share one run (2026-12-13, Gaurav: "select A-ATR600U, C-ATR600U and B-ATR600
# at the same time ... run all the three"). ATR600U has no B, so its A and C can run beside ATR600's
# B on one shared book - one 3-open cap, one ledger - as long as no leg is picked twice (A-ATR600
# with A-ATR600U would be two versions of A watching the same stocks). Each strategy still keeps
# its own per-stock state: a stock may take an A-ATR600U and a B-ATR600 trade on the same day.
BOOK_FAMILY = {"atr-stop-600": "atr600", "atr600-u": "atr600"}


def family_of(book):
    return BOOK_FAMILY.get(book, book)


# ---------------- setups as the unit of a run ----------------
#
# A run names *setups*, not strategies. The long rule is two legs joined by an
# "OR" in its own spec - break a resistance and retrace (A), or hold a support
# and cross a level (B) - and they are different trades with different reasons
# for working. Bundling them means never finding out which of the two is
# carrying the result. The short rule is one leg and was already separate.
#
# This is a reporting split, not a rule change: each setup still runs under its
# own strategy's parameters and version, and nothing in registry.ts moves. What
# changes is that a run can replay one leg at a time.


_OPTION = {"LONG": "CE", "SHORT": "PE", "BOTH": "CE/PE"}


def _setup_index():
    out = {}
    for strategy in ALL_STRATEGIES:
        for setup in strategy["setups"]:
            out[setup] = {
                "setup": setup,
                "strategy": strategy["id"],
                "label": strategy["setupLabels"][setup],
                "side": strategy["sides"][setup],
                "option": _OPTION[strategy["sides"][setup]],
                "version": strategy["version"],
            }
    return out


SETUPS = _setup_index()
ALL_SETUPS = list(SETUPS)


def selection(setup_ids):
    """Setup ids -> (sorted strategy ids, {strategy id: selected setups}).

    The runner needs both: which strategies to build plans and state for, and
    which of each one's legs are actually allowed to fire.
    """
    if not setup_ids:
        raise SystemExit("pick at least one setup - one of " + ", ".join(ALL_SETUPS))
    chosen = {}
    for setup in setup_ids:
        if setup not in SETUPS:
            raise SystemExit(f"unknown setup {setup!r} - one of {ALL_SETUPS}")
        chosen.setdefault(SETUPS[setup]["strategy"], set()).add(setup)
    # A standalone rule trades a different instrument on its own book. Mixed into
    # a run with the stock legs, the desk's shared three-position cap would decide
    # between them, which is a question nobody asked.
    for sid in chosen:
        if STRATEGIES[sid].get("standalone") and len(chosen) > 1:
            raise SystemExit(f"setup {', '.join(sorted(chosen[sid]))} runs on its own - "
                             f"replay it in a run of its own")
    # The variants (ATR600, ATR600U) are other versions of the desk's legs, so no two books share a
    # run - except within a family (BOOK_FAMILY), one version of each leg.
    books = {book_of(STRATEGIES[sid]) for sid in chosen}
    if len({family_of(b) for b in books}) > 1:
        raise SystemExit("A/B/C, its variants (-ATR600, -ATR600U, -WALL3, -WALL5), the quant ideas, Gamma Blast and the MTF swings are alternatives, not additions - replay "
                         "each set in a run of its own (A-ATR600U / C-ATR600U may run with B-ATR600)")
    if len(books) > 1:
        legs = [leg_of(STRATEGIES[SETUPS[s]["strategy"]], s) for s in set(setup_ids)]
        twice = sorted({leg for leg in legs if legs.count(leg) > 1})
        if twice:
            raise SystemExit(f"leg {', '.join(twice)} picked twice ({', '.join(sorted(setup_ids))}) - "
                             "pick one version of each leg")
    return sorted(chosen), chosen


def describe(setup_ids):
    return ", ".join(f"{s} ({SETUPS[s]['side'].lower()})" for s in sorted(setup_ids))


def get(strategy_id):
    s = STRATEGIES.get(strategy_id)
    if s is None:
        raise SystemExit(f"unknown strategy {strategy_id!r} - one of {list(STRATEGIES)}")
    return s


def option_type(strategy, setup):
    """Which option a setup buys.

    Both rules *buy* an option, which is why there is no sign flip anywhere in
    position.py: the short rule is a bought put, so its premium still has to rise
    for the trade to make money.
    """
    return "CE" if strategy["sides"][setup] == "LONG" else "PE"


# ---------------- drift check against registry.ts ----------------

def _strip_comments(text):
    """Removes // and /* */ comments.

    Not cosmetic. registry.ts documents its own history in prose - the v7 note
    says the rule no longer sets `excludedPivots`, and the shared params are
    explained in block comments that quote the very numbers being checked.
    Parsing the comments along with the code reports a rule that is only
    described, not applied.
    """
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"(?<![:\"'])//[^\n]*", "", text)


def _ts_number(text, key):
    """A `key: 3` field, or a `const KEY = 3` declaration."""
    m = re.search(r"\b%s\s*[:=]\s*(-?[\d.]+)" % re.escape(key), text)
    return float(m.group(1)) if m else None


def _ts_string(text, key):
    m = re.search(r"\b%s\s*:\s*[\"']([^\"']*)[\"']" % re.escape(key), text)
    return m.group(1) if m else None


def _ts_pivot_table(text, const_name):
    """A `const NAME ... = { R1: 5, P: 0 }` table, as {pivot: float}. None when absent."""
    m = re.search(r"const %s\b[^=]*=\s*\{([^}]*)\}" % re.escape(const_name), text)
    if not m:
        return None
    return {k: float(v) for k, v in re.findall(r"\b([RSP]\d?)\s*:\s*(-?[\d.]+)", m.group(1))}


def _ts_bool(text, key):
    m = re.search(r"\b%s\s*:\s*(true|false)\b" % re.escape(key), text)
    return (m.group(1) == "true") if m else None


def _ts_block(text, const_name, exported=True):
    """The source of one definition, from its name to the line that closes it."""
    prefix = "export const" if exported else r"(?<!export )const"
    m = re.search(r"%s %s\b[^=]*=\s*\{" % (prefix, re.escape(const_name)), text)
    if not m:
        return None
    depth, i = 0, m.end() - 1
    while i < len(text):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return text[m.start():i + 1]
        i += 1
    return None


def check_against_registry():
    """Compares every mirrored number with registry.ts. Returns a list of differences.

    Deliberately a parse of the TypeScript rather than a hand-kept checklist: a
    checklist drifts silently, and the failure mode of drift here is a backtest
    that quietly measures a rule nobody trades.
    """
    if not REGISTRY_TS.exists():
        return ["registry.ts not found at %s - cannot verify the mirror" % REGISTRY_TS]

    text = _strip_comments(REGISTRY_TS.read_text(encoding="utf-8"))
    bad = []

    shared = text[:text.find("export const BREAKOUT")] if "export const BREAKOUT" in text else text
    for key, mine in SHARED_PARAMS.items():
        theirs = _ts_string(shared, key) if isinstance(mine, str) else _ts_number(shared, key)
        if key == "maxOpenTrades":
            theirs = _ts_number(shared, "MAX_OPEN_POSITIONS")
        if theirs is None:
            bad.append(f"params.{key}: not found in registry.ts")
        elif isinstance(mine, str):
            if theirs != mine:
                bad.append(f"params.{key}: registry.ts has {theirs!r}, mirror has {mine!r}")
        elif float(theirs) != float(mine):
            bad.append(f"params.{key}: registry.ts has {theirs}, mirror has {mine}")

    for key, mine in SHARED_RISK.items():
        theirs = _ts_string(shared, key) if isinstance(mine, str) else _ts_number(shared, key)
        if theirs is None:
            bad.append(f"risk.{key}: not found in registry.ts")
        elif isinstance(mine, str):
            if theirs != mine:
                bad.append(f"risk.{key}: registry.ts has {theirs!r}, mirror has {mine!r}")
        elif float(theirs) != float(mine):
            bad.append(f"risk.{key}: registry.ts has {theirs}, mirror has {mine}")

    for const, mine in (("BREAKOUT_RETRACE_21EMA", BREAKOUT_RETRACE_21EMA),
                        ("BREAKDOWN_RETRACE_21EMA", BREAKDOWN_RETRACE_21EMA)):
        block = _ts_block(text, const)
        if block is None:
            bad.append(f"{const}: not found in registry.ts")
            continue
        version = _ts_number(block, "version")
        if version is None or int(version) != mine["version"]:
            bad.append(f"{const}.version: registry.ts has {version}, mirror has {mine['version']}")
        sid = _ts_string(block, "id")
        if sid != mine["id"]:
            bad.append(f"{const}.id: registry.ts has {sid!r}, mirror has {mine['id']!r}")
        setups = re.findall(r"\bid\s*:\s*[\"']([ABC])[\"']", block)
        if setups != mine["setups"]:
            bad.append(f"{const}.setups: registry.ts has {setups}, mirror has {mine['setups']}")
        # The skew bar the major pick uses. Up to v9 / v5 one number per side;
        # from v10 / v6 a table per pivot, shared through PIVOT_MIN_SKEW.
        for key in ("resistanceSkew", "supportSkew"):
            theirs = _ts_number(block, key)
            if key in mine["params"]:
                if theirs is None or float(theirs) != float(mine["params"][key]):
                    bad.append(f"{const}.params.{key}: registry.ts has {theirs}, "
                               f"mirror has {mine['params'][key]}")
            elif theirs is not None:
                bad.append(f"{const}.params.{key}: registry.ts sets {theirs}, which the mirror "
                           f"does not apply")
        if "pivotMinSkew" in mine["params"]:
            if not re.search(r"\bpivotMinSkew\s*:\s*PIVOT_MIN_SKEW\b", block):
                bad.append(f"{const}.params.pivotMinSkew: registry.ts does not use PIVOT_MIN_SKEW")
            theirs = _ts_pivot_table(text, "PIVOT_MIN_SKEW")
            if theirs != {k: float(v) for k, v in mine["params"]["pivotMinSkew"].items()}:
                bad.append(f"{const}.params.pivotMinSkew: registry.ts has {theirs}, "
                           f"mirror has {mine['params']['pivotMinSkew']}")

        # v6 excluded R3 and v7 took it back. If an excludedPivots list reappears
        # in registry.ts, this mirror is silently trading a pivot the desk does not.
        if "excludedPivots" in block:
            bad.append(f"{const}: registry.ts sets excludedPivots, which this mirror does not model")

        # Long v13 / short v9: the ATR600U entry for A and C (U_ENTRY_PARAMS spread into the params)
        # and its ATR stop as that leg's risk (legRisk: { A: U_STOP_RISK }).
        mine_u = all(mine["params"].get(k) == v for k, v in U_ENTRY_PARAMS.items())
        theirs_u = bool(re.search(r"\.\.\.U_ENTRY_PARAMS\b", block))
        if mine_u != theirs_u:
            bad.append(f"{const}.params: registry.ts {'spreads' if theirs_u else 'does not spread'} "
                       f"U_ENTRY_PARAMS, the mirror {'does' if mine_u else 'does not'} apply it")
        legs = re.search(r"\blegRisk\s*:\s*\{([^}]*)\}", block)
        theirs_legs = dict(re.findall(r"\b([ABC])\s*:\s*(U_STOP_RISK)\b", legs.group(1))) if legs else {}
        mine_legs = {leg: "U_STOP_RISK" for leg, over in mine.get("legRisk", {}).items() if over == U_STOP_RISK}
        if theirs_legs != mine_legs or len(mine_legs) != len(mine.get("legRisk", {})):
            bad.append(f"{const}.legRisk: registry.ts has {theirs_legs}, mirror has "
                       f"{ {k: ('U_STOP_RISK' if v == U_STOP_RISK else v) for k, v in mine.get('legRisk', {}).items()} }")

    # The two shared tables themselves, key by key.
    for name, table in (("U_ENTRY_PARAMS", U_ENTRY_PARAMS), ("U_STOP_RISK", U_STOP_RISK)):
        block = _ts_block(text, name, exported=False)
        if block is None:
            bad.append(f"{name}: not found in registry.ts")
            continue
        found = set(re.findall(r"\b(\w+)\s*:", block[block.find("{"):]))
        for key, mine in table.items():
            if isinstance(mine, bool):
                theirs = _ts_bool(block, key)
            elif isinstance(mine, str):
                theirs = _ts_string(block, key)
            else:
                theirs = _ts_number(block, key)
            if theirs is None:
                bad.append(f"{name}.{key}: not found in registry.ts")
            elif (theirs != mine) if isinstance(mine, (bool, str)) else (float(theirs) != float(mine)):
                bad.append(f"{name}.{key}: registry.ts has {theirs!r}, mirror has {mine!r}")
        extra = found - set(table)
        if extra:
            bad.append(f"{name}: registry.ts sets {sorted(extra)}, which the mirror does not")

    return bad


if __name__ == "__main__":
    problems = check_against_registry()
    print("\n".join(problems) if problems else "mirror matches registry.ts")
