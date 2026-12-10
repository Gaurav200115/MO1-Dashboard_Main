"""The entry rules, as a state machine per stock.

Ported line for line from app/src/lib/strategy/signals.ts and ema.ts.

A machine rather than a predicate because both legs of the rule are about
*sequence*, not about a condition being true right now. "Below the level, then
crosses it, then retraces" cannot be answered from a single tick - price sitting
above a level says nothing about whether it ever crossed from below, and the
difference between those two is the whole setup.

The replay feeds this one 1-minute close at a time, where the live engine feeds
it a tick. That difference is a stated limit of the backtest, not a change to
the rule: the machine itself is identical.

Every distance the retrace legs measure - the zone around the EMA, the minimum
pullback, the entry turn, the line a closed bar kills the setup at - is asked of
a *ruler* (adr.py). The live rule's ruler is a fixed percent of price and
reproduces the original arithmetic exactly; the backtest-only ADR variant's
ruler is a rupee distance set from the stock's own daily range. The machine
itself is the same for both.
"""
import math
from dataclasses import dataclass, field

from .adr import ruler
from .levels import cross_candidates


class Ema:
    """ema.ts Ema: an SMA of the first `period` closes, then a standard EMA."""

    def __init__(self, period):
        if not isinstance(period, int) or period < 2:
            raise ValueError(f"EMA period must be an integer >= 2, got {period}")
        self.period = period
        self.k = 2 / (period + 1)
        self.value = None
        self._seed = []

    def push(self, close):
        if not (isinstance(close, (int, float)) and math.isfinite(close) and close > 0):
            return self.value
        if self.value is None:
            self._seed.append(close)
            if len(self._seed) < self.period:
                return None
            self.value = sum(self._seed) / len(self._seed)
            return self.value
        self.value = close * self.k + self.value * (1 - self.k)
        return self.value

    def seed_from(self, closes):
        for close in closes:
            self.push(close)
        return self.value


def ema_gap_pct(price, ema):
    return abs(price - ema) / ema * 100


def near_ema(price, ema, proximity_pct):
    if not (math.isfinite(price) and price > 0 and math.isfinite(ema) and ema > 0):
        return False
    return ema_gap_pct(price, ema) <= proximity_pct


@dataclass
class Signal:
    setup: str
    symbol: str
    spot: float
    ema: float
    level: object             # the ConfirmedLevel broken (A, C) or crossed (B)
    basis: object             # setup B: the major support held above. None otherwise.
    retracement: dict | None  # setups A and C: the pullback entered off. None for B.
    crossed_at: object
    at: object
    adr: dict | None = None   # ADR variant only: the stock's ADR and the bands it set.


@dataclass
class SymbolState:
    symbol: str
    # Setup A - break the major resistance, then pull back to the EMA.
    phase_a: str = "idle"
    crossed_at: object = None
    high_since_cross: float = 0.0
    zone_low: float | None = None
    zone_at: object = None
    # Setup B - holding above the major support, crossing some other level.
    phase_b: str = "idle"
    below: dict = field(default_factory=dict)
    # Setup C - the short. Mirror of A.
    phase_c: str = "idle"
    broke_at: object = None
    low_since_break: float = 0.0
    zone_high: float | None = None
    zone_high_at: object = None

    last_ltp: float | None = None
    # A-RB (aRebreak, 2026-12-07): has price been back under the level since the break; when it
    # first touched the 21 EMA itself (no buffer); the 5-minute bucket last seen; the lowest price
    # since the break.
    rb_went_below: bool = False
    rb_touch_at: object = None
    rb_bucket: object = None
    rb_low: float | None = None
    # C-RB (cRebreak, 2026-12-07): the mirror for the short - back above the support since the
    # break; first touch of the 21 EMA; the 5-minute bucket last seen; the highest price since.
    rc_went_above: bool = False
    rc_touch_at: object = None
    rc_bucket: object = None
    rc_high: float | None = None
    # ATR600U live (uPullbackFirst - long v13 / short v9, 2026-12-10): has a 1-minute close been
    # above the 21 EMA (A) / below it (C) since the break. Way 2 needs one before its close at the
    # EMA counts, so a stock that opens over the level but under yesterday's EMA is not bought at
    # 09:16 (BEL 1 Dec, ONGC 2 Dec).
    ua_above_ema: bool = False
    uc_below_ema: bool = False
    trades_today: int = 0
    # Setup A's own trades on this stock today - only read by -2X, where A may
    # trade a stock twice (maxATradesPerSymbolPerDay).
    a_trades: int = 0
    note: str | None = None


