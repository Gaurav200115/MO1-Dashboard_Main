"""NIFTY OI reversal at pivot + OI levels. A backtest-only rule, built from scratch (2026-11-30).

Not a variant of A / B / C: no EMA, no retrace, no skew gate. As Gaurav specified it:

The levels, each morning
  1. Daily Fibonacci pivots from NIFTY's previous session: P, R1-R3, S1-S3 (0.382 / 0.618 / 1.0).
  2. The previous session's closing OI per strike (F&O bhavcopy) of the weekly contract the day
     trades, over a band of +-10 strikes around the 09:15 open. Anchored to the open, not
     yesterday's close, so a gap re-sides the levels: after a gap-up, strikes above the open are
     resistances and strikes below it supports.
  3. Resistances: the 2 call strikes above the open with the biggest share of the band's call OI;
     supports: the 2 put strikes below it with the biggest share of the band's put OI. A strike is
     kept only if a pivot sits within 50 points of it - a level is a pivot AND an OI wall.

During the day
  4. Re-pick: a strike on the same side whose live share of OI (the minute data's strikes) is at
     least 20% bigger than the weakest level's, for 15 minutes running, replaces that level. It
     must have a pivot within 50 points too. A side with no level stays without one.
  5. The zone of a level is its strike +-2 strikes (5 strikes). Its change in OI is the zone's
     total OI now against 15 minutes ago, over the strikes that carry OI at both minutes (at
     least 3), in percent.
  6. Only while NIFTY is within 25 points of the level. Reversals only:
       at a resistance, call OI up >= the threshold   -> buy a put
       at a support,    put OI up  >= the threshold   -> buy a call
     The "both sides" versions also need the other side's OI in the zone to have fallen (any
     amount): at a resistance put OI down, at a support call OI down. Thresholds 5% and 10%.
     OI only - no candle, no price confirmation.
  7. The first signal can come at 09:30 (15 minutes of OI).

The trade
  8. One strike in the money (a call one strike under the ATM, a put one over), the weekly
     contract, 1 lot, filled at the signal minute's close.
  9. R = NIFTY's 5-minute ATR(14) at entry / the divisor (1, 2 or 3), in NIFTY points. The stop
     is on NIFTY's price, not the premium: 1R against the entry.
 10. At +3R the stop moves to +2R; after that every further +5 NIFTY points moves it up 5.
     Until +3R it stays at -1R.
 11. Squared off at 15:15. At most 2 trades a day (1 on the weekly expiry day), one trade per
     level per day, one open at a time.

How the minute is read, as everywhere in this backtest: NIFTY's bar is tested for the stop on
the adverse extreme before the trail on the favourable one (the conservative reading of a bar
whose order inside the minute is unknown); the option is sold at its close that minute, or its
last print if it did not trade; a contract that leaves the downloaded band (ATM+-5) is closed at
its last price.

riskPerUnit on the trade is R x an assumed 0.6 delta, in premium - only for the R figures the
Trade Analysis page draws. The exit never reads it; the real stop is in `trigger.oiSignal`.
"""
import bisect
import datetime as dt
import math
from collections import defaultdict

from . import atr_stop, db
from .config import ist_time
from .fills import minute_band_state
from .gate import CLEAR, fill_price
from .levels import fib_pivots
from .position import Position, close_position

CALL, PUT = "CE", "PE"
FIFTEEN = dt.timedelta(minutes=15)


def _notes():
    return {"signals": 0, "rejected": defaultdict(int), "skipped": defaultdict(int),
            "bySetup": defaultdict(int), "symbols": 0, "incomplete": 0}


# ---------------------------------------------------------------- levels

