"""Quant ideas B2, B3 and C1: the desk's own B and C signals, traded in the stock (2026-12-25).

The signal is the live desk's, unchanged - signals.evaluate_symbol with the long v14 / short v10 params,
1-minute closes, the 21 EMA on 5-minute bars, previous session's pivots + OI, till 13:00. What changes is
what is bought and for how long (strategies.py, "the quant ideas"):

  B2       every B signal: the stock for delivery, Rs 35,000, at the signal minute's close. Stop one daily
           ATR under the entry. Out at 15:15 two sessions later. B2-D1 / B2-D3: one / three later.
  B3       B2, but only signals a win-chance formula gives 50% or more (class Score).
  C1       every C signal: the stock sold short for the day, Rs 35,000, stop one daily ATR over the
           entry, out 15:15.
  C1-PUT   the ATM put instead, 1 lot, out when the STOCK reaches that stop, or 15:15.
  C1-WARN  B2, without the B signals in a stock whose C signal has already fired that day.

One a stock a day, 3 open in the book, 15 a day, never a second position in a stock already held - the
desk's limits. A stop is tested on each minute's low (a short: high); a session that opens past it fills
at the open, because an overnight gap is real. A dividend, split or bonus while a stock is held is
followed: later prices are turned back to the scale of the entry, so the profit includes it.

Positions open when the range ends run on to their own exit, without new entries.
"""
import datetime as dt
import math
from collections import defaultdict

from . import costs, db, hold_study, hour_swing, idea_check, trend_study
from .config import S, ist_time
from .gate import assess, contract_tick, fill_price, step_too_costly
from .ledger import Ledger
from .position import PREMIUM_FLOOR, Position, close_position
from .signals import evaluate_symbol, initial_state
from .strategies import is_stock, leg_of, setup_for_leg

INDEX = "NIFTY"
BIG_ACTION = 0.02           # an adjust factor further than this from 1 is a split or a bonus


# ---------------- B3's formula ----------------

class Score:
    """The win chance of a B signal, 0 to 1, from the facts fixed in strategies.IDEA_B3.

    A logistic regression with a small ridge - the plainest formula that turns facts into a chance. It is
    refitted on the first session of a month, only on signals whose trade had already FINISHED before
    that session, so nothing it learns from was unknown at the time. A missing fact counts as average.
    """

    def __init__(self, spec):
        self.spec = spec
        self.examples = []          # (session it finished, [facts], won)
        self.weights = self.centre = self.spread = None
        self.trained = 0
        self._month = None

    def learn(self, finished, facts, won):
        self.examples.append((finished, facts, won))

    def start_day(self, day):
        # Before the first formula exists, every session tries; after that, once a month.
        if self.weights is None or (day.year, day.month) != self._month:
            self.fit([(x, y) for d, x, y in self.examples if d < day])
            self._month = (day.year, day.month)

    def fit(self, examples):
        if len(examples) < self.spec["minTrained"] or len({y for _, y in examples}) < 2:
            return
        k = len(self.spec["facts"])
        self.centre, self.spread = [], []
        for j in range(k):
            xs = [x[j] for x, _ in examples if x[j] is not None]
            m = sum(xs) / len(xs) if xs else 0.0
            sd = math.sqrt(sum((x - m) ** 2 for x in xs) / len(xs)) if xs else 0.0
            self.centre.append(m)
            self.spread.append(sd if sd > 1e-9 else 1.0)
        rows = [(self._scaled(x), 1.0 if y else 0.0) for x, y in examples]
        w = [0.0] * (k + 1)
        for _ in range(25):                                 # Newton's method
            grad = [0.0] + [self.spec["ridge"] * v for v in w[1:]]
            hess = [[(self.spec["ridge"] if i == j and i else 0.0) for j in range(k + 1)] for i in range(k + 1)]
            for x, y in rows:
                p = _chance(w, x)
                g = max(p * (1 - p), 1e-9)
                for i in range(k + 1):
                    grad[i] += (p - y) * x[i]
                    for j in range(k + 1):
                        hess[i][j] += g * x[i] * x[j]
            step = _solve(hess, grad)
            w = [a - b for a, b in zip(w, step)]
            if max(abs(s) for s in step) < 1e-8:
                break
        self.weights, self.trained = w, len(examples)

    def _scaled(self, facts):
        return [1.0] + [0.0 if v is None else (v - m) / s for v, m, s in zip(facts, self.centre, self.spread)]

    def chance(self, facts):
        """None while it has not seen enough finished signals."""
        return None if self.weights is None else _chance(self.weights, self._scaled(facts))