def initial_state(plan):
    """Seeded from the previous session's official close rather than the first tick.

    This is deliberate and it changes what the rule does. A stock that closed
    below its major resistance and gaps open above it has crossed that level -
    the cross happened in the auction - and seeding from the first tick would
    class it as "was never below" and sit out the entire move. Seeding from the
    close treats the gap as the break it is.
    """
    below = {lv.pivot: plan.close < lv.pivot_value for lv in plan.marked}
    resistance, support = plan.major_resistance, plan.major_support
    return SymbolState(
        symbol=plan.symbol,
        phase_a=("below" if plan.close < resistance.pivot_value else "idle") if resistance else "idle",
        phase_c=("above" if plan.close > support.pivot_value else "idle") if support else "idle",
        phase_b="watching" if support else "idle",
        below=below,
    )


def _bucket(at, minutes):
    """The start of the `minutes`-long bar `at` falls in (the session's bars start at 09:15)."""
    return at.replace(minute=at.minute - at.minute % minutes, second=0, microsecond=0)


def _rb_reset(state, at, params):
    state.rb_went_below = False
    state.rb_touch_at = None
    state.rb_bucket = _bucket(at, params["emaIntervalMinutes"])
    state.rb_low = None
    state.zone_low = None
    state.zone_at = None


def _a_rebreak(plan, state, params, ltp, ema, last_bar_close, at, entries_open, rule, resistance):
    """Setup A, the re-break version (A-RB, aRebreak - Gaurav, 2026-12-07). After the break of the
    major resistance L:

      - the pullback has been back under L: the retrace must reach the EMA zone (the usual
        0.15 ADR buffer), then the first 1-minute close above L is the entry;
      - the pullback has stayed above L: no buffer - price must touch the 21 EMA itself - then the
        first 5-minute candle to close above the 21 EMA is the entry (taken at the next minute).

    Touching the EMA above L and later going under L switches to the first path. There is no kill:
    a close through the EMA does not end the setup; only an entry or the entry cutoff does.
    """
    level = resistance.pivot_value
    interval = params["emaIntervalMinutes"]
    bucket = _bucket(at, interval)
    new_bar = state.rb_bucket is not None and bucket != state.rb_bucket
    state.rb_bucket = bucket
    if ltp < level:
        state.rb_went_below = True
    state.rb_low = ltp if state.rb_low is None else min(state.rb_low, ltp)
    if ema is None:
        state.note = "EMA warming"
        return None
    if not rule.ready:
        state.note = "no ADR history"
        return None

    pulled = _retraced(state, ltp, rule)
    if state.phase_a == "crossed" and rule.near(ltp, ema) and pulled:
        state.phase_a = "retraced"
        state.zone_at = at
    if state.rb_touch_at is None and ltp <= ema and pulled:
        state.rb_touch_at = at

    if state.rb_went_below:
        if state.phase_a != "retraced":
            state.note = "back under the level, waiting for the retrace to the EMA"
            return None
        if ltp <= level:
            state.note = f"retraced, waiting for a 1-min close above {level:.2f}"
            return None
        path = "re-break"
    else:
        if state.rb_touch_at is None:
            state.note = "above the level, waiting for a touch of the 21 EMA"
            return None
        closed_after_touch = _bucket(state.rb_touch_at, interval) < bucket
        if not (new_bar and closed_after_touch and last_bar_close is not None and last_bar_close > ema):
            state.note = "touched the 21 EMA, waiting for a 5-min close above it"
            return None
        path = "ema-close"

    if not (entries_open and _a_open(params, at) and _can_trade_a(state, params)):
        return None
    state.phase_a = "spent"
    low = state.rb_low
    return Signal(
        setup="A", symbol=plan.symbol, spot=ltp, ema=ema, level=resistance, basis=None,
        retracement={"extreme": low, "emaGapPct": abs(low - ema) / ema * 100,
                     "at": state.zone_at or state.rb_touch_at or at,
                     "turnPct": (ltp - low) / low * 100, "path": path},
        crossed_at=state.crossed_at, at=at, adr=rule.record())


