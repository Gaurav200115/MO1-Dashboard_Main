"""NIFTY opening range breakout, lines at 40% of the range (2026-12-05). Backtest only.

As Gaurav specified it, in three range lengths, each its own rule (strategies._orb_40pct):
ORB15-40 = 09:15-09:29, ORB30 = 09:15-09:44, ORB45-40 = 09:15-09:59 - entries from the minute the
range ends. Everything below is the same for all three.

  1. The opening range is the high and low of NIFTY's 1-minute bars over the window.
  2. Buy line = range high + 40% of the range. Sell line = range low - 40% of the range.
  3. From the window's end, the first 1-minute candle that CLOSES above the buy line buys the ATM call; the
     first that closes below the sell line buys the ATM put. A wick through that closes back inside
     is not a break.
  4. Stop = the other side of the range, on NIFTY's price: the range low for a call, the range high
     for a put.
  5. One trade a day: the first break, nothing after it. NIFTY weekly options, 1 lot, the ATM strike
     at the break minute, filled at that minute's close.

Not in his rules, so the defaults here: no target - the trade runs to its stop or to the square-off
at 15:15; no entry cutoff other than the square-off. A day with a missing minute in the range is
skipped (the missing minute could be the high or the low).

Variants (2026-12-05, from the analysis of the ORB15-40 / ORB30 runs - shorts made all the money):
  - `params.sides = "short"`: shorts only. The day is still decided by its FIRST break; a day whose
    first break is above the buy line has no trade (it does not wait for a later break below).
  - `risk.breakevenAtR = 1`: once NIFTY has gone 1R in the trade's favour (R = the points from the
    entry to the stop), the stop moves to the entry level.
  - `risk.trailBehindR = 1`: from then on the stop follows NIFTY's best level 1R behind, never back.
Every trade records how far NIFTY went for it (bestPoints) and against it (worstPoints) before the
exit, so any other exit can be measured on the stored trades.

The minute is read as everywhere in this backtest: NIFTY's bar is tested for the stop on its
adverse extreme before the stop is moved on its favourable one; the option is sold at its close that
minute, or its last print if it did not trade; a contract that leaves the downloaded band closes at
its last price.
"""
from collections import defaultdict

from . import db
from .config import ist_time
from .fills import minute_band_state
from .gate import CLEAR, fill_price
from .orb import opening_range
from .position import Position, close_position

CALL, PUT = "CE", "PE"


def _notes():
    return {"signals": 0, "rejected": defaultdict(int), "skipped": defaultdict(int),
            "bySetup": defaultdict(int), "symbols": 0, "incomplete": 0}


def lines(high, low, pct):
    """(buy line, sell line): the range's high + pct of the range, its low - pct."""
    width = high - low
    return high + pct / 100 * width, low - pct / 100 * width


def find_break(bars, buy_line, sell_line, after, cutoff):
    """The first minute in [after, cutoff) to close beyond a line: (bar, "CE" | "PE") or None.
    A close exactly on a line has not broken it."""
    for bar in bars:
        t = bar["at"].time()
        if t < after:
            continue
        if t >= cutoff:
            return None
        if bar["close"] > buy_line:
            return bar, CALL
        if bar["close"] < sell_line:
            return bar, PUT
    return None


def moved_stop(entry_spot, stop_spot, direction, r, best, risk):
    """The NIFTY stop after NIFTY has gone `best` points our way: unchanged, or at the entry once
    best >= breakevenAtR x R, or trailBehindR x R behind the best once that has started. Never back."""
    be, trail = risk.get("breakevenAtR"), risk.get("trailBehindR")
    new = stop_spot
    if be is not None and best + 1e-9 >= be * r:
        new = entry_spot
        if trail is not None:
            new = entry_spot + direction * max(0.0, best - trail * r)
    return new if (new - stop_spot) * direction > 0 else stop_spot


def run_trade(position, spot_bars, by_strike, band, stop_spot, direction, flatten, risk=None, entry_spot=None):
    """Runs the position minute by minute to its stop (on NIFTY, moved per `risk`) or the square-off,
    recording NIFTY's best and worst points for the trade on the way."""
    risk = risk or {}
    entry_spot = position.context["spotAtEntry"] if entry_spot is None else entry_spot
    r = abs(entry_spot - stop_spot)
    best = worst = 0.0
    rng = position.context["openingRange"]

    def done(price, at, reason):
        rng["bestPoints"], rng["worstPoints"] = round(best, 2), round(worst, 2)
        rng["spotStopAtExit"] = round(stop_spot, 2)
        return close_position(position, price, at, reason)

    def reason():
        if (stop_spot - entry_spot) * direction > 1e-9:
            return "trail-stop"
        if abs(stop_spot - entry_spot) <= 1e-9:
            return "breakeven"
        return "stop"

    for bar in spot_bars:
        minute = bar["at"]
        if minute <= position.entry_at:
            continue
        obar = by_strike.get(position.strike, {}).get(minute)
        if obar is not None:
            position.last_price, position.last_at = obar["close"], minute
        if minute.time() >= flatten:
            return done(position.last_price, position.last_at, "eod-flatten")
        if obar is None and minute_band_state(band, minute, position.strike) == "outside":
            return done(position.last_price, position.last_at, "out-of-band")
        adverse = bar["low"] if direction > 0 else bar["high"]
        favourable = bar["high"] if direction > 0 else bar["low"]
        worst = max(worst, (entry_spot - adverse) * direction)
        if (adverse - stop_spot) * direction <= 0:
            return done(position.last_price, minute, reason())
        best = max(best, (favourable - entry_spot) * direction)
        new = moved_stop(entry_spot, stop_spot, direction, r, best, risk)
        if new != stop_spot:
            stop_spot = new
            position.step += 1
            position.ladder.append({"at": minute, "step": position.step, "stop": round(new, 2), "target": None,
                                    "locked": round((new - entry_spot) * direction, 2)})
    return done(position.last_price, position.last_at, "eod-flatten")


