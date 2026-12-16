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

# The desk's rule on NIFTY's weekly options (nearest expiry - 0 DTE on expiry day), the base of the
# NIFTY ATR variant below. The overnight scan is the same, on the index: Fibonacci pivots from NIFTY's
# previous session, confirmed by the NIFTY weekly chain's OI (1.8x, ATM+-8, 0.8% band, per-pivot 5x
# for R1/R3/S1/S3), ADR from NIFTY's own 14 sessions, the 21 EMA on 5-minute bars. The gate's monthly
# stock-liquidity proxies do not apply to an index and are skipped; its exact checks (volume, strike
# OI >= 3% of the chain's heaviest) run on the index options.
NIFTY_ABC_PARAMS = {
    # The desk's v12 entry (as when this was built) - not v13's ATR600U entry for A and C.
    **dict(SHARED_PARAMS, pivotMinSkew=dict(PIVOT_MIN_SKEW)),
    "instrument": "NIFTY",
    "maxTradesPerDay": None,
    "maxTradesPerSymbolPerDay": None,
    "skipStockLiquidity": True,
}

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

# NIFTY on the ATR600 exit (2026-11-29, as Gaurav chose it). Backtest only.
#
#   - stop: NIFTY's 5-min ATR(14) / 2, straight in premium points, and the ATR600 ladder: cost at
#     +900, +600 locked at +1,200, then every +600
#   - A, B, C on every pivot
#   - no entries on the weekly expiry day (Tuesday; whatever day it falls on when a holiday moves
#     it). The archive holds only the nearest weekly's minutes, so expiry day is skipped.
#   - re-arm after every signal, at most 2 entries a day across the run's setups
#   - otherwise the NIFTY rule above: levels, ADR retrace, 13:00 cutoff, 15:15 flat, 3 open
NATR2_TAG = "NIFTY, ATR/2 SL, ladder Rs 600, 2 a day, no expiry day"

NIFTY_ATR_PARAMS = dict(NIFTY_ABC_PARAMS, rearmAfterSignal=True, maxTradesPerDayBook=2,
                        skipExpiryDay=True)


def _nifty_atr(sid, name, tag, book, setups, side, params, divisor):
    labels = {"A": "NIFTY break & retrace", "B": "NIFTY support hold & level cross",
              "C": "NIFTY breakdown & retrace"}
    return {
        "id": sid,
        "version": 1,
        "name": f"{name} [{tag}]",
        "backtestOnly": True,
        "instrument": "NIFTY",
        "book": book,
        "setups": list(setups),
        "setupLabels": {s: f"{labels[s[0]]} [{tag}]" for s in setups},
        "sides": {s: side for s in setups},
        "legs": {s: s[0] for s in setups},
        "params": dict(params),
        "risk": dict(ATR600_RISK, atrStopDivisor=divisor),
    }


_NL, _NS = "NIFTY Level Break -> 21 EMA Retrace", "NIFTY Support Break -> 21 EMA Retrace (Short)"
NIFTY_BREAKOUT_RETRACE_21EMA_NATR2 = _nifty_atr(
    "nifty-breakout-retrace-21ema-atr2", _NL, NATR2_TAG, "nifty-atr2", ["A-NATR2", "B-NATR2"], "LONG",
    NIFTY_ATR_PARAMS, 2)
NIFTY_BREAKDOWN_RETRACE_21EMA_NATR2 = _nifty_atr(
    "nifty-breakdown-retrace-21ema-atr2", _NS, NATR2_TAG, "nifty-atr2", ["C-NATR2"], "SHORT",
    NIFTY_ATR_PARAMS, 2)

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

# Opened below P, 1-minute close below S1 -> ATM put (2026-12-10, Gaurav's rule). Backtest only; its
# own replay in open_s1.py, whose docstring has the full rule. Stocks, daily Fibonacci P and S1 (no
# OI confirmation). The stock opens below P and above S1 (a gap under S1 = no trade); the first 1-min
# close below S1 buys the ATM put, 1 lot. Stop Rs 600 a lot; 1:1 trail with no fixed target: +600 ->
# cost, +1,200 -> +600, then every +600. One trade a stock a day, no limit on trades open at once
# (the capital ledger decides), square-off 15:15. Two versions, each run alone: entries till 09:30
# (S1-0930) or till 09:45 (S1-0945); running trades keep trailing after the cutoff.
# v2 (2026-12-10, his changes): entries only from the 09:16 candle (a 09:15 close below S1 is
# ignored, the next one counts); no trade books more than -Rs 600 a lot, spread included.
OPEN_S1_TAG = "Open < P, 1-min close < S1, SL 600, 1:1 trail"