def _rc_reset(state, at, params):
    state.rc_went_above = False
    state.rc_touch_at = None
    state.rc_bucket = _bucket(at, params["emaIntervalMinutes"])
    state.rc_high = None
    state.zone_high = None
    state.zone_high_at = None


def _c_rebreak(plan, state, params, ltp, ema, last_bar_close, at, entries_open, rule, support):
    """Setup C, the re-break version (C-RB, cRebreak - Gaurav, 2026-12-07): A-RB's mirror. After the
    break of the major support L:

      - the rally has been back above L: the rally must reach the EMA zone (the usual 0.15 ADR
        buffer), then the first 1-minute close below L is the entry;
      - the rally has stayed below L: no buffer - price must touch the 21 EMA itself - then the
        first 5-minute candle to close below the 21 EMA is the entry (taken at the next minute).

    Touching the EMA below L and later going above L switches to the first path. No kill: a close
    back above the EMA does not end the setup; only an entry or the entry cutoff does.
    """
    level = support.pivot_value
    interval = params["emaIntervalMinutes"]
    bucket = _bucket(at, interval)
    new_bar = state.rc_bucket is not None and bucket != state.rc_bucket
    state.rc_bucket = bucket
    if ltp > level:
        state.rc_went_above = True
    state.rc_high = ltp if state.rc_high is None else max(state.rc_high, ltp)
    if ema is None:
        state.note = "EMA warming"
        return None
    if not rule.ready:
        state.note = "no ADR history"
        return None

    rallied = _rallied(state, ltp, rule)
    if state.phase_c == "broken" and rule.near(ltp, ema) and rallied:
        state.phase_c = "retraced"
        state.zone_high_at = at
    if state.rc_touch_at is None and ltp >= ema and rallied:
        state.rc_touch_at = at

    if state.rc_went_above:
        if state.phase_c != "retraced":
            state.note = "back above the level, waiting for the rally to the EMA"
            return None
        if ltp >= level:
            state.note = f"rallied, waiting for a 1-min close below {level:.2f}"
            return None
        path = "re-break"
    else:
        if state.rc_touch_at is None:
            state.note = "below the level, waiting for a touch of the 21 EMA"
            return None
        closed_after_touch = _bucket(state.rc_touch_at, interval) < bucket
        if not (new_bar and closed_after_touch and last_bar_close is not None and last_bar_close < ema):
            state.note = "touched the 21 EMA, waiting for a 5-min close below it"
            return None
        path = "ema-close"

    if not (entries_open and _can_trade(state, params)):
        return None
    state.phase_c = "spent"
    high = state.rc_high
    return Signal(
        setup="C", symbol=plan.symbol, spot=ltp, ema=ema, level=support, basis=None,
        retracement={"extreme": high, "emaGapPct": abs(high - ema) / ema * 100,
                     "at": state.zone_high_at or state.rc_touch_at or at,
                     "turnPct": (high - ltp) / high * 100, "path": path},
        crossed_at=state.broke_at, at=at, adr=rule.record())


def _u_zone_long(ltp, ema, pct):
    """ATR600U: has the pullback come down to within `pct`% of the 21 EMA (or through it)?
    EMA 1,000 at 0.15% -> a close at 1,001.50 or lower."""
    return ltp <= ema * (1 + pct / 100)


def _u_zone_short(ltp, ema, pct):
    """The short's mirror: a close at 998.50 or higher on an EMA of 1,000."""
    return ltp >= ema * (1 - pct / 100)


def _wick_on_level_a(params, ltp, low, level):
    """The wick rule (`uWickClear`, long v14 - Gaurav, 2026-12-10): does this 1-minute candle's low
    reach the level? Then it is not wholly above it, and neither the break nor way 1's re-break.
    No low given -> the candle is its close alone. A low exactly on the level touches it."""
    if not params.get("uWickClear"):
        return False
    return (ltp if low is None else low) <= level


def _wick_on_level_c(params, ltp, high, level):
    """C's mirror (short v10): does the candle's high reach the support?"""
    if not params.get("uWickClear"):
        return False
    return (ltp if high is None else high) >= level