class Level:
    """One resistance (call wall above) or support (put wall below)."""

    def __init__(self, kind, strike, share, pivot, pivot_value, source, at=None):
        self.kind = kind                  # "resistance" | "support"
        self.strike = strike
        self.share = share                # % of the band's call (or put) OI when picked
        self.pivot = pivot
        self.pivot_value = pivot_value
        self.source = source              # "morning" | "re-pick"
        self.at = at
        self.traded = False

    @property
    def option_type(self):
        """The side of the chain the wall is made of."""
        return CALL if self.kind == "resistance" else PUT

    def __repr__(self):
        return f"Level({self.kind} {self.strike:g} {self.share:.1f}% {self.pivot})"


def nearest_pivot(pivots, strike, within):
    """(label, value) of the pivot nearest `strike`, if it is within `within` points; else None."""
    label, value = min(pivots.items(), key=lambda kv: abs(kv[1] - strike))
    return (label, value) if abs(value - strike) <= within + 1e-9 else None


def morning_levels(chain, anchor, pivots, params):
    """[Level] for the day: the top `levelsPerSide` call strikes above the open by share of the
    band's call OI, and put strikes below it by share of put OI - each kept only with a pivot
    within `pivotWithinPoints`. `chain` is {strike: {"CE": oi, "PE": oi}}."""
    step, n = params["strikeStep"], params["bandStrikes"]
    centre = round(anchor / step) * step
    band = {k: v for k, v in chain.items() if abs(k - centre) <= n * step + 1e-9}
    out = []
    for kind, otype, above in (("resistance", CALL, True), ("support", PUT, False)):
        total = sum(v.get(otype, 0.0) for v in band.values())
        if total <= 0:
            continue
        side = [(k, v.get(otype, 0.0) / total * 100) for k, v in band.items()
                if (k > anchor if above else k < anchor) and v.get(otype, 0.0) > 0]
        side.sort(key=lambda kv: -kv[1])
        for strike, share in side[:params["levelsPerSide"]]:
            piv = nearest_pivot(pivots, strike, params["pivotWithinPoints"])
            if piv is not None:
                out.append(Level(kind, strike, share, piv[0], piv[1], "morning"))
    return out


# ---------------------------------------------------------------- open interest

class OiBook:
    """The minute OI of one expiry's calls and puts, read as 'the last OI at or before a minute'."""

    def __init__(self, series):
        self._t = {k: [m for m, _ in v] for k, v in series.items()}
        self._v = {k: [x for _, x in v] for k, v in series.items()}

    def at(self, otype, strike, minute):
        times = self._t.get((otype, strike))
        if not times:
            return None
        i = bisect.bisect_right(times, minute)
        return self._v[(otype, strike)][i - 1] if i else None


def zone_change(book, otype, centre, minute, params):
    """(% change of the zone's total OI over the last oiWindowMinutes, strikes used) or (None, n).

    The zone is centre +- zoneStrikes strikes. Only strikes with an OI at both minutes count, so a
    strike that came into the downloaded band during the window cannot fake a jump."""
    step, z = params["strikeStep"], params["zoneStrikes"]
    then = minute - dt.timedelta(minutes=params["oiWindowMinutes"])
    now_sum = then_sum = 0.0
    used = 0
    for k in range(-z, z + 1):
        strike = centre + k * step
        a, b = book.at(otype, strike, minute), book.at(otype, strike, then)
        if a is None or b is None:
            continue
        now_sum += a
        then_sum += b
        used += 1
    if used < params["minZoneStrikes"] or then_sum <= 0:
        return None, used
    return (now_sum - then_sum) / then_sum * 100, used


def live_shares(book, otype, spot, minute, params):
    """{strike: % of the live band's OI} - the strikes within ATM+-5 (the minute data) that carry
    an OI at this minute. The denominator for the re-pick, on both sides of the comparison."""
    step = params["strikeStep"]
    atm = round(spot / step) * step
    vals = {}
    for k in range(-params["liveBandStrikes"], params["liveBandStrikes"] + 1):
        strike = atm + k * step
        v = book.at(otype, strike, minute)
        if v is not None and v > 0:
            vals[strike] = v
    total = sum(vals.values())
    return {k: v / total * 100 for k, v in vals.items()} if total > 0 else {}


