"""Trade analytics & strategy optimization engine - one backtest run at a time (2026-12-11).

Gaurav picked the features; the dashboard's Analyse button queues a run (`backtest_analysis`), the
worker computes everything here once and stores it, and the tab only reads the stored result. It
measures and suggests - it never changes a rule.

  B1 compliance   every trade checked against its rule: entry before the cutoff, out by the
                  flatten, the stop's size, 1 a stock a day, 3 open, half the account (fixed
                  capital), and its exit replayed on the archive landing where the run put it
  B2 cards        per trade: result in R, MFE / MAE (best / worst while open), giveback, and the
                  best the option reached after the exit
  B3 summary      after charges: win rate, expectancy, profit factor, drawdown, losing streak
  B4 breakdowns   the same by leg, pivot, side, entry hour, weekday, days to expiry, exit reason
  B5 excursion    trades that reached 1R / 1.5R / 2R / 3R; losers that were once +1R
  W1-W3 what-ifs  every trade's exit replayed with ONE exit setting changed - a take-profit, the
                  stop's distance, the break-even, the ladder's rung - on the same option minutes,
                  through the backtest's own exit code (fills.step_position). The trade list is
                  the run's: only exits change, so capital the run had is not re-decided.
  W4 grid (2026-12-15)  stop distance x take-profit together, every pair, each scored on the
                  whole run, its first 2/3 of days (pick) and its last 1/3 (check): a pair that
                  only wins on the days it was picked from is fitted to them.
  W5 exit shapes (2026-12-30)  every leg's trades under 5 exits in the trade's OWN R (its stop
                  distance): now, T2 / T3 (a fixed target at +2R / +3R, no trail, no break-even),
                  W2 / W3 (no break-even; the stop untouched until +2R / +3R, then 1R behind it,
                  stepping 1R) - scored on the grid's pick / check split.
  F  A/C filters (2026-12-30)  the A and C trades under their own exit, kept or dropped by F1 NIFTY
                  on the trade's side of its 21 EMA (5-min), F2 2+ ATR to the next pivot, F3 way 1
                  only - every combination, on the grid's pick / check split.
  A3 Monte Carlo  the trades' results resampled 2,000 times: spread of drawdown and losing streak
  A4 market       results by NIFTY's gap, India VIX's level and change, expiry and day type
  A6 desk match   the run's trades against the desk's paper trades of the same rule and version,
                  day by day, and the live orders those paper trades sent
B6, the day view, is the tab reading B1 / B2 / A6 for one day.

R: a trade's own risk in rupees - its ATR stop (A / C) or the Rs 550 (B). A "unit" (u) is the
step its ladder moves in - Rs 600 a lot for A / C, the Rs 550 R for B.
"""
import bisect
import copy
import datetime as dt
import itertools
import math
import random
from collections import defaultdict

from . import atr_stop, charges, costs, db
from .config import IST, ist_time
from .fills import manage_position
from .ledger import scale_risk
from .levels import fib_pivots
from .position import PREMIUM_FLOOR, Position, apply_bar
from .runner import SymbolClock, _seed_closes
from .strategies import MAX_OPEN_POSITIONS, STRATEGIES, leg_of, risk_of

ANALYSIS = "backtest_analysis"
RUNS, TRADES = "backtest_runs", "backtest_trades"         # results.py's (not imported: no pymongo here)
LOW_SAMPLE = 30                       # under this many trades a group is marked "too few to trust"
MC_PATHS = 2000
REACH = (1, 1.5, 2, 3)

# W1-W3: one exit setting changed at a time. {} is the rule as it trades ("now").
WHAT_IF = {
    "target": [("none", {}), ("1u", {"tp": 1}), ("1.5u", {"tp": 1.5}), ("2u", {"tp": 2}),
               ("3u", {"tp": 3}), ("4u", {"tp": 4})],
    "stop": [("0.5x", {"stop": 0.5}), ("0.75x", {"stop": 0.75}), ("1x", {}), ("1.25x", {"stop": 1.25}),
             ("1.5x", {"stop": 1.5})],
    "breakeven": [("off", {"be": None}), ("1u", {"be": 1}), ("1.5u", {"be": 1.5}), ("2u", {"be": 2})],
    "rung": [("0.5x", {"rung": 0.5}), ("1x", {}), ("1.5x", {"rung": 1.5}), ("2x", {"rung": 2})],
}
# W4: stop (x the trade's own stop) by take-profit (u; None = the rule's own exits). (1, None) is now.
GRID_STOPS = (0.5, 0.75, 1, 1.25, 1.5)
GRID_TARGETS = (None, 0.5, 1, 1.5, 2, 3, 4)
GRID_CELLS = list(itertools.product(GRID_STOPS, GRID_TARGETS))
PICK_SHARE = 2 / 3                    # first 2/3 of the run's trading days pick, the rest check
GOAL_WIN = 55                         # his target win rate, % (2026-12-15)
# W5 exit shapes, in the trade's own R (entry - its stop): a fixed target with no trail, or the stop
# walked 1R behind once the trade first reaches +2R / +3R. No break-even in any of them.
SHAPES = [("now", {}), ("T2", {"tpR": 2}), ("T3", {"tpR": 3}), ("W2", {"walkR": 2}), ("W3", {"walkR": 3})]
# The A/C filters and every combination of them; () is no filter.
FILTERS = ("niftyAgrees", "roomToRun", "way1Only")
COMBOS = [c for n in range(len(FILTERS) + 1) for c in itertools.combinations(FILTERS, n)]
AC_LEGS = ("A", "C")
NIFTY, NIFTY_EMA = "NIFTY", (21, 5)   # F1: NIFTY's 21 EMA on 5-minute closes, kept as the runner keeps a stock's
ROOM_MIN = 2                          # F2: kept with this many 5-min ATRs or more to the next pivot
ROOM_BUCKETS = ("<1", "1-2", "2-3", "3-4", "4+", "no level beyond")
# Trades the ladder replay cannot model: their exits are not the premium ladder. "volTrail" is the
# retired -RVX (removed 2026-12-13), kept so a stored -RVX run is still read correctly.
_OWN_EXIT = ("volTrail", "openS1")