def _open_s1(cutoff):
    hhmm = cutoff.replace(":", "")
    setup = f"S1-{hhmm}"
    return {
        "id": f"open-below-p-s1-break-{hhmm}",
        "version": 2,
        "name": f"Opened below P -> 1-min close below S1 (Short), entries till {cutoff} [{OPEN_S1_TAG}]",
        "backtestOnly": True,
        "standalone": True,
        "replay": "open-s1",
        "book": "open-s1",
        "setups": [setup],
        "setupLabels": {setup: f"Open below P, S1 break till {cutoff}"},
        "sides": {setup: "SHORT"},
        "params": {
            "pivots": "fibonacci",
            "openBelow": "P",
            "openAbove": "S1",
            "breakLevel": "S1",
            "breakOn": "1-minute close",
            "firstEntryIst": "09:16",        # the first candle that may enter (09:15's is ignored)
            "entryCutoffIst": cutoff,        # exclusive: the candle starting the minute before is the last
            "flattenIst": "15:15",
            "maxOpenTrades": None,
            "maxTradesPerSymbolPerDay": 1,
            "minStrikeOiShare": SHARED_PARAMS["minStrikeOiShare"],
        },
        "risk": {
            "rupeesPerTrade": 600,
            "maxLossRupees": 600,            # v2: the booked loss never passes Rs 600 a lot, spread included
            "lots": 1,
            "moneyness": "ATM",
            # 1:1 ladder: first rung at +1R puts the stop at cost (lock 0), then one rung behind.
            "rewardMultiple": 1,
            "trailStartMultiple": 1,
            "trailLockMultiple": 0,
            "trail": "ladder",
        },
    }


OPEN_S1_0930 = _open_s1("09:30")
OPEN_S1_0945 = _open_s1("09:45")

# Entry filters (2026-12-15, Gaurav, after the entry-filter research: "minimum premium 15, relative
# volume top 5, and also a variant with top 3"). Each is the desk's rule as it trades today - long
# v14 / short v10: A and C ATR600U with the wick rule, B on its Rs 550 ladder - copied and frozen at
# version 1, with ONE entry filter added. Exits, levels, skews, 3 open, 1 a stock a day, 13:00 and
# 15:15 are the desk's. A refused signal spends its setup, as any gate refusal does.
#
#   -P15  the option's premium at entry must be Rs 15 or more (runner._fill): one price step is too
#         large a share of a cheap option - where the 6 Dec audit found the spread ate the profit.
#   -RV5  the stock must be in the top 5 of the stocks watched that day by relative volume at the
#         signal minute, and at least 1.5x its usual (relrank.py: 09:15..signal minute against the
#         median of the same window over the last 20 sessions).
#   -RV3  the same, top 3.
FILTERS = (("P15", "premium >= Rs 15", {"minPremium": 15}),
           ("RV5", "top 5 by relative volume", {"relVolRank": {"top": 5, "min": 1.5, "sessions": 20}}),
           ("RV3", "top 3 by relative volume", {"relVolRank": {"top": 3, "min": 1.5, "sessions": 20}}))


def _filtered(base, suffix, tag, extra):
    """The desk rule `base`, copied and frozen at version 1, with one entry filter in its params."""
    base = copy.deepcopy(base)
    return {
        "id": f"{base['id']}-{suffix.lower()}",
        "version": 1,
        "name": f"{base['name']} [{tag}]",
        "backtestOnly": True,
        "book": f"desk-{suffix.lower()}",
        "setups": [f"{s}-{suffix}" for s in base["setups"]],
        "setupLabels": {f"{s}-{suffix}": f"{base['setupLabels'][s]} [{tag}]" for s in base["setups"]},
        "sides": {f"{s}-{suffix}": base["sides"][s] for s in base["setups"]},
        "legs": {f"{s}-{suffix}": s for s in base["setups"]},
        "params": dict(base["params"], **copy.deepcopy(extra)),
        "risk": base["risk"],
        "legRisk": base["legRisk"],
    }


FILTER_VARIANTS = tuple(_filtered(base, suffix, tag, extra)
                        for suffix, tag, extra in FILTERS
                        for base in (BREAKOUT_RETRACE_21EMA, BREAKDOWN_RETRACE_21EMA))