def _a_u(plan, state, params, ltp, ema, at, entries_open, rule, resistance, low=None):
    """Setup A of ATR600U (uEntry - Gaurav, 2026-12-09). After the break of the major resistance L,
    on 1-minute closes:

      way 1  price has closed back under L: the pullback must also have reached the 21 EMA - a close
             within 0.15% of it (or through it) - then the first 1-minute close above L is the entry;
      way 2  price never closed under L: the entry is the first 1-minute close at or below the
             21 EMA. Live from long v13 (`uPullbackFirst`, 2026-12-10): only once a 1-minute close
             since the break (the break minute's included) has been above the EMA - a real pullback.

    No kill, no pullback-size check, no ADR: only an entry or the entry cutoff ends it.
    """
    level = resistance.pivot_value
    if ltp < level:
        state.rb_went_below = True
    state.rb_low = ltp if state.rb_low is None else min(state.rb_low, ltp)
    if ema is None:
        state.note = "EMA warming"
        return None
    if ltp > ema:
        state.ua_above_ema = True
    pct = params["uZonePct"]
    if state.phase_a == "crossed" and _u_zone_long(ltp, ema, pct):
        state.phase_a = "retraced"
        state.zone_at = at

    if state.rb_went_below:
        if state.phase_a != "retraced":
            state.note = f"back under the level, waiting for a close within {pct:g}% of the EMA"
            return None
        if ltp <= level:
            state.note = f"retraced, waiting for a 1-min close above {level:.2f}"
            return None
        if _wick_on_level_a(params, ltp, low, level):
            state.note = (f"closed above {level:.2f} but the candle's low touched it - "
                          "waiting for a whole candle above")
            return None
        path = "re-break"
    else:
        if ltp > ema:
            state.note = "above the level, waiting for a 1-min close at or below the 21 EMA"
            return None
        if params.get("uPullbackFirst") and not state.ua_above_ema:
            # Live v13: a real pullback - price must have closed above the EMA since the break.
            state.note = "at or under the 21 EMA but no close above it since the break yet"
            return None
        path = "ema-close"

    if not (entries_open and _a_open(params, at) and _can_trade_a(state, params)):
        return None
    state.phase_a = "spent"
    low = state.rb_low
    return Signal(
        setup="A", symbol=plan.symbol, spot=ltp, ema=ema, level=resistance, basis=None,
        retracement={"extreme": low, "emaGapPct": abs(low - ema) / ema * 100,
                     "at": state.zone_at or at, "turnPct": (ltp - low) / low * 100, "path": path},
        crossed_at=state.crossed_at, at=at, adr=rule.record())


def _c_u(plan, state, params, ltp, ema, at, entries_open, rule, support, high=None):
    """Setup C of ATR600U: _a_u's mirror. After the break of the major support L, on 1-minute
    closes: way 1 - price closed back above L and the rally reached within 0.15% of the 21 EMA (or
    through it), then the first 1-minute close below L; way 2 - price never closed above L, the
    first 1-minute close at or above the 21 EMA. No kill."""
    level = support.pivot_value
    if ltp > level:
        state.rc_went_above = True
    state.rc_high = ltp if state.rc_high is None else max(state.rc_high, ltp)
    if ema is None:
        state.note = "EMA warming"
        return None
    if ltp < ema:
        state.uc_below_ema = True
    pct = params["uZonePct"]
    if state.phase_c == "broken" and _u_zone_short(ltp, ema, pct):
        state.phase_c = "retraced"
        state.zone_high_at = at

    if state.rc_went_above:
        if state.phase_c != "retraced":
            state.note = f"back above the level, waiting for a close within {pct:g}% of the EMA"
            return None
        if ltp >= level:
            state.note = f"rallied, waiting for a 1-min close below {level:.2f}"
            return None
        if _wick_on_level_c(params, ltp, high, level):
            state.note = (f"closed below {level:.2f} but the candle's high touched it - "
                          "waiting for a whole candle below")
            return None
        path = "re-break"
    else:
        if ltp < ema:
            state.note = "below the level, waiting for a 1-min close at or above the 21 EMA"
            return None
        if params.get("uPullbackFirst") and not state.uc_below_ema:
            # Live v9: a real rally - price must have closed below the EMA since the break.
            state.note = "at or over the 21 EMA but no close below it since the break yet"
            return None
        path = "ema-close"

    if not (entries_open and _can_trade(state, params)):
        return None
    state.phase_c = "spent"
    high = state.rc_high
    return Signal(
        setup="C", symbol=plan.symbol, spot=ltp, ema=ema, level=support, basis=None,
        retracement={"extreme": high, "emaGapPct": abs(high - ema) / ema * 100,
                     "at": state.zone_high_at or at, "turnPct": (high - ltp) / high * 100, "path": path},
        crossed_at=state.broke_at, at=at, adr=rule.record())