def _at(ms):
    return dt.datetime.fromtimestamp(ms / 1000, IST)


def _hhmm(at):
    return at.strftime("%H:%M")


def _r(x, n=2):
    return None if x is None else round(x, n)


# ---------------- the replay ----------------

def base_position(doc, strategy):
    """(position at its entry, the risk its exit steps with) rebuilt from a stored trade."""
    trig = doc["trigger"]
    risk = risk_of(strategy, doc["setup"])
    atr, spread = trig.get("atrStop"), trig.get("spread")
    entry = spread["entryLast"] if spread else doc["buy"]["price"]
    qty, rpu = doc["qty"], doc["riskPerUnit"]
    if atr:
        stop, unit = atr["stop"], atr["ladderRupees"] / qty
        risk = dict(risk, rupeesPerTrade=atr["ladderRupees"])
    else:
        stop, unit = max(PREMIUM_FLOOR, entry - rpu), rpu
    inst = doc["instrument"]
    pos = Position(symbol=doc["symbol"], setup=doc["setup"], trading_date=doc["tradingDate"],
                   strategy_id=doc["strategyId"], strategy_version=doc["strategyVersion"],
                   option_type=inst["type"], expiry=dt.date.fromisoformat(inst["expiry"]),
                   strike=inst["strike"], qty=qty, entry=entry, entry_at=_at(doc["buy"]["at"]),
                   risk_per_unit=rpu, risk_capped=bool(doc.get("riskCapped")), stop=stop,
                   target=entry + risk["rewardMultiple"] * unit, ladder_unit=unit,
                   context={"tick": spread["tick"]} if spread else {})
    return pos, risk


def _with_target(price):
    """apply_bar plus a take-profit: out at `price` once the minute's high reaches it (the stop is
    still tested first, on the low)."""
    def apply(position, bar, risk, at):
        verdict = apply_bar(position, bar, risk, at)
        if verdict["action"] == "hold" and bar["high"] >= price:
            return {"action": "exit", "price": max(price, bar["open"]), "reason": "target"}
        return verdict
    return apply


def simulate(base, risk, change, bars, band, minutes, flatten):
    """The trade replayed from its entry with one exit setting changed. Returns the closed copy.

    The exit shapes step in the trade's own R (entry - its stop): `tpR` k is a fixed target at +kR with
    the ladder and the break-even off; `walkR` k is the ladder in own R that first moves at +kR, to
    +(k-1)R, then one step behind, with no break-even."""
    pos = copy.copy(base)
    pos.ladder, pos.context = [], dict(base.context)
    risk = dict(risk)
    entry, unit = base.entry, base.ladder_unit
    own = entry - base.stop
    if "tpR" in change or "walkR" in change:
        risk.pop("breakevenAtR", None)
    if "tpR" in change:
        pos.target = math.inf                              # the ladder never moves
    if "walkR" in change:
        k = change["walkR"]
        risk.update(rewardMultiple=k, trailStartMultiple=k, trailLockMultiple=k - 1, trail="ladder")
        pos.ladder_unit, pos.target = own, entry + k * own
    if "stop" in change:
        pos.stop = max(PREMIUM_FLOOR, entry - change["stop"] * (entry - base.stop))
    if "rung" in change:
        pos.ladder_unit = unit * change["rung"]
        pos.target = entry + risk["rewardMultiple"] * pos.ladder_unit
        if risk.get("breakevenAtR") is not None:          # the same break-even in rupees
            risk["breakevenAtR"] = risk["breakevenAtR"] / change["rung"]
    if "be" in change:
        if change["be"] is None:
            risk.pop("breakevenAtR", None)
        else:
            risk["breakevenAtR"] = change["be"]
    apply = (_with_target(entry + change["tp"] * unit) if "tp" in change else
             _with_target(entry + change["tpR"] * own) if "tpR" in change else apply_bar)
    return manage_position(pos, bars, band, minutes[bisect.bisect_right(minutes, base.entry_at):], flatten, risk, apply)


def _net(position):
    return position.profit - charges.of_position(position)


# ---------------- B2: one trade's card ----------------

def excursion(base, exit_at, bars, flatten):
    """(best high, worst low) while open, best high after the exit until the flatten."""
    hi, lo, after = base.entry, base.entry, None
    for minute, bar in bars.items():
        if minute <= base.entry_at:
            continue
        if minute <= exit_at:
            hi, lo = max(hi, bar["high"]), min(lo, bar["low"])
        elif minute.time() < flatten:
            after = bar["high"] if after is None else max(after, bar["high"])
    return hi, lo, after


