"""One run: replay a date range, session by session, and collect the trades.

The shape of a session mirrors the live desk's day. The overnight scan builds
each stock's levels from the previous session. The morning seeds a 21 EMA from
the last 84 settled 5-minute bars. Then the session runs forward one minute at a
time, and on every minute the open book is managed *before* new signals are
considered - because the desk's three-position cap is shared across every
running strategy, and a signal at 11:04 can only be taken if something has
closed by 11:04.

Two deliberate departures from DATA/BACKTEST-PLAN.md, both to avoid look-ahead:

  - The gate's open-interest and contracts-traded figures are read from the
    **previous** session's F&O bhavcopy, not the session being traded. The live
    gate takes them from the overnight scan, which is the previous session; and
    a day's own end-of-day numbers are not knowable at 10am. Reading them would
    let the replay dodge contracts that turned out to be thin that day, which
    the live desk could not do.
  - A run names a *set* of strategies rather than one. The three-position cap is
    desk-wide, so replaying the long rule alone and giving it all three slots
    reports a rule that had more room than it really had. Running both together
    is what the desk did.
"""
import copy
import datetime as dt
import hashlib
import json
import math
from collections import defaultdict

from . import (atr_stop, cash, charges, costs, db, oi_levels, open_s1, orb, orb30, pivot_continuation, pullback_stop,
               relvol, voltrail, what_if)
from .adr import adr_pct
from .ledger import ACCOUNT_MULTIPLE, Ledger, scale_risk, scale_strategy
from .config import S, ist_time
from .fills import step_position
from .gate import CLEAR, assess, contract_tick, fill_price, step_too_costly
from .levels import chain_window, plan_for_stock
from .position import close_position, open_position
from .signals import Ema, evaluate_symbol, initial_state, rearm
from .strategies import (NIFTY_ORB_15M, SETUPS, STRATEGIES, leg_of, option_type, risk_of, selection,
                         setup_for_leg)

# bars.ts: the seed takes the last emaPeriod * 4 settled bars.
SEED_BAR_MULTIPLE = 4