class Repicker:
    """The re-pick rule for one side: a stronger strike that holds for repickHoldMinutes replaces
    the weakest level."""

    def __init__(self, kind):
        self.kind = kind
        self.pending = {}                 # strike -> first minute it beat the weakest

    def step(self, levels, book, spot, minute, pivots, params):
        mine = [lv for lv in levels if lv.kind == self.kind]
        if not mine:
            return None
        otype = CALL if self.kind == "resistance" else PUT
        shares = live_shares(book, otype, spot, minute, params)
        measured = [(shares[lv.strike], lv) for lv in mine if lv.strike in shares]
        if not measured:
            self.pending.clear()
            return None
        weakest_share, weakest = min(measured, key=lambda x: x[0])
        taken = {lv.strike for lv in levels}
        bar = weakest_share * params["repickMinShareRatio"]
        beat = {}
        for strike, share in shares.items():
            if strike in taken or share < bar:
                continue
            if (self.kind == "resistance" and strike <= spot) or (self.kind == "support" and strike >= spot):
                continue
            piv = nearest_pivot(pivots, strike, params["pivotWithinPoints"])
            if piv is not None:
                beat[strike] = (share, piv)
        self.pending = {k: t for k, t in self.pending.items() if k in beat}
        for strike in beat:
            self.pending.setdefault(strike, minute)
        held = [k for k, t in self.pending.items()
                if minute - t >= dt.timedelta(minutes=params["repickHoldMinutes"])]
        if not held:
            return None
        best = max(held, key=lambda k: beat[k][0])
        share, (label, value) = beat[best]
        new = Level(self.kind, best, share, label, value, "re-pick", at=minute)
        levels[levels.index(weakest)] = new
        self.pending.clear()
        return weakest, new


def signal_for(level, book, spot, minute, params):
    """The trade a level gives this minute - (option to buy, context) - or None.

    Resistance: call OI in the zone up by >= the threshold -> buy a put. Support: put OI up ->
    buy a call. With `confirm` (the both-sides versions) the other side's OI must have fallen."""
    if abs(spot - level.strike) > params["nearPoints"] + 1e-9:
        return None
    th = params["oiChangePct"]
    call_chg, n_call = zone_change(book, CALL, level.strike, minute, params)
    put_chg, n_put = zone_change(book, PUT, level.strike, minute, params)
    if level.kind == "resistance":
        main, other, buy = call_chg, put_chg, PUT
    else:
        main, other, buy = put_chg, call_chg, CALL
    if main is None or main < th:
        return None
    if params["confirm"] and (other is None or other >= 0):
        return None
    return buy, {"zoneCallChangePct": call_chg, "zonePutChangePct": put_chg,
                 "zoneCallStrikes": n_call, "zonePutStrikes": n_put}


# ---------------------------------------------------------------- the trade

def itm_strike(spot, buy, step):
    """One strike in the money: a call one strike under the ATM, a put one over."""
    atm = round(spot / step) * step
    return atm - step if buy == CALL else atm + step


def spot_stop_after(entry_spot, direction, r, best, risk):
    """Where the NIFTY stop sits once NIFTY has gone `best` points our way (best >= 0)."""
    lock_at = risk["lockAtR"] * r
    if best + 1e-9 < lock_at:
        return entry_spot - direction * r
    steps = math.floor((best - lock_at) / risk["trailStepPoints"] + 1e-9)
    return entry_spot + direction * (risk["lockR"] * r + steps * risk["trailStepPoints"])