def card(doc, strategy, base, bars, flatten):
    trig, sell = doc["trigger"], doc["sell"]
    atr, spread = trig.get("atrStop"), trig.get("spread")
    qty, exit_at = doc["qty"], _at(sell["at"])
    risk_rs = atr["rupees"] if atr else doc["riskPerUnit"] * qty
    gross = doc["profit"]
    out = {
        "id": doc["_id"], "day": doc["tradingDate"], "symbol": doc["symbol"],
        "leg": leg_of(strategy, doc["setup"]), "side": doc["side"],
        "pivot": (trig.get("level") or {}).get("pivot"),
        "path": (trig.get("retracement") or {}).get("path"),
        "in": _hhmm(_at(doc["buy"]["at"])), "out": _hhmm(exit_at), "reason": sell["reason"],
        "net": _r(gross - doc.get("charges", 0)), "r": _r(gross / risk_rs) if risk_rs else None,
        "dte": (dt.date.fromisoformat(doc["instrument"]["expiry"]) - dt.date.fromisoformat(doc["tradingDate"])).days
        if doc["instrument"].get("expiry") else None,
        "flags": [],
    }
    if bars is not None and risk_rs:
        hi, lo, after = excursion(base, exit_at, bars, flatten)
        to_r = qty / risk_rs
        out["mfeR"] = _r((hi - base.entry) * to_r)
        out["maeR"] = _r((lo - base.entry) * to_r)
        exit_last = spread["exitLast"] if spread else sell["price"]
        out["givebackR"] = _r((hi - exit_last) * to_r)
        out["afterR"] = None if after is None else _r((after - exit_last) * to_r)
    return out


# ---------------- B3 / B4: the numbers ----------------

def stats(rows):
    """rows: [(net, exit_ms)] -> the summary a group is read by."""
    if not rows:
        return {"trades": 0}
    rows = sorted(rows, key=lambda r: r[1])
    nets = [n for n, _ in rows]
    wins = [n for n in nets if n > 0]
    losses = [n for n in nets if n <= 0]
    cum = peak = dd = 0.0
    streak = longest = 0
    for n in nets:
        cum += n
        peak = max(peak, cum)
        dd = min(dd, cum - peak)
        streak = streak + 1 if n <= 0 else 0
        longest = max(longest, streak)
    lost = -sum(losses)
    return {
        "trades": len(nets), "wins": len(wins), "winPct": _r(len(wins) / len(nets) * 100, 1),
        "net": _r(sum(nets), 0), "expectancy": _r(sum(nets) / len(nets), 0),
        "avgWin": _r(sum(wins) / len(wins), 0) if wins else None,
        "avgLoss": _r(-lost / len(losses), 0) if losses else None,
        "pf": _r(sum(wins) / lost) if lost > 0 else None,
        "maxDD": _r(dd, 0), "losingStreak": longest, "lowSample": len(nets) < LOW_SAMPLE,
    }


def _hour(hhmm):
    h = int(hhmm[:2])
    return "09:15-10:00" if h < 10 else f"{h:02d}:00-{h + 1:02d}:00"


def _dte(d):
    return None if d is None else "0-2" if d <= 2 else "3-7" if d <= 7 else "8-15" if d <= 15 else "16+"


BREAKDOWNS = {
    "leg": lambda c: c["leg"],
    "pivot": lambda c: c["pivot"],
    "side": lambda c: c["side"],
    "entryHour": lambda c: _hour(c["in"]),
    "weekday": lambda c: dt.date.fromisoformat(c["day"]).strftime("%a"),
    "daysToExpiry": lambda c: _dte(c["dte"]),
    "exitReason": lambda c: c["reason"],
    "entryWay": lambda c: c["path"],
}


def grouped(cards, rows, key):
    groups = defaultdict(list)
    for c, row in zip(cards, rows):
        k = key(c)
        if k is not None:
            groups[k].append(row)
    return [dict(key=k, **stats(v)) for k, v in sorted(groups.items())]


def reach(cards):
    """B5: how far trades ran (best while open, in R)."""
    known = [c for c in cards if c.get("mfeR") is not None]
    if not known:
        return {"trades": 0}
    gave = [c["givebackR"] for c in known if c["givebackR"] is not None and c["mfeR"] > 0]
    return {
        "trades": len(known),
        "reached": {str(x): sum(c["mfeR"] >= x for c in known) for x in REACH},
        "losersOnce1R": sum(c["net"] < 0 and c["mfeR"] >= 1 for c in known),
        "losers": sum(c["net"] < 0 for c in known),
        "avgGivebackR": _r(sum(gave) / len(gave)) if gave else None,
        "afterExit1R": sum((c.get("afterR") or 0) >= 1 for c in known),
    }


# ---------------- W4: stop x take-profit ----------------

def _change(stop, tp):
    ch = {} if stop == 1 else {"stop": stop}
    return ch if tp is None else dict(ch, tp=tp)


def check_from(days):
    """The first day of the check part: the run's first PICK_SHARE of trading days pick, the rest check."""
    days = sorted(set(days))
    return days[min(len(days) - 1, int(len(days) * PICK_SHARE))]