def _chance(w, x):
    z = sum(a * b for a, b in zip(w, x))
    return 1 / (1 + math.exp(-max(-35.0, min(35.0, z))))


def _solve(a, b):
    """Gaussian elimination with pivoting, for the few rows of the formula."""
    n = len(b)
    m = [row[:] + [v] for row, v in zip(a, b)]
    for i in range(n):
        p = max(range(i, n), key=lambda r: abs(m[r][i]))
        m[i], m[p] = m[p], m[i]
        for r in range(i + 1, n):
            f = m[r][i] / m[i][i]
            for c in range(i, n + 1):
                m[r][c] -= f * m[i][c]
    out = [0.0] * n
    for i in reversed(range(n)):
        out[i] = (m[i][n] - sum(m[i][c] * out[c] for c in range(i + 1, n))) / m[i][i]
    return out


# ---------------- one position ----------------

def scaled(bar, scale):
    if scale == 1.0:
        return bar
    return dict(bar, open=bar["open"] / scale, high=bar["high"] / scale, low=bar["low"] / scale,
                close=bar["close"] / scale)


def stock_exit(position, bar):
    """(price, reason) when this minute takes the stock out at its stop, else None."""
    stop = position.stop
    if position.context["cash"]["side"] == "SHORT":
        return (max(bar["open"], stop), "stop") if bar["high"] >= stop else None
    return (min(bar["open"], stop), "stop") if bar["low"] <= stop else None


def scale_for(last, opened, factor):
    """How far prices moved scale on an ex-date. The factor - unless the minute data is already on the
    new scale (Dhan back-adjusts a few stocks): then the open sits next to the last price as it is."""
    if abs(factor - 1) <= BIG_ACTION or not last or not opened:
        return factor
    return 1.0 if abs(math.log(opened / last)) < abs(math.log(opened / (last * factor))) else factor


def _position(signal, strategy, day, price, qty, opt, expiry, strike, gate):
    level = signal.level
    return Position(
        symbol=signal.symbol, setup=signal.setup, trading_date=day.isoformat(),
        strategy_id=strategy["id"], strategy_version=strategy["version"], option_type=opt, expiry=expiry,
        strike=strike, qty=qty, entry=price, entry_at=signal.at, risk_per_unit=0.0, risk_capped=False,
        stop=0.0, target=price, gate=gate,
        context={"pivot": level.pivot, "pivotValue": level.pivot_value, "levelStrike": level.strike,
                 "levelKind": level.kind, "skew": None if level.skew() == float("inf") else level.skew(),
                 "gapPct": level.gap_pct, "spotAtEntry": signal.spot, "emaAtEntry": signal.ema,
                 "retracement": signal.retracement, "adr": getattr(signal, "adr", None), "scale": 1.0})


def open_stock(signal, strategy, day, atr, lots=1):
    """The stock at the signal minute's close. None when one share costs more than a trade may."""
    risk, side = strategy["risk"], strategy["sides"][signal.setup]
    shares = hour_swing.stock_shares(signal.spot, risk, lots)
    if shares < 1:
        return None
    p = _position(signal, strategy, day, signal.spot, shares, "EQ", None, None, "clear")
    p.context["cash"] = {"side": side, "product": risk["product"], "leverage": 1,
                         "entryValue": round(signal.spot * shares, 2),
                         "rupeesPerTrade": risk["cashPerTradeRupees"] * lots}
    p.context["tick"] = costs.TICK
    away = atr * risk["stopAtr"]
    p.stop = p.entry + away if side == "SHORT" else max(PREMIUM_FLOOR, p.entry - away)
    p.risk_per_unit = away
    p.context["idea"] = {"atr": atr, "stop": p.stop}
    if lots != 1:
        p.context["lots"] = lots
    return p