def bucket_start(at, interval_minutes):
    """bars.ts bucketStart. IST is a whole number of 5-minute steps off UTC, so
    5-minute buckets land on :00, :05, :10 in IST as well."""
    minutes = at.hour * 60 + at.minute
    floored = (minutes // interval_minutes) * interval_minutes
    return at.replace(hour=floored // 60, minute=floored % 60, second=0, microsecond=0)


def fold_bars(bars, interval_minutes):
    """1-minute bars into closed interval bars. Returns [(bucket_start, close)].

    A bucket that saw no trades is not a bar - Kite omits those and so does
    this, for the same reason: an illiquid stock that stops ticking would
    otherwise hold its bar open and freeze its EMA.
    """
    out = []
    current, close = None, None
    for bar in bars:
        start = bucket_start(bar["at"], interval_minutes)
        if current is not None and start != current:
            out.append((current, close))
        current, close = start, bar["close"]
    if current is not None:
        out.append((current, close))
    return out


class SymbolClock:
    """One stock's 5-minute bars and EMA for one session.

    Seeded from previous sessions, then advanced by the day's own minutes. The
    EMA handed to the rule is always the one from the last *closed* bar -
    folding a bar that is still forming would put a provisional value into the
    EMA that the next minute silently changes.
    """

    def __init__(self, period, interval_minutes, seed_closes):
        self.interval = interval_minutes
        self.ema = Ema(period)
        self.ema.seed_from(seed_closes)
        self.last_bar_close = seed_closes[-1] if seed_closes else None
        self._bucket = None
        self._close = None

    @property
    def value(self):
        return self.ema.value

    def push_minute(self, bar):
        """Advances by one 1-minute bar, closing the previous bucket if it ended."""
        start = bucket_start(bar["at"], self.interval)
        if self._bucket is not None and start != self._bucket:
            self.ema.push(self._close)
            self.last_bar_close = self._close
        self._bucket, self._close = start, bar["close"]


def _session_plans(conn, day, prev, strategies, universe):
    """Each stock's levels for `day`, built from `prev` exactly as the overnight scan does."""
    meta = db.lot_sizes(conn, universe)
    factors = db.adjust_factors(conn, universe, prev, day)
    ohlc = db.session_ohlc(conn, prev, universe)

    plans = defaultdict(dict)        # strategy id -> symbol -> plan
    chains = {}
    for symbol, (high, low, close) in ohlc.items():
        info = meta.get(symbol)
        if not info or not info.get("lot_size"):
            continue

        # Prices before an ex-date are on the old scale. Left unadjusted, the
        # pivots would land far from where the stock now trades and every level
        # derived from them would be wrong.
        factor = factors.get(symbol, 1.0)
        high, low, close = high * factor, low * factor, close * factor

        expiry = db.levels_expiry(conn, prev, symbol)
        if expiry is None:
            continue
        raw = db.option_chain(conn, prev, symbol, expiry)
        chain = chain_window(raw, close)
        if not chain:
            continue
        chains[symbol] = chain

        for strategy in strategies:
            plan = plan_for_stock(symbol, (high, low, close), chain,
                                  info["lot_size"], info.get("strike_step"),
                                  strategy["params"])
            if plan is not None:
                plans[strategy["id"]][symbol] = plan

    # The ADR variant's band, set once per stock before the open from the 14
    # sessions ending on `prev`. Only that variant's plans carry it.
    for strategy in strategies:
        params = strategy["params"]
        if params.get("entryBasis") != "adr" or not plans[strategy["id"]]:
            continue
        history = db.daily_history(conn, prev, list(plans[strategy["id"]]), params["adrPeriod"])
        for symbol, plan in plans[strategy["id"]].items():
            plan.adr_pct = adr_pct(history.get(symbol, []), params["adrPeriod"])
    return plans


def _index_plans(conn, day, prev, strategies, symbol):
    """The NIFTY legs' levels for `day`: the same overnight scan as a stock's, on the index.

    High and low of `prev` come from the index's own 1-minute bars (an index is
    not in the equity bhavcopy); the close is NSE's official close, read off the
    index option rows of the F&O bhavcopy, falling back to the last 1-minute
    close before that column exists (2024-07-08). The option chain is the index
    options' (OPTIDX), nearest expiry strictly after `prev` - the weekly - and
    the ADR is NIFTY's own over the 14 sessions ending on `prev`.
    """
    plans = defaultdict(dict)
    period = max(st["params"].get("adrPeriod", 1) for st in strategies)
    daily = db.index_daily(conn, prev, symbol, period)
    if not daily or daily[-1][0] != prev:
        return plans
    _, high, low, last = daily[-1]
    close = db.index_close(conn, prev, symbol) or last

    expiry = db.levels_expiry(conn, prev, symbol, "OPTIDX")
    if expiry is None:
        return plans
    chain = chain_window(db.option_chain(conn, prev, symbol, expiry, "OPTIDX"), close)
    lot = db.index_lot_size(conn, prev, symbol, expiry)
    if not chain or not lot:
        return plans

    for strategy in strategies:
        params = strategy["params"]
        plan = plan_for_stock(symbol, (high, low, close), chain, lot, None, params)
        if plan is None:
            continue
        if params.get("entryBasis") == "adr":
            plan.adr_pct = adr_pct(daily, params["adrPeriod"])
        plans[strategy["id"]][symbol] = plan
    return plans


def _seed_days(conn, prev):
    """The sessions the morning seeds read: `prev` and the two before it."""
    days = []
    d = prev
    # A session is 375 minutes = 75 five-minute bars, so 84 bars reaches into the
    # session before last. Three gives room for a short or missing day.
    for _ in range(3):
        if d is None:
            break
        days.append(d)
        d = db.previous_trading_day(conn, d)
    return days


def _seed_atr(conn, day, prev, symbols, period, interval):
    """{symbol: AtrClock} seeded from the same three sessions as the EMA."""
    days = _seed_days(conn, prev)
    factors = db.adjust_factors(conn, symbols, min(days), day) if days else {}
    out = {}
    for symbol in symbols:
        by_day = db.spot_ohlc(conn, days, symbol) if days else {}
        factor = factors.get(symbol, 1.0)
        bars = []
        for d in sorted(by_day):
            bars.extend((start, h * factor, l * factor, c * factor)
                        for start, h, l, c in atr_stop.fold_ohlc(by_day[d], interval))
        out[symbol] = atr_stop.AtrClock(period, interval, bars)
    return out


def _seed_closes(conn, day, prev, symbols, period, interval):
    """{symbol: [closes]} - the last period*4 settled interval bars before `day`."""
    need = period * SEED_BAR_MULTIPLE
    days = _seed_days(conn, prev)
    if not days:
        return {}

    factors = db.adjust_factors(conn, symbols, min(days), day)
    out = {}
    for symbol in symbols:
        by_day = db.spot_closes(conn, days, symbol)
        bars = []
        for d in sorted(by_day):
            bars.extend(fold_bars(by_day[d], interval))
        factor = factors.get(symbol, 1.0)
        out[symbol] = [close * factor for _, close in bars[-need:]]
    return out


def replay_session(conn, day, strategies, floors, log=None, setups=None, ledger=None, only_symbols=None):
    """Replays one session. Returns (closed_positions, notes).

    `setups` limits which legs may fire, as {strategy id: {setup ids}}. Left out,
    every leg of every strategy passed runs - which is what the live desk does.
    Narrowing it is how a run replays setup A on its own: the state machine still
    tracks all three phases, because a break that happened while a leg was not
    selected is still a break, but only the selected legs can produce a trade.

    The NIFTY opening-range rule is a different instrument on its own book and
    has a replay of its own; `selection` guarantees it never arrives mixed in.
    """
    if strategies[0]["id"] == NIFTY_ORB_15M["id"]:
        return orb.replay_session(conn, day, strategies[0], log=log)
    # The NIFTY OI-reversal rule (oi_levels.py): its own replay too, books its trades in the
    # ledger itself as they close.
    if strategies[0].get("replay") == "oi-levels":
        return oi_levels.replay_session(conn, day, strategies[0], log=log, ledger=ledger)
    # The NIFTY pivot-continuation rule (pivot_continuation.py): likewise its own replay.
    if strategies[0].get("replay") == "pivot-cont":
        return pivot_continuation.replay_session(conn, day, strategies[0], log=log, ledger=ledger)
    # The NIFTY 30-minute opening range at 40% (orb30.py): its own replay too.
    if strategies[0].get("replay") == "orb30":
        return orb30.replay_session(conn, day, strategies[0], log=log, ledger=ledger)
    # Opened below P, 1-min close below S1 (open_s1.py): stocks, its own replay too.
    if strategies[0].get("replay") == "open-s1":
        return open_s1.replay_session(conn, day, strategies[0], floors, log=log, ledger=ledger)

    notes = {"signals": 0, "rejected": defaultdict(int), "skipped": defaultdict(int),
             "bySetup": defaultdict(int), "symbols": 0, "incomplete": 0}

    prev = db.previous_trading_day(conn, day)
    if prev is None:
        return [], notes

    # The NIFTY legs trade one instrument, the index's weekly options, instead of
    # the month's stock universe. Everything after the plans is the same replay.
    index = strategies[0]["params"].get("instrument")
    if index:
        coverage = {index: db.index_coverage(conn, day, index)}
        full = db.INDEX_SERIES_PER_DAY
        # -NATR2 / -NATR1 / -NLVL2 / -NLVL1: no entries on the weekly expiry day.
        # Nothing is held overnight, so a day without entries is a day without trades.
        if any(st["params"].get("skipExpiryDay") for st in strategies) \
                and db.index_entry_expiry(conn, day, index) == day:
            notes["skipped"]["weekly expiry day - no entries"] += 1
            return [], notes
        plans = _index_plans(conn, day, prev, strategies, index)
    else:
        universe = db.option_universe(conn, day)
        if not universe:
            notes["skipped"]["no option universe for the month"] += 1
            return [], notes
        coverage = db.option_coverage(conn, day, universe)
        full = db.OPTION_SERIES_PER_DAY
        plans = _session_plans(conn, day, prev, strategies, universe)
    symbols = sorted({s for by_symbol in plans.values() for s in by_symbol})
    # The day check (daycheck.py): only the stocks the desk traded that day.
    if only_symbols is not None:
        symbols = [s for s in symbols if s in set(only_symbols)]
    notes["symbols"] = len(symbols)
    if not symbols:
        return [], notes

    notes["incomplete"] = sum(1 for s in symbols
                              if coverage.get(s, 0) < full)

    # A stock without 14 sessions of history has no ADR, so its retrace legs
    # cannot arm under the ADR rule. Counted, not hidden.
    for strategy in strategies:
        if strategy["params"].get("entryBasis") == "adr":
            missing = sum(1 for plan in plans[strategy["id"]].values() if plan.adr_pct is None)
            if missing:
                notes["skipped"]["no 14-session ADR - retrace legs could not arm"] += missing

    period = strategies[0]["params"]["emaPeriod"]
    interval = strategies[0]["params"]["emaIntervalMinutes"]
    seeds = _seed_closes(conn, day, prev, symbols, period, interval)

    bars = db.spot_bars(conn, day, symbols)
    symbols = [s for s in symbols if bars.get(s)]
    if not symbols:
        return [], notes

    clocks = {s: SymbolClock(period, interval, seeds.get(s, [])) for s in symbols}
    # ATR-stop variant only: each stock's 5-minute ATR, read at the entry minute.
    atr_spec = atr_stop.in_run(strategies)
    atrs = _seed_atr(conn, day, prev, symbols, *atr_spec) if atr_spec else {}
    # -RV / -RVX / -RVR: relative volume at the signal minute (relvol.py). One book a run, so one spec.
    rv_spec = next((st["params"]["relVol"] for st in strategies if st["params"].get("relVol")), None)
    relvols = relvol.RelVol(conn, day, rv_spec["sessions"]) if rv_spec else None
    # -RVR: high-volume trades stopped out, waiting for the stock to come back past their entry.
    # [{"strategy", "symbol", "state", "signal", "spot", "sign", "after", "until", "of"}]
    reentries = []
    # -RVR: positions that may come back once, {id(position): {"strategy", "symbol", "state", "signal", "side"}}
    may_return = {}
    # -BB5 / -BB15: the Bollinger middle band (a 21 EMA here, as Gaurav set it) on its own
    # timeframe, one clock per stock, seeded like the EMA. {interval: {symbol: SymbolClock}}.
    bands = {}
    for st in strategies:
        bb = st["params"].get("bollinger")
        if bb and bb["intervalMinutes"] not in bands:
            band_seeds = _seed_closes(conn, day, prev, symbols, bb["period"], bb["intervalMinutes"])
            bands[bb["intervalMinutes"]] = {s: SymbolClock(bb["period"], bb["intervalMinutes"],
                                                           band_seeds.get(s, [])) for s in symbols}
    # Signals waiting for the middle band to be crossed: [(strategy, symbol, state, signal, expires)].
    pending = []
    states = {(st["id"], s): initial_state(plans[st["id"]][s])
              for st in strategies for s in symbols if s in plans[st["id"]]}

    minutes = sorted({bar["at"] for s in symbols for bar in bars[s]})
    bar_at = {s: {bar["at"]: bar for bar in bars[s]} for s in symbols}

    # Option data is read once per (symbol, side) and only when a signal needs it.
    option_cache = {}
    expiry_cache = {}
    gate_cache = {}

    def option_data(symbol, side):
        key = (symbol, side)
        if key not in option_cache:
            if symbol not in expiry_cache:
                # An index's weekly: the expiry archived for that day, which on
                # expiry day is the contract expiring that day (0 days to expiry).
                expiry_cache[symbol] = (db.index_entry_expiry(conn, day, symbol) if index
                                        else db.entry_expiry(conn, day, symbol))
            expiry = expiry_cache[symbol]
            option_cache[key] = ((None, None, None) if expiry is None
                                 else (expiry,) + db.option_day(conn, day, symbol, expiry, side))
        return option_cache[key]

    cutoff = ist_time(strategies[0]["params"]["entryCutoffIst"])
    flatten = ist_time(strategies[0]["params"]["flattenIst"])
    max_open = max(st["params"]["maxOpenTrades"] for st in strategies)

    open_positions = []
    closed = []
    taken = defaultdict(int)
    # Every trade replayed again under the live exit and the 1.5R break-even
    # (what_if.py). Never part of the book: no slot, budget or count.
    shadows = []

    # A/B/C-EQ: each cash position runs on its stock's own minutes (cash.series), not an option's.
    cash_series = {}
    # A position is managed under the strategy that opened it - the one in this run, which is the
    # registry's except in a test handing in a frozen version (strategies.DESK_V12_LONG).
    run_rules = {st["id"]: st for st in strategies}

    def step_one(position, minute, extra=None):
        if position.context.get("cash"):
            by_strike, band = cash_series[id(position)]
        else:
            expiry, by_strike, band = option_cache[(position.symbol, position.option_type)][0:3]
        # The pullback-stop variant's stop is on the stock, so its minute bar
        # is looked at before the option's. No-op for every other rule.
        pullback_stop.watch_stock(position, bar_at[position.symbol].get(minute), minute)
        # -RVX: a high-volume trade's stop is on the stock, trailed by its 5-min ATR (voltrail.py).
        if voltrail.applies(position):
            voltrail.watch(position, bar_at[position.symbol].get(minute), minute,
                           atrs[position.symbol].value if position.symbol in atrs else None)
        # A trade sized above its rule's lots (the ledger's growing lots) reads its
        # rule's risk at that size, as it was opened.
        risk, apply = pullback_stop.exit_rule(
            position, scale_risk(risk_of(run_rules.get(position.strategy_id)
                                         or STRATEGIES[position.strategy_id], position.setup),
                                 position.context.get("lots", 1)))
        risk = atr_stop.ladder_risk(position, risk)
        if extra is not None:
            risk = what_if.risk_for(risk, extra)
        if voltrail.applies(position):
            apply = voltrail.apply_trail_bar
        return step_position(position, by_strike, band, minute, flatten, risk, apply)

    # The daily loss limit, on the -DL variant only: the day's net P&L on closed
    # trades. A run holds one book, so every strategy in it carries the same limit.
    loss_limit = next((st["risk"]["dailyLossLimitRupees"] for st in strategies
                       if st["risk"].get("dailyLossLimitRupees")), None)
    limit_reached = False

    # The -CAP variant: entries a day across every setup in the run, not per rule.
    book_cap = next((st["params"]["maxTradesPerDayBook"] for st in strategies
                     if st["params"].get("maxTradesPerDayBook")), None)
    # The -CAP and -35K variants: premium that may sit in open trades at once.
    budget = next((st["risk"]["capitalRupees"] for st in strategies
                   if st["risk"].get("capitalRupees")), None)

    for minute in minutes:
        # The open book first: a stop that fires this minute frees a slot this
        # minute, exactly as it would live.
        still_open = []
        for position in open_positions:
            done = step_one(position, minute)
            (closed if done is not None else still_open).append(done or position)
            if done is not None:
                _rearm_a_after_close(done, states)
                # -RVR: a high-volume trade stopped out may come back once (take() marked it).
                wait = may_return.pop(id(done), None)
                if wait is not None and done.exit_reason in REENTRY_AFTER:
                    side = wait["side"]
                    reentries.append(dict(wait, spot=done.context["spotAtEntry"],
                                          sign=1 if side == "LONG" else -1, after=done.exit_at,
                                          until=done.exit_at + dt.timedelta(minutes=rv_spec["reentryMinutes"]),
                                          of={"entryAtMs": int(done.entry_at.timestamp() * 1000),
                                              "exitAtMs": int(done.exit_at.timestamp() * 1000),
                                              "exitReason": done.exit_reason,
                                              "profit": round(done.profit, 2) if done.profit is not None else None}))
                # The ledger books it now, so its money is free for this minute's signals.
                if ledger is not None:
                    ledger.close(done)
        open_positions = still_open

        still_shadowed = []
        for parent, key, shadow in shadows:
            if step_one(shadow, minute, key) is None:
                still_shadowed.append((parent, key, shadow))
            else:
                what_if.record(parent, key, shadow)
        shadows = still_shadowed

        # Counted once per day, the first minute the line is crossed - even if a
        # later winner brings the day back above it.
        if loss_limit is not None and not limit_reached and day_net(closed) <= -loss_limit:
            limit_reached = True
            notes["skipped"][f"days the Rs {loss_limit:g} daily loss limit was reached"] += 1

        entries_open = minute.time() < cutoff

        # Every clock advances once per minute, before any strategy reads it.
        # Advancing it inside the strategy loop would tick a stock's EMA twice
        # when both rules watch it, and not at all when only the second does.
        for symbol in symbols:
            bar = bar_at[symbol].get(minute)
            if bar is not None:
                clocks[symbol].push_minute(bar)
                if symbol in atrs:
                    atrs[symbol].push_minute(bar)
                for band_clocks in bands.values():
                    band_clocks[symbol].push_minute(bar)

        def take(strategy, symbol, state, signal, reentry=None):
            """The checks every signal meets before it becomes a trade, and the trade itself."""
            sid = strategy["id"]
            # -RV / -RVX / -RVR: the stock's volume so far today against its last 10 sessions'.
            rv = strategy["params"].get("relVol")
            ratio = relvols.at(symbol, bar_at[symbol], minute) if rv else None
            if rv and rv["mode"] == "filter" and reentry is None:
                if ratio is None:
                    notes["rejected"]["no relative-volume history"] += 1
                    return None
                if ratio < rv["min"]:
                    notes["rejected"][f"relative volume under {rv['min']:g}x"] += 1
                    return None
            # Checked first, so a signal turned away by it is counted against
            # the limit rather than against whatever else was also true.
            if loss_limit is not None and day_net(closed) <= -loss_limit:
                notes["rejected"][f"daily loss limit Rs {loss_limit:g}"] += 1
                return None
            if len(open_positions) >= max_open:
                notes["rejected"]["book full"] += 1
                return None
            day_cap = strategy["params"]["maxTradesPerDay"]
            if day_cap is not None and taken[sid] >= day_cap:
                notes["rejected"]["daily cap"] += 1
                return None
            if book_cap is not None and sum(taken.values()) >= book_cap:
                notes["rejected"][f"{book_cap} a day reached (all setups)"] += 1
                return None

            # The ledger's growing lots: read now, off the balance of closed trades.
            lots = ledger.lots_now() if ledger is not None else 1
            if cash.applies(strategy):
                # A/B/C-EQ: the stock itself, sized on the margin still free.
                capital = (ledger.trading_capital() if ledger is not None
                           else strategy["risk"]["cashCapitalRupees"])
                position = cash.open_cash(
                    strategy, risk_of(strategy, signal.setup), signal,
                    strategy["sides"][signal.setup], bar_at[symbol][minute]["close"],
                    atrs[symbol].value if symbol in atrs else None,
                    cash.free_margin(capital, open_positions), notes, day.isoformat())
                if position is not None:
                    cash_series[id(position)] = cash.series(position, bar_at[symbol])
            else:
                position = _try_fill(conn, day, prev, strategy, signal, plans[sid][symbol],
                                     minute, floors, option_data, gate_cache, notes,
                                     bar_at[symbol],
                                     atrs[symbol].value if symbol in atrs else None, lots)
            if position is None:
                return None
            # Over budget: skipped, never made room for by closing an open trade.
            # Not counted as taken, so it does not use up one of the day's 3.
            if budget is not None and over_budget(open_positions, position, budget):
                notes["rejected"][f"over the Rs {budget:g} budget"] += 1
                return None
            # The run's capital ledger: skipped when its premium does not fit in
            # the balance left after the premium already in open trades.
            if ledger is not None and not ledger.fits(open_positions, position):
                notes["rejected"]["not enough capital (ledger)"] += 1
                ledger.skip()
                return None

            if rv:
                high = ratio is not None and ratio >= rv["min"]
                position.context["relVol"] = {"ratio": None if ratio is None else round(ratio, 3),
                                              "min": rv["min"], "sessions": rv["sessions"], "mode": rv["mode"],
                                              "high": high}
                side = strategy["sides"][signal.setup]
                if rv["mode"] == "exit" and high:
                    atr = atrs[symbol].value if symbol in atrs else None
                    if atr:
                        voltrail.arm(position, side, signal.spot, atr, rv["exit"], lots)
                    else:
                        position.context["relVol"]["note"] = "no 5-min ATR - desk exit kept"
                if rv["mode"] == "reentry" and high and reentry is None:
                    may_return[id(position)] = {"strategy": strategy, "symbol": symbol, "state": state,
                                                "signal": signal, "side": side}
                if reentry is not None:
                    position.context["reentry"] = dict(reentry)

            state.trades_today += 1
            if leg_of(strategy, signal.setup) == "A":
                state.a_trades += 1
            taken[sid] += 1
            open_positions.append(position)
            # The what-if exits replay option premiums; a cash trade has none to replay. A stock-trail
            # trade (-RVX) has no premium ladder for them to replay either.
            if not cash.applies(strategy) and not voltrail.applies(position):
                shadows.extend(what_if.open_shadows(position))
            return position

        # -RVR: one re-entry. A high-volume trade (>= 2x) closed on its stop, trailing stop or cost,
        # and within reentryMinutes of the exit the stock closes back past that trade's entry spot
        # (above for a long, below for a short): the same setup is taken again at that close - ATM
        # then, the desk's own stop and ladder, every usual check (slots, gate, 13:00). Once only:
        # a re-entry never waits for another, and a waiting stock that does not come back is dropped.
        still_waiting = []
        for wait in reentries:
            if minute <= wait["after"]:
                still_waiting.append(wait)
                continue
            if minute > wait["until"] or not entries_open:
                notes["skipped"]["re-entry: not back past the entry in time"] += 1
                continue
            bar = bar_at[wait["symbol"]].get(minute)
            if bar is None or (bar["close"] - wait["spot"]) * wait["sign"] <= 0:
                still_waiting.append(wait)
                continue
            again = copy.copy(wait["signal"])
            again.at, again.spot, again.ema = minute, bar["close"], clocks[wait["symbol"]].value
            took = take(wait["strategy"], wait["symbol"], wait["state"], again,
                        reentry=dict(wait["of"], afterExitMinutes=int((minute - wait["after"]).total_seconds() // 60),
                                     spotBack=bar["close"], entrySpot=wait["spot"]))
            notes["skipped"]["re-entries taken" if took is not None else "re-entries refused (slots / gate)"] += 1
        reentries = still_waiting

        # -BB5 / -BB15: a signal waiting for the middle band. The first minute the stock trades
        # through it (above for a long, below for a short) within the wait, the signal is taken at
        # that minute; past the wait or the entry cutoff it is dropped.
        still_pending = []
        for strategy, symbol, state, signal, expires in pending:
            bb = strategy["params"]["bollinger"]
            if minute > expires or not entries_open:
                notes["rejected"][f"no middle-band cross within {bb['waitMinutes']} min"] += 1
                continue
            bar = bar_at[symbol].get(minute)
            band = bands[bb["intervalMinutes"]][symbol].value
            long = strategy["sides"][signal.setup] == "LONG"
            if bar is None or band is None or not (bar["high"] > band if long else bar["low"] < band):
                still_pending.append((strategy, symbol, state, signal, expires))
                continue
            limit = strategy["params"].get("maxTradesPerSymbolPerDay")
            if limit is not None and state.trades_today >= limit:
                notes["rejected"]["stock already traded today (while waiting for the band)"] += 1
                continue
            waited = copy.copy(signal)
            first_at = signal.at
            waited.at, waited.spot = minute, bar["close"]
            position = take(strategy, symbol, state, waited)
            if position is not None:
                position.context["bollinger"] = {
                    "intervalMinutes": bb["intervalMinutes"], "period": bb["period"], "basis": bb["basis"],
                    "band": round(band, 4), "signalAtMs": int(first_at.timestamp() * 1000),
                    "waitedMinutes": int((minute - first_at).total_seconds() // 60), "entered": "on the cross"}
        pending = still_pending

        for strategy in strategies:
            sid = strategy["id"]
            # The state machine knows legs A, B and C. A setup like "A-ADR" is
            # leg A run under its own strategy's ruler, so it is passed as "A"
            # and the signal is named back to "A-ADR" below.
            allowed = {leg_of(strategy, s)
                       for s in (setups[sid] if setups else strategy["setups"])}
            for symbol in symbols:
                state = states.get((sid, symbol))
                bar = bar_at[symbol].get(minute)
                if state is None or bar is None:
                    continue

                clock = clocks[symbol]
                signal = evaluate_symbol(
                    plans[sid][symbol], state, strategy["params"], bar["close"],
                    clock.value, clock.last_bar_close, minute, entries_open, allowed,
                    low=bar.get("low"), high=bar.get("high"))
                if signal is None:
                    continue
                # NIFTY legs: the leg waits for a fresh setup straight away,
                # whether or not this signal is taken.
                if strategy["params"].get("rearmAfterSignal"):
                    rearm(state, signal.setup)
                signal.setup = setup_for_leg(strategy, signal.setup)

                notes["signals"] += 1
                notes["bySetup"][signal.setup] += 1

                # -NLVL2 / -NLVL1: the leg trades only off the pivots listed for it
                # (B: the level it crosses). Turned away here, it is not taken and
                # does not count toward the day's entries; the leg has re-armed.
                pivots = strategy["params"].get("legPivots", {}).get(leg_of(strategy, signal.setup))
                if pivots is not None and signal.level.pivot not in pivots:
                    notes["rejected"][f"level {signal.level.pivot} not in {'/'.join(pivots)}"] += 1
                    continue

                # -BB5 / -BB15: the third check. On the right side of the Bollinger middle band
                # (a long above it, a short below it) the signal goes on as usual; on the wrong
                # side it waits up to waitMinutes for the stock to trade through the band.
                bb = strategy["params"].get("bollinger")
                if bb:
                    band = bands[bb["intervalMinutes"]][symbol].value
                    if band is None:
                        notes["rejected"]["no Bollinger middle band yet"] += 1
                        continue
                    long = strategy["sides"][signal.setup] == "LONG"
                    if not (bar["close"] > band if long else bar["close"] < band):
                        notes["skipped"]["signals that waited for the middle band (not a skip)"] += 1
                        pending.append((strategy, symbol, state, signal,
                                        minute + dt.timedelta(minutes=bb["waitMinutes"])))
                        continue
                position = take(strategy, symbol, state, signal)
                if position is not None and bb:
                    position.context["bollinger"] = {
                        "intervalMinutes": bb["intervalMinutes"], "period": bb["period"], "basis": bb["basis"],
                        "band": round(band, 4), "signalAtMs": int(signal.at.timestamp() * 1000),
                        "waitedMinutes": 0, "entered": "at the signal"}

    # Anything still open at the end of the data is flattened on its last price.
    for position in open_positions:
        close_position(position, position.last_price, position.last_at, "eod-flatten")
        closed.append(position)
        if ledger is not None:
            ledger.close(position)
    for parent, key, shadow in shadows:
        shadow.exit_price, shadow.exit_at, shadow.exit_reason = (
            shadow.last_price, shadow.last_at, "eod-flatten")
        what_if.record(parent, key, shadow)

    if log:
        log(f"{day}  {len(symbols)} stocks, {notes['signals']} signals, "
            f"{len(closed)} trades")
    return closed, notes


# -RVR: the exits after which a high-volume trade may come back.
REENTRY_AFTER = {"stop", "trail-stop", "breakeven"}


def _rearm_a_after_close(position, states):
    """-2X: once an A trade on a stock closes, A waits on that stock for a fresh
    break and retrace - while it still has an A trade left today."""
    strategy = STRATEGIES[position.strategy_id]
    params = strategy["params"]
    if not params.get("rearmAAfterClose") or leg_of(strategy, position.setup) != "A":
        return
    state = states.get((position.strategy_id, position.symbol))
    if state is not None and state.a_trades < params["maxATradesPerSymbolPerDay"]:
        rearm(state, "A")


def option_ema(bars, before, period):
    """The option's own EMA over its 1-minute closes strictly before `before`
    (SMA of the first `period`, then EMA - the stock EMA's own definition).
    `bars` is {minute: bar} for one strike; a minute it did not trade is not a
    bar. None with fewer than `period` closes."""
    ema = Ema(period)
    for minute in sorted(m for m in bars if m < before):
        ema.push(bars[minute]["close"])
    return ema.value


def premium_in(position):
    """The money a position ties up: the premium paid for it."""
    return position.entry * position.qty


def over_budget(open_positions, position, budget):
    """Whether taking `position` would put more than `budget` in open trades."""
    return sum(premium_in(p) for p in open_positions) + premium_in(position) > budget


def day_net(closed):
    """The day's net P&L on trades already closed: wins offset losses, open trades do not count."""
    return sum(p.profit for p in closed if p.profit is not None)


def _try_fill(conn, day, prev, strategy, signal, plan, minute, floors,
              option_data, gate_cache, notes, spot_bars=None, atr=None, lots=1):
    """Picks the contract, runs the gate, and opens the position - or explains why not."""
    position = _fill(conn, day, prev, scale_strategy(strategy, lots), signal, plan, minute, floors,
                     option_data, gate_cache, notes, spot_bars, atr)
    if position is not None and lots != 1:
        position.context["lots"] = lots
    # Realistic costs: the spread is paid in the contract's own price step (costs.on_close).
    if position is not None and costs.realistic():
        by_strike = option_data(signal.symbol, position.option_type)[1] or {}
        position.context["tick"] = contract_tick(by_strike.get(position.strike, {}).values())
    return position


def _fill(conn, day, prev, strategy, signal, plan, minute, floors,
          option_data, gate_cache, notes, spot_bars=None, atr=None):
    """_try_fill at a given size: `strategy` already carries the trade's lots."""
    side = option_type(strategy, signal.setup)
    # This setup's risk: the strategy's, with its leg's own overrides (legRisk).
    leg_risk = risk_of(strategy, signal.setup)

    # ATR-stop variant: the stop is the stock's 5-minute ATR / 3, known before any
    # contract is looked at. A stock without 14 closed bars yet has no ATR, and
    # the signal is turned away rather than given a made-up stop.
    atr_plan = None
    if atr_stop.applies(strategy, signal.setup):
        atr_plan = atr_stop.plan(atr, plan.lot_size * leg_risk["lots"], leg_risk)
        if atr_plan is None:
            notes["rejected"]["no 5-min ATR yet"] += 1
            return None
        # -F / -FA: a floor on the stock's own 5-min ATR, as a percent of price,
        # per leg. A stock barely moving is skipped before any contract is read.
        floor = strategy["params"].get("minAtrPct", {}).get(leg_of(strategy, signal.setup))
        if floor is not None and atr / signal.spot * 100 < floor:
            notes["rejected"][f"stock 5-min ATR under {floor:g}%"] += 1
            return None

    # Pullback-stop variant: R is known from the stock alone, so a trade whose
    # stop would cost more than the cap is turned away before any contract is
    # looked at. The setup is already spent, exactly as a gate rejection leaves it.
    stop = None
    if pullback_stop.applies(strategy, signal):
        risk = strategy["risk"]
        direction = strategy["sides"][signal.setup]
        extreme = pullback_stop.true_extreme(
            direction, spot_bars or {}, signal.retracement["at"], signal.at,
            signal.retracement["extreme"])
        stop = pullback_stop.plan_stop(direction, signal.spot, extreme,
                                       plan.lot_size * risk["lots"], risk)
        if pullback_stop.over_cap(stop, risk):
            notes["rejected"][f"stop risk over Rs {risk['maxRiskRupees']:g}"] += 1
            return None

    expiry, by_strike, band = option_data(signal.symbol, side)
    if expiry is None or not by_strike:
        notes["skipped"]["no option data for the stock"] += 1
        return None

    picked = db.atm_strike_at(by_strike, band, minute)
    if picked is None:
        notes["skipped"]["no at-the-money strike at the entry minute"] += 1
        return None
    strike, entry_bar = picked
    # ATR600U: a capped stop is rounded down to this contract's own price step (0.05, or 0.01 on
    # a few) now that the contract is known.
    if atr_plan is not None and atr_plan.get("capped"):
        atr_plan = atr_stop.plan(atr, plan.lot_size * leg_risk["lots"], leg_risk,
                                 tick=contract_tick(by_strike.get(strike, {}).values()))

    # -OEMA: setup A enters only while the option it would buy trades above its
    # own 1-minute 21 EMA. Checked once, here; failing it spends the setup.
    gate = strategy["params"].get("optionEmaGate")
    if gate and leg_of(strategy, signal.setup) in gate["legs"]:
        ema = option_ema(by_strike.get(strike, {}), minute, gate["period"])
        if ema is None:
            notes["rejected"]["option 1-min EMA not ready"] += 1
            return None
        if entry_bar["close"] <= ema:
            notes["rejected"]["option under its 1-min 21 EMA"] += 1
            return None

    key = (signal.symbol, side, strike)
    if key not in gate_cache:
        # The previous session's figures: what the overnight scan knew, and what
        # was knowable at the entry minute. The day's own end-of-day numbers
        # would be look-ahead.
        instrument = "OPTIDX" if strategy["params"].get("instrument") else "OPTSTK"
        gate_cache[key] = (db.strike_day_stats(conn, prev, signal.symbol, expiry, strike, side,
                                               instrument),
                           db.chain_max_oi(conn, prev, signal.symbol, expiry, side, instrument),
                           db.liquidity_row(conn, day, signal.symbol))
    strike_stats, chain_max, liquidity = gate_cache[key]

    result = assess(entry_bar, strike_stats, chain_max, liquidity,
                    plan.lot_size, strategy["params"], floors)
    if not result.ok:
        notes["rejected"][result.reason or "illiquid"] += 1
        return None

    # Long v11 / short v7: a contract where one price step across the lot costs
    # more than a fifth of the risk is skipped, as the live gate skips it.
    # A run with a spread (costs.py) applies the same gate to every option rule, on the trade's
    # own risk - its ATR stop's rupees for the ATR rules.
    step_cap = strategy["params"].get("maxStepCostOfRiskPct")
    if step_cap is None and costs.realistic():
        step_cap = costs.STEP_CAP_PCT
    if step_cap is not None:
        tick = contract_tick(by_strike.get(strike, {}).values())
        rupees = atr_plan["rupees"] if atr_plan is not None else strategy["risk"]["rupeesPerTrade"]
        if step_too_costly(tick, plan.lot_size * strategy["risk"]["lots"], rupees, step_cap):
            notes["rejected"]["step-too-costly"] += 1
            return None

    if atr_plan is not None:
        sized = dict(strategy, risk=atr_stop.sized_risk(leg_risk, atr_plan))
        position = open_position(signal, sized, {"price": fill_price(entry_bar)},
                                 plan.lot_size, expiry, strike, side, result.mark,
                                 day.isoformat())
        return atr_stop.arm(position, atr_plan, leg_risk)

    if stop is None:
        return open_position(signal, strategy, {"price": fill_price(entry_bar)},
                             plan.lot_size, expiry, strike, side, result.mark,
                             day.isoformat())

    # Sized in the trade's own R, so the target and every ladder rung are in it;
    # `arm` then swaps the premium stop for the 1.5R backstop.
    sized = dict(strategy, risk=dict(strategy["risk"], rupeesPerTrade=stop.rupees))
    position = open_position(signal, sized, {"price": fill_price(entry_bar)},
                             plan.lot_size, expiry, strike, side, result.mark,
                             day.isoformat())
    return pullback_stop.arm(position, stop, strategy["risk"])


# ---------------- the run ----------------

def run_key(setup_ids, start, end, capital=None, lot_step=None, spread_ticks=0, fixed_capital=False):
    """A run's id, from the three things the person actually chose.

    Deliberately *not* a hash of everything that decides the result. The
    dashboard has to produce the same id to answer "you have already run this"
    the moment the dates are picked, and the dashboard cannot see PostgreSQL -
    so it cannot know the archive's revision, and a key that included it could
    only ever be computed here. Keeping the key to the chosen inputs makes the
    two sides agree by construction.

    What the key leaves out is not lost: the floors, the rule versions and the
    data revision are all stored on the run and shown next to it, so a result
    produced under different conditions is visible rather than silently reused.
    `lib/backtest/key.ts` is the other half of this and must match it.
    """
    base = "|".join([",".join(sorted(setup_ids)), str(start), str(end)])
    # A run with a capital ledger is a different run from the same legs without
    # one, or with another capital. Added only when set, so every run made
    # before the ledger keeps its id. `lib/backtest/key.ts` does the same.
    if capital:
        base += f"|capital={int(round(capital))}"
        # The 2x account rule (ledger.py, 2026-12-11): a ledger run now trades half its capital, so it
        # is a different run from every one made before the rule - those keep their ids and results.
        base += "|account=2x"
    # Lots growing with the balance: its own run, the same way.
    if lot_step:
        base += f"|lotstep={int(round(lot_step))}"
    # Realistic costs (costs.py) and fixed capital: their own runs, the same way.
    if spread_ticks:
        base += f"|spread={int(spread_ticks)}"
    if fixed_capital and capital:
        base += "|fixed"
    return hashlib.sha1(base.encode("utf-8")).hexdigest()[:16]


def fingerprint(setup_ids, start, end, floors, data_revision, capital=None, lot_step=None,
                spread_ticks=0, fixed_capital=False):
    """(run id, everything that decided the result) - the latter stored for the record."""
    setup_ids = sorted(setup_ids)
    strategy_ids, _ = selection(setup_ids)
    payload = {
        "setups": [{"setup": s, **SETUPS[s]} for s in setup_ids],
        "strategies": [{"id": sid, "version": STRATEGIES[sid]["version"],
                        "params": STRATEGIES[sid]["params"],
                        "risk": STRATEGIES[sid]["risk"]} for sid in strategy_ids],
        "from": str(start), "to": str(end),
        "floors": floors,
        "fillRule": "entry-minute-close",
        "dataRevision": data_revision,
        "capitalRupees": capital or None,
    }
    if capital:
        payload["accountMultiple"] = ACCOUNT_MULTIPLE
    if lot_step:
        payload["lotStepRupees"] = lot_step
    if spread_ticks:
        payload["spreadTicks"] = int(spread_ticks)
    if fixed_capital and capital:
        payload["fixedCapital"] = True
    blob = json.dumps(payload, sort_keys=True, default=str)
    payload["conditions"] = hashlib.sha1(blob.encode("utf-8")).hexdigest()[:16]
    return run_key(setup_ids, start, end, capital, lot_step, spread_ticks, fixed_capital), payload


def data_revision(conn, start, end, setup_ids=()):
    """Changes whenever the archive under this range changes, so a run made
    before a gap was backfilled is not silently reused afterwards. Counted on
    the option data the run actually reads - NIFTY's for the opening-range rule."""
    index = any(SETUPS[s]["strategy"] == NIFTY_ORB_15M["id"]
                or STRATEGIES[SETUPS[s]["strategy"]]["params"].get("instrument")
                for s in setup_ids)
    dataset = db.INDEX_DATASET if index else "options_1min"
    row = conn.execute(
        "SELECT count(*), coalesce(max(finished_at), 'epoch') FROM done "
        "WHERE dataset = %s AND d BETWEEN %s AND %s", (dataset, start, end)).fetchone()
    return f"{row[0]}@{row[1]:%Y%m%d%H%M%S}" if row else "0@epoch"


def summarise(positions):
    """The headline figures, computed the way the Trade Analysis page computes them.

    Each comes twice: as the replay saw it, and after Zerodha's estimated
    charges (charges.py) - about 65-70 a round trip on a typical lot, which on
    an edge of roughly 120 a trade is not a rounding error.
    """
    rows = [p for p in positions if p.profit is not None]
    if not rows:
        return {"trades": 0, "wins": 0, "losses": 0, "winRate": None, "net": 0.0,
                "profitFactor": None, "maxDrawdown": 0.0, "expectancy": 0.0,
                "charges": 0.0, "netAfterCharges": 0.0, "profitFactorAfterCharges": None,
                "maxDrawdownAfterCharges": 0.0, "expectancyAfterCharges": 0.0}

    def headline(profits):
        net = sum(profits)
        gross_win = sum(x for x in profits if x >= 0.5)
        gross_loss = -sum(x for x in profits if x <= -0.5)
        peak, drawdown, running = 0.0, 0.0, 0.0
        for x in profits:
            running += x
            peak = max(peak, running)
            drawdown = min(drawdown, running - peak)
        pf = (gross_win / gross_loss) if gross_loss > 0 else (math.inf if gross_win > 0 else None)
        return net, pf, drawdown

    ordered = sorted(rows, key=lambda x: (x.exit_at or x.entry_at))
    gross = [p.profit for p in ordered]
    costs = [charges.of_position(p) for p in ordered]
    after = [g - c for g, c in zip(gross, costs)]

    net, pf, drawdown = headline(gross)
    net_after, pf_after, drawdown_after = headline(after)
    wins = [x for x in gross if x >= 0.5]
    losses = [x for x in gross if x <= -0.5]
    decided = len(wins) + len(losses)
    return {
        "trades": len(rows),
        "wins": len(wins),
        "losses": len(losses),
        "winRate": (len(wins) / decided) if decided else None,
        "net": round(net, 2),
        "profitFactor": pf,
        "maxDrawdown": round(drawdown, 2),
        "expectancy": round(net / len(rows), 2),
        "charges": round(sum(costs), 2),
        "netAfterCharges": round(net_after, 2),
        "profitFactorAfterCharges": pf_after,
        "maxDrawdownAfterCharges": round(drawdown_after, 2),
        "expectancyAfterCharges": round(net_after / len(rows), 2),
    }


def run_range(conn, setup_ids, start, end, floors, log=None, on_progress=None, capital=None,
              lot_step=None, spread_ticks=0, fixed_capital=False):
    """Replays every trading day in [start, end]. Returns (positions, report).

    `setup_ids` names the legs to replay - A, B, C or any mix. One leg at a time
    is how you find out which of them is carrying the result; all three together
    is what the desk actually runs.
    """
    strategy_ids, chosen = selection(setup_ids)
    strategies = [STRATEGIES[sid] for sid in strategy_ids]
    days = db.trading_days(conn, start, end)
    if not days:
        raise SystemExit(f"no trading days between {start} and {end}")

    positions = []
    totals = {"signals": 0, "symbols": 0, "incomplete": 0}
    rejected = defaultdict(int)
    skipped = defaultdict(int)
    by_setup = defaultdict(int)

    # The capital ledger, when the run has a capital: carried across every day.
    # A/B/C-ATRF add Rs 35,000 to it every month (ledger.py); no other rule does.
    top_up = next((st["risk"]["monthlyTopUpRupees"] for st in strategies
                   if st["risk"].get("monthlyTopUpRupees")), None)
    ledger = Ledger(capital, lot_step, fixed_capital, top_up) if capital else None
    # Realistic costs for this run (costs.py); always reset, so one run never leaks into the next.
    costs.configure(spread_ticks)

    for i, day in enumerate(days, 1):
        if ledger is not None:
            ledger.start_day(day)
        day_positions, notes = replay_session(conn, day, strategies, floors, log=log,
                                              setups=chosen, ledger=ledger)
        if ledger is not None:
            # The NIFTY opening-range rule has a replay of its own: its trades are
            # booked here, at the end of their day, rather than minute by minute.
            for position in sorted(day_positions, key=lambda p: p.exit_at or p.entry_at):
                ledger.close(position)
            ledger.end_day()
        positions.extend(day_positions)
        totals["signals"] += notes["signals"]
        totals["symbols"] = max(totals["symbols"], notes["symbols"])
        totals["incomplete"] += notes["incomplete"]
        for k, v in notes["rejected"].items():
            rejected[k] += v
        for k, v in notes["skipped"].items():
            skipped[k] += v
        for k, v in notes["bySetup"].items():
            by_setup[k] += v
        if on_progress and i % S.PROGRESS_EVERY == 0:
            on_progress(i, len(days), day)

    gate_counts = defaultdict(int)
    for p in positions:
        gate_counts[p.gate] += 1
    gate_counts["rejected"] = sum(rejected.values())

    report = {
        "sessions": len(days),
        "setups": sorted(setup_ids),
        "summary": summarise(positions),
        "summaryExApprox": summarise([p for p in positions if p.gate == CLEAR]),
        # Each leg on its own, always - even when they were replayed together.
        # The whole point of separating them is being able to read them apart.
        "bySetup": {s: dict(summarise([p for p in positions if p.setup == s]),
                            signals=by_setup.get(s, 0))
                    for s in sorted(setup_ids)},
        "gateCounts": dict(gate_counts),
        "rejected": dict(rejected),
        "skipped": dict(skipped),
        "signals": totals["signals"],
        "incompleteStockDays": totals["incomplete"],
        "ledger": ledger.report() if ledger is not None else None,
        "spreadTicks": int(spread_ticks or 0),
    }
    costs.configure(0)
    return positions, report
