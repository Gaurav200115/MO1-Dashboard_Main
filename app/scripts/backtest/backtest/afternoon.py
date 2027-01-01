"""NIFTY's afternoon window (2027-01-01) - three strategies, the grid that tunes them, and the baseline
study that checks the window first.

Gaurav: "from 1:45 p.m. to 3 p.m. there is a move in Nifty most of the times ... the entry can be from 1:45
to 2:20 and exit till 3 p.m. or 3:15". He answered "yes" to all six of these:
  1. three strategies: PM-EMA (21 / 55 EMA pullback), PM-FIB (Fibonacci pullback of the day's own move, with
     the pivots as a bonus), PM-ST (5-minute Supertrend)
  2. the day's direction as a filter - longs only on an up day, shorts only on a down day - tested with and
     without
  3. the stop is the strategy's own line (55 EMA / 78.6% level / Supertrend line), capped at Rs 1,000 a lot as
     B-BATR; the Rs 600 ladder; out at 15:00 or 15:15, both tested; no fixed targets
  4. a small grid, chosen on Jan-Aug 2026, checked on Sep-Dec 2026 and on older years where the option data
     is; only settings that also work on the check months count
  5. expiry day traded, reported apart
  6. the baseline study first ("does NIFTY move 13:45-15:15?"); the grid as ONE command on the VPS writing a
     table to Mongo `afternoon_study`; the winner of each strategy becomes its Backtest page setup

Common to all three:
  chart    NIFTY spot, 5-minute candles counted from 09:15. The EMAs, the ATR and the Supertrend run on across
           sessions, as on the chart (seeded from the WARMUP_SESSIONS before the range).
  window   a 5-minute candle that starts at or after 13:45 and closes by 14:20 (the 13:45 ... 14:15 candles).
           The entry is at its close, on NIFTY's weekly ATM option - the call for a long, the put for a short -
           1 lot. On expiry day that is the contract expiring that day.
  a day    one trade a strategy: the first signal in the window.
  filter   (dayFilter) longs only when NIFTY at 13:45 is above the previous session's close, shorts only when
           below it.
  stop     the line: a 1-minute NIFTY close beyond it closes the trade at that minute's option close. Besides
           that, the premium may never lose more than Rs 1,000 a lot (the points floored to the contract's
           tick, as B-BATR), tested on each option minute's low.
  ladder   the Rs 600 ladder on the premium (ATR600's): stop to cost at +Rs 900, +Rs 600 locked at +Rs 1,200,
           then every +Rs 600.
  exit     anything still open at exitIst (15:00 or 15:15) closes on the last option price before it.

The rules (the grid's values in brackets, the Backtest page setups' own in strategies.py PM_*):
  PM-EMA   long: the 21 EMA over the 55; the [2, 3, 4] candles before the signal all CLOSED within [0.05, 0.10,
           0.15]% of their 21 EMA and over their 55 EMA (the huddle at the 21); the signal candle closes over
           the huddle's highest high and over the 21 EMA. Short the mirror. Line: the 55 EMA (as it moves).
  PM-FIB   the day's move: the high and low of the candles closed by 13:45; low first = an up move, high first
           = a down move; at least [0.3, 0.5]% of NIFTY. Long on an up move: after the high, a candle reaches the
           [38.2, 50]% retracement, no candle has CLOSED under the 78.6% level, and a window candle closes over
           the previous candle's high, still under the day's high. [pivot bonus on / off]: on = one of the
           desk's Fibonacci pivots (previous session) lies inside the 38.2-61.8% zone. Short the mirror.
           Line: the 78.6% level (fixed).
  PM-ST    Supertrend [7, 10, 14] x [2, 3] on 5-minute candles (TradingView's: hl2, Wilder ATR). [flip]: a window
           candle turns it - trade the new direction. [pullback]: it keeps its direction, the candle's low comes
           within 0.5 ATR of the line (high, for a short), and the candle closes in the trend's colour, beyond
           the line. Line: the Supertrend line (as it moves; a flip against the trade is a close through it).

The grid also reports every combination's signals in NIFTY points (spot only, the line and the exit time, no
option) over every day with spot minutes - 5 years where the archive has them - since the option minutes
reach back less far.
"""
import bisect
import csv
import datetime as dt
import math
import statistics
from collections import defaultdict
from dataclasses import dataclass, field
from functools import cached_property

from . import costs, db
from .config import IST, LOGS, ist_time
from .fills import minute_band_state
from .gate import CLEAR, contract_tick, fill_price
from .levels import fib_pivots
from .position import PREMIUM_FLOOR, Position, apply_bar, close_position
from .strategies import PM_RISK

SYMBOL = "NIFTY"
CANDLE_MINUTES = 5
WINDOW_FROM, WINDOW_TO = dt.time(13, 45), dt.time(14, 20)
MORNING_END = dt.time(13, 45)          # the day's move and the day filter are read as of 13:45
WARMUP_SESSIONS = 6                    # the 55 EMA's 220 candles are ~3 sessions; 6 leaves room
EMA_FAST, EMA_SLOW = 21, 55
FIB_ZONE = (0.382, 0.618)
FIB_DEAD = 0.786
ST_TOUCH_ATR = 0.5
LONG, SHORT = "LONG", "SHORT"

# The premium side, as Gaurav agreed (answer 3): Rs 1,000 a lot at most; ATR600's Rs 600 ladder (strategies.PM_RISK).

COLLECTION = "afternoon_study"
# The verdict (answer 4): enough trades to read, positive after charges on the months it was chosen on, and
# still positive on the check months - and on the older years, when they hold enough trades to say anything.
MIN_CHOOSE_TRADES = 20
MIN_CHECK_TRADES = 8
MIN_EARLIER_TRADES = 20


# ---------------- 5-minute candles and the indicators ----------------