class Open:
    """An open trade: the option position plus its NIFTY-price stop."""

    def __init__(self, position, entry_spot, direction, r, risk):
        self.position = position
        self.entry_spot = entry_spot
        self.direction = direction        # +1 a call (NIFTY up), -1 a put
        self.r = r
        self.risk = risk
        self.best = 0.0
        self.stop = entry_spot - direction * r

    def locked(self):
        return (self.stop - self.entry_spot) * self.direction > 0

    def step(self, bar, option_bar, band_state, minute, flatten):
        """One minute. Returns the closed Position, or None while it holds."""
        p = self.position
        if minute <= p.entry_at:
            return None
        if option_bar is not None:
            p.last_price, p.last_at = option_bar["close"], minute
        if minute.time() >= flatten:
            return self._close(p.last_price, p.last_at, "eod-flatten")
        if option_bar is None and band_state == "outside":
            return self._close(p.last_price, p.last_at, "out-of-band")
        if bar is None:
            return None
        adverse = bar["low"] if self.direction > 0 else bar["high"]
        if (adverse - self.stop) * self.direction <= 0:
            return self._close(p.last_price, minute, "trail-stop" if self.locked() else "stop")
        favourable = (bar["high"] - self.entry_spot) if self.direction > 0 else (self.entry_spot - bar["low"])
        if favourable > self.best:
            self.best = favourable
            new = spot_stop_after(self.entry_spot, self.direction, self.r, self.best, self.risk)
            if (new - self.stop) * self.direction > 1e-9:
                self.stop = new
                p.step += 1
                p.ladder.append({"at": minute, "step": p.step, "stop": new, "target": None,
                                 "locked": round((new - self.entry_spot) * self.direction, 2)})
        return None

    def _close(self, price, at, reason):
        p = self.position
        p.context["oiSignal"]["spotStopAtExit"] = round(self.stop, 2)
        p.context["oiSignal"]["bestPoints"] = round(self.best, 2)
        return close_position(p, price, at, reason)


def open_trade(strategy, day, minute, level, buy, sig, spot, strike, entry_bar, expiry, lot_size, atr,
               open_gap_pct):
    params, risk = strategy["params"], strategy["risk"]
    r = atr / risk["atrStopDivisor"]
    direction = 1 if buy == CALL else -1
    entry = fill_price(entry_bar)
    premium_r = round(risk["assumedDelta"] * r, 4)
    position = Position(
        symbol=params["symbol"],
        setup=strategy["setups"][0],
        trading_date=day.isoformat(),
        strategy_id=strategy["id"],
        strategy_version=strategy["version"],
        option_type=buy,
        expiry=expiry,
        strike=strike,
        qty=lot_size * risk["lots"],
        entry=entry,
        entry_at=minute,
        risk_per_unit=premium_r,
        risk_capped=False,
        stop=round(entry - premium_r, 2),
        target=round(entry + risk["lockAtR"] * premium_r, 2),
        gate=CLEAR,
        context={
            "pivot": level.pivot,
            "pivotValue": level.pivot_value,
            "levelStrike": level.strike,
            "levelKind": level.kind,
            "skew": None,
            "gapPct": round(abs(level.pivot_value - level.strike) / level.strike * 100, 4),
            "spotAtEntry": spot,
            "emaAtEntry": None,
            "retracement": None,
            "oiSignal": {
                **{k: (None if v is None else round(v, 4)) for k, v in sig.items()},
                "thresholdPct": params["oiChangePct"],
                "confirm": params["confirm"],
                "levelSource": level.source,
                "levelSharePct": round(level.share, 2),
                "openGapPct": None if open_gap_pct is None else round(open_gap_pct, 4),
                "atr": round(atr, 4),
                "atrDivisor": risk["atrStopDivisor"],
                "rPoints": round(r, 4),
                "spotEntry": spot,
                "spotStop": round(spot - direction * r, 2),
                "spotLockAt": round(spot + direction * risk["lockAtR"] * r, 2),
            },
        },
    )
    return Open(position, spot, direction, r, risk)


# ---------------------------------------------------------------- one session

