"""NIFTY pivot continuation with OI (2026-12-04). A backtest-only rule, as Gaurav specified it.

Only daily Fibonacci pivots and the change in call OI around them - continuation trades:

  1. Pivots from NIFTY's previous session: P, R1-R3, S1-S3 (0.382 / 0.618 / 1.0).
  2. NIFTY above P: longs only. Below P: shorts only.
  3. Long levels P, R1, R2, R3: a 5-minute candle closes above the level, having been at or under
     it (the break). Short levels P, S1, S2, S3: a 5-minute close below the level, from at or above.
  4. OI, change since the start of the day (the previous session's closing OI of the weekly
     contract, from the F&O bhavcopy, against the latest minute OI), totalled over 4 strikes:
       long  - the 4 strikes above the level: call OI change < 0 (call sellers leaving)
       short - the 4 strikes below the level: call OI change > 0 (call sellers writing lower)
     Checked twice: at the break, and again at the entry. Both must pass.
  5. Entry: after the break, a 5-minute candle touches the 21 EMA (5-minute) - its low at or under
     the EMA for a long, its high at or over it for a short - and a later candle closes back in the
     trade's direction: beyond the EMA and beyond the touching candle's close. The entry is at that
     candle's close. A 5-minute close back through the broken level, or across P, cancels the setup.
     A newer break (a higher level for longs, lower for shorts) that passes its OI check takes over.
  6. The ATM weekly option at the entry minute: a call for a long, a put for a short. 1 lot.
  7. Stop on NIFTY's price: R = NIFTY's 5-minute ATR(14) at entry / the divisor (1 or 2).
     Trail in NIFTY points: once NIFTY is 15 points in profit the stop moves to +10; every further
     5 points it moves up 5 (+20 -> +15, +25 -> +20 ...). It never moves back.
  8. At most 2 entries a day, one per level, one open at a time. Squared off at 15:15.

The minute is read as everywhere in this backtest: NIFTY's bar is tested for the stop on its
adverse extreme before the trail on its favourable one; the option is sold at its close that
minute (or its last print); a contract leaving the downloaded band closes at its last price.
riskPerUnit on a trade is R x an assumed 0.5 delta (ATM), for the R figures only.
"""
import math
from collections import defaultdict

from . import db
from .atr_stop import bucket_start
from .config import ist_time
from .fills import minute_band_state
from .gate import CLEAR, fill_price
from .levels import fib_pivots
from .oi_levels import OiBook, _seed_atr
from .position import Position, close_position
from .signals import Ema

CALL, PUT = "CE", "PE"
LONG_LEVELS = ("P", "R1", "R2", "R3")
SHORT_LEVELS = ("P", "S1", "S2", "S3")


def _notes():
    return {"signals": 0, "rejected": defaultdict(int), "skipped": defaultdict(int),
            "bySetup": defaultdict(int), "symbols": 0, "incomplete": 0}


# ---------------------------------------------------------------- OI

def oi_strikes(level, direction, step, n):
    """The n strikes above a level (long) or below it (short), starting at the first strike at or
    beyond it: R1 26,181 -> 26,200 / 26,250 / 26,300 / 26,350."""
    if direction > 0:
        first = math.ceil(level / step - 1e-9) * step
        return [first + k * step for k in range(n)]
    first = math.floor(level / step + 1e-9) * step
    return [first - k * step for k in range(n)]


def call_oi_change(book, base, strikes, minute):
    """Total change in call OI since the start of the day over `strikes`: the latest minute OI
    against the previous session's close. None unless every strike has both."""
    total = 0.0
    for strike in strikes:
        now, then = book.at(CALL, strike, minute), base.get(strike)
        if now is None or then is None:
            return None
        total += now - then
    return total


def oi_ok(direction, change):
    """Long: call OI down above the level. Short: call OI up below it."""
    if change is None:
        return False
    return change < 0 if direction > 0 else change > 0


# ---------------------------------------------------------------- 5-minute candles and the setup