def _retraced(state, ltp, rule):
    """Did price actually come back down to the EMA, as opposed to the EMA rising to
    meet a price that never moved? Measured against the high since the break,
    and held to the same size as the entry turn."""
    return rule.pulled_back(state.high_since_cross, ltp)


def _rallied(state, ltp, rule):
    """The short's mirror of _retraced."""
    return rule.rallied(state.low_since_break, ltp)


def _can_trade(state, params):
    # None = no per-symbol limit (the NIFTY legs, where the one symbol is the whole book).
    limit = params["maxTradesPerSymbolPerDay"]
    return limit is None or state.trades_today < limit


def _a_open(params, at):
    """Setup A's own entry cutoff (`legCutoffIst`, -ATR2 / -ATR1: none from
    12:00), on top of the strategy's. Exclusive, like the strategy cutoff."""
    cutoff = params.get("legCutoffIst", {}).get("A")
    if cutoff is None or at is None:
        return True
    hh, mm = (int(x) for x in cutoff.split(":"))
    return (at.hour, at.minute) < (hh, mm)


def _can_trade_a(state, params):
    """Setup A's per-stock limit. -2X: A may take a stock up to
    maxATradesPerSymbolPerDay times, but only while every trade on it today was
    A's - a stock B or C has traded stays closed to A, as with the usual limit."""
    limit = params.get("maxATradesPerSymbolPerDay")
    if limit is None:
        return _can_trade(state, params)
    return state.trades_today == state.a_trades and state.a_trades < limit


def rearm(state, leg):
    """Puts a leg that just fired back to waiting for a *fresh* setup, the same day.

    Backtest-only NIFTY legs (`rearmAfterSignal`). A and C go back to idle, so
    they need price to come back through the level and break it again before a
    new pullback can arm them; B goes back to watching, and its per-level memory
    already says price is above the level it just crossed, so it needs a new cross.
    """
    if leg == "A":
        state.phase_a = "idle"
        state.crossed_at = None
        state.high_since_cross = 0.0
        state.zone_low = None
        state.zone_at = None
    elif leg == "B":
        state.phase_b = "watching"
    elif leg == "C":
        state.phase_c = "idle"
        state.broke_at = None
        state.low_since_break = 0.0
        state.zone_high = None
        state.zone_high_at = None


