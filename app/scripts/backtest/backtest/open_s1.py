"""Opened below P, 1-minute close below S1 -> ATM put (2026-12-10, Gaurav's rule). Backtest only.

Two versions, identical except for the last entry minute (strategies._open_s1):
S1-0930 takes entries until 09:30, S1-0945 until 09:45. Each is run on its own.

  1. Levels: the stock's daily Fibonacci pivots from the previous session's high, low and official
     close (cm_bhavcopy, corporate-action adjusted) - P and S1 only. No option-OI confirmation: the
     plain pivots, as he set it.
  2. The stock must OPEN below P and above S1 - the open of its 09:15 1-minute bar. A stock that
     opens at or above P, or at or below S1 (a gap under S1), does not trade that day (his answer).
  3. Entry: the first 1-minute candle from 09:16 on that CLOSES below S1, if that candle starts
     before the cutoff (09:30 / 09:45 - the 09:29 / 09:44 candle is the last one). The 09:15 candle
     never enters: if it closes below S1, the rule waits for a 09:16-or-later close below S1 (v2,
     his answer). The ATM put of the stock, 1 lot, at that minute's close - the same fill every
     other stock rule here uses.
  4. One trade a stock a day: the first close below S1 from 09:16 spends the stock, taken or turned away.
  5. Stop = Rs 600 a lot under the fill, in premium (600 / qty points). Then 1:1 trailing, no
     fixed target: at +600 the stop moves to cost, at +1,200 to +600, at +1,800 to +1,200, and so on
     every +600 (his answer "SL 600, 1:1 trail"). Running trades keep trailing after the cutoff.
     v2: no trade loses more than Rs 600 a lot, INCLUDING the run's spread ticks (his answer) - a
     minute that gaps through the stop, the spread, or a square-off/out-of-band exit can push the
     booked loss past 600; it is then booked at exactly -600 a lot (context.lossCapped records the
     price it would have had). Charges are separate, as on every rule.
  6. No limit on trades open at once (his answer); only the run's capital ledger, when it has one,
     can turn a signal away.

From the rest of the stock backtest, unchanged (not in his rules): the month's archived option
universe (top 100 by liquidity), the nearest monthly expiry, the archive's pre-trade gate (contract
traded that minute, strike OI share, liquidity floors), the run's spread / step-cost option, the
capital ledger and its growing lots, the 15:15 square-off, and the minute read - the stop is tested
on the option's low before the ladder on its high; a contract that leaves the downloaded band closes
at its last price.
"""
from collections import defaultdict

from . import costs, db
from .config import ist_time
from .fills import step_position
from .gate import assess, contract_tick, fill_price, step_too_costly
from .ledger import scale_risk
from .levels import fib_pivots
from .position import Position, apply_bar, close_position, size_trade

PUT = "PE"


def _notes():
    return {"signals": 0, "rejected": defaultdict(int), "skipped": defaultdict(int),
            "bySetup": defaultdict(int), "symbols": 0, "incomplete": 0}


def find_signal(bars, p, s1, cutoff, first=None):
    """The day's entry candle, or (None, why).

    `bars` is one stock's 1-minute bars for the day, oldest first. The day's open is the 09:15
    bar's open; without that bar the open is unknown and the stock is skipped. Returns the first
    bar that closes below S1, starts at or after `first` (09:16) and before `cutoff`; a close
    exactly on S1 has not closed below. A close below S1 before `first` is ignored, not a skip.
    """
    if not bars or bars[0]["at"].time() != ist_time("09:15"):
        return None, "no 09:15 bar - open unknown"
    day_open = bars[0]["open"]
    if day_open >= p:
        return None, "opened at or above P"
    if day_open <= s1:
        return None, "opened at or below S1"
    for bar in bars:
        if bar["at"].time() >= cutoff:
            return None, "no 1-min close below S1 before the cutoff"
        if first is not None and bar["at"].time() < first:
            continue
        if bar["close"] < s1:
            return bar, None
    return None, "no 1-min close below S1 before the cutoff"