def split_table(rows, n, legs, cut):
    """rows: [(leg, day, [(net, exit_ms) or None] * n)] -> for each of the n columns, its stats on the
    whole run (full), the days before `cut` (pick) and from it (check), for all legs and each leg.
    None: the trade is not in that column (a filter dropped it)."""
    parts = {"full": lambda d: True, "pick": lambda d: d < cut, "check": lambda d: d >= cut}
    out = []
    for i in range(n):
        col = {}
        for name, keep in parts.items():
            got = [(leg, x[i]) for leg, d, x in rows if keep(d) and x[i] is not None]
            col[name] = dict(all=stats([v for _, v in got]), **{leg: stats([v for lg, v in got if lg == leg]) for leg in legs})
        out.append(col)
    return out


def best_pick(cols, leg, ok=None):
    """The column with the best net a trade on the pick part for `leg`, among those with LOW_SAMPLE or
    more pick trades (and passing `ok`). None when there is none."""
    known = [i for i, c in enumerate(cols) if c["pick"][leg]["trades"] >= LOW_SAMPLE and (ok is None or ok(c["pick"][leg]))]
    return max(known, key=lambda i: cols[i]["pick"][leg]["expectancy"], default=None)


def grid(rows, legs):
    """rows: [(leg, day, [(net, exit_ms) for each of GRID_CELLS])] -> every pair's stats on the whole
    run, its first PICK_SHARE of days and the rest, and the pair each leg would have picked from the
    first part: best per trade, and best per trade at GOAL_WIN or more."""
    if not rows:
        return None
    cut = check_from([d for _, d, _ in rows])
    cells = [dict(stop=stop, target=tp, now=stop == 1 and tp is None, **col)
             for (stop, tp), col in zip(GRID_CELLS, split_table(rows, len(GRID_CELLS), legs, cut))]
    at_goal = lambda s: s["winPct"] >= GOAL_WIN and s["expectancy"] > 0
    picks = {leg: {"bestExpectancy": best_pick(cells, leg), "bestAtGoal": best_pick(cells, leg, at_goal)}
             for leg in ["all", *legs]}
    return {"stops": GRID_STOPS, "targets": GRID_TARGETS, "checkFrom": cut, "goalWinPct": GOAL_WIN,
            "minTrades": LOW_SAMPLE, "cells": cells, "picks": picks}


# ---------------- W5: exit shapes ----------------

def exit_shapes(rows, legs):
    """rows: [(leg, day, [(net, exit_ms) for each of SHAPES])] -> each shape's stats on the grid's split
    and the shape each leg would have picked from the first part (best per trade)."""
    if not rows:
        return None
    cut = check_from([d for _, d, _ in rows])
    cols = split_table(rows, len(SHAPES), legs, cut)
    return {"legs": legs, "checkFrom": cut, "minTrades": LOW_SAMPLE,
            "shapes": [dict(shape=label, **col) for (label, _), col in zip(SHAPES, cols)],
            "best": {leg: best_pick(cols, leg) for leg in ["all", *legs]}}


# ---------------- F: the A/C filters ----------------

def nifty_marks(conn, day, prev):
    """NIFTY's 5-minute clock through `day`, kept the runner's way (SymbolClock, seeded by _seed_closes):
    ([minute], [(close of the last closed 5-min candle, its 21 EMA)]), where marks[k] is the clock after
    the day's first k minutes - a trade entered at minute t reads marks[bisect_right(minutes, t)]. As in
    the runner, a candle closes when the next one's first minute arrives. ([], []) without NIFTY minutes."""
    bars = db.spot_closes(conn, [day], NIFTY).get(day)
    if not bars:
        return [], []
    clock = SymbolClock(*NIFTY_EMA, _seed_closes(conn, day, prev, [NIFTY], *NIFTY_EMA).get(NIFTY, []))
    marks = [(clock.last_bar_close, clock.value)]
    for bar in bars:
        clock.push_minute(bar)
        marks.append((clock.last_bar_close, clock.value))
    return [b["at"] for b in bars], marks


def day_pivots(conn, day, prev, symbols):
    """{symbol: {pivot: value}} - the day's Fibonacci pivots from the previous session, adjusted for a
    corporate action in between, as the runner's overnight scan builds them (runner._session_plans)."""
    if prev is None or not symbols:
        return {}
    symbols = sorted(symbols)
    factors = db.adjust_factors(conn, symbols, prev, day)
    return {sym: fib_pivots(*(v * factors.get(sym, 1.0) for v in hlc))
            for sym, hlc in db.session_ohlc(conn, prev, symbols).items()}


def room_to_run(pivots, spot, atr, long):
    """5-min ATRs from the entry price to the nearest of the day's pivots beyond it in the trade's
    direction (above for a long, below for a short); inf when none is beyond (a long over R3), None when
    the pivots or the ATR are not known."""
    if not pivots or not spot or not atr:
        return None
    beyond = [v - spot for v in pivots.values() if v > spot] if long else \
        [spot - v for v in pivots.values() if v < spot]
    return min(beyond) / atr if beyond else math.inf


def room_bucket(room):
    if room is None:
        return None
    return ROOM_BUCKETS[-1] if room == math.inf else ROOM_BUCKETS[min(4, int(room))]


