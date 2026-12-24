"""The 1-hour swing replay: A-H1 / B-H1 / C-H1 (the ATM option) and A-H1EQ / B-H1EQ (the stock).

As Gaurav specified it on 2026-12-24 (strategies.py H1_* has the rule in one place):

  entry   the desk's A, B and C exactly as they run live (signals.evaluate_symbol, long v14 / short
          v10 params), fed one closed 1-HOUR candle at a time instead of one 1-minute candle, with
          the 55 EMA on 1-hour candles instead of the 21 EMA on 5-minute ones. Levels as the desk's:
          the previous session's pivots + OI, rebuilt every morning. Entries on any 1-hour close up to 15:14, one a stock
          a day, 3 open in the book, and never a second position in a stock already held.
  candles 09:15-10:14, 10:15-11:14, ... 14:15-15:14, then 15:15 to the close - the chart's 1-hour
          candles on NSE. A candle closes with its last minute (10:14); the entry is at that
          minute's close, the price the candle closed at. The EMA and the ATR handed to the rule
          include the candle just closed, as the chart shows them at its close.
  hold    up to 3 sessions, the entry day the first: out at 15:15 on the third (`time-exit`). An
          option is also out at 15:15 on its expiry day (`expiry`) - the archive holds only the
          nearest monthly, so there is nothing to roll into.
  stop    the stock's 1-hour ATR(14) / 2 under the entry, the ATR read at the entry candle's close.
          The option: those points straight off the premium (as ATR600U). The stock: off its price.
  ladder  at +1 ATR the stop goes to the entry; at +2 ATR to +1 ATR; at +3 to +2, and on. Read on
          each minute's high after the stop was tested on its low (a minute that does both is a
          stop at the old level), and a session that opens through the stop fills at its open -
          the overnight gap is real here, the price is not the stop.

The EMA and the ATR run on across sessions and across the whole run - seeded once per stock from the
sessions before it is first needed (4 x 55 candles, as the desk's seed takes 4 x its period), then
advanced minute by minute. A corporate action rescales both; a position held through one is closed
at its last price before the ex-date (`corporate-action`), since its prices change scale under it.

Positions open when the range ends are carried on past it, without new entries, to their own exit.
"""
import datetime as dt
import math
from collections import defaultdict

from . import charges, costs, db
from .config import IST, ist_time
from .gate import assess, contract_tick, fill_price, step_too_costly
from .ledger import Ledger
from .position import PREMIUM_FLOOR, Position, close_position
from .signals import Ema, evaluate_symbol, initial_state
from .strategies import is_stock, leg_of, option_type, setup_for_leg

SESSION_START = 9 * 60 + 15
# The desk's seed takes emaPeriod x 4 settled candles (runner.SEED_BAR_MULTIPLE).
SEED_BAR_MULTIPLE = 4
# Full 1-hour candles a session gives: 6 (09:15 to 15:14) plus the short 15:15 one, absent since the
# closing auction session (Aug 2026). 6 a session keeps the seed long enough in both eras.
SEED_BARS_PER_SESSION = 6
# Calendar days past the range end that open positions may run into (3 sessions + holidays).
CARRY_DAYS = 10


# ---------------- 1-hour candles ----------------