class Candles:
    """NIFTY's 5-minute candles and their 21 EMA, closed one at a time."""

    def __init__(self, interval, period, seed_closes):
        self.interval = interval
        self.ema = Ema(period)
        self.ema.seed_from(seed_closes)
        self.last_close = seed_closes[-1] if seed_closes else None
        self._bucket = None
        self._bar = None

    def push(self, bar):
        """Adds a 1-minute bar. Returns the candle it closed (a dict), or None."""
        start = bucket_start(bar["at"], self.interval)
        done = None
        if self._bucket is not None and start != self._bucket:
            done = self._finish()
        if self._bucket is None or start != self._bucket:
            self._bucket = start
            self._bar = {"start": start, "open": bar["open"], "high": bar["high"], "low": bar["low"],
                         "close": bar["close"], "last_at": bar["at"]}
        else:
            b = self._bar
            b["high"], b["low"] = max(b["high"], bar["high"]), min(b["low"], bar["low"])
            b["close"], b["last_at"] = bar["close"], bar["at"]
        return done

    def _finish(self):
        b = dict(self._bar)
        b["prev_close"] = self.last_close
        b["ema"] = self.ema.push(b["close"])
        self.last_close = b["close"]
        return b


class Setup:
    """A broken level waiting for its pullback to the EMA."""

    def __init__(self, label, value, direction, at):
        self.label, self.value, self.direction, self.at = label, value, direction, at
        self.touched = False
        self.touch_close = None


def broke(candle, value, direction):
    """A 5-minute close beyond the level, from at or behind it."""
    prev = candle["prev_close"]
    if prev is None:
        return False
    if direction > 0:
        return prev <= value < candle["close"]
    return prev >= value > candle["close"]


# ---------------------------------------------------------------- the trade

def trail_stop(entry_spot, direction, best, risk):
    """The NIFTY stop's distance in profit once NIFTY has gone `best` points our way, or None
    before the trail starts: +15 -> +10, then +5 for every further 5."""
    start = risk["trailStartPoints"]
    if best + 1e-9 < start:
        return None
    steps = math.floor((best - start) / risk["trailStepPoints"] + 1e-9)
    return entry_spot + direction * (risk["trailLockPoints"] + steps * risk["trailStepPoints"])


class Open:
    def __init__(self, position, entry_spot, direction, r, risk):
        self.position, self.entry_spot, self.direction, self.r, self.risk = position, entry_spot, direction, r, risk
        self.best = 0.0
        self.stop = entry_spot - direction * r

    def locked(self):
        return (self.stop - self.entry_spot) * self.direction > 0

    def step(self, bar, option_bar, band_state, minute, flatten):
        p = self.position
        if minute <= p.entry_at:
            return None
        if option_bar is not None:
            p.last_price, p.last_at = option_bar["close"], minute
        if minute.time() >= flatten:
            return self.close(p.last_price, p.last_at, "eod-flatten")
        if option_bar is None and band_state == "outside":
            return self.close(p.last_price, p.last_at, "out-of-band")
        if bar is None:
            return None
        adverse = bar["low"] if self.direction > 0 else bar["high"]
        if (adverse - self.stop) * self.direction <= 0:
            return self.close(p.last_price, minute, "trail-stop" if self.locked() else "stop")
        favourable = (bar["high"] - self.entry_spot) if self.direction > 0 else (self.entry_spot - bar["low"])
        if favourable > self.best:
            self.best = favourable
            new = trail_stop(self.entry_spot, self.direction, self.best, self.risk)
            if new is not None and (new - self.stop) * self.direction > 1e-9:
                self.stop = new
                p.step += 1
                p.ladder.append({"at": minute, "step": p.step, "stop": new, "target": None,
                                 "locked": round((new - self.entry_spot) * self.direction, 2)})
        return None

    def close(self, price, at, reason):
        p = self.position
        p.context["pivotCont"]["spotStopAtExit"] = round(self.stop, 2)
        p.context["pivotCont"]["bestPoints"] = round(self.best, 2)
        return close_position(p, price, at, reason)