def filter_marks(conn, docs, cards):
    """{trade index: {filter: True / False / None (unknown), "room": bucket}} for every A and C trade.

    niftyAgrees  the last closed 5-min NIFTY candle at the entry minute closed above its 21 EMA (A) /
                 below it (C); equal = no; no NIFTY minutes that day = unknown
    roomToRun    ROOM_MIN or more 5-min ATRs (trigger.atrStop.atr, the ATR the stop was built from) from
                 the entry price (trigger.spot, the 1-minute close that fired) to the next pivot beyond
                 it; no pivot beyond = yes
    way1Only     the entry was way 1, the re-break (trigger.retracement.path "re-break"); way 2 is
                 "ema-close"; a rule that keeps no path = unknown
    Unknown is dropped from every combination that holds the filter. Each day is read once."""
    by_day = defaultdict(list)
    for i, c in enumerate(cards):
        if c["leg"] in AC_LEGS:
            by_day[c["day"]].append(i)
    out = {}
    for day, ids in sorted(by_day.items()):
        d = dt.date.fromisoformat(day)
        prev = db.previous_trading_day(conn, d)
        minutes, marks = nifty_marks(conn, d, prev)
        pivots = day_pivots(conn, d, prev, {docs[i]["symbol"] for i in ids})
        for i in ids:
            trig, long = docs[i]["trigger"], cards[i]["side"] == "LONG"
            close, ema = marks[bisect.bisect_right(minutes, _at(docs[i]["buy"]["at"]))] if minutes else (None, None)
            room = room_to_run(pivots.get(docs[i]["symbol"]), trig.get("spot"), (trig.get("atrStop") or {}).get("atr"), long)
            path = (trig.get("retracement") or {}).get("path")
            out[i] = {
                "niftyAgrees": None if close is None or ema is None else (close > ema if long else close < ema),
                "roomToRun": None if room is None else room >= ROOM_MIN,
                "way1Only": None if path is None else path == "re-break",
                "room": room_bucket(room),
            }
    return out


def ac_filters(cards, rows, marks, cut=None):
    """Every combination of the A/C filters (and none) on the A and C trades' own results, per leg on the
    grid's split, the combination each leg would have picked from the first part, and roomToRun's
    distance in buckets. `cut`: the grid's first check day (else these trades' own split)."""
    ids = sorted(marks)
    if not ids:
        return None
    legs = sorted({cards[i]["leg"] for i in ids})
    cut = cut or check_from([cards[i]["day"] for i in ids])
    combo_rows = [(cards[i]["leg"], cards[i]["day"], [rows[i] if all(marks[i][f] for f in combo) else None
                                                      for combo in COMBOS]) for i in ids]
    room_rows = [(cards[i]["leg"], cards[i]["day"], [rows[i] if marks[i]["room"] == b else None
                                                     for b in ROOM_BUCKETS]) for i in ids]
    cols = split_table(combo_rows, len(COMBOS), legs, cut)
    return {"legs": legs, "checkFrom": cut, "minTrades": LOW_SAMPLE, "roomMinAtr": ROOM_MIN,
            "unknown": {f: sum(marks[i][f] is None for i in ids) for f in FILTERS},
            "combos": [dict(filters=list(combo), **col) for combo, col in zip(COMBOS, cols)],
            "best": {leg: best_pick(cols, leg) for leg in ["all", *legs]},
            "room": [dict(bucket=b, **col) for b, col in zip(ROOM_BUCKETS, split_table(room_rows, len(ROOM_BUCKETS), legs, cut))]}


# ---------------- A3 ----------------

def monte_carlo(nets, capital=None, paths=MC_PATHS, seed=7):
    """The results drawn again with replacement, `paths` times: what else this set could have done."""
    n = len(nets)
    if n < 2:
        return None
    rng = random.Random(seed)
    dds, streaks, finals = [], [], []
    for _ in range(paths):
        cum = peak = dd = 0.0
        streak = longest = 0
        for x in rng.choices(nets, k=n):
            cum += x
            if cum > peak:
                peak = cum
            elif cum - peak < dd:
                dd = cum - peak
            streak = streak + 1 if x <= 0 else 0
            if streak > longest:
                longest = streak
        dds.append(dd)
        streaks.append(longest)
        finals.append(cum)
    dds.sort()
    streaks.sort()
    finals.sort()

    def pct(xs, p):
        return xs[min(len(xs) - 1, int(p / 100 * len(xs)))]

    out = {
        "paths": paths, "trades": n,
        "drawdown": {"p50": _r(pct(dds, 50), 0), "p95": _r(pct(dds, 5), 0), "p99": _r(pct(dds, 1), 0)},
        "losingStreak": {"p50": pct(streaks, 50), "p95": pct(streaks, 95), "p99": pct(streaks, 99)},
        "final": {"p5": _r(pct(finals, 5), 0), "p50": _r(pct(finals, 50), 0), "p95": _r(pct(finals, 95), 0)},
        "lossChancePct": _r(sum(f < 0 for f in finals) / paths * 100, 1),
    }
    if capital:
        out["drawdownPctOfAccount95"] = _r(-pct(dds, 5) / capital * 100, 1)
    return out


# ---------------- A4 ----------------

def index_days(conn, symbol, start, end):
    """{date: (open, high, low, close)} of an index, folded from its 1-minute bars."""
    lo = dt.datetime.combine(start, dt.time(0, 0), tzinfo=IST)
    hi = dt.datetime.combine(end, dt.time(0, 0), tzinfo=IST) + dt.timedelta(days=1)
    rows = conn.execute(
        "SELECT (ts AT TIME ZONE 'Asia/Kolkata')::date, (array_agg(open_paise ORDER BY ts))[1], "
        "max(high_paise), min(low_paise), (array_agg(close_paise ORDER BY ts DESC))[1] "
        "FROM spot_1min WHERE symbol = %s AND ts >= %s AND ts < %s GROUP BY 1 ORDER BY 1",
        (symbol, lo, hi))
    return {d: (o / 100, h / 100, l / 100, c / 100) for d, o, h, l, c in rows if None not in (o, h, l, c)}