def replay_session(conn, day, strategy, log=None, ledger=None):
    """Replays one session. Returns (closed_positions, notes) - at most one position."""
    notes = _notes()
    params, risk = strategy["params"], strategy["risk"]
    symbol, setup = params["symbol"], strategy["setups"][0]

    bars = db.spot_bars(conn, day, [symbol]).get(symbol, [])
    if not bars:
        notes["skipped"][f"no {symbol} minute bars"] += 1
        return [], notes
    notes["symbols"] = 1
    if db.index_coverage(conn, day, symbol) < db.INDEX_SERIES_PER_DAY:
        notes["incomplete"] = 1

    range_end = ist_time(params["rangeEndIst"])
    opening = opening_range(bars, ist_time(params["rangeStartIst"]), range_end)
    if opening is None:
        notes["skipped"]["opening range incomplete"] += 1
        return [], notes
    high, low = opening
    buy_line, sell_line = lines(high, low, params["linePct"])
    flatten = ist_time(params["flattenIst"])

    hit = find_break(bars, buy_line, sell_line, range_end, flatten)
    if hit is None:
        notes["skipped"]["no close beyond either line before 15:15"] += 1
        return [], notes
    signal_bar, side = hit
    notes["signals"] += 1
    notes["bySetup"][setup] += 1
    # Shorts-only versions: the day is decided by its first break; above the buy line, no trade.
    if params.get("sides") == "short" and side == CALL:
        notes["skipped"]["first break was up - shorts only"] += 1
        return [], notes

    # One trade a day: the day is spent on the first break, priced or not.
    expiry = db.index_entry_expiry(conn, day, symbol)
    if expiry is None:
        notes["skipped"][f"no {symbol} option data for the day"] += 1
        return [], notes
    by_strike, band = db.option_day(conn, day, symbol, expiry, side)
    picked = db.atm_strike_at(by_strike, band, signal_bar["at"])
    if picked is None:
        notes["skipped"]["no at-the-money strike at the entry minute"] += 1
        return [], notes
    strike, entry_bar = picked
    if not entry_bar["volume"]:
        notes["rejected"]["contract did not trade in the entry minute"] += 1
        return [], notes
    lot_size = db.index_lot_size(conn, day, symbol, expiry)
    if not lot_size:
        notes["skipped"]["no lot size in the F&O bhavcopy"] += 1
        return [], notes

    direction = 1 if side == CALL else -1
    stop_spot = low if side == CALL else high
    spot = signal_bar["close"]
    entry = fill_price(entry_bar)
    risk_points = abs(spot - stop_spot)
    premium_r = round(risk["assumedDelta"] * risk_points, 4)
    position = Position(
        symbol=symbol, setup=setup, trading_date=day.isoformat(), strategy_id=strategy["id"],
        strategy_version=strategy["version"], option_type=side, expiry=expiry, strike=strike,
        qty=lot_size * risk["lots"], entry=entry, entry_at=signal_bar["at"],
        risk_per_unit=premium_r, risk_capped=False, stop=round(entry - premium_r, 2), target=entry,
        gate=CLEAR,
        context={
            "pivot": "ORH+40%" if side == CALL else "ORL-40%",
            "pivotValue": round(buy_line if side == CALL else sell_line, 2),
            "levelStrike": None,
            "levelKind": "resistance" if side == CALL else "support",
            "skew": None,
            "gapPct": None,
            "spotAtEntry": spot,
            "emaAtEntry": None,
            "retracement": None,
            "openingRange": {"high": high, "low": low, "width": round(high - low, 2),
                             "buyLine": round(buy_line, 2), "sellLine": round(sell_line, 2),
                             "spotStop": stop_spot, "riskPoints": round(risk_points, 2)},
        },
    )
    if ledger is not None and not ledger.fits([], position):
        notes["rejected"]["not enough capital (ledger)"] += 1
        ledger.skip()
        return [], notes

    closed = run_trade(position, bars, by_strike, band, stop_spot, direction, flatten, risk, spot)
    if ledger is not None:
        ledger.close(closed)
    if log:
        log(f"{day}  {symbol} {side} {strike:g} {closed.exit_reason} {closed.profit:+,.0f}")
    return [closed], notes