# Sector filters (2026-12-16, Gaurav, after the study of the 375 paper trades: trades in stocks whose
# sector was Lagging lost money, so trade only stocks whose sector is in the right phase). The
# sector's quadrant is the desk's rotation (lib/sector/rotation.ts) on the chain rebuilt from the
# archive (sectors.py), read at the close of the trading day BEFORE the trade. A stock whose sector
# has no index (Realty, Chemicals, Telecom ... under 8 members) is skipped on both sides - his call.
#
#   -SEC1  long only when the sector is Leading, short only when it is Lagging
#   -SEC2  long only when the sector is Leading, short only when it is Weakening   (his idea)
#   -SEC6  long in any sector but a Lagging one, short in any sector
#
# On the desk's A/B/C (long v14 / short v10, frozen at v1 like -P15), on ATR600's A/B/C and on
# ATR600U's A/C - each with its rule, exits and caps unchanged, ONE filter added. A refused signal
# spends its setup, as any gate refusal does. Each variant is its own book, so it runs on its own:
# compare it with a run of the same legs without the filter over the same dates.
ALL_QUADRANTS = ["leading", "improving", "weakening", "lagging"]
SECTOR_FILTERS = (
    ("SEC1", "sector: long Leading, short Lagging", {"LONG": ["leading"], "SHORT": ["lagging"]}),
    ("SEC2", "sector: long Leading, short Weakening", {"LONG": ["leading"], "SHORT": ["weakening"]}),
    ("SEC6", "sector: long not Lagging, short any",
     {"LONG": ["leading", "improving", "weakening"], "SHORT": list(ALL_QUADRANTS)}),
)
# (base rule, the base's book) - the book names the variant's own book: desk-sec1, atr-stop-600-sec1 ...
SECTOR_BASES = (
    (BREAKOUT_RETRACE_21EMA, "desk"), (BREAKDOWN_RETRACE_21EMA, "desk"),
    (BREAKOUT_RETRACE_21EMA_ATR600, "atr-stop-600"), (BREAKDOWN_RETRACE_21EMA_ATR600, "atr-stop-600"),
    (BREAKOUT_RETRACE_21EMA_U, "atr600-u"), (BREAKDOWN_RETRACE_21EMA_U, "atr600-u"),
)


def _sector_filtered(base, base_book, suffix, tag, allowed):
    """`base` copied and frozen at version 1, with the sector filter in its params."""
    base = copy.deepcopy(base)
    out = {
        "id": f"{base['id']}-{suffix.lower()}",
        "version": 1,
        "name": f"{base['name']} [{tag}]",
        "backtestOnly": True,
        "book": f"{base_book}-{suffix.lower()}",
        "setups": [f"{s}-{suffix}" for s in base["setups"]],
        "setupLabels": {f"{s}-{suffix}": f"{base['setupLabels'][s]} [{tag}]" for s in base["setups"]},
        "sides": {f"{s}-{suffix}": base["sides"][s] for s in base["setups"]},
        "legs": {f"{s}-{suffix}": leg_of(base, s) for s in base["setups"]},
        "params": dict(base["params"], sectorFilter=copy.deepcopy(allowed)),
        "risk": base["risk"],
    }
    if "legRisk" in base:
        out["legRisk"] = base["legRisk"]
    return out


def leg_of(strategy, setup):
    """The state-machine leg a setup runs: "A-ADR" is leg A measured with the ADR ruler."""
    return strategy.get("legs", {}).get(setup, setup)


SECTOR_VARIANTS = tuple(_sector_filtered(base, book, suffix, tag, allowed)
                        for suffix, tag, allowed in SECTOR_FILTERS
                        for base, book in SECTOR_BASES)

ALL_STRATEGIES = (BREAKOUT_RETRACE_21EMA, BREAKDOWN_RETRACE_21EMA,
                  BREAKOUT_RETRACE_21EMA_ATR600, BREAKDOWN_RETRACE_21EMA_ATR600,
                  BREAKOUT_RETRACE_21EMA_U, BREAKDOWN_RETRACE_21EMA_U,
                  NIFTY_BREAKOUT_RETRACE_21EMA_NATR2, NIFTY_BREAKDOWN_RETRACE_21EMA_NATR2,
                  OPEN_S1_0930, OPEN_S1_0945) + FILTER_VARIANTS + SECTOR_VARIANTS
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
# The sector-filtered ATR600 / ATR600U books pair the same way, one filter at a time: A-ATR600U-SEC1 and
# C-ATR600U-SEC1 may run with B-ATR600-SEC1.
for _suffix, _, _ in SECTOR_FILTERS:
    BOOK_FAMILY[f"atr-stop-600-{_suffix.lower()}"] = f"atr600-{_suffix.lower()}"
    BOOK_FAMILY[f"atr600-u-{_suffix.lower()}"] = f"atr600-{_suffix.lower()}"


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
        raise SystemExit("A/B/C and its variants (-ATR600, -ATR600U, -P15, -RV5, -RV3, -SEC1, -SEC2, -SEC6) and the NIFTY "
                         "legs (-NATR2) are alternatives, not additions - replay each set in a run of its own "
                         "(A-ATR600U / C-ATR600U may run with B-ATR600, and the same with one -SEC filter)")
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