def day_labels(nifty, vix):
    """{date: {label kind: label}} and the thresholds used (VIX low / high: thirds of every VIX open
    given). Known before the first entry: gap, VIX level and change. Known only after the close: day
    type."""
    opens = sorted(v[0] for v in vix.values())
    low = opens[len(opens) // 3] if opens else None
    high = opens[2 * len(opens) // 3] if opens else None
    out, days = {}, sorted(nifty)
    for prev, day in zip(days, days[1:]):
        o, h, l, c = nifty[day]
        pc = nifty[prev][3]
        gap = (o - pc) / pc * 100
        labels = {
            "gap": "gap up" if gap >= 0.3 else "gap down" if gap <= -0.3 else "flat open",
            "dayType": ("trend up" if c > o else "trend down") if h > l and abs(c - o) >= 0.6 * (h - l) else "range",
        }
        if day in vix and low is not None:
            vo = vix[day][0]
            labels["vixLevel"] = "VIX low" if vo < low else "VIX high" if vo >= high else "VIX normal"
            if prev in vix:
                ch = (vo - vix[prev][3]) / vix[prev][3] * 100
                labels["vixChange"] = "VIX up at open" if ch >= 3 else "VIX down at open" if ch <= -3 else "VIX flat"
        out[day.isoformat()] = labels
    rules = {"gapPct": 0.3, "vixLowBelow": _r(low), "vixHighFrom": _r(high), "vixChangePct": 3,
             "trendBodyOfRange": 0.6}
    return out, rules


def market(cards, rows, labels):
    groups = {}
    for kind in ("gap", "vixLevel", "vixChange", "dayType"):
        groups[kind] = grouped(cards, rows, lambda c, k=kind: labels.get(c["day"], {}).get(k))
    groups["expiry"] = grouped(cards, rows, lambda c: None if c["dte"] is None else
                               "expiry day" if c["dte"] == 0 else "expiry week" if c["dte"] <= 4 else "other days")
    return groups


# ---------------- A6 ----------------

def desk_match(mdb, run, docs):
    """The run's trades against the desk's paper trades of the rule each strategy mirrors."""
    wanted = set()
    for sid in {d["strategyId"] for d in docs}:
        s = STRATEGIES[sid]
        m = s.get("mirrors") or (None if s.get("backtestOnly") else {"id": sid, "version": s["version"]})
        if m:
            wanted.add((m["id"], m["version"]))
    if not wanted:
        return {"applicable": False}
    desk = [t for t in mdb["strategy_trades"].find(
        {"strategyId": {"$in": [i for i, _ in wanted]}, "tradingDate": {"$gte": run["from"], "$lte": run["to"]},
         "status": "closed"},
        {"tradingDate": 1, "symbol": 1, "setup": 1, "strategyId": 1, "strategyVersion": 1, "buy": 1, "profit": 1})
        if (t["strategyId"], t.get("strategyVersion")) in wanted]
    if not desk:
        return {"applicable": True, "days": [], "note": "no desk paper trades of this rule in the run's dates"}
    live = {o["tradeId"]: o for o in mdb["live_orders"].find(
        {"tradeId": {"$in": [t["_id"] for t in desk]}}, {"tradeId": 1, "entry.status": 1, "profit": 1})}
    first = min(t["tradingDate"] for t in desk)

    def by_day(items, key):
        out = defaultdict(dict)
        for t in items:
            out[t["tradingDate"]][key(t)] = t
        return out

    bt = by_day([d for d in docs if d["tradingDate"] >= first],
                lambda d: (d["symbol"], leg_of(STRATEGIES[d["strategyId"]], d["setup"])))
    dk = by_day(desk, lambda t: (t["symbol"], t["setup"]))
    days, tot = [], defaultdict(float)
    for day in sorted(set(bt) | set(dk)):
        b, k = bt.get(day, {}), dk.get(day, {})
        both = sorted(set(b) & set(k))
        fills = [live[k[x]["_id"]] for x in k if k[x]["_id"] in live]
        filled = [o for o in fills if (o.get("entry") or {}).get("status") == "filled"]
        row = {
            "day": day, "backtest": len(b), "desk": len(k), "matched": len(both),
            "onlyBacktest": [f"{s} {g}" for s, g in sorted(set(b) - set(k))],
            "onlyDesk": [f"{s} {g}" for s, g in sorted(set(k) - set(b))],
            "entryGap": _r(sum(k[x]["buy"]["price"] - b[x]["buy"]["price"] for x in both) / len(both)) if both else None,
            "backtestPnl": _r(sum(t["profit"] or 0 for t in b.values()), 0),
            "deskPnl": _r(sum(t.get("profit") or 0 for t in k.values()), 0),
            "liveSent": len(fills), "liveFilled": len(filled),
            "livePnl": _r(sum(o.get("profit") or 0 for o in filled), 0),
        }
        for key in ("backtest", "desk", "matched", "backtestPnl", "deskPnl", "liveSent", "liveFilled", "livePnl"):
            tot[key] += row[key] or 0
        days.append(row)
    return {"applicable": True, "from": first, "days": days, "totals": {k: _r(v, 0) for k, v in tot.items()}}


# ---------------- B1 ----------------

def compliance(docs, cards, run):
    """Each trade's breaks of its rule, as flags on its card."""
    def flag(i, text):
        cards[i]["flags"].append(text)

    per_stock = defaultdict(int)
    events = []
    half = run["capitalRupees"] / 2 if run.get("capitalRupees") and run.get("fixedCapital") else None
    for i, d in enumerate(docs):
        s = STRATEGIES[d["strategyId"]]
        p, trig = s["params"], d["trigger"]
        entry_at, exit_at = _at(d["buy"]["at"]), _at(d["sell"]["at"])
        # The run's own "entries until" (runner.entry_until_for) when it had one, else the rule's cutoff.
        cutoff = run.get("entryUntilIst") or p.get("entryCutoffIst")
        if cutoff and entry_at.time() >= ist_time(cutoff):
            flag(i, f"entry {_hhmm(entry_at)} at or after the {cutoff} cutoff")
        if p.get("flattenIst") and exit_at.time() > ist_time(p["flattenIst"]):
            flag(i, f"exit {_hhmm(exit_at)} after the {p['flattenIst']} flatten")
        risk = risk_of(s, d["setup"])
        atr, spread = trig.get("atrStop"), trig.get("spread")
        if atr and (spread or not atr.get("capped")):     # a capped stop needs the contract's tick
            lots = max(1, round(atr["ladderRupees"] / risk["rupeesPerTrade"]))
            want = atr_stop.plan(atr["atr"], d["qty"], scale_risk(risk, lots), (spread or {}).get("tick"))
            if want and abs(want["points"] - atr["points"]) > 1e-6:
                flag(i, f"stop {atr['points']:.2f} pts, rule gives {want['points']:.2f}")
        elif not atr and risk.get("stopBasis") is None:
            lots = d["riskPerUnit"] * d["qty"] / risk["rupeesPerTrade"]
            if lots < 1 - 1e-6 or abs(lots - round(lots)) > 1e-6:
                flag(i, f"risk Rs {d['riskPerUnit'] * d['qty']:.0f}, rule gives Rs {risk['rupeesPerTrade']:.0f} a lot")
        cap = p.get("maxTradesPerSymbolPerDay")
        k = (d["tradingDate"], d["symbol"], d["strategyId"])
        per_stock[k] += 1
        if cap and per_stock[k] > cap:
            flag(i, f"trade {per_stock[k]} in {d['symbol']} today (rule: {cap})")
        paid = (spread["entryLast"] if spread else d["buy"]["price"]) * d["qty"]    # what the ledger held
        events.append((d["buy"]["at"], 1, i, paid))
        events.append((d["sell"]["at"], 0, i, paid))
    opened = held = 0
    for _, kind, i, paid in sorted(events):          # an exit frees its slot before an entry that minute
        if kind:
            opened, held = opened + 1, held + paid
            if opened > MAX_OPEN_POSITIONS:
                flag(i, f"{opened} open at once (rule: {MAX_OPEN_POSITIONS})")
            if half is not None and held > half + 1e-6:
                flag(i, f"Rs {held:,.0f} in open trades, over half the account (Rs {half:,.0f})")
        else:
            opened, held = opened - 1, held - paid


# ---------------- the whole run ----------------

def analyse(conn, mdb, run, progress=None):
    docs = list(mdb[TRADES].find({"runId": run["_id"], "status": "closed"}, {"ladder": 0, "whatIf": 0})
                .sort("openedAt", 1))
    if run.get("spreadTicks") and docs and not any("spread" in d["trigger"] for d in docs):
        # Its entry price already holds the spread, which the replay would charge again.
        raise ValueError("this run was made before trades kept their spread - run the backtest again, then analyse")
    costs.configure(run.get("spreadTicks") or 0)
    try:
        cards, rows = [], []
        sims = {g: defaultdict(list) for g in WHAT_IF}         # group -> label -> [(leg, net, exit_ms)]
        grid_rows = []                                         # [(leg, day, [(net, exit_ms) per cell])]
        shape_rows = []                                        # [(leg, day, [(net, exit_ms) per shape])]
        cache, day, skipped = {}, None, 0
        for n, doc in enumerate(docs):
            if progress and n % 25 == 0:
                progress(n, len(docs))
            s = STRATEGIES[doc["strategyId"]]
            flatten = ist_time(s["params"].get("flattenIst") or "15:15")
            own = any(doc["trigger"].get(k) for k in _OWN_EXIT) or doc["instrument"].get("type") not in ("CE", "PE")
            base = risk = bars = None
            if not own:
                key = (doc["tradingDate"], doc["symbol"], doc["instrument"]["expiry"], doc["instrument"]["type"])
                if key[0] != day:                              # docs come in day order
                    cache, day = {}, key[0]
                if key not in cache:
                    by_strike, band = db.option_day(conn, dt.date.fromisoformat(key[0]), key[1],
                                                    dt.date.fromisoformat(key[2]), key[3])
                    cache[key] = (by_strike, band, sorted(band))
                by_strike, band, minutes = cache[key]
                base, risk = base_position(doc, s)
                bars = by_strike.get(base.strike)
            c = card(doc, s, base, bars, flatten)
            cards.append(c)
            rows.append((c["net"], doc["sell"]["at"]))
            if not bars:
                skipped += 1
                continue
            now = simulate(base, risk, {}, by_strike, band, minutes, flatten)
            if abs(now.exit_price - doc["sell"]["price"]) > 1e-6 or \
                    int(now.exit_at.timestamp() * 1000) != doc["sell"]["at"]:
                c["flags"].append(f"replayed exit {now.exit_price:.2f} at {_hhmm(now.exit_at)} "
                                  f"({now.exit_reason}), run has {doc['sell']['price']:.2f} at {c['out']}")
            done = {(): now}                                   # one replay per distinct change

            def replay(ch):
                key = tuple(sorted(ch.items()))
                if key not in done:
                    done[key] = simulate(base, risk, ch, by_strike, band, minutes, flatten)
                sim = done[key]
                return _net(sim), int(sim.exit_at.timestamp() * 1000)

            for g, vs in WHAT_IF.items():
                for label, ch in vs:
                    same = ch == {"be": risk.get("breakevenAtR")}          # the rule as it trades
                    sims[g][label].append((c["leg"], *replay({} if same else ch)))
            grid_rows.append((c["leg"], doc["tradingDate"], [replay(_change(s, t)) for s, t in GRID_CELLS]))
            shape_rows.append((c["leg"], doc["tradingDate"], [replay(ch) for _, ch in SHAPES]))
    finally:
        costs.configure(0)

    compliance(docs, cards, run)
    legs = sorted({c["leg"] for c in cards})
    now_be = {c["leg"]: risk_of(STRATEGIES[d["strategyId"]], d["setup"]).get("breakevenAtR") for d, c in zip(docs, cards)}
    what = {}
    for g, vs in WHAT_IF.items():
        table = []
        for label, ch in vs:
            got = sims[g][label]
            by_leg = {leg: stats([(net, at) for lg, net, at in got if lg == leg]) for leg in legs}
            if g == "breakeven":
                now_for = [leg for leg in legs if ch["be"] == now_be[leg]]
            else:
                now_for = [] if ch else legs
            table.append({"label": label, "nowFor": now_for, "all": stats([(net, at) for _, net, at in got]), **by_leg})
        what[g] = table

    labels, rules = {}, None
    start, end = dt.date.fromisoformat(run["from"]), dt.date.fromisoformat(run["to"])
    nifty = index_days(conn, "NIFTY", start - dt.timedelta(days=10), end)
    if nifty:
        labels, rules = day_labels(nifty, index_days(conn, "INDIA VIX", dt.date(2000, 1, 1), end))

    return {
        "summary": dict(all=stats(rows), **{leg: stats([r for c, r in zip(cards, rows) if c["leg"] == leg]) for leg in legs}),
        "breakdowns": {name: grouped(cards, rows, key) for name, key in BREAKDOWNS.items()},
        "reach": reach(cards),
        "compliance": {"checked": len(cards), "flagged": sum(bool(c["flags"]) for c in cards)},
        "cards": cards,
        "whatIf": {"replayed": len(docs) - skipped, "notReplayed": skipped, "legs": legs, "tables": what,
                   "grid": grid(grid_rows, legs)},
        "exitShapes": exit_shapes(shape_rows, legs),
        "acFilters": ac_filters(cards, rows, filter_marks(conn, docs, cards),
                                check_from([d for _, d, _ in grid_rows]) if grid_rows else None),
        "monteCarlo": monte_carlo([c["net"] for c in cards], run.get("capitalRupees")),
        "market": {"rules": rules, "groups": market(cards, rows, labels) if labels else {}},
        "deskMatch": desk_match(mdb, run, docs),
    }


# ---------------- the queue ----------------

def _now():
    return dt.datetime.now(dt.timezone.utc)


def poll_once(conn, mdb, log, pause=None):
    """Claims and analyses one queued run. Returns True if one was found.

    `pause` (the worker's market-hours wait) is called at every progress write.
    """
    from pymongo import ReturnDocument
    job = mdb[ANALYSIS].find_one_and_update(
        {"status": "queued"}, {"$set": {"status": "running", "startedAt": _now(), "progress": None}},
        sort=[("queuedAt", 1)], return_document=ReturnDocument.AFTER)
    if job is None:
        return False
    run_id = job["_id"]
    try:
        run = mdb[RUNS].find_one({"_id": run_id})
        if not run or run.get("status") != "done":
            raise ValueError("the run is not finished")
        log(f"analysis {run_id}: started")

        def progress(done, total):
            mdb[ANALYSIS].update_one({"_id": run_id}, {"$set": {"progress": {"done": done, "total": total}}})
            if pause:
                pause()

        result = analyse(conn, mdb, run, progress)
        mdb[ANALYSIS].update_one({"_id": run_id}, {"$set": {
            "status": "done", "finishedAt": _now(), "progress": None, "error": None, "result": result}})
        log(f"analysis {run_id}: done - {result['summary']['all'].get('trades', 0)} trades")
    except Exception as exc:                       # a bad analysis must not kill the worker
        log(f"analysis {run_id}: FAILED - {exc}")
        mdb[ANALYSIS].update_one({"_id": run_id}, {"$set": {"status": "failed", "error": str(exc)}})
    return True