# ---------------- the run ----------------

class Book:
    def __init__(self, strategy, floors, ledger):
        self.strategy, self.floors, self.ledger = strategy, floors, ledger
        self.params, self.risk = strategy["params"], strategy["risk"]
        self.setup = strategy["setups"][0]
        self.leg = leg_of(strategy, self.setup)
        self.stock = is_stock(strategy)
        self.score = Score(self.params["score"]) if self.params.get("score") else None
        self.open, self.closed = [], []
        self.shadows, self.finished = [], []        # B3: every B signal's trade, taken or not
        self.notes = {"signals": 0, "rejected": defaultdict(int), "skipped": defaultdict(int),
                      "bySetup": defaultdict(int), "symbols": 0, "incomplete": 0}


class Day:
    """What one session's replay reads: bars, NIFTY, options and daily ATRs, each fetched once."""

    def __init__(self, conn, day, prev, bars):
        self.conn, self.day, self.prev = conn, day, prev
        self.nifty = bars.pop(INDEX, [])
        self.bars = bars
        self.at = {s: {b["at"]: b for b in bs} for s, bs in bars.items()}
        self.minutes = sorted({m for at in self.at.values() for m in at})
        self._nifty_at, last, i = {}, None, 0
        for m in self.minutes:
            while i < len(self.nifty) and self.nifty[i]["at"] <= m:
                last = self.nifty[i]["close"]
                i += 1
            self._nifty_at[m] = last
        self._atr, self._expiry, self._options = {}, {}, {}

    def index(self, minute):
        """NIFTY's last close by `minute`; a position closed on an earlier print reads that minute."""
        return self._nifty_at.get(minute)

    def index_move(self, minute):
        now = self.index(minute)
        return (now / self.nifty[0]["open"] - 1) * 100 if now and self.nifty else None

    def atr(self, symbol, price, sessions):
        if symbol not in self._atr:
            rows = trend_study.daily_rows(self.conn, [symbol], self.prev, sessions + 1).get(symbol, [])
            self._atr[symbol] = hold_study.daily_atr_pct(rows)
        pct = self._atr[symbol]
        return None if not pct else pct / 100 * price

    def days_to_expiry(self, symbol):
        if symbol not in self._expiry:
            self._expiry[symbol] = db.levels_expiry(self.conn, self.prev, symbol)
        expiry = self._expiry[symbol]
        return (expiry - self.day).days if expiry else None

    def put(self, symbol):
        """(expiry, by_strike, band) of the stock's nearest put series today."""
        if symbol not in self._options:
            expiry = db.entry_expiry(self.conn, self.day, symbol)
            self._options[symbol] = ((None, {}, {}) if expiry is None
                                     else (expiry,) + tuple(db.option_day(self.conn, self.day, symbol, expiry, "PE")))
        return self._options[symbol]