def open_trade(strategy, day, minute, setup, spot, strike, entry_bar, expiry, lot_size, atr,
               oi_break, oi_entry, ema, pivots):
    params, risk = strategy["params"], strategy["risk"]
    r = atr / risk["atrStopDivisor"]
    direction = setup.direction
    entry = fill_price(entry_bar)
    premium_r = round(risk["assumedDelta"] * r, 4)
    position = Position(
        symbol=params["symbol"],
        setup=strategy["setups"][0],
        trading_date=day.isoformat(),
        strategy_id=strategy["id"],
        strategy_version=strategy["version"],
        option_type=CALL if direction > 0 else PUT,
        expiry=expiry,
        strike=strike,
        qty=lot_size * risk["lots"],
        entry=entry,
        entry_at=minute,
        risk_per_unit=premium_r,
        risk_capped=False,
        stop=round(entry - premium_r, 2),
        target=round(entry + premium_r, 2),
        gate=CLEAR,
        context={
            "pivot": setup.label,
            "pivotValue": setup.value,
            "levelStrike": None,
            "levelKind": "resistance" if direction > 0 else "support",
            "skew": None,
            "gapPct": None,
            "spotAtEntry": spot,
            "emaAtEntry": ema,
            "retracement": None,
            "pivotCont": {
                "pivotP": round(pivots["P"], 2),
                "brokeAtMs": None,
                "oiStrikes": oi_strikes(setup.value, direction, params["strikeStep"], params["oiStrikes"]),
                "callOiChangeAtBreak": oi_break,
                "callOiChangeAtEntry": oi_entry,
                "atr": round(atr, 4),
                "atrDivisor": risk["atrStopDivisor"],
                "rPoints": round(r, 4),
                "spotEntry": spot,
                "spotStop": round(spot - direction * r, 2),
            },
        },
    )
    return Open(position, spot, direction, r, risk)


# ---------------------------------------------------------------- one session

def _seed_closes(conn, prev, symbol, interval, need):
    days, d = [], prev
    for _ in range(3):
        if d is None:
            break
        days.append(d)
        d = db.previous_trading_day(conn, d)
    closes = []
    by_day = db.spot_closes(conn, days, symbol) if days else {}
    for day in sorted(by_day):
        bucket, close = None, None
        for bar in by_day[day]:
            start = bucket_start(bar["at"], interval)
            if bucket is not None and start != bucket:
                closes.append(close)
            bucket, close = start, bar["close"]
        if bucket is not None:
            closes.append(close)
    return closes[-need:]