def evaluate_symbol(plan, state, params, ltp, ema, last_bar_close, at, entries_open, setups,
                    low=None, high=None):
    """Advances one stock's state by one tick and returns a Signal if one fired.

    `low` / `high`: the 1-minute bar's, for the wick rule (`uWickClear`, long v14 / short v10). Left
    out, the bar is taken to be its close alone - no wick - and no other rule reads them.

    Level tracking runs even when entries are closed or the EMA is still
    warming. Skipping it would leave the machine in the wrong phase the moment
    it *is* allowed to trade - a break that happened during warm-up is still a
    break.
    """
    if not (isinstance(ltp, (int, float)) and math.isfinite(ltp) and ltp > 0):
        return None

    state.last_ltp = ltp
    state.note = None

    # The ruler the retrace legs measure with. `ready` is only ever False for the
    # ADR variant on a stock with under 14 sessions of history: it still tracks
    # its levels, but its A and C legs cannot arm, because there is no band to
    # arm them against.
    rule = ruler(plan, params)

    # --- Setup A: break the major resistance, then retrace to the EMA ---------
    resistance = plan.major_resistance
    if "A" in setups and resistance and state.phase_a != "spent":
        level = resistance.pivot_value

        if state.phase_a == "idle" and ltp < level:
            # Price came back under the level, so a fresh break is now observable.
            state.phase_a = "below"
        elif state.phase_a == "below" and ltp > level and not _wick_on_level_a(params, ltp, low, level):
            state.phase_a = "crossed"
            state.crossed_at = at
            state.high_since_cross = ltp
            if params.get("aRebreak") or params.get("uEntry"):
                _rb_reset(state, at, params)
            # The break minute's own close counts towards way 2's "closed above the EMA first".
            state.ua_above_ema = ema is not None and ltp > ema
        elif state.phase_a in ("crossed", "retraced") and params.get("uEntry"):
            # ATR600U: re-break after the retrace, or a 1-min close at the EMA (_a_u). No kill.
            state.high_since_cross = max(state.high_since_cross, ltp)
            signal = _a_u(plan, state, params, ltp, ema, at, entries_open, rule, resistance, low)
            if signal is not None:
                return signal
        elif state.phase_a in ("crossed", "retraced") and params.get("aRebreak"):
            # A-RB: the re-break version - no kill, its own entry (_a_rebreak).
            state.high_since_cross = max(state.high_since_cross, ltp)
            signal = _a_rebreak(plan, state, params, ltp, ema, last_bar_close, at, entries_open, rule,
                                resistance)
            if signal is not None:
                return signal
        elif state.phase_a in ("crossed", "retraced"):
            state.high_since_cross = max(state.high_since_cross, ltp)

            # A closed bar decisively under the EMA ends the setup rather than
            # arming it. The rule wants a pullback the EMA holds; price closing
            # through it is the pullback failing, and re-requiring a fresh break
            # is what stops one dead break from arming all afternoon.
            broke = (rule.ready and ema is not None and last_bar_close is not None
                     and rule.closed_below_zone(last_bar_close, ema))

            if broke:
                state.phase_a = "below" if ltp < level else "idle"
                state.crossed_at = None
                state.high_since_cross = 0.0
                state.zone_low = None
                state.zone_at = None
            elif ema is None:
                state.note = "EMA warming"
            elif not rule.ready:
                state.note = "no ADR history"
            else:
                # Two separate events, in order. Reaching the zone is the setup;
                # turning back up off the low of it is the trigger.
                if state.phase_a == "crossed":
                    if not rule.near(ltp, ema):
                        state.note = "waiting for retrace"
                    elif not _retraced(state, ltp, rule):
                        # Price at the EMA is not the same event as price having
                        # come back to it. If a break stalls and goes sideways
                        # the EMA rises into the price and the zone test starts
                        # passing without any retrace having happened.
                        state.note = "EMA caught up, no pullback"
                    else:
                        state.phase_a = "retraced"
                        state.zone_low = ltp
                        state.zone_at = at

                if state.phase_a == "retraced" and state.zone_low is not None:
                    # The pullback may deepen after it first reaches the zone;
                    # the rebound is always measured from the lowest point it
                    # actually reached.
                    if ltp < state.zone_low:
                        state.zone_low = ltp

                    low = state.zone_low
                    trigger = rule.trigger_up(low)

                    if ltp < trigger:
                        state.note = f"retraced to {low:.2f}, needs {show_trigger(trigger, 'up')}"
                    elif ltp <= ema:
                        # The zone is two-sided so a wick through the EMA still
                        # counts as reaching it, which means a rebound can
                        # trigger from below the line. Requiring the entry
                        # itself to be above the EMA keeps a long from being
                        # opened while price is still under it.
                        state.note = "rebounded but still under the EMA"
                    elif entries_open and _a_open(params, at) and _can_trade_a(state, params):
                        state.phase_a = "spent"
                        return Signal(
                            setup="A", symbol=plan.symbol, spot=ltp, ema=ema,
                            level=resistance, basis=None,
                            retracement={"extreme": low,
                                         "emaGapPct": abs(low - ema) / ema * 100,
                                         "at": state.zone_at if state.zone_at is not None else at,
                                         "turnPct": (ltp - low) / low * 100},
                            crossed_at=state.crossed_at, at=at, adr=rule.record())

    # --- Setup B: hold above the major support, cross another marked level ----
    support = plan.major_support
    fired = None

    if "B" in setups and support and state.phase_b == "watching":
        holding = ltp > support.pivot_value

        for level in cross_candidates(plan):
            was_below = state.below.get(level.pivot, plan.close < level.pivot_value)

            if (fired is None and holding and was_below and ltp > level.pivot_value
                    and ema is not None and ltp > ema
                    and entries_open and _can_trade(state, params)):
                fired = Signal(setup="B", symbol=plan.symbol, spot=ltp, ema=ema,
                               level=level, basis=support, retracement=None,
                               crossed_at=at, at=at, adr=rule.record())

            state.below[level.pivot] = ltp < level.pivot_value

        if fired is not None:
            state.phase_b = "spent"
        elif not holding:
            state.note = state.note if state.note is not None else "below major support"

    # Keep the ladder's own memory current even when setup B is spent, so a
    # later strategy reading this state is not looking at a snapshot frozen at
    # entry.
    if fired is None and state.phase_b != "watching":
        for level in plan.marked:
            state.below[level.pivot] = ltp < level.pivot_value

    # --- Setup C: break the major support, rally to the EMA, roll over --------
    #
    # The mirror image of setup A, and deliberately written as one rather than
    # folded into it with sign flips. Every comparison reverses - a break is
    # downward, the pullback is a rally, the confirmation is a drop, and the
    # invalidation is a close back *above* the EMA - and the version of this
    # with a `direction` multiplier scattered through it is the version where
    # one missed flip silently shorts a stock that is going up.
    short_basis = plan.major_support
    if fired is None and "C" in setups and short_basis and state.phase_c != "spent":
        level = short_basis.pivot_value

        if state.phase_c == "idle" and ltp > level:
            state.phase_c = "above"
        elif state.phase_c == "above" and ltp < level and not _wick_on_level_c(params, ltp, high, level):
            state.phase_c = "broken"
            state.broke_at = at
            state.low_since_break = ltp
            if params.get("cRebreak") or params.get("uEntry"):
                _rc_reset(state, at, params)
            state.uc_below_ema = ema is not None and ltp < ema
        elif state.phase_c in ("broken", "retraced") and params.get("uEntry"):
            # ATR600U: the mirror (_c_u). No kill.
            state.low_since_break = min(state.low_since_break, ltp)
            signal = _c_u(plan, state, params, ltp, ema, at, entries_open, rule, short_basis, high)
            if signal is not None:
                return signal
        elif state.phase_c in ("broken", "retraced") and params.get("cRebreak"):
            # C-RB: the re-break version - no kill, its own entry (_c_rebreak).
            state.low_since_break = min(state.low_since_break, ltp)
            signal = _c_rebreak(plan, state, params, ltp, ema, last_bar_close, at, entries_open, rule,
                                short_basis)
            if signal is not None:
                return signal
        elif state.phase_c in ("broken", "retraced"):
            state.low_since_break = min(state.low_since_break, ltp)

            # A bar closing back above the EMA is the breakdown failing.
            reclaimed = (rule.ready and ema is not None and last_bar_close is not None
                         and rule.closed_above_zone(last_bar_close, ema))

            if reclaimed:
                state.phase_c = "above" if ltp > level else "idle"
                state.broke_at = None
                state.low_since_break = 0.0
                state.zone_high = None
                state.zone_high_at = None
            elif ema is None:
                state.note = "EMA warming"
            elif not rule.ready:
                state.note = "no ADR history"
            else:
                if state.phase_c == "broken":
                    if not rule.near(ltp, ema):
                        state.note = "waiting for retrace"
                    elif not _rallied(state, ltp, rule):
                        state.note = "EMA came down, no rally"
                    else:
                        state.phase_c = "retraced"
                        state.zone_high = ltp
                        state.zone_high_at = at

                if state.phase_c == "retraced" and state.zone_high is not None:
                    if ltp > state.zone_high:
                        state.zone_high = ltp

                    high = state.zone_high
                    trigger = rule.trigger_down(high)

                    if ltp > trigger:
                        state.note = f"retraced to {high:.2f}, needs {show_trigger(trigger, 'down')}"
                    elif ltp >= ema:
                        state.note = "rolled over but still above the EMA"
                    elif entries_open and _can_trade(state, params):
                        state.phase_c = "spent"
                        return Signal(
                            setup="C", symbol=plan.symbol, spot=ltp, ema=ema,
                            level=short_basis, basis=None,
                            retracement={"extreme": high,
                                         "emaGapPct": abs(high - ema) / ema * 100,
                                         "at": state.zone_high_at if state.zone_high_at is not None else at,
                                         "turnPct": (high - ltp) / high * 100},
                            crossed_at=state.broke_at, at=at, adr=rule.record())

    return fired


def show_trigger(price, towards):
    """Renders a trigger price so the number shown would actually fire.

    Rounding to the nearest paise is wrong in one direction: a long needing
    1206.909 displayed as 1206.91 is fine, but a short needing 1193.109 shown as
    1193.11 names a price a paise *above* the threshold, which would not
    trigger. Round away from the level in each case instead.
    """
    rounded = (math.ceil(price * 100) / 100 if towards == "up"
               else math.floor(price * 100) / 100)
    return f"{rounded:.2f}"