def open_put(book, signal, plan, today, minute, atr, lots):
    """C1-PUT: the ATM put at the signal minute, through the desk's own option checks."""
    strategy, risk, notes = book.strategy, book.risk, book.notes
    expiry, by_strike, band = today.put(signal.symbol)
    picked = db.atm_strike_at(by_strike, band, minute) if by_strike else None
    if picked is None:
        notes["skipped"]["no option data for the stock" if not by_strike
                         else "no at-the-money strike at the entry minute"] += 1
        return None
    strike, bar = picked
    result = assess(bar, db.strike_day_stats(today.conn, today.prev, signal.symbol, expiry, strike, "PE"),
                    db.chain_max_oi(today.conn, today.prev, signal.symbol, expiry, "PE"),
                    db.liquidity_row(today.conn, today.day, signal.symbol), plan.lot_size, book.params, book.floors)
    if not result.ok:
        notes["rejected"][result.reason or "illiquid"] += 1
        return None
    tick = contract_tick(by_strike[strike].values())
    if step_too_costly(tick, plan.lot_size, risk["stepCostRupees"], book.params["maxStepCostOfRiskPct"]):
        notes["rejected"]["step-too-costly"] += 1
        return None
    price = fill_price(bar)
    p = _position(signal, strategy, today.day, price, plan.lot_size * risk["lots"] * lots, "PE", expiry, strike,
                  result.mark)
    # Nothing is stopped on the premium: the most it can lose is the premium.
    p.stop, p.risk_per_unit = PREMIUM_FLOOR, price
    p.context.update(tick=tick, idea={"atr": atr, "stockStop": signal.spot + atr * risk["stopAtr"]})
    if lots != 1:
        p.context["lots"] = lots
    return p


def step(p, today, minute, flatten):
    """One minute of a held position: (price, at, reason) when it ends, else None."""
    if minute <= p.entry_at:
        return None
    if minute.time() >= flatten and p.context["holdUntil"] <= today.day.isoformat():
        return p.last_price, p.last_at, "time-exit"
    bar = today.at.get(p.symbol, {}).get(minute)
    if p.option_type == "EQ":
        if bar is None:
            return None
        bar = scaled(bar, p.context["scale"])
        p.last_price, p.last_at = bar["close"], minute
        done = stock_exit(p, bar)
        return (done[0], minute, done[1]) if done else None

    _, by_strike, band = today.put(p.symbol)
    option = by_strike.get(p.strike, {}).get(minute)
    if option is not None:
        p.last_price, p.last_at = option["close"], minute
    elif minute in band and not band[minute][0] <= p.strike <= band[minute][1]:
        return p.last_price, p.last_at, "out-of-band"
    if bar is not None and bar["high"] >= p.context["idea"]["stockStop"]:
        return p.last_price, minute, "stop"
    return None


def finish(p, today, price, at, reason):
    close_position(p, price, at, reason)
    start, now = p.context["idea"].get("niftyIn"), today.index(at)
    if now is None and today.nifty:
        now = today.nifty[-1]["close"]
    p.context["idea"].update(niftyOut=now, niftyPct=(now / start - 1) * 100 if start and now else None)