def _bucket(at):
    minutes = at.hour * 60 + at.minute
    floored = (minutes // CANDLE_MINUTES) * CANDLE_MINUTES
    return at.replace(hour=floored // 60, minute=floored % 60, second=0, microsecond=0)


def candles_of(bars):
    """The day's 5-minute candles from its 1-minute bars, as the chart draws them from 09:15.

    Each candle's `at` is the minute its close is known on: its own last minute (10:19 for 10:15-10:19), or -
    when that minute never printed - the first minute of the next candle.
    """
    out = []
    for bar in bars:
        start = _bucket(bar["at"])
        if out and out[-1]["start"] == start:
            c = out[-1]
            c["high"], c["low"] = max(c["high"], bar["high"]), min(c["low"], bar["low"])
            c["close"], c["last"] = bar["close"], bar["at"]
        else:
            out.append({"start": start, "first": bar["at"], "last": bar["at"], "open": bar["open"],
                        "high": bar["high"], "low": bar["low"], "close": bar["close"]})
    for i, c in enumerate(out):
        full = c["start"] + dt.timedelta(minutes=CANDLE_MINUTES - 1)
        c["at"] = c["last"] if c["last"] == full or i + 1 == len(out) else out[i + 1]["first"]
    return out


class Ema:
    """An SMA of the first `period` closes, then a standard EMA (signals.Ema, the desk's)."""

    def __init__(self, period):
        self.period, self.k, self.value, self._seed = period, 2 / (period + 1), None, []

    def push(self, close):
        if self.value is None:
            self._seed.append(close)
            if len(self._seed) == self.period:
                self.value = sum(self._seed) / self.period
        else:
            self.value = close * self.k + self.value * (1 - self.k)
        return self.value


class Atr:
    """Wilder's ATR, seeded with the mean of the first `period` true ranges (atr_stop.AtrClock's)."""

    def __init__(self, period):
        self.period, self.value, self._first, self._prev = period, None, [], None

    def push(self, high, low, close):
        tr = high - low if self._prev is None else max(high - low, abs(high - self._prev), abs(low - self._prev))
        self._prev = close
        if self.value is None:
            self._first.append(tr)
            if len(self._first) == self.period:
                self.value = sum(self._first) / self.period
        else:
            self.value = (self.value * (self.period - 1) + tr) / self.period
        return self.value


class SuperTrend:
    """TradingView's ta.supertrend: hl2 +- multiplier x ATR, the bands only ever tightening while the trend
    holds. `push` returns (line, direction) - direction +1 up (the line is under price), -1 down - or None
    while the ATR is still seeding. The first value is down, as TradingView's."""

    def __init__(self, period, multiplier):
        self.atr = Atr(period)
        self.multiplier = multiplier
        self.upper = self.lower = self.direction = self._prev_close = None

    def push(self, high, low, close):
        atr = self.atr.push(high, low, close)
        prev_close, self._prev_close = self._prev_close, close
        if atr is None:
            return None
        mid = (high + low) / 2
        upper, lower = mid + self.multiplier * atr, mid - self.multiplier * atr
        if self.direction is None:
            self.upper, self.lower, self.direction = upper, lower, -1
        else:
            if not (lower > self.lower or prev_close < self.lower):
                lower = self.lower
            if not (upper < self.upper or prev_close > self.upper):
                upper = self.upper
            if self.direction < 0:
                self.direction = 1 if close > upper else -1
            else:
                self.direction = -1 if close < lower else 1
            self.upper, self.lower = upper, lower
        return (self.lower if self.direction > 0 else self.upper), self.direction


def mark_indicators(days, st_specs):
    """Adds the 21 / 55 EMA and every Supertrend asked for (with its own ATR) to each candle, running on
    across `days` in order: {day: [candle]}."""
    fast, slow = Ema(EMA_FAST), Ema(EMA_SLOW)
    trends = {spec: SuperTrend(*spec) for spec in st_specs}
    for day in sorted(days):
        for c in days[day]:
            c["ema21"], c["ema55"] = fast.push(c["close"]), slow.push(c["close"])
            c["st"], c["stAtr"] = {}, {}
            for spec, trend in trends.items():
                c["st"][spec] = trend.push(c["high"], c["low"], c["close"])
                c["stAtr"][spec] = trend.atr.value


# ---------------- one day ----------------

@dataclass
class Day:
    day: dt.date
    bars: list                       # NIFTY's 1-minute bars
    candles: list                    # its 5-minute candles, indicators marked
    prev_close: float | None = None  # the previous session's official close (its last minute before 2024-07-08)
    pivots: dict | None = None       # the desk's Fibonacci pivots off the previous session
    expiry: dt.date | None = None    # the weekly traded that day; None = no option minutes
    lot: int | None = None

    def price_before(self, t):
        """The last 1-minute close before the clock time `t`."""
        last = None
        for bar in self.bars:
            if bar["at"].time() >= t:
                break
            last = bar["close"]
        return last

    # Read once a day: every rule and every combination of the grid asks.
    @cached_property
    def at1345(self):
        return self.price_before(MORNING_END)

    @cached_property
    def direction(self):
        """+1 when NIFTY at 13:45 is over the previous close, -1 under it, 0 level or unknown."""
        now, ref = self.at1345, self.prev_close
        if now is None or ref is None or now == ref:
            return 0
        return 1 if now > ref else -1

    @property
    def is_expiry(self):
        return self.expiry is not None and self.expiry == self.day


def in_window(candle):
    end = (candle["start"] + dt.timedelta(minutes=CANDLE_MINUTES)).time()
    return candle["start"].time() >= WINDOW_FROM and end <= WINDOW_TO


def allowed(side, d, params):
    if not params.get("dayFilter"):
        return True
    return d.direction == (1 if side == LONG else -1)


@dataclass
class Signal:
    rule: str
    side: str
    at: dt.datetime                  # the minute the entry is filled on (the signal candle's close)
    spot: float
    line: tuple                      # ("static", value) | ("ema55",) | ("st", (period, multiplier))
    detail: dict = field(default_factory=dict)


def ema_signal(d, p):
    cs, n, hug = d.candles, p["huddleBars"], p["hugPct"] / 100
    for i, c in enumerate(cs):
        if not in_window(c) or i < n or c["ema21"] is None or c["ema55"] is None:
            continue
        huddle = cs[i - n:i]
        if any(h["ema21"] is None or h["ema55"] is None for h in huddle):
            continue
        hugging = all(abs(h["close"] - h["ema21"]) <= hug * h["ema21"] for h in huddle)
        for side in (LONG, SHORT):
            if side == LONG:
                ok = (c["ema21"] > c["ema55"] and hugging and all(h["close"] > h["ema55"] for h in huddle)
                      and c["close"] > max(h["high"] for h in huddle) and c["close"] > c["ema21"])
            else:
                ok = (c["ema21"] < c["ema55"] and hugging and all(h["close"] < h["ema55"] for h in huddle)
                      and c["close"] < min(h["low"] for h in huddle) and c["close"] < c["ema21"])
            if ok and allowed(side, d, p):
                return Signal("ema", side, c["at"], c["close"], ("ema55",),
                              {"ema21": c["ema21"], "ema55": c["ema55"], "huddleFrom": huddle[0]["start"]})
    return None


def day_move(d):
    """(high, low, index of the high, index of the low) of the candles closed by 13:45, or None."""
    morning = [c for c in d.candles if c["start"] + dt.timedelta(minutes=CANDLE_MINUTES)
               <= c["start"].replace(hour=13, minute=45)]
    if len(morning) < 2:
        return None
    hi_i = lo_i = 0
    for k, c in enumerate(morning):
        if c["high"] > morning[hi_i]["high"]:
            hi_i = k
        if c["low"] < morning[lo_i]["low"]:
            lo_i = k
    return morning[hi_i]["high"], morning[lo_i]["low"], hi_i, lo_i


def fib_signal(d, p):
    move = day_move(d)
    base = d.at1345
    if move is None or base is None:
        return None
    high, low, hi_i, lo_i = move
    size = high - low
    if size <= 0 or size < p["minMovePct"] / 100 * base or hi_i == lo_i:
        return None
    side = LONG if lo_i < hi_i else SHORT
    if not allowed(side, d, p):
        return None

    def level(x):
        return high - x * size if side == LONG else low + x * size

    reach, dead = level(p["retraceMin"]), level(FIB_DEAD)
    zone = sorted((level(FIB_ZONE[0]), level(FIB_ZONE[1])))
    confluence = sorted(name for name, v in (d.pivots or {}).items() if zone[0] <= v <= zone[1])
    if p["pivotConfluence"] and not confluence:
        return None
    cs = d.candles
    touched = False
    for i in range(max(hi_i, lo_i) + 1, len(cs)):
        c, before = cs[i], cs[i - 1]
        if c["start"].time() >= WINDOW_TO:
            break
        if side == LONG:
            if c["close"] < dead:
                return None                      # the 78.6% level lost: no pullback to trade today
            touched = touched or c["low"] <= reach
            turn = c["close"] > before["high"] and c["close"] < high
        else:
            if c["close"] > dead:
                return None
            touched = touched or c["high"] >= reach
            turn = c["close"] < before["low"] and c["close"] > low
        if touched and turn and in_window(c):
            return Signal("fib", side, c["at"], c["close"], ("static", dead),
                          {"high": high, "low": low, "reach": reach, "dead": dead, "pivots": confluence})
    return None


def st_signal(d, p):
    spec = (p["stPeriod"], p["stMultiplier"])
    cs = d.candles
    for i, c in enumerate(cs):
        if i == 0 or not in_window(c):
            continue
        now, before = c["st"].get(spec), cs[i - 1]["st"].get(spec)
        if now is None or before is None:
            continue
        (line, direction), (line_before, direction_before) = now, before
        side = LONG if direction > 0 else SHORT
        if p["stEntry"] == "flip":
            ok = direction != direction_before
        else:
            atr = cs[i - 1]["stAtr"].get(spec) or 0.0
            if direction != direction_before:
                ok = False
            elif side == LONG:
                ok = c["low"] <= line_before + ST_TOUCH_ATR * atr and c["close"] > c["open"] and c["close"] > line
            else:
                ok = c["high"] >= line_before - ST_TOUCH_ATR * atr and c["close"] < c["open"] and c["close"] < line
        if ok and allowed(side, d, p):
            return Signal("st", side, c["at"], c["close"], ("st", spec), {"line": line})
    return None


DETECT = {"ema": ema_signal, "fib": fib_signal, "st": st_signal}


def detect(d, p):
    return DETECT[p["rule"]](d, p)


def line_track(d, line):
    """The line's value at each minute: fixed, or the last value known before that minute - the candle
    that closed on minute t changes the line from t + 1 on, so the minute that closes through it is read
    against the line it closed through."""
    if line[0] == "static":
        return lambda t: line[1]
    times, values = [], []
    for c in d.candles:
        value = c["ema55"] if line[0] == "ema55" else (c["st"].get(line[1]) or (None,))[0]
        if value is not None:
            times.append(c["at"])
            values.append(value)

    def at(t):
        i = bisect.bisect_left(times, t)             # the candles known strictly before t
        return values[i - 1] if i else None
    return at


LINE_NAMES = {"ema55": "55 EMA", "static": "fixed line", "st": "Supertrend"}


def beyond(side, price, line):
    return line is not None and (price < line if side == LONG else price > line)


# ---------------- the trade ----------------

def scaled_risk(risk, lots):
    return dict(risk, maxRiskRupees=risk["maxRiskRupees"] * lots, rupeesPerTrade=risk["rupeesPerTrade"] * lots)


def arm(position, risk, tick):
    """The premium stop (Rs 1,000 a lot at most, floored to the tick) and the Rs 600 ladder's first rung."""
    step = tick or 0.05
    points = round(math.floor(risk["maxRiskRupees"] / position.qty / step + 1e-9) * step, 6)
    raw = position.entry - points
    position.risk_capped = raw <= PREMIUM_FLOOR
    position.stop = PREMIUM_FLOOR if position.risk_capped else raw
    position.risk_per_unit = points
    position.ladder_unit = risk["rupeesPerTrade"] / position.qty
    position.target = position.entry + risk["rewardMultiple"] * position.ladder_unit
    position.context["pmStop"] = {"capRupees": risk["maxRiskRupees"], "points": points, "stop": position.stop,
                                  "ladderRupees": risk["rupeesPerTrade"], "target": position.target}
    return position


def open_trade(sig, d, options, setup, strategy_id, version, risk, lots=1):
    """The signal on the ATM option of its side, at its minute. (position, None) or (None, why not)."""
    opt = "CE" if sig.side == LONG else "PE"
    by_strike, band = options.get(opt) or ({}, {})
    if not by_strike:
        return None, "no option data for the day"
    picked = db.atm_strike_at(by_strike, band, sig.at)
    if picked is None:
        return None, "no at-the-money strike at the entry minute"
    strike, bar = picked
    qty = d.lot * lots
    position = Position(
        symbol=SYMBOL, setup=setup, trading_date=d.day.isoformat(), strategy_id=strategy_id,
        strategy_version=version, option_type=opt, expiry=d.expiry, strike=strike, qty=qty,
        entry=fill_price(bar), entry_at=sig.at, risk_per_unit=0.0, risk_capped=False, stop=0.0, target=0.0,
        gate=CLEAR,
        context={
            # The desk's level fields (results.trade_document reads them): the rule's line stands in for the level.
            "pivot": LINE_NAMES.get(sig.line[0], sig.line[0]), "pivotValue": line_track(d, sig.line)(
                sig.at + dt.timedelta(minutes=1)),
            "levelKind": "support" if sig.side == LONG else "resistance", "levelStrike": None, "skew": None,
            "gapPct": None, "emaAtEntry": sig.detail.get("ema21"), "retracement": None, "spotAtEntry": sig.spot,
            "rule": sig.rule, "side": sig.side,
            "signal": {k: (v.isoformat() if isinstance(v, dt.datetime) else v) for k, v in sig.detail.items()},
            "expiryDay": d.is_expiry, "dayDirection": d.direction,
            "tick": contract_tick(by_strike.get(strike, {}).values())})
    if lots != 1:
        position.context["lots"] = lots
    return arm(position, scaled_risk(risk, lots), position.context["tick"]), None


def run_trade(position, sig, d, options, exit_ist, risk):
    """One trade, minute by minute, to its exit: the time, the premium stop / ladder (option minute), the
    line (NIFTY 1-minute close). Returns the closed position."""
    risk = scaled_risk(risk, position.context.get("lots", 1))
    by_strike, band = options[position.option_type]
    held = by_strike.get(position.strike, {})
    spot = {bar["at"]: bar for bar in d.bars}
    line = line_track(d, sig.line)
    out_at = ist_time(exit_ist)
    minutes = sorted(m for m in set(spot) | set(held) if m > position.entry_at)
    pending = False                                     # the line was closed through on a minute with no option print
    for t in minutes:
        if t.time() >= out_at:
            return close_position(position, position.last_price, position.last_at, "time-exit")
        bar = held.get(t)
        through = t in spot and beyond(sig.side, spot[t]["close"], line(t))
        if bar is None:
            if minute_band_state(band, t, position.strike) == "outside":
                return close_position(position, position.last_price, position.last_at, "out-of-band")
            pending = pending or through
            continue
        if pending:
            return close_position(position, bar["open"], t, "line-stop")
        position.last_price, position.last_at = bar["close"], t
        verdict = apply_bar(position, bar, risk, t)
        if verdict["action"] == "exit":
            return close_position(position, verdict["price"], t, verdict["reason"])
        if through:
            return close_position(position, bar["close"], t, "line-stop")
    return close_position(position, position.last_price, position.last_at, "eod-flatten")


def run_points(sig, d, exit_ist):
    """The signal in NIFTY points, no option: the line and the exit time only. (points, reason)."""
    line = line_track(d, sig.line)
    out_at = ist_time(exit_ist)
    sign = 1 if sig.side == LONG else -1
    last = sig.spot
    for bar in d.bars:
        if bar["at"] <= sig.at:
            continue
        if bar["at"].time() >= out_at:
            return sign * (last - sig.spot), "time-exit"
        last = bar["close"]
        if beyond(sig.side, bar["close"], line(bar["at"])):
            return sign * (last - sig.spot), "line-stop"
    return sign * (last - sig.spot), "eod-flatten"


# ---------------- the archive, one day at a time ----------------

class ArchiveSource:
    """What the afternoon replay reads, off the PostgreSQL archive. The tests hand in a stand-in."""

    def __init__(self, conn):
        self.conn = conn

    def trading_days(self, start, end):
        return db.trading_days(self.conn, start, end)

    def bars(self, day):
        return db.spot_bars(self.conn, day, [SYMBOL]).get(SYMBOL, [])

    def official_close(self, day):
        return db.index_close(self.conn, day, SYMBOL)

    def expiry(self, day):
        return db.index_entry_expiry(self.conn, day, SYMBOL)

    def lot(self, day, expiry):
        return db.index_lot_size(self.conn, day, SYMBOL, expiry)

    def options(self, day, expiry):
        return {side: db.option_day(self.conn, day, SYMBOL, expiry, side) for side in ("CE", "PE")}

    def pause(self, log):
        """Between two days: ends the read transaction (a study runs for many minutes, and an open one holds
        back the archive's own jobs), then waits out market hours - the live desk trades on the same VPS."""
        from . import market_hours
        self.conn.rollback()
        market_hours.wait_out(log or (lambda _m: None), "afternoon", before_wait=self.conn.rollback)


def load_days(source, start, end, st_specs, log=None):
    """{day: Day} for every trading day in [start, end] with NIFTY minutes, indicators run on from the
    WARMUP_SESSIONS before `start`. Option minutes are not read here (options_for)."""
    days = source.trading_days(start - dt.timedelta(days=WARMUP_SESSIONS * 2 + 20), end)
    warm = [d for d in days if d < start][-WARMUP_SESSIONS:]
    wanted = warm + [d for d in days if d >= start]
    bars, candles = {}, {}
    for n, day in enumerate(wanted, 1):
        rows = source.bars(day)
        if rows:
            bars[day], candles[day] = rows, candles_of(rows)
        if log and n % 100 == 0:
            log(f"  NIFTY minutes read: {n} of {len(wanted)} sessions")
    mark_indicators(candles, st_specs)
    out, prev = {}, None
    for day in sorted(bars):
        if day >= start and prev is not None:
            p_bars = bars[prev]
            close = source.official_close(prev) or p_bars[-1]["close"]
            pivots = fib_pivots(max(b["high"] for b in p_bars), min(b["low"] for b in p_bars), close)
            expiry = source.expiry(day)
            lot = source.lot(day, expiry) if expiry else None
            out[day] = Day(day, bars[day], candles[day], close, pivots, expiry if lot else None, lot)
        prev = day
    return out


# ---------------- the Backtest page's PM-EMA / PM-FIB / PM-ST ----------------

def run_range(conn, strategies, setups, start, end, floors=None, log=None, on_progress=None, capital=None,
              lot_step=None, fixed_capital=False, source=None):
    """Replays [start, end] for the PM setups picked - each its own rule, one trade a day each, one ledger.
    Returns (positions, notes, ledger, sessions)."""
    from .ledger import Ledger
    source = source or ArchiveSource(conn)
    ledger = Ledger(capital, lot_step, fixed_capital) if capital else None
    notes = {"signals": 0, "rejected": defaultdict(int), "skipped": defaultdict(int),
             "bySetup": defaultdict(int), "symbols": 1, "incomplete": 0}
    rules = [(st, st["setups"][0]) for st in strategies
             if not setups or st["setups"][0] in (setups.get(st["id"]) or ())]
    specs = {(st["params"]["stPeriod"], st["params"]["stMultiplier"]) for st, _ in rules if st["params"]["rule"] == "st"}
    days = load_days(source, start, end, specs, log)
    if not days:
        raise SystemExit(f"no NIFTY minutes between {start} and {end}")
    positions = []
    for n, day in enumerate(sorted(days), 1):
        d = days[day]
        if d.expiry is None:
            notes["skipped"]["no NIFTY option minutes for the day"] += 1
            continue
        if ledger is not None:
            ledger.start_day(day)
        options = None
        open_today = []
        # The rules' signals in the order they came, so the ledger sees what was open at each entry.
        fired = sorted(((detect(d, st["params"]), st, setup) for st, setup in rules), key=lambda x: (
            x[0] is None, x[0].at if x[0] else None))
        for sig, strategy, setup in fired:
            if sig is None:
                continue
            notes["signals"] += 1
            notes["bySetup"][setup] += 1
            options = options if options is not None else source.options(day, d.expiry)
            lots = ledger.lots_now() if ledger is not None else 1
            position, why = open_trade(sig, d, options, setup, strategy["id"], strategy["version"],
                                       strategy["risk"], lots)
            if position is None:
                notes["skipped"][why] += 1
                continue
            # The ledger sees the trades of the day that are still open at this one's entry.
            still = [p for p in open_today if p.exit_at is None or p.exit_at > position.entry_at]
            if ledger is not None and not ledger.fits(still, position):
                notes["rejected"]["not enough capital (ledger)"] += 1
                ledger.skip()
                continue
            run_trade(position, sig, d, options, strategy["params"]["exitIst"], strategy["risk"])
            open_today.append(position)
            positions.append(position)
        if ledger is not None:
            for position in sorted(open_today, key=lambda p: p.exit_at):
                ledger.close(position)
            ledger.end_day()
        if on_progress:
            on_progress(n, len(days), day)
    return positions, notes, ledger, len(days)


# ---------------- the grid ----------------

def grid():
    """Every combination the grid tries (answer 4: a small set per strategy). 36 + 32 + 48 = 116."""
    common = [{"dayFilter": f, "exitIst": e} for f in (False, True) for e in ("15:00", "15:15")]
    ema = [{"rule": "ema", "huddleBars": n, "hugPct": h} for n in (2, 3, 4) for h in (0.05, 0.10, 0.15)]
    fib = [{"rule": "fib", "retraceMin": r, "pivotConfluence": pc, "minMovePct": m}
           for r in (0.382, 0.5) for pc in (False, True) for m in (0.3, 0.5)]
    st = [{"rule": "st", "stPeriod": pp, "stMultiplier": mm, "stEntry": en}
          for pp in (7, 10, 14) for mm in (2, 3) for en in ("flip", "pullback")]
    return [dict(rule, **c) for rule in ema + fib + st for c in common]


def combo_key(p):
    common = f"{'day-filter' if p['dayFilter'] else 'no-filter'} out-{p['exitIst']}"
    if p["rule"] == "ema":
        return f"EMA huddle-{p['huddleBars']} hug-{p['hugPct']:.2f}% {common}"
    if p["rule"] == "fib":
        return (f"FIB reach-{p['retraceMin'] * 100:.1f}% {'pivot' if p['pivotConfluence'] else 'any'} "
                f"move-{p['minMovePct']}% {common}")
    return f"ST {p['stPeriod']}x{p['stMultiplier']:g} {p['stEntry']} {common}"


RULE_NAMES = {"ema": "PM-EMA", "fib": "PM-FIB", "st": "PM-ST"}


def segment(day, choose_from, check_from):
    return "earlier" if day < choose_from else "choose" if day < check_from else "check"


def stats(positions):
    """The dashboard's summary (runner.summarise) plus the splits Gaurav asked for: long / short, expiry day
    / the rest."""
    from .runner import summarise
    out = summarise(positions)
    for name, keep in (("long", lambda p: p.option_type == "CE"), ("short", lambda p: p.option_type == "PE"),
                       ("expiryDay", lambda p: p.context.get("expiryDay")),
                       ("otherDays", lambda p: not p.context.get("expiryDay"))):
        part = summarise([p for p in positions if keep(p)])
        out[name] = {"trades": part["trades"], "netAfterCharges": part["netAfterCharges"],
                     "winRate": part["winRate"]}
    return out


def point_stats(points):
    """[(points, reason)] -> count, wins, sum and average points."""
    if not points:
        return {"signals": 0, "wins": 0, "points": 0.0, "avgPoints": None}
    total = sum(p for p, _ in points)
    return {"signals": len(points), "wins": sum(1 for p, _ in points if p > 0), "points": round(total, 2),
            "avgPoints": round(total / len(points), 2)}


def verdict(seg):
    """Does a combination count (answer 4)? `seg` is {segment: stats}."""
    choose, check, earlier = seg.get("choose") or {}, seg.get("check") or {}, seg.get("earlier") or {}
    reasons = []
    if (choose.get("trades") or 0) < MIN_CHOOSE_TRADES:
        reasons.append(f"under {MIN_CHOOSE_TRADES} trades in the months it is chosen on")
    elif (choose.get("netAfterCharges") or 0) <= 0:
        reasons.append("loses in the months it is chosen on")
    if (check.get("trades") or 0) < MIN_CHECK_TRADES:
        reasons.append(f"under {MIN_CHECK_TRADES} trades in the check months")
    elif (check.get("netAfterCharges") or 0) <= 0:
        reasons.append("loses in the check months")
    if (earlier.get("trades") or 0) >= MIN_EARLIER_TRADES and (earlier.get("netAfterCharges") or 0) <= 0:
        reasons.append("loses in the older years")
    return {"passes": not reasons, "why": reasons}


# ---------------- the baseline study (answer 6: first) ----------------

STUDY_WINDOWS = (("09:15", "10:45"), ("10:45", "12:15"), ("12:15", "13:45"), ("13:45", "15:15"))


def window_move(d, t1, t2):
    """(move, range) of NIFTY between two clock times: the last close before t2 less the last close before t1,
    and the high less the low of the minutes in between."""
    a, b = ist_time(t1), ist_time(t2)
    inside = [bar for bar in d.bars if a <= bar["at"].time() < b]
    start, end = d.price_before(a), d.price_before(b)
    if start is None and inside:                     # the 09:15 window starts at the day's open
        start = inside[0]["open"]
    if not inside or start is None or end is None:
        return None, None
    return end - start, max(x["high"] for x in inside) - min(x["low"] for x in inside)


def baseline_row(d):
    at1345, at1500, at1515 = d.at1345, d.price_before(dt.time(15, 0)), d.price_before(dt.time(15, 15))
    if None in (at1345, at1500, at1515):
        return None
    row = {"day": d.day.isoformat(), "year": d.day.year, "expiryDay": d.is_expiry,
           "options": d.expiry is not None, "prevClose": d.prev_close, "at1345": at1345,
           "dayMove": None if d.prev_close is None else round(at1345 - d.prev_close, 2),
           "move1500": round(at1500 - at1345, 2), "move1515": round(at1515 - at1345, 2)}
    for t1, t2 in STUDY_WINDOWS:
        move, rng = window_move(d, t1, t2)
        key = t1.replace(":", "")
        row[f"move{key}"] = None if move is None else round(move, 2)
        row[f"range{key}"] = None if rng is None else round(rng, 2)
    return row


def _median(values):
    values = [v for v in values if v is not None]
    return round(statistics.median(values), 2) if values else None


def baseline_summary(rows):
    """What the rows say about the window: how big the 13:45-15:15 move is, against the other 90 minutes of the
    day, and how often it goes the day's way."""
    if not rows:
        return {"days": 0}
    pct = lambda r, k: abs(r[k]) / r["at1345"] * 100
    with_dir = [r for r in rows if r["dayMove"]]
    same = [r for r in with_dir if r["move1515"] and (r["move1515"] > 0) == (r["dayMove"] > 0)]
    out = {
        "days": len(rows),
        "medianAbsMove1500": _median([abs(r["move1500"]) for r in rows]),
        "medianAbsMove1515": _median([abs(r["move1515"]) for r in rows]),
        "share1515Over025pct": round(sum(1 for r in rows if pct(r, "move1515") >= 0.25) / len(rows), 3),
        "share1515Over05pct": round(sum(1 for r in rows if pct(r, "move1515") >= 0.5) / len(rows), 3),
        "sameWayAsDay1515": round(len(same) / len(with_dir), 3) if with_dir else None,
        "avgPointsDaysWay1515": round(sum((1 if r["dayMove"] > 0 else -1) * r["move1515"] for r in with_dir)
                                      / len(with_dir), 2) if with_dir else None,
        "windows": {},
    }
    for t1, t2 in STUDY_WINDOWS:
        key = t1.replace(":", "")
        moves = [r[f"move{key}"] for r in rows if r[f"move{key}"] is not None]
        ranges = [r[f"range{key}"] for r in rows if r[f"range{key}"] is not None]
        out["windows"][f"{t1}-{t2}"] = {"medianAbsMove": _median([abs(m) for m in moves]),
                                        "medianRange": _median(ranges)}
    return out


# ---------------- the whole study: baseline + grid, one command ----------------

def _trade_row(p):
    return {"day": p.trading_date, "side": "LONG" if p.option_type == "CE" else "SHORT",
            "entryAt": p.entry_at.strftime("%H:%M"), "exitAt": p.exit_at.strftime("%H:%M") if p.exit_at else None,
            "strike": p.strike, "entry": round(p.entry, 2), "exit": round(p.exit_price, 2),
            "reason": p.exit_reason, "profit": round(p.profit, 2), "expiryDay": p.context.get("expiryDay")}


def run_study(source, start, end, choose_from, check_from, spread_ticks=1, log=None, combos=None):
    """The baseline study and every grid combination over [start, end]. Returns the study document."""
    combos = combos or grid()
    specs = {(p["stPeriod"], p["stMultiplier"]) for p in combos if p["rule"] == "st"}
    log = log or (lambda _m: None)
    log(f"afternoon study {start} .. {end}: reading NIFTY minutes")
    days = load_days(source, start, end, specs, log)
    if not days:
        raise SystemExit(f"no NIFTY minutes between {start} and {end}")
    costs.configure(spread_ticks)
    trades = defaultdict(list)                       # combo key -> positions
    points = defaultdict(list)                       # combo key -> [(day, points, reason)]
    naive = defaultdict(list)                        # exit -> positions of "follow the day at 13:45"
    rows, skipped = [], defaultdict(int)
    try:
        for n, day in enumerate(sorted(days), 1):
            source.pause(log)
            d = days[day]
            row = baseline_row(d)
            if row:
                rows.append(row)
            options = source.options(day, d.expiry) if d.expiry else None
            if options is None:
                skipped["days with no NIFTY option minutes (points only)"] += 1
            for p in combos:
                sig = detect(d, p)
                if sig is None:
                    continue
                key = combo_key(p)
                pts, reason = run_points(sig, d, p["exitIst"])
                points[key].append((day, pts, reason))
                if options is None:
                    continue
                position, why = open_trade(sig, d, options, RULE_NAMES[p["rule"]], "afternoon-grid", 1, PM_RISK)
                if position is None:
                    skipped[why] += 1
                    continue
                trades[key].append(run_trade(position, sig, d, options, p["exitIst"], PM_RISK))
            if options is not None and d.direction:
                _naive(d, options, naive)
            if n % 20 == 0:
                log(f"  {n} of {len(days)} sessions ({day})")
    finally:
        costs.configure(0)
    return _document(start, end, choose_from, check_from, spread_ticks, days, rows, combos, trades, points,
                     naive, skipped)


def _naive(d, options, out):
    """The yardstick: buy the ATM option the day's way at 13:45 (the 13:44 close), no stop, out at 15:00 / 15:15."""
    at = next((b["at"] for b in reversed(d.bars) if b["at"].time() < MORNING_END), None)
    if at is None:
        return
    sig = Signal("naive", LONG if d.direction > 0 else SHORT, at, d.at1345, ("static", None))
    for exit_ist in ("15:00", "15:15"):
        position, _ = open_trade(sig, d, options, "NAIVE", "afternoon-naive", 1, dict(PM_RISK, maxRiskRupees=1e12))
        if position is None:
            continue
        position.stop, position.target = -1.0, float("inf")       # no stop, no ladder: the drift alone
        out[exit_ist].append(run_trade(position, sig, d, options, exit_ist, dict(PM_RISK, breakevenAtR=None)))


def _document(start, end, choose_from, check_from, spread_ticks, days, rows, combos, trades, points, naive, skipped):
    def by_segment(positions):
        parts = defaultdict(list)
        for p in positions:
            parts[segment(dt.date.fromisoformat(p.trading_date), choose_from, check_from)].append(p)
        return {s: stats(parts[s]) for s in ("earlier", "choose", "check")}

    table = []
    for p in combos:
        key = combo_key(p)
        seg = by_segment(trades.get(key, []))
        pts_all = points.get(key, [])
        pts = {"all": point_stats([(x, r) for _, x, r in pts_all])}
        for s in ("earlier", "choose", "check"):
            pts[s] = point_stats([(x, r) for day, x, r in pts_all if segment(day, choose_from, check_from) == s])
        table.append({"key": key, "strategy": RULE_NAMES[p["rule"]], "params": p, "segments": seg,
                      "all": stats(trades.get(key, [])), "points": pts, "verdict": verdict(seg)})

    best = {}
    for rule, name in RULE_NAMES.items():
        mine = [r for r in table if r["strategy"] == name]
        passing = [r for r in mine if r["verdict"]["passes"]]
        pick = max(passing, key=lambda r: r["segments"]["choose"]["netAfterCharges"]) if passing else None
        top = sorted(mine, key=lambda r: r["segments"]["choose"]["netAfterCharges"], reverse=True)[:3]
        best[name] = {"key": pick["key"] if pick else None, "params": pick["params"] if pick else None,
                      "trades": [_trade_row(p) for p in trades.get(pick["key"], [])] if pick else [],
                      "topByChoose": [{"key": r["key"], "trades": [_trade_row(p) for p in trades.get(r["key"], [])]}
                                      for r in top]}

    in_options = [day for day, d in days.items() if d.expiry is not None]
    doc = {
        "_id": f"{start}_{end}",
        "from": start.isoformat(), "to": end.isoformat(),
        "chooseFrom": choose_from.isoformat(), "checkFrom": check_from.isoformat(),
        "createdAt": dt.datetime.now(dt.timezone.utc),
        "spreadTicks": spread_ticks,
        "sessions": len(days),
        "optionSessions": len(in_options),
        "optionsFrom": min(in_options).isoformat() if in_options else None,
        "skipped": dict(skipped),
        "baseline": {"all": baseline_summary(rows),
                     "withOptions": baseline_summary([r for r in rows if r["options"]]),
                     "expiryDays": baseline_summary([r for r in rows if r["expiryDay"]]),
                     "otherDays": baseline_summary([r for r in rows if not r["expiryDay"]]),
                     "byYear": {str(y): baseline_summary([r for r in rows if r["year"] == y])
                                for y in sorted({r["year"] for r in rows})},
                     "naive": {e: by_segment(naive.get(e, [])) for e in ("15:00", "15:15")}},
        "grid": table,
        "best": best,
        "rules": {"window": f"{WINDOW_FROM:%H:%M}-{WINDOW_TO:%H:%M}", "risk": PM_RISK,
                  "minTrades": {"choose": MIN_CHOOSE_TRADES, "check": MIN_CHECK_TRADES, "earlier": MIN_EARLIER_TRADES}},
    }
    doc["report"] = report(doc)
    doc["baselineRows"] = rows
    return doc


def _money(v):
    return "-" if v is None else f"{'-' if v < 0 else '+'}Rs {abs(round(v)):,}"


def report(doc):
    b = doc["baseline"]["all"]
    lines = [f"NIFTY afternoon study {doc['from']} .. {doc['to']}  ({doc['sessions']} sessions, "
             f"{doc['optionSessions']} with option minutes from {doc['optionsFrom']}; spread {doc['spreadTicks']} tick)",
             f"choose on {doc['chooseFrom']} .. {doc['checkFrom']} (exclusive), check from {doc['checkFrom']}, "
             f"earlier = before {doc['chooseFrom']}", "",
             "1. BASELINE - does NIFTY move 13:45-15:15?"]
    if b.get("days"):
        lines += [f"   days {b['days']}: median move 13:45->15:00 {b['medianAbsMove1500']} pts, ->15:15 "
                  f"{b['medianAbsMove1515']} pts; moved >= 0.25% on {b['share1515Over025pct']:.0%} of days, "
                  f">= 0.5% on {b['share1515Over05pct']:.0%}",
                  f"   went the day's way (13:45 vs previous close) on {b['sameWayAsDay1515']:.0%} of days; "
                  f"average {b['avgPointsDaysWay1515']} pts the day's way"
                  if b.get("sameWayAsDay1515") is not None else "   (no day direction)",
                  "   the same 90 minutes elsewhere in the day (median |move| / median range, pts):"]
        for name, w in b["windows"].items():
            lines.append(f"     {name}  {w['medianAbsMove']} / {w['medianRange']}")
        for part in ("expiryDays", "otherDays"):
            x = doc["baseline"][part]
            if x.get("days"):
                lines.append(f"   {part}: {x['days']} days, median ->15:15 {x['medianAbsMove1515']} pts, day's way "
                             f"{x['sameWayAsDay1515']:.0%}" if x.get("sameWayAsDay1515") is not None else
                             f"   {part}: {x['days']} days")
    for exit_ist, seg in doc["baseline"]["naive"].items():
        lines.append(f"   yardstick - buy the day's way at 13:45, no stop, out {exit_ist}: "
                     + ", ".join(f"{s} {seg[s]['trades']} tr {_money(seg[s]['netAfterCharges'])}"
                                 for s in ("earlier", "choose", "check")))
    lines += ["", "2. THE GRID (after charges; trades / net) - best 8 per strategy by the months chosen on"]
    for name in RULE_NAMES.values():
        mine = sorted((r for r in doc["grid"] if r["strategy"] == name),
                      key=lambda r: r["segments"]["choose"]["netAfterCharges"], reverse=True)
        lines.append(f"  {name}  ({len(mine)} combinations, "
                     f"{sum(1 for r in mine if r['verdict']['passes'])} pass)")
        for r in mine[:8]:
            s = r["segments"]
            pts = r["points"]["all"]
            lines.append(f"    {'PASS' if r['verdict']['passes'] else '    '} {r['key']:<54} "
                         f"choose {s['choose']['trades']:>3} {_money(s['choose']['netAfterCharges']):>10}  "
                         f"check {s['check']['trades']:>3} {_money(s['check']['netAfterCharges']):>10}  "
                         f"earlier {s['earlier']['trades']:>3} {_money(s['earlier']['netAfterCharges']):>10}  "
                         f"pts {pts['signals']} sig {pts['points']:+}")
        pick = doc["best"][name]["key"]
        lines.append(f"    -> winner: {pick or 'none passes'}")
    return "\n".join(lines)


def save(doc, mdb=None):
    """LOGS/afternoon-study-<from>_<to>/ (report.txt, grid.csv, baseline.csv) and Mongo `afternoon_study`."""
    folder = LOGS / f"afternoon-study-{doc['_id']}"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "report.txt").write_text(doc["report"], encoding="utf-8")
    with open(folder / "grid.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["strategy", "combination", "passes", "why"]
                   + [f"{s}_{k}" for s in ("choose", "check", "earlier")
                      for k in ("trades", "winRate", "netAfterCharges", "maxDrawdownAfterCharges")]
                   + ["points_signals", "points_sum"])
        for r in doc["grid"]:
            s = r["segments"]
            w.writerow([r["strategy"], r["key"], r["verdict"]["passes"], "; ".join(r["verdict"]["why"])]
                       + [s[x][k] for x in ("choose", "check", "earlier")
                          for k in ("trades", "winRate", "netAfterCharges", "maxDrawdownAfterCharges")]
                       + [r["points"]["all"]["signals"], r["points"]["all"]["points"]])
    rows = doc.get("baselineRows") or []
    if rows:
        with open(folder / "baseline.csv", "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
    if mdb is not None:
        mdb[COLLECTION].replace_one({"_id": doc["_id"]}, doc, upsert=True)
    return folder