def hour_start(at, minutes=60):
    """The 1-hour candle a minute belongs to, counted from 09:15: 10:14 -> 09:15, 10:15 -> 10:15."""
    offset = at.hour * 60 + at.minute - SESSION_START
    start = SESSION_START + (offset // minutes) * minutes
    return at.replace(hour=start // 60, minute=start % 60, second=0, microsecond=0)


def is_last_minute(at, minutes=60):
    """Is this the candle's last minute (10:14 of 09:15-10:14)?"""
    return (at.hour * 60 + at.minute - SESSION_START + 1) % minutes == 0


class HourClock:
    """One stock's 1-hour candles, the 55 EMA of their closes and their ATR(14), across sessions.

    The ATR is the chart's (atr_stop.AtrClock): true range with the previous candle's close,
    Wilder-smoothed, seeded with the mean of the first 14 - so the first candle of a session
    carries the overnight gap.
    """

    def __init__(self, ema_period, atr_period, minutes=60):
        self.minutes = minutes
        self.ema = Ema(ema_period)
        self.atr_period = atr_period
        self.atr = None
        self.bars = 0
        self._first_tr = []
        self._prev_close = None
        self._bucket = None
        self._o = self._h = self._l = self._c = None

    # -- one candle --
    def _close(self):
        high, low, close = self._h, self._l, self._c
        if self._prev_close is None:
            tr = high - low
        else:
            tr = max(high - low, abs(high - self._prev_close), abs(low - self._prev_close))
        self._prev_close = close
        if self.atr is None:
            self._first_tr.append(tr)
            if len(self._first_tr) == self.atr_period:
                self.atr = sum(self._first_tr) / self.atr_period
        else:
            self.atr = (self.atr * (self.atr_period - 1) + tr) / self.atr_period
        self.ema.push(close)
        self.bars += 1
        bar = {"start": self._bucket, "open": self._o, "high": high, "low": low, "close": close,
               "ema": self.ema.value, "atr": self.atr}
        self._bucket = None
        return bar

    def push_minute(self, bar):
        """Advances by one 1-minute bar. Returns the candles that closed with it, oldest first:
        a candle whose last minute never printed closes late, when the next candle's first minute
        arrives; a candle closes on time with its own last minute."""
        closed = []
        start = hour_start(bar["at"], self.minutes)
        if self._bucket is not None and start != self._bucket:
            closed.append(self._close())
        if self._bucket is None:
            self._bucket, self._o, self._h, self._l = start, bar["open"], bar["high"], bar["low"]
        else:
            self._h, self._l = max(self._h, bar["high"]), min(self._l, bar["low"])
        self._c = bar["close"]
        if is_last_minute(bar["at"], self.minutes):
            closed.append(self._close())
        return closed

    def end_session(self):
        """Closes the session's last candle (15:15 to the close, or one cut short)."""
        return self._close() if self._bucket is not None else None

    def rescale(self, factor):
        """A corporate action: everything before it onto the new price scale."""
        if self.ema.value is not None:
            self.ema.value *= factor
        self.ema._seed = [c * factor for c in self.ema._seed]
        if self.atr is not None:
            self.atr *= factor
        self._first_tr = [t * factor for t in self._first_tr]
        if self._prev_close is not None:
            self._prev_close *= factor


def seed_clock(conn, day, symbol, params, risk, days_before):
    """A stock's clock, seeded from the sessions before `day` - prices on each session's own scale
    brought onto `day`'s by every corporate action between them."""
    clock = HourClock(params["emaPeriod"], risk["atrPeriod"], params["signalBarMinutes"])
    if not days_before:
        return clock
    by_day = db.spot_ohlc_full(conn, days_before, symbol)
    actions = db.corporate_actions(conn, [symbol], min(days_before), day).get(symbol, [])
    for d in sorted(by_day):
        factor = 1.0
        for ex_date, f in actions:
            if ex_date > d:
                factor *= f
        for bar in by_day[d]:
            clock.push_minute({"at": bar["at"], "open": bar["open"] * factor, "high": bar["high"] * factor,
                               "low": bar["low"] * factor, "close": bar["close"] * factor})
        clock.end_session()
    return clock


# ---------------- the exit ----------------

def arm(position, atr, risk):
    """Sets a just-opened position's stop and first rung from the ATR at its entry candle."""
    points = atr / risk["atrStopDivisor"]
    raw = position.entry - points
    floor = PREMIUM_FLOOR if position.option_type != "EQ" else 0.05
    position.risk_capped = raw <= floor
    position.stop = floor if position.risk_capped else raw
    position.risk_per_unit = points
    position.ladder_unit = atr * risk["ladderStepAtr"]
    position.target = position.entry + atr * risk["breakevenAtAtr"]
    position.context["h1Atr"] = {
        "atr": atr, "period": risk["atrPeriod"], "intervalMinutes": risk["atrIntervalMinutes"],
        "divisor": risk["atrStopDivisor"], "points": points, "rupees": points * position.qty,
        "breakevenAtAtr": risk["breakevenAtAtr"], "stepAtr": risk["ladderStepAtr"],
        "stop": position.stop, "target": position.target,
    }
    return position


def apply_bar(position, bar, at):
    """One minute of what the position holds (the option, or the stock): stop on the low first,
    then the ladder on the high."""
    if bar["low"] <= position.stop:
        reason = ("trail-stop" if position.stop > position.entry + 1e-9
                  else "breakeven" if abs(position.stop - position.entry) <= 1e-9 else "stop")
        return {"action": "exit", "price": min(bar["open"], position.stop), "reason": reason}

    h1 = position.context["h1Atr"]
    atr, be, step = h1["atr"], h1["breakevenAtAtr"], h1["stepAtr"]
    if atr <= 0:
        return {"action": "hold"}
    gained = bar["high"] - position.entry
    if gained + 1e-9 >= be * atr:
        # Rungs reached: 1 at +be ATR (stop to cost), then one more every `step` ATR.
        rungs = 1 + int(math.floor((gained - be * atr) / (step * atr) + 1e-9))
        new_stop = position.entry + (rungs - 1) * step * atr
        if new_stop > position.stop + 1e-9:
            position.stop = new_stop
            position.step = rungs + 1
            position.target = position.entry + (be + rungs * step) * atr if step else position.target
            position.ladder.append({"at": at, "step": position.step, "stop": new_stop,
                                    "target": position.target,
                                    "locked": (new_stop - position.entry) * position.qty})
            if rungs == 1 and "breakeven" not in position.context:
                position.context["breakeven"] = {"at": at, "atR": be}
    return {"action": "hold"}


# ---------------- positions ----------------

def _new_position(signal, strategy, price, qty, expiry, strike, opt, gate, day):
    return Position(
        symbol=signal.symbol, setup=signal.setup, trading_date=day.isoformat(),
        strategy_id=strategy["id"], strategy_version=strategy["version"],
        option_type=opt, expiry=expiry, strike=strike, qty=qty, entry=price, entry_at=signal.at,
        risk_per_unit=0.0, risk_capped=False, stop=0.0, target=0.0, gate=gate,
        context={
            "pivot": signal.level.pivot, "pivotValue": signal.level.pivot_value,
            "levelStrike": signal.level.strike, "levelKind": signal.level.kind,
            "skew": (None if signal.level.skew() == float("inf") else signal.level.skew()),
            "gapPct": signal.level.gap_pct, "spotAtEntry": signal.spot, "emaAtEntry": signal.ema,
            "retracement": signal.retracement, "adr": getattr(signal, "adr", None),
        })


def stock_shares(price, risk, lots=1):
    """Shares for one stock trade: the fixed rupees a trade (x lots when lots grow) / the price."""
    if not price or price <= 0:
        return 0
    return int((risk["cashPerTradeRupees"] * lots) // price)


def open_stock(signal, strategy, risk, price, atr, day, notes, lots=1):
    shares = stock_shares(price, risk, lots)
    if shares < 1:
        notes["rejected"]["price over the rupees a trade"] += 1
        return None
    position = _new_position(signal, strategy, price, shares, None, None, "EQ", "clear", day)
    position.context["cash"] = {"side": strategy["sides"][signal.setup], "product": risk["product"],
                                "leverage": 1, "entryValue": round(price * shares, 2),
                                "rupeesPerTrade": risk["cashPerTradeRupees"] * lots}
    position.context["tick"] = costs.TICK
    if lots != 1:
        position.context["lots"] = lots
    return arm(position, atr, risk)


def _hold_until(conn, day, sessions):
    """The session a position entered on `day` is out by: the `sessions`-th, counting `day`."""
    days = db.trading_days(conn, day, day + dt.timedelta(days=sessions * 3 + 10))
    return days[sessions - 1] if len(days) >= sessions else (days[-1] if days else day)


# ---------------- the run ----------------

class _Book:
    """Everything that lives across sessions in one run."""

    def __init__(self, strategies, setups, floors, ledger):
        self.strategies = strategies
        self.setups = setups
        self.floors = floors
        self.ledger = ledger
        self.params = strategies[0]["params"]
        self.risk = strategies[0]["risk"]
        self.stock = is_stock(strategies[0])
        self.clocks = {}
        self.clock_day = {}           # symbol -> the last session its clock ran through
        self.open = []
        self.closed = []
        self.notes = {"signals": 0, "rejected": defaultdict(int), "skipped": defaultdict(int),
                      "bySetup": defaultdict(int), "symbols": 0, "incomplete": 0}


def _close(book, position, price, at, reason):
    close_position(position, price, at, reason)
    book.closed.append(position)
    book.open = [p for p in book.open if p is not position]
    if book.ledger is not None:
        book.ledger.close(position)


def _seed_sessions(conn, day, need):
    """The `need` trading sessions before `day`, oldest first."""
    since = day - dt.timedelta(days=need * 2 + 30)
    days = [d for d in db.trading_days(conn, since, day) if d < day]
    return days[-need:]


def replay_day(conn, book, day, prev, entries_allowed, log=None):
    """One session of the swing book: hold, exit, enter."""
    params, risk, notes = book.params, book.risk, book.notes
    ledger = book.ledger
    cutoff = ist_time(params["entryCutoffIst"])
    flatten = ist_time(params["flattenIst"])
    max_open = params["maxOpenTrades"]

    # A corporate action overnight: the clocks onto the new scale; a held position closed at its
    # last price before it, since what it holds changed scale under it.
    tracked = sorted(set(book.clocks) | {p.symbol for p in book.open})
    if tracked:
        for symbol, actions in db.corporate_actions(conn, tracked, prev, day).items():
            factor = 1.0
            for _, f in actions:
                factor *= f
            if symbol in book.clocks:
                book.clocks[symbol].rescale(factor)
            for position in [p for p in book.open if p.symbol == symbol]:
                _close(book, position, position.last_price, position.last_at, "corporate-action")

    plans, universe = {}, []
    if entries_allowed:
        from .runner import _session_plans          # late: the runner imports this module
        universe = db.option_universe(conn, day)
        if not universe:
            notes["skipped"]["no option universe for the month"] += 1
        else:
            plans = _session_plans(conn, day, prev, book.strategies, universe)
    signal_symbols = sorted({s for by_symbol in plans.values() for s in by_symbol})
    notes["symbols"] = max(notes["symbols"], len(signal_symbols))
    held = {p.symbol for p in book.open}
    # Every stock of the month's list keeps its clock running, with or without a plan today, so a
    # stock with no major level on Tuesday still has Tuesday's candles in its EMA on Wednesday.
    need = sorted(set(universe) | set(signal_symbols) | held)
    if not need:
        return

    bars = db.spot_bars(conn, day, need)
    signal_symbols = [s for s in signal_symbols if bars.get(s)]

    # A clock that did not run through the previous session (a stock new to the list, or back on it
    # after a month off) is seeded afresh from the sessions before today; one that did runs on.
    stale = [s for s in need if bars.get(s) and book.clock_day.get(s) != prev]
    if stale:
        seed_days = _seed_sessions(conn, day, math.ceil(
            params["emaPeriod"] * SEED_BAR_MULTIPLE / SEED_BARS_PER_SESSION))
        for symbol in stale:
            book.clocks[symbol] = seed_clock(conn, day, symbol, params, risk, seed_days)
    for symbol in need:
        if bars.get(symbol):
            book.clock_day[symbol] = day

    states = {(st["id"], s): initial_state(plans[st["id"]][s])
              for st in book.strategies for s in signal_symbols if s in plans.get(st["id"], {})}
    bar_at = {s: {bar["at"]: bar for bar in bars.get(s, [])} for s in need}
    minutes = sorted({at for s in need for at in bar_at[s]})

    # Option minutes, per (symbol, expiry, side), read once a day when something needs them.
    option_cache, expiry_cache, gate_cache = {}, {}, {}

    def option_series(symbol, expiry, side):
        key = (symbol, expiry, side)
        if key not in option_cache:
            option_cache[key] = db.option_day(conn, day, symbol, expiry, side)
        return option_cache[key]

    taken = defaultdict(int)

    def last_day_of(position):
        return position.context["holdUntil"] == day.isoformat() or (
            position.expiry is not None and position.expiry == day)

    def step(position, minute):
        """One minute of a held position. True when it closed."""
        if minute <= position.entry_at:
            return False
        if minute.time() >= flatten and last_day_of(position):
            reason = ("expiry" if position.expiry is not None and position.expiry == day
                      and position.context["holdUntil"] != day.isoformat() else "time-exit")
            _close(book, position, position.last_price, position.last_at, reason)
            return True
        if position.option_type == "EQ":
            bar = bar_at.get(position.symbol, {}).get(minute)
        else:
            by_strike, band = option_series(position.symbol, position.expiry, position.option_type)
            bar = by_strike.get(position.strike, {}).get(minute)
            if bar is None:
                present = band.get(minute)
                if present is not None and not (present[0] <= position.strike <= present[1]):
                    _close(book, position, position.last_price, position.last_at, "out-of-band")
                    return True
        if bar is None:
            return False
        position.last_price, position.last_at = bar["close"], minute
        verdict = apply_bar(position, bar, minute)
        if verdict["action"] == "exit":
            _close(book, position, verdict["price"], minute, verdict["reason"])
            return True
        return False

    def fill_option(strategy, signal, plan, minute, atr, lots):
        side = option_type(strategy, signal.setup)
        if signal.symbol not in expiry_cache:
            expiry_cache[signal.symbol] = db.entry_expiry(conn, day, signal.symbol)
        expiry = expiry_cache[signal.symbol]
        if expiry is None:
            notes["skipped"]["no option data for the stock"] += 1
            return None
        by_strike, band = option_series(signal.symbol, expiry, side)
        if not by_strike:
            notes["skipped"]["no option data for the stock"] += 1
            return None
        picked = db.atm_strike_at(by_strike, band, minute)
        if picked is None:
            notes["skipped"]["no at-the-money strike at the entry minute"] += 1
            return None
        strike, entry_bar = picked
        key = (signal.symbol, side, strike)
        if key not in gate_cache:
            gate_cache[key] = (db.strike_day_stats(conn, prev, signal.symbol, expiry, strike, side),
                               db.chain_max_oi(conn, prev, signal.symbol, expiry, side),
                               db.liquidity_row(conn, day, signal.symbol))
        strike_stats, chain_max, liquidity = gate_cache[key]
        result = assess(entry_bar, strike_stats, chain_max, liquidity, plan.lot_size,
                        strategy["params"], book.floors)
        if not result.ok:
            notes["rejected"][result.reason or "illiquid"] += 1
            return None
        qty = plan.lot_size * risk["lots"] * lots
        tick = contract_tick(by_strike.get(strike, {}).values())
        step_cap = strategy["params"].get("maxStepCostOfRiskPct")
        stop_rupees = atr / risk["atrStopDivisor"] * qty
        if step_cap is not None and step_too_costly(tick, qty, stop_rupees, step_cap):
            notes["rejected"]["step-too-costly"] += 1
            return None
        position = _new_position(signal, strategy, fill_price(entry_bar), qty, expiry, strike, side,
                                 result.mark, day)
        position.context["tick"] = tick
        if lots != 1:
            position.context["lots"] = lots
        return arm(position, atr, risk)

    def take(strategy, symbol, state, signal, minute, atr):
        sid = strategy["id"]
        if len(book.open) >= max_open:
            notes["rejected"]["book full"] += 1
            return
        if any(p.symbol == symbol for p in book.open):
            notes["rejected"]["already holding the stock"] += 1
            return
        day_cap = strategy["params"]["maxTradesPerDay"]
        if day_cap is not None and taken[sid] >= day_cap:
            notes["rejected"]["daily cap"] += 1
            return
        if atr is None or atr <= 0:
            notes["rejected"]["no 1-hour ATR yet"] += 1
            return
        lots = ledger.lots_now() if ledger is not None else 1
        if book.stock:
            position = open_stock(signal, strategy, risk, signal.spot, atr, day, notes, lots)
        else:
            position = fill_option(strategy, signal, plans[sid][symbol], minute, atr, lots)
        if position is None:
            return
        if ledger is not None and not ledger.fits(book.open, position):
            notes["rejected"]["not enough capital (ledger)"] += 1
            ledger.skip()
            return
        position.context["holdUntil"] = _hold_until(conn, day, params["holdSessions"]).isoformat()
        state.trades_today += 1
        taken[sid] += 1
        book.open.append(position)

    for minute in minutes:
        # The held book first: a stop this minute frees its slot and its money for this minute.
        for position in list(book.open):
            step(position, minute)

        closed_now = {}
        for symbol in need:
            bar = bar_at[symbol].get(minute)
            if bar is not None and symbol in book.clocks:
                done = book.clocks[symbol].push_minute(bar)
                if done:
                    closed_now[symbol] = done

        entries_open = minute.time() < cutoff
        for strategy in book.strategies:
            sid = strategy["id"]
            allowed = {leg_of(strategy, s) for s in (book.setups.get(sid) or strategy["setups"])}
            for symbol in signal_symbols:
                state = states.get((sid, symbol))
                if state is None or symbol not in closed_now:
                    continue
                for candle in closed_now[symbol]:
                    signal = evaluate_symbol(plans[sid][symbol], state, strategy["params"], candle["close"],
                                             candle["ema"], candle["close"], minute, entries_open, allowed,
                                             low=candle["low"], high=candle["high"])
                    if signal is None:
                        continue
                    signal.setup = setup_for_leg(strategy, signal.setup)
                    notes["signals"] += 1
                    notes["bySetup"][signal.setup] += 1
                    take(strategy, symbol, state, signal, minute, candle["atr"])

    # The session's last candle, and the time and expiry exits of a session whose bars stop before
    # 15:15 (the closing auction era ends the equity minutes at 15:14).
    for symbol in need:
        if symbol in book.clocks:
            book.clocks[symbol].end_session()
    for position in list(book.open):
        if last_day_of(position):
            reason = ("expiry" if position.expiry is not None and position.expiry == day
                      and position.context["holdUntil"] != day.isoformat() else "time-exit")
            _close(book, position, position.last_price, position.last_at, reason)

    if log:
        log(f"{day}  {len(signal_symbols)} stocks, {len(book.open)} held overnight")


def run_range(conn, strategies, setups, start, end, floors, log=None, on_progress=None, capital=None,
              lot_step=None, fixed_capital=False):
    """Replays [start, end] for one 1-hour swing book. Returns (positions, notes, ledger)."""
    ledger = Ledger(capital, lot_step, fixed_capital) if capital else None
    book = _Book(strategies, setups, floors, ledger)
    days = db.trading_days(conn, start, end + dt.timedelta(days=CARRY_DAYS))
    in_range = [d for d in days if d <= end]
    if not in_range:
        raise SystemExit(f"no trading days between {start} and {end}")

    for i, day in enumerate(days, 1):
        entries = day <= end
        if not entries and not book.open:
            break
        prev = db.previous_trading_day(conn, day)
        if prev is None:
            continue
        if ledger is not None:
            ledger.start_day(day)
        replay_day(conn, book, day, prev, entries, log=log)
        if ledger is not None:
            ledger.end_day()
        if on_progress and entries and i % _progress_every() == 0:
            on_progress(i, len(in_range), day)

    # The end of the data: anything still held is closed on its last price.
    for position in list(book.open):
        _close(book, position, position.last_price, position.last_at, "eod-flatten")
    return book.closed, book.notes, ledger, len(in_range)


def _progress_every():
    from .config import S
    return S.PROGRESS_EVERY