def replay_day(conn, book, day, prev, entries):
    from . import runner                                # late: the runner imports this module
    params, notes, sid = book.params, book.notes, book.strategy["id"]
    cutoff, flatten = ist_time(params["entryCutoffIst"]), ist_time(params["flattenIst"])

    plans = {}
    if entries:
        universe = db.option_universe(conn, day)
        if universe:
            plans = runner._session_plans(conn, day, prev, [book.strategy], universe)[sid]
        else:
            notes["skipped"]["no option universe for the month"] += 1
    held = {p.symbol for p in book.open + book.shadows}
    need = sorted(set(plans) | held)
    if not need:
        return
    today = Day(conn, day, prev, db.spot_bars(conn, day, need + [INDEX]))
    if book.score:
        book.score.start_day(day)

    # An ex-date this morning: what is held is read on the new scale from here on.
    if held:
        for symbol, actions in db.corporate_actions(conn, sorted(held), prev, day).items():
            factor = math.prod(f for _, f in actions)
            first = today.bars.get(symbol)
            for p in book.open + book.shadows:
                if p.symbol == symbol:
                    p.context["scale"] *= scale_for(p.last_price * p.context["scale"],
                                                    first[0]["open"] if first else None, factor)

    symbols = sorted(s for s in plans if today.bars.get(s))
    notes["symbols"] = max(notes["symbols"], len(symbols))
    period, interval = params["emaPeriod"], params["emaIntervalMinutes"]
    seeds = runner._seed_closes(conn, day, prev, symbols, period, interval) if symbols else {}
    clocks = {s: runner.SymbolClock(period, interval, seeds.get(s, [])) for s in symbols}
    states = {s: initial_state(plans[s]) for s in symbols}
    warn = {s: initial_state(plans[s]) for s in symbols} if params.get("skipAfterC") else {}
    warned, taken = set(), 0

    def close(p, price, at, reason):
        finish(p, today, price, at, reason)
        book.closed.append(p)
        book.open = [q for q in book.open if q is not p]
        if book.ledger is not None:
            book.ledger.close(p)

    def close_shadow(p, price, at, reason):
        finish(p, today, price, at, reason)
        book.shadows = [q for q in book.shadows if q is not p]
        book.finished.append(p)
        book.score.learn(day, p.context["facts"], idea_check.net_of(p) > 0)

    def enter(symbol, signal, minute):
        nonlocal taken
        atr = today.atr(symbol, signal.spot, book.risk["atrSessions"])
        if atr is None:
            notes["rejected"]["no daily ATR yet"] += 1
            return
        until = hour_swing._hold_until(conn, day, params["holdSessions"]).isoformat()
        chance = facts = None
        if book.score:
            facts = [(minute.hour * 60 + minute.minute) - hour_swing.SESSION_START,
                     (today.bars[symbol][0]["open"] / plans[symbol].close - 1) * 100,
                     today.index_move(minute), (signal.spot / signal.ema - 1) * 100, today.days_to_expiry(symbol)]
            chance = book.score.chance(facts)
            shadow = open_stock(signal, book.strategy, day, atr)
            if shadow is not None:
                shadow.context.update(holdUntil=until, facts=facts, chance=chance)
                shadow.context["idea"]["niftyIn"] = today.index(minute)
                book.shadows.append(shadow)
            if chance is None:
                notes["rejected"][f"score still learning (needs {params['score']['minTrained']} finished signals)"] += 1
                return
            if chance < params["score"]["minChance"]:
                notes["rejected"]["score under 50%"] += 1
                return
        if len(book.open) >= params["maxOpenTrades"]:
            notes["rejected"]["book full"] += 1
            return
        if any(p.symbol == symbol for p in book.open):
            notes["rejected"]["already holding the stock"] += 1
            return
        if taken >= params["maxTradesPerDay"]:
            notes["rejected"]["daily cap"] += 1
            return
        lots = book.ledger.lots_now() if book.ledger is not None else 1
        if book.stock:
            p = open_stock(signal, book.strategy, day, atr, lots)
            if p is None:
                notes["rejected"]["price over the rupees a trade"] += 1
        else:
            p = open_put(book, signal, plans[symbol], today, minute, atr, lots)
        if p is None:
            return
        if book.ledger is not None and not book.ledger.fits(book.open, p):
            notes["rejected"]["not enough capital (ledger)"] += 1
            book.ledger.skip()
            return
        p.context["holdUntil"] = until
        p.context["idea"].update(niftyIn=today.index(minute), holdUntil=until)
        if chance is not None:
            p.context["idea"].update(winChance=round(chance, 4), trainedOn=book.score.trained,
                                     facts=dict(zip(params["score"]["facts"], facts)))
        states[symbol].trades_today += 1
        taken += 1
        book.open.append(p)

    for minute in today.minutes:
        # What is held first: a stop this minute frees its slot and its money for this minute's signals.
        for p in list(book.open):
            done = step(p, today, minute, flatten)
            if done:
                close(p, *done)
        for p in list(book.shadows):
            done = step(p, today, minute, flatten)
            if done:
                close_shadow(p, *done)
        if minute.time() >= cutoff:
            continue                                    # no entry after this, so nothing left to watch
        for symbol in symbols:
            bar = today.at[symbol].get(minute)
            if bar is None:
                continue
            clock = clocks[symbol]
            clock.push_minute(bar)

            def fired(state, leg):
                return evaluate_symbol(plans[symbol], state, params, bar["close"], clock.value,
                                       clock.last_bar_close, minute, True, {leg}, low=bar["low"], high=bar["high"])
            if symbol in warn and symbol not in warned and fired(warn[symbol], "C"):
                warned.add(symbol)
            signal = fired(states[symbol], book.leg)
            if signal is None:
                continue
            signal.setup = setup_for_leg(book.strategy, signal.setup)
            notes["signals"] += 1
            notes["bySetup"][signal.setup] += 1
            if symbol in warned:
                notes["rejected"]["C fired in this stock today"] += 1
                continue
            enter(symbol, signal, minute)

    # A session whose bars stop before 15:15 (the closing-auction era ends at 15:14).
    for p in list(book.open):
        if p.context["holdUntil"] <= day.isoformat():
            close(p, p.last_price, p.last_at, "time-exit")
    for p in list(book.shadows):
        if p.context["holdUntil"] <= day.isoformat():
            close_shadow(p, p.last_price, p.last_at, "time-exit")