def apply_ladder(position, bar, risk, at):
    """position.apply_bar, marking the minute the 1:1 ladder first put the stop at cost, so a
    trade stopped there is reported as "breakeven" rather than as a stop."""
    verdict = apply_bar(position, bar, risk, at)
    if (verdict["action"] == "hold" and "breakeven" not in position.context
            and abs(position.stop - position.entry) < 1e-9):
        position.context["breakeven"] = {"at": at, "atR": 1}
    return verdict


def cap_loss(position, rupees):
    """Books a closed trade's loss at no more than `rupees` (Rs 600 a lot), spread included: the
    exit price is raised to entry - rupees / qty when it would lose more. Returns the position."""
    if position.profit is not None and position.profit < -rupees - 1e-9:
        position.context["lossCapped"] = {"exitPrice": position.exit_price,
                                          "profit": round(position.profit, 2)}
        position.exit_price = position.entry - rupees / position.qty
    return position


def _open(conn, day, prev, strategy, symbol, signal_bar, levels, lot_size, floors,
          option_cache, notes, lots):
    """The ATM put at the signal minute, through the gate - or None, with the reason counted."""
    params, setup = strategy["params"], strategy["setups"][0]
    if symbol not in option_cache:
        expiry = db.entry_expiry(conn, day, symbol)
        option_cache[symbol] = ((None, {}, {}) if expiry is None
                                else (expiry,) + db.option_day(conn, day, symbol, expiry, PUT))
    expiry, by_strike, band = option_cache[symbol]
    if expiry is None or not by_strike:
        notes["skipped"]["no option data for the stock"] += 1
        return None
    minute = signal_bar["at"]
    picked = db.atm_strike_at(by_strike, band, minute)
    if picked is None:
        notes["skipped"]["no at-the-money strike at the entry minute"] += 1
        return None
    strike, entry_bar = picked

    result = assess(entry_bar,
                    db.strike_day_stats(conn, prev, symbol, expiry, strike, PUT),
                    db.chain_max_oi(conn, prev, symbol, expiry, PUT),
                    db.liquidity_row(conn, day, symbol),
                    lot_size, params, floors)
    if not result.ok:
        notes["rejected"][result.reason or "illiquid"] += 1
        return None

    risk = scale_risk(strategy["risk"], lots)
    tick = contract_tick(by_strike.get(strike, {}).values())
    # A run with a spread applies the desk's step-cost gate to every option rule (costs.py).
    if costs.realistic() and step_too_costly(tick, lot_size * risk["lots"], risk["rupeesPerTrade"],
                                             costs.STEP_CAP_PCT):
        notes["rejected"]["step-too-costly"] += 1
        return None

    entry = fill_price(entry_bar)
    sizing = size_trade(entry, lot_size, risk)
    position = Position(
        symbol=symbol, setup=setup, trading_date=day.isoformat(), strategy_id=strategy["id"],
        strategy_version=strategy["version"], option_type=PUT, expiry=expiry, strike=strike,
        qty=sizing.qty, entry=entry, entry_at=minute, risk_per_unit=sizing.risk_per_unit,
        risk_capped=sizing.risk_capped, stop=sizing.stop, target=sizing.target, gate=result.mark,
        context={
            "pivot": "S1",
            "pivotValue": round(levels["S1"], 2),
            "levelStrike": None,
            "levelKind": "support",
            "skew": None,
            "gapPct": None,
            "spotAtEntry": signal_bar["close"],
            "emaAtEntry": None,
            "retracement": None,
            "openS1": {"open": levels["open"], "P": round(levels["P"], 2), "S1": round(levels["S1"], 2),
                       "signalClose": signal_bar["close"], "cutoff": params["entryCutoffIst"]},
        },
    )
    if lots != 1:
        position.context["lots"] = lots
    if costs.realistic():
        position.context["tick"] = tick
    return position