def replay_session(conn, day, strategy, log=None, ledger=None):
    """Replays one session. Returns (closed_positions, notes)."""
    notes = _notes()
    params, risk = strategy["params"], strategy["risk"]
    symbol, setup_id, step = params["symbol"], strategy["setups"][0], params["strikeStep"]

    prev = db.previous_trading_day(conn, day)
    if prev is None:
        return [], notes
    bars = db.spot_bars(conn, day, [symbol]).get(symbol, [])
    if not bars:
        notes["skipped"][f"no {symbol} minute bars"] += 1
        return [], notes
    notes["symbols"] = 1
    if db.index_coverage(conn, day, symbol) < db.INDEX_SERIES_PER_DAY:
        notes["incomplete"] = 1
    expiry = db.index_entry_expiry(conn, day, symbol)
    if expiry is None:
        notes["skipped"][f"no {symbol} option data for the day"] += 1
        return [], notes
    daily = db.index_daily(conn, prev, symbol, 1)
    if not daily or daily[-1][0] != prev:
        notes["skipped"]["no previous session for the pivots"] += 1
        return [], notes
    _, high, low, last = daily[-1]
    close = db.index_close(conn, prev, symbol) or last
    pivots = fib_pivots(high, low, close)
    if pivots is None:
        notes["skipped"]["no previous session for the pivots"] += 1
        return [], notes
    series = db.option_oi_day(conn, day, symbol, expiry)
    if not series:
        notes["skipped"]["no minute open interest for the day"] += 1
        return [], notes
    book = OiBook(series)
    base = {k: v.get(CALL) for k, v in db.option_chain(conn, prev, symbol, expiry, "OPTIDX").items()
            if v.get(CALL) is not None}
    lot_size = db.index_lot_size(conn, day, symbol, expiry)
    if not lot_size:
        notes["skipped"]["no lot size in the F&O bhavcopy"] += 1
        return [], notes

    interval, period = params["emaIntervalMinutes"], params["emaPeriod"]
    candles = Candles(interval, period, _seed_closes(conn, prev, symbol, interval, period * 4))
    atr = _seed_atr(conn, prev, symbol, risk["atrPeriod"], risk["atrIntervalMinutes"])
    flatten = ist_time(params["flattenIst"])
    n_oi = params["oiStrikes"]
    prices = {}

    def option_side(otype):
        if otype not in prices:
            prices[otype] = db.option_day(conn, day, symbol, expiry, otype)
        return prices[otype]

    def oi_change(level, direction, minute):
        return call_oi_change(book, base, oi_strikes(level, direction, step, n_oi), minute)

    closed, current, taken, traded = [], None, 0, set()
    armed = {1: None, -1: None}
    for bar in bars:
        minute = bar["at"]
        atr.push_minute(bar)
        candle = candles.push(bar)

        if candle is not None and candle["ema"] is not None:
            at = candle["last_at"]
            c, ema = candle["close"], candle["ema"]
            for direction, labels in ((1, LONG_LEVELS), (-1, SHORT_LEVELS)):
                s = armed[direction]
                # cancel: back through the broken level, or across P
                if s is not None and ((c - s.value) * direction <= 0 or (c - pivots["P"]) * direction <= 0):
                    armed[direction] = None
                    s = None
                # a new break - the bias side of P only
                if (c - pivots["P"]) * direction > 0:
                    for label in labels:
                        value = pivots[label]
                        if (direction, label) in traded or not broke(candle, value, direction):
                            continue
                        if s is not None and (value - s.value) * direction <= 0:
                            continue
                        change = oi_change(value, direction, at)
                        if not oi_ok(direction, change):
                            notes["rejected"][f"{'long' if direction > 0 else 'short'} break of {label}: "
                                              f"call OI check failed"] += 1
                            continue
                        s = Setup(label, value, direction, at)
                        s.oi_break = change
                        armed[direction] = s
                    if armed[direction] is not None and armed[direction].at == at:
                        continue                  # the break candle itself is not the pullback
                s = armed[direction]
                if s is None:
                    continue
                touch = candle["low"] <= ema if direction > 0 else candle["high"] >= ema
                turned = (s.touched and (c - ema) * direction > 0 and (c - s.touch_close) * direction > 0)
                if turned:
                    if current is not None or taken >= params["maxTradesPerDay"] or at.time() >= flatten:
                        continue
                    notes["signals"] += 1
                    notes["bySetup"][setup_id] += 1
                    change = oi_change(s.value, direction, at)
                    if not oi_ok(direction, change):
                        notes["rejected"]["call OI check failed at entry"] += 1
                        continue
                    if atr.value is None:
                        notes["rejected"]["no 5-min ATR yet"] += 1
                        continue
                    otype = CALL if direction > 0 else PUT
                    by_strike, band = option_side(otype)
                    picked = db.atm_strike_at(by_strike, band, at)
                    if picked is None or not picked[1]["volume"]:
                        notes["rejected"]["ATM option did not trade in the entry minute"] += 1
                        continue
                    strike, entry_bar = picked
                    trade = open_trade(strategy, day, at, s, c, strike, entry_bar, expiry, lot_size,
                                       atr.value, s.oi_break, change, round(ema, 2), pivots)
                    trade.position.context["pivotCont"]["brokeAtMs"] = int(s.at.timestamp() * 1000)
                    if ledger is not None and not ledger.fits([], trade.position):
                        notes["rejected"]["not enough capital (ledger)"] += 1
                        ledger.skip()
                        continue
                    traded.add((direction, s.label))
                    armed[direction] = None
                    taken += 1
                    current = trade
                elif touch:
                    s.touched, s.touch_close = True, c
                elif s.touched:
                    s.touch_close = c if (c - s.touch_close) * direction < 0 else s.touch_close

        if current is not None:
            by_strike, band = option_side(current.position.option_type)
            obar = by_strike.get(current.position.strike, {}).get(minute)
            done = current.step(bar, obar, minute_band_state(band, minute, current.position.strike),
                                minute, flatten)
            if done is not None:
                closed.append(done)
                if ledger is not None:
                    ledger.close(done)
                current = None

    if current is not None:
        p = current.position
        done = current.close(p.last_price, p.last_at, "eod-flatten")
        closed.append(done)
        if ledger is not None:
            ledger.close(done)
    if log:
        for p in closed:
            log(f"{day}  {symbol} {p.option_type} {p.strike:g} {p.exit_reason} {p.profit:+,.0f}")
    return closed, notes