def run_range(conn, strategies, start, end, floors, on_progress=None, capital=None, lot_step=None,
              fixed_capital=False):
    """Replays [start, end] for one idea. Returns (positions, notes, ledger, sessions, check lines)."""
    ledger = Ledger(capital, lot_step, fixed_capital) if capital else None
    book = Book(strategies[0], floors, ledger)
    days = db.trading_days(conn, start, end + dt.timedelta(days=book.params["holdSessions"] * 3 + 10))
    in_range = [d for d in days if d <= end]
    if not in_range:
        raise SystemExit(f"no trading days between {start} and {end}")
    for i, day in enumerate(days, 1):
        entries = day <= end
        if not entries and not (book.open or book.shadows):
            break
        prev = db.previous_trading_day(conn, day)
        if prev is None:
            continue
        if ledger is not None:
            ledger.start_day(day)
        replay_day(conn, book, day, prev, entries)
        if ledger is not None:
            ledger.end_day()
        if on_progress and entries and i % S.PROGRESS_EVERY == 0:
            on_progress(i, len(in_range), day)
    # The end of the data: closed on the last price seen.
    for p in book.open:
        close_position(p, p.last_price, p.last_at, "eod-flatten")
        book.closed.append(p)
        if ledger is not None:
            ledger.close(p)
    check = idea_check.lines(book.closed, book.strategy["name"], INDEX, extra=notes_for(book),
                             before_ten=book.leg == "B")
    return book.closed, book.notes, ledger, len(in_range), check


def notes_for(book):
    """What this idea's result has to be read with."""
    out = []
    if book.setup in ("B2-D1", "B2-D3"):
        out.append("Day 2 (setup B2) is the main test, fixed beforehand. This run is only a record.")
    if book.leg == "B":
        out.append("'Before 10:00' was first seen in data from 23 Oct 2025 on. Judge it on older dates.")
    if book.setup == "C1":
        out.append("A stock locked at its upper circuit cannot be bought back; the backtest cannot see that.")
    if book.setup == "C1-PUT":
        out.append("Slippage here is 1% of the premium each way - an assumption, the archive has no bid / ask.")
    if book.score:
        def side(ps, name):
            if not ps:
                return f"  {name:<22}none"
            nets = [idea_check.net_of(p) for p in ps]
            return (f"  {name:<22}{len(ps):>5} signals  {sum(n > 0 for n in nets) / len(ps) * 100:.0f}% won  "
                    f"{idea_check.rs(sum(nets) / len(nets))} a trade after costs")
        scored = [p for p in book.finished if p.context["chance"] is not None]
        least = book.params["score"]["minChance"]
        out += ["Did the score help? Every B signal after the formula was ready, taken or not:",
                side([p for p in scored if p.context["chance"] >= least], "score 50% or more"),
                side([p for p in scored if p.context["chance"] < least], "score under 50%"),
                f"  ({len(book.finished) - len(scored)} earlier signals were used only to learn from)",
                "The score cannot repair a signal with no edge: read this only if B2 itself passes."]
    return out