def _seed_atr(conn, prev, symbol, period, interval):
    days, d = [], prev
    for _ in range(3):                    # the EMA's and ATR's usual three seed sessions
        if d is None:
            break
        days.append(d)
        d = db.previous_trading_day(conn, d)
    by_day = db.spot_ohlc(conn, days, symbol) if days else {}
    bars = []
    for d in sorted(by_day):
        bars.extend(atr_stop.fold_ohlc(by_day[d], interval))
    return atr_stop.AtrClock(period, interval, bars)


def replay_session(conn, day, strategy, log=None, ledger=None):
    """Replays one session. Returns (closed_positions, notes)."""
    notes = _notes()
    params, risk = strategy["params"], strategy["risk"]
    symbol, setup, step = params["symbol"], strategy["setups"][0], params["strikeStep"]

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

    anchor = bars[0]["open"] if bars[0].get("open") is not None else bars[0]["close"]
    open_gap = (anchor - close) / close * 100 if close else None
    chain = db.option_chain(conn, prev, symbol, expiry, "OPTIDX")
    levels = morning_levels(chain, anchor, pivots, params)
    if not levels:
        notes["skipped"]["no level: no top-2 OI strike with a pivot within 50 points"] += 1
        return [], notes

    series = db.option_oi_day(conn, day, symbol, expiry)
    if not series:
        notes["skipped"]["no minute open interest for the day"] += 1
        return [], notes
    book = OiBook(series)
    lot_size = db.index_lot_size(conn, day, symbol, expiry)
    if not lot_size:
        notes["skipped"]["no lot size in the F&O bhavcopy"] += 1
        return [], notes

    atr = _seed_atr(conn, prev, symbol, risk["atrPeriod"], risk["atrIntervalMinutes"])
    flatten = ist_time(params["flattenIst"])
    first_signal = ist_time(params["firstSignalIst"])
    cap = params["maxTradesExpiryDay"] if expiry == day else params["maxTradesPerDay"]
    repick = {k: Repicker(k) for k in ("resistance", "support")}
    prices = {}

    def option_side(otype):
        if otype not in prices:
            prices[otype] = db.option_day(conn, day, symbol, expiry, otype)
        return prices[otype]

    closed, current, taken = [], None, 0
    for bar in bars:
        minute = bar["at"]
        atr.push_minute(bar)
        spot = bar["close"]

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

        if minute.time() >= flatten or minute.time() < first_signal:
            continue

        for kind in ("resistance", "support"):
            swap = repick[kind].step(levels, book, spot, minute, pivots, params)
            if swap is not None:
                notes["skipped"]["levels re-picked during the day (not a skip)"] += 1

        if current is not None or taken >= cap:
            continue

        for level in sorted((lv for lv in levels if not lv.traded), key=lambda lv: abs(spot - lv.strike)):
            hit = signal_for(level, book, spot, minute, params)
            if hit is None:
                continue
            buy, sig = hit
            notes["signals"] += 1
            notes["bySetup"][setup] += 1
            if atr.value is None:
                notes["rejected"]["no 5-min ATR yet"] += 1
                break
            strike = itm_strike(spot, buy, step)
            by_strike, band = option_side(buy)
            entry_bar = by_strike.get(strike, {}).get(minute)
            if entry_bar is None or not entry_bar["volume"]:
                notes["rejected"]["in-the-money strike did not trade in the signal minute"] += 1
                break
            trade = open_trade(strategy, day, minute, level, buy, sig, spot, strike, entry_bar, expiry,
                               lot_size, atr.value, open_gap)
            if ledger is not None and not ledger.fits([], trade.position):
                notes["rejected"]["not enough capital (ledger)"] += 1
                ledger.skip()
                break
            level.traded = True
            taken += 1
            current = trade
            break

    if current is not None:
        p = current.position
        done = current._close(p.last_price, p.last_at, "eod-flatten")
        closed.append(done)
        if ledger is not None:
            ledger.close(done)
    if log:
        for p in closed:
            log(f"{day}  {symbol} {p.option_type} {p.strike:g} {p.exit_reason} {p.profit:+,.0f}")
    return closed, notes