def replay_session(conn, day, strategy, floors, log=None, ledger=None):
    """Replays one session across the month's stock universe. Returns (closed_positions, notes)."""
    notes = _notes()
    params, risk = strategy["params"], strategy["risk"]
    setup = strategy["setups"][0]

    prev = db.previous_trading_day(conn, day)
    if prev is None:
        return [], notes
    universe = db.option_universe(conn, day)
    if not universe:
        notes["skipped"]["no option universe for the month"] += 1
        return [], notes

    meta = db.lot_sizes(conn, universe)
    factors = db.adjust_factors(conn, universe, prev, day)
    ohlc = db.session_ohlc(conn, prev, universe)
    pivots = {}
    for symbol, (high, low, close) in ohlc.items():
        if not (meta.get(symbol) or {}).get("lot_size"):
            continue
        # Prices before an ex-date are on the old scale (runner._session_plans does the same).
        factor = factors.get(symbol, 1.0)
        piv = fib_pivots(high * factor, low * factor, close * factor)
        if piv is not None:
            pivots[symbol] = piv
    symbols = sorted(pivots)
    bars = db.spot_bars(conn, day, symbols)
    symbols = [s for s in symbols if bars.get(s)]
    notes["symbols"] = len(symbols)
    if not symbols:
        return [], notes
    coverage = db.option_coverage(conn, day, symbols)
    notes["incomplete"] = sum(1 for s in symbols if coverage.get(s, 0) < db.OPTION_SERIES_PER_DAY)

    # Each stock's entry candle is known from its own prices alone, so it is found up front;
    # whether it becomes a trade is decided minute by minute below, with the ledger as it stands.
    cutoff = ist_time(params["entryCutoffIst"])
    first = ist_time(params["firstEntryIst"])
    signals = defaultdict(list)                      # minute -> [(symbol, bar, levels)]
    for symbol in symbols:
        piv = pivots[symbol]
        bar, why = find_signal(bars[symbol], piv["P"], piv["S1"], cutoff, first)
        if bar is None:
            notes["skipped"][f"stock-days {why}"] += 1
            continue
        signals[bar["at"]].append((symbol, bar, {"open": bars[symbol][0]["open"], **piv}))

    flatten = ist_time(params["flattenIst"])
    minutes = sorted({b["at"] for s in symbols for b in bars[s]})
    option_cache = {}
    open_positions, closed = [], []

    def max_loss(position):
        return risk["maxLossRupees"] * position.context.get("lots", 1)

    def step(position, minute):
        _, by_strike, band = option_cache[position.symbol]
        done = step_position(position, by_strike, band, minute, flatten,
                             scale_risk(risk, position.context.get("lots", 1)), apply_ladder)
        return None if done is None else cap_loss(done, max_loss(position))

    for minute in minutes:
        # The open book first: a trade closing this minute frees its money for this minute's signals.
        still_open = []
        for position in open_positions:
            done = step(position, minute)
            if done is None:
                still_open.append(position)
                continue
            closed.append(done)
            if ledger is not None:
                ledger.close(done)
        open_positions = still_open

        for symbol, bar, levels in sorted(signals.get(minute, ()), key=lambda x: x[0]):
            notes["signals"] += 1
            notes["bySetup"][setup] += 1
            lots = ledger.lots_now() if ledger is not None else 1
            position = _open(conn, day, prev, strategy, symbol, bar, levels,
                             meta[symbol]["lot_size"], floors, option_cache, notes, lots)
            if position is None:
                continue
            if ledger is not None and not ledger.fits(open_positions, position):
                notes["rejected"]["not enough capital (ledger)"] += 1
                ledger.skip()
                continue
            open_positions.append(position)

    # Anything still open at the end of the data is flattened on its last price.
    for position in open_positions:
        close_position(position, position.last_price, position.last_at, "eod-flatten")
        cap_loss(position, max_loss(position))
        closed.append(position)
        if ledger is not None:
            ledger.close(position)

    if log:
        log(f"{day}  {len(symbols)} stocks, {notes['signals']} signals, {len(closed)} trades")
    return closed, notes
