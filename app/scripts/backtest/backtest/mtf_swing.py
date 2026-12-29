"""The MTF swing: a stock that has gone sideways for a week or two in one of the strongest sectors, bought
on Kotak Neo's Margin Trading Facility (2026-12-29, Gaurav's rules). Backtest only, long only.

  sectors  only stocks of the 3 sectors with the best return over the last month (MTF-1M: 21 sessions) or
           quarter (MTF-3M: 63), ranked every morning at the close before (sector_returns.py).
  chart    15-minute candles, and the week's Fibonacci pivots from the week before (P, 0.382 / 0.618 /
           1.0 of its range).
  point 1  every 15-minute CLOSE of the last 5 to 10 sessions lies between S1 and R2 of its own week.
           Wicks do not count. The signal day is the newest of those sessions.
  point 2  the 55 EMA crosses over the 144 EMA. That candle's close is the signal, so the cross has to
           come while the stock is still in the range.
  order    the volume of the range by price, 24 rows, from the candle the range began with (at most 10
           sessions back) to the signal: a limit buy in the middle of the heaviest row. No order if the
           price is already under it. It waits for the rest of the signal day (day 1) and day 2, and is
           cancelled earlier if a candle closes with the 55 EMA back under the 144.
  size     Rs 10,000 of own money at a flat 4x = up to Rs 40,000 of stock. 5 positions, one a stock,
           Rs 60,000 of own money in all.
  stop     the second pivot under the entry, from the week it is bought in; it does not move with later
           weeks. R is the distance to it.
  trail    nothing until 2R; there the stop goes to 1.5R, at 3R to 2.5R, at 4R to 3.5R, and on.
  time     10 trading days with the entry day the first: out at 15:15 on the tenth, whatever it is doing.
  charges  charges.py MTF_RATES: statutory + interest on the borrowed 75% for every calendar day held
           + pledge, unpledge and the DP charge.

How a run goes. First every stock is read on its own, for its signals (`find_signals`): they depend on
nothing but the stock and the sector ranking. Then the days are replayed minute by minute, only for the
stocks with an order or a position (`Book`), because only there the 5 places are shared.

What a minute can and cannot say:
  - An order fills when the minute's low reaches it, at the limit - or at the open, if that is lower.
  - The minute it fills in can also stop it out (the low came at or after the fill), but cannot trail it
    (the high may have come before).
  - After that the stop is tested on the low first, then the trail on the high. A session that opens
    under the stop sells at its open.
  - A stock whose order is reached while 5 positions are held is a missed trade; the order is gone.

Prices run on one adjusted scale, so splits, bonuses and dividends do not look like moves; a trade is
written on the scale of its entry day and its profit includes a dividend. A 40% jump the archive has no
factor for (a demerger) restarts the averages, and closes a position at the price before it.
"""
import datetime as dt
import math
from bisect import bisect_left, bisect_right
from collections import defaultdict

from . import costs, db, idea_check, sector_returns
from .config import IST, S, ist_time
from .ledger import Ledger
from .levels import fib_pivots
from .position import Position, close_position
from .signals import Ema

INDEX = "NIFTY"
TICK = 0.05
WARM_UP_DAYS = 100              # calendar days of 15-minute closes before the range: 4 x the 144 EMA
CARRY_DAYS = 30                 # calendar days past the range open positions may run into
BREAK_MOVE = 0.40


# ---------------- one stock ----------------

class Prices:
    """What turns one stock's archive prices into one scale, and its weekly pivots."""

    def __init__(self, symbol, daily, actions=()):
        self.symbol = symbol
        self.actions = sorted(actions)
        weeks = {}
        for d, _, high, low, close, _ in daily:
            f = self.factor(d)
            w = weeks.get(d.isocalendar()[:2])
            if w is None:
                weeks[d.isocalendar()[:2]] = [high * f, low * f, close * f]
            else:
                w[0], w[1], w[2] = max(w[0], high * f), min(w[1], low * f), close * f
        self._weeks = sorted(weeks)
        self._hlc = weeks
        self._pivots = {}

    def factor(self, day):
        """Multiply a price of `day` by this for the adjusted scale: every action after it."""
        f = 1.0
        for ex_date, factor in self.actions:
            if ex_date > day:
                f *= factor
        return f

    def pivots(self, day):
        """The week's pivots, adjusted: from the last week the stock traded before this one."""
        week = tuple(day.isocalendar()[:2])
        if week not in self._pivots:
            k = bisect_left(self._weeks, week)
            self._pivots[week] = fib_pivots(*self._hlc[self._weeks[k - 1]]) if k else None
        return self._pivots[week]


def second_pivot_below(pivots, price, count=2):
    """(name, price) of the `count`-th pivot strictly under a price, or None: at P that is S2, between
    P and R1 it is S1."""
    below = sorted(((v, k) for k, v in (pivots or {}).items() if v < price - 1e-9), reverse=True)
    return (below[count - 1][1], below[count - 1][0]) if len(below) >= count else None


def heaviest_price(bars, rows, near):
    """The middle of the price row that traded the most, over 1-minute bars (low, high, volume).

    The range's low to high is cut into `rows` equal rows and each minute's volume is shared over the
    rows it touched. Of two equal rows the one nearer to `near` is taken. None without volume.
    """
    bars = [(l, h, v) for l, h, v in bars if v > 0]
    if not bars:
        return None
    low, high = min(b[0] for b in bars), max(b[1] for b in bars)
    if high - low < 1e-9:
        return low
    step = (high - low) / rows
    volume = [0.0] * rows
    for l, h, v in bars:
        first = min(rows - 1, int((l - low) / step))
        last = min(rows - 1, int((h - low) / step))
        if first == last or h - l < 1e-12:
            volume[first] += v
            continue
        for r in range(first, last + 1):
            top, bottom = low + (r + 1) * step, low + r * step
            volume[r] += v * max(0.0, min(h, top) - max(l, bottom)) / (h - l)
    most = max(volume)
    middles = [low + (r + 0.5) * step for r in range(rows) if volume[r] >= most * (1 - 1e-9)]
    return min(middles, key=lambda p: abs(p - near))


def tick_down(price, tick=TICK):
    return round(math.floor(price / tick + 1e-6) * tick, 2)


def find_signals(prices, closes, params, sector, ranks, start, end, funnel, volumes):
    """The stock's signals in [start, end], oldest first.

    `closes` are its 15-minute closes [(candle start, close)] in archive prices, oldest first, and
    `volumes(first minute, last minute)` gives its 1-minute (at, low, high, volume) between two times.
    """
    fast, slow = Ema(params["emaFast"]), Ema(params["emaSlow"])
    minutes = dt.timedelta(minutes=params["candleMinutes"])
    out, waiting = [], None
    sessions, first_of = [], []             # the sessions seen, and the index of each one's first candle
    last_outside, before, before_over = -1, None, None
    factor, pivots = 1.0, None

    for i, (at, raw) in enumerate(closes):
        day = at.date()
        if not sessions or sessions[-1] != day:
            sessions.append(day)
            first_of.append(i)
            factor, pivots = prices.factor(day), prices.pivots(day)
        close = raw * factor
        if before is not None and abs(close / before - 1) > BREAK_MOVE:
            fast, slow, before_over, last_outside = Ema(params["emaFast"]), Ema(params["emaSlow"]), None, i - 1
        before = close
        f, s = fast.push(close), slow.push(close)
        if pivots is None or not pivots[params["rangeLow"]] <= close <= pivots[params["rangeHigh"]]:
            last_outside = i
        over = f > s if f is not None and s is not None else None
        crossed = over is True and before_over is False
        before_over = over

        if waiting is not None and over is False:
            waiting["cancelAt"] = at + minutes
            waiting = None
        if not crossed or not start <= day <= end:
            continue
        funnel["crosses"] += 1

        # Point 1. The oldest candle the range may start with, and the newest it must have started by.
        need, most = params["rangeSessionsMin"], params["rangeSessionsMax"]
        if len(sessions) < need or last_outside >= first_of[-need]:
            funnel["not in the range"] += 1
            continue
        funnel["in the range"] += 1
        begin = max(last_outside + 1, first_of[-min(most, len(sessions))])

        place = ranks.place(day, sector)
        if place is None:
            funnel["no sector ranking yet"] += 1
            continue
        if place[0] > params["topSectors"]:
            funnel["sector not in the top 3"] += 1
            continue
        funnel["all points met"] += 1

        known = at + minutes                # the candle has closed: nothing before this minute is used
        bars = []
        for t, low, high, volume in volumes(closes[begin][0], known):
            k = prices.factor(t.date())
            bars.append((low * k, high * k, volume / k))
        heavy = heaviest_price(bars, params["profileRows"], close)
        if heavy is None:
            funnel["no volume in the archive"] += 1
            continue
        limit = tick_down(heavy / factor)
        if raw < limit:
            funnel["price already under the high-volume price"] += 1
            continue
        waiting = {"symbol": prices.symbol, "day": day, "at": known, "cancelAt": None, "limit": limit,
                   "scale": factor, "close": raw, "emaFast": f / factor, "emaSlow": s / factor,
                   "sector": sector, "sectorPlace": place[0], "sectorReturnPct": place[1],
                   "rangeFrom": closes[begin][0].date(),
                   "rangeSessions": len(sessions) - bisect_right(first_of, begin) + 1}
        out.append(waiting)
    return out


# ---------------- the book ----------------

class Book:
    def __init__(self, strategy, prices, days, ledger):
        self.strategy, self.prices, self.days, self.ledger = strategy, prices, days, ledger
        self.params, self.risk = strategy["params"], strategy["risk"]
        self.setup = strategy["setups"][0]
        self.place_of = {d: i for i, d in enumerate(days)}
        self.open, self.closed, self.orders = [], [], []
        self.index = None                       # NIFTY's last price seen
        self.notes = {"signals": 0, "rejected": defaultdict(int), "skipped": defaultdict(int),
                      "bySetup": defaultdict(int), "symbols": len(prices), "incomplete": 0}

    def symbols(self):
        return sorted({p.symbol for p in self.open} | {o["symbol"] for o in self.orders})

    # -- leaving --
    def sell(self, p, price, at, reason):
        idea = p.context["idea"]
        entered = dt.date.fromisoformat(p.trading_date)
        idea["daysHeld"] = self.place_of[at.date()] - self.place_of[entered] + 1
        idea["interestDays"] = (at.date() - entered).days
        bought = idea.pop("niftyAtEntry", None)
        idea["niftyPct"] = (self.index / bought - 1) * 100 if bought and self.index else None
        close_position(p, price, at, reason)
        self.open.remove(p)
        self.closed.append(p)
        if self.ledger is not None:
            self.ledger.close(p)

    def _stopped(self, p, bar, at):
        if bar["low"] > p.stop:
            return False
        self.sell(p, min(bar["open"], p.stop), at, "trail-stop" if p.stop > p.entry else "stop")
        return True

    def _trail(self, p, high, at):
        """The stop follows by 0.5R from 2R on, one whole R at a time."""
        start, gap, step = self.risk["trailStartR"], self.risk["trailGapR"], self.risk["trailStepR"]
        r = p.risk_per_unit
        gained = (high - p.entry) / r + 1e-9
        if gained < start:
            return
        reached = start + math.floor((gained - start) / step) * step
        stop = p.entry + (reached - gap) * r
        if stop > p.stop + 1e-9:
            p.stop, p.target = stop, p.entry + (reached + step) * r
            p.step = 2 + int(round((reached - start) / step))
            p.ladder.append({"at": at, "step": p.step, "stop": stop, "target": p.target,
                             "locked": (stop - p.entry) * p.qty})

    # -- entering --
    def _scaled(self, symbol, bar, day, scale):
        """An archive minute on the scale a trade or an order is written in."""
        k = self.prices[symbol].factor(day) / scale
        if abs(k - 1) < 1e-12:
            return bar
        return dict(bar, open=bar["open"] * k, high=bar["high"] * k, low=bar["low"] * k, close=bar["close"] * k)

    def _buy(self, order, bar, at, day):
        """The order was reached in this minute (`bar` in the day's own prices)."""
        rejected, risk, symbol = self.notes["rejected"], self.risk, order["symbol"]
        prices = self.prices[symbol]
        scale = prices.factor(day)
        limit = tick_down(order["limit"] * order["scale"] / scale)
        price = min(bar["open"], limit)
        if any(p.symbol == symbol for p in self.open):
            rejected["already holding the stock"] += 1
            return
        if len(self.open) >= self.params["maxOpenTrades"]:
            rejected["5 positions already open"] += 1
            return
        shares = int(risk["ownMoneyRupees"] * risk["leverage"] // price)
        if shares < 1:
            rejected["one share is over the size of a trade"] += 1
            return
        pivots = prices.pivots(day)
        level = second_pivot_below({k: v / scale for k, v in (pivots or {}).items()}, price,
                                   risk["stopPivotsBelow"])
        stop = tick_down(level[1]) if level else 0.0
        if stop <= 0 or stop >= price:
            rejected["no second pivot under the entry"] += 1
            return
        own = price * shares / risk["leverage"]
        used = sum(p.context["cash"]["ownMoney"] for p in self.open)
        if used + own > risk["budgetRupees"] + 1e-6:
            rejected["over the Rs 60,000 budget"] += 1
            return
        held = self.place_of[day] + self.params["holdSessions"] - 1
        r = price - stop
        p = Position(
            symbol=symbol, setup=self.setup, trading_date=day.isoformat(), strategy_id=self.strategy["id"],
            strategy_version=self.strategy["version"], option_type="EQ", expiry=None, strike=None, qty=shares,
            entry=price, entry_at=at, risk_per_unit=r, risk_capped=False, stop=stop,
            target=price + risk["trailStartR"] * r,
            context={
                "pivot": "POC", "pivotValue": limit, "levelStrike": None, "levelKind": "support", "skew": None,
                "gapPct": None, "spotAtEntry": price, "emaAtEntry": order["emaFast"] * order["scale"] / scale,
                "retracement": None, "tick": TICK, "scale": scale,
                "holdUntil": self.days[held].isoformat() if held < len(self.days) else None,
                "cash": {"side": "LONG", "product": risk["product"], "leverage": risk["leverage"],
                         "entryValue": round(price * shares, 2), "ownMoney": round(own, 2)},
                "idea": {"sector": order["sector"], "sectorPlace": order["sectorPlace"],
                         "sectorReturnPct": round(order["sectorReturnPct"], 2),
                         "signalAt": order["at"].isoformat(), "rangeFrom": order["rangeFrom"].isoformat(),
                         "rangeSessions": order["rangeSessions"], "highVolumePrice": limit,
                         "stop": stop, "stopPivot": level[0], "riskPct": round(r / price * 100, 2),
                         "niftyAtEntry": self.index}})
        if self.ledger is not None and not self.ledger.fits(self.open, p):
            rejected["not enough capital (ledger)"] += 1
            self.ledger.skip()
            return
        self.open.append(p)
        # The rest of this minute is still ahead of the fill.
        if not self._stopped(p, bar, at):
            p.last_price = bar["close"]

    # -- a session --
    def day(self, day, new_orders, bars):
        """`new_orders` are the day's signals; `bars` {symbol: its 1-minute bars today} for them, for the
        orders carried from yesterday, for the open positions and for NIFTY."""
        flatten = ist_time(self.params["exitIst"])
        self.orders += new_orders
        self.orders.sort(key=lambda o: (o["sectorPlace"], o["at"], o["symbol"]))
        index_at = {b["at"]: b["close"] for b in bars.get(INDEX, ())}
        by_minute = defaultdict(dict)
        for symbol in self.symbols():
            for bar in bars.get(symbol, ()):
                by_minute[bar["at"]][symbol] = bar

        # A jump overnight that no factor explains: what is held is not the same share any more.
        for p in list(self.open):
            first = (bars.get(p.symbol) or [None])[0]
            if first and abs(self._scaled(p.symbol, first, day, p.context["scale"])["open"] / p.last_price - 1) > BREAK_MOVE:
                self.sell(p, p.last_price, p.last_at, "corporate-action")

        for at in sorted(by_minute):
            self.index = index_at.get(at, self.index)
            for p in list(self.open):
                bar = by_minute[at].get(p.symbol)
                if at.time() >= flatten and self._last_day(p, day):
                    self.sell(p, p.last_price, p.last_at, "time-exit")
                    continue
                if bar is None:
                    continue
                bar = self._scaled(p.symbol, bar, day, p.context["scale"])
                if not self._stopped(p, bar, at):
                    p.last_price, p.last_at = bar["close"], at
                    self._trail(p, bar["high"], at)
            for order in list(self.orders):
                if at < order["at"]:
                    continue
                if order["cancelAt"] is not None and at >= order["cancelAt"]:
                    self.orders.remove(order)
                    self.notes["skipped"]["cancelled: the 55 EMA fell back under the 144"] += 1
                    continue
                bar = by_minute[at].get(order["symbol"])
                if bar is None:
                    continue
                if bar["low"] <= tick_down(order["limit"] * order["scale"] / self.prices[order["symbol"]].factor(day)) + 1e-9:
                    self.orders.remove(order)
                    self._buy(order, bar, at, day)

        # The session is over: the tenth day of a session whose minutes end before 15:15, and the orders.
        for p in list(self.open):
            if self._last_day(p, day):
                self.sell(p, p.last_price, p.last_at, "time-exit")
        waits = self.params["orderSessions"]
        for order in list(self.orders):
            if self.place_of[day] - self.place_of[order["day"]] + 1 >= waits:
                self.orders.remove(order)
                self.notes["skipped"][f"not filled in {waits} days"] += 1

    @staticmethod
    def _last_day(p, day):
        """The tenth day, once the stock has traded on it - a stock with no minutes that day is held to the
        next session it trades."""
        until = p.context["holdUntil"]
        return until is not None and day.isoformat() >= until and p.last_at.date() == day


# ---------------- the run ----------------

def run_range(conn, strategies, start, end, floors=None, on_progress=None, capital=None, lot_step=None,
              fixed_capital=False):
    """Replays [start, end]. Returns (positions, notes, ledger, sessions, check lines)."""
    strategy = strategies[0]
    params = strategy["params"]
    days = db.trading_days(conn, start, end + dt.timedelta(days=CARRY_DAYS))
    in_range = [d for d in days if d <= end]
    if not in_range:
        raise SystemExit(f"no trading days between {start} and {end}")

    def tick(done, day):
        # Also where a run on the VPS waits out market hours, so it is called while the stocks are read too.
        if on_progress:
            on_progress(done, len(in_range), day)

    sectors, shares = sector_returns.load_universe()
    # Sessions to calendar days, with room for holidays.
    since = start - dt.timedelta(days=int(params["sectorSessions"] * 1.6) + 20)
    ranks = sector_returns.load(conn, sectors, shares, since, end, params["sectorSessions"])

    # 1. every stock on its own
    warm = start - dt.timedelta(days=WARM_UP_DAYS)
    symbols = sorted(sectors)
    actions = db.corporate_actions(conn, symbols, warm - dt.timedelta(days=14), days[-1])
    daily = db.daily_ohlcv(conn, symbols, warm - dt.timedelta(days=14), days[-1])
    funnel, by_day, prices, found = defaultdict(int), defaultdict(list), {}, 0
    for n, symbol in enumerate(symbols):
        prices[symbol] = one = Prices(symbol, daily.get(symbol, ()), actions.get(symbol, ()))
        closes = db.candle_closes(conn, symbol, warm, end, params["candleMinutes"]) if daily.get(symbol) else []
        if closes:
            funnel["stocks read"] += 1
        for signal in find_signals(one, closes, params, sectors[symbol], ranks, start, end, funnel,
                                   lambda a, b, s=symbol: db.minute_volumes(conn, s, a, b)):
            by_day[signal["day"]].append(signal)
            found += 1
        if n % 5 == 0:
            tick(0, in_range[0])

    # 2. the days, minute by minute, for the stocks that have an order or a position
    ledger = Ledger(capital, None, fixed_capital) if capital else None
    book = Book(strategy, prices, days, ledger)
    book.notes["signals"] = book.notes["bySetup"][book.setup] = found
    for i, day in enumerate(days, 1):
        if day > end:
            book.orders = []                    # nothing is bought after the range
            if not book.open:
                break
        if ledger is not None:
            ledger.start_day(day)
        new = by_day.get(day, []) if day <= end else []
        need = sorted({o["symbol"] for o in new} | set(book.symbols()))
        if need:
            book.day(day, new, db.spot_bars(conn, day, need + [INDEX]))
        if ledger is not None:
            ledger.end_day()
        if day <= end and i % S.PROGRESS_EVERY == 0:
            tick(i, day)
    for p in list(book.open):
        book.sell(p, p.last_price, p.last_at, "eod-flatten")

    check = report(book, strategy, funnel, ranks, in_range[0], lot_step)
    return book.closed, book.notes, ledger, len(in_range), check


# ---------------- what is written under the run ----------------

def _table(title, rows):
    """A small table of (name, costed trades): trades, won, average and total after costs."""
    out = ["", title]
    for name, group in rows:
        nets = [r["net"] for r in group]
        out.append(f"  {name:<26}{len(nets):>5} trades  {sum(1 for x in nets if x > 0) / len(nets) * 100:>3.0f}% won  "
                   f"{idea_check.rs(sum(nets) / len(nets)):>10} a trade  {idea_check.rs(sum(nets)):>12}")
    return out


def report(book, strategy, funnel, ranks, first_day, lot_step=None):
    """The marks (idea_check.py) and, before them, where the signals went and what the trades were."""
    params, notes = strategy["params"], book.notes
    trades = sorted(book.closed, key=lambda p: p.entry_at)
    out = [f"HOW THE SIGNALS CAME ABOUT ({funnel['stocks read']} stocks read)",
           f"  55 EMA over the 144 on 15 minutes       {funnel['crosses']:>6}",
           f"  ... with the stock in the range         {funnel['in the range']:>6}",
           f"  ... and its sector in the top 3         {funnel['all points met']:>6}   all points met",
           f"  price already under the volume price   -{funnel['price already under the high-volume price']:>6}   no order"]
    if funnel["no volume in the archive"]:
        out.append(f"  no volume in the archive               -{funnel['no volume in the archive']:>6}   no order")
    if funnel["no sector ranking yet"]:
        out.append(f"  before the first sector ranking         {funnel['no sector ranking yet']:>6}   not counted above")
    out.append(f"  orders placed                           {notes['signals']:>6}")
    for reason, count in list(notes["skipped"].items()) + list(notes["rejected"].items()):
        out.append(f"    {reason:<37}-{count:>6}")
    out.append(f"  TRADES                                  {len(trades):>6}")

    if trades:
        rows = [dict(idea_check.costed(p), p=p) for p in trades]

        def groups(key):
            made = defaultdict(list)
            for r in rows:
                made[key(r["p"])].append(r)
            return sorted(made.items())
        ideas = [p.context["idea"] for p in trades]
        out += ["", f"Held {idea_check.mean([i['daysHeld'] for i in ideas]):.1f} trading days on average; the stop was "
                    f"{idea_check.mean([i['riskPct'] for i in ideas]):.2f}% away on average."]
        out += _table("By exit (after all costs)", groups(lambda p: p.exit_reason))
        out += _table("By year of entry (after all costs)", groups(lambda p: p.trading_date[:4]))
        out += _table("By sector (after all costs)", groups(lambda p: p.context["idea"]["sector"]))

    extra = [
        "Charges are Kotak Neo MTF's: STT, exchange, SEBI, stamp, interest at 0.041% a day on the borrowed 75%,",
        "pledge and unpledge Rs 20 each, DP Rs 30, with GST. The rate is the higher of the two Kotak publishes.",
        "A flat 4x is assumed for every stock; Kotak's own margin differs by stock and is not in the archive.",
        "Uses TODAY's NIFTY 200 list, sectors and free float for every old year, so stocks that were thrown out are",
        "missing and the older years read too well."]
    ready = ranks.first_day()
    if ready is None or ready >= first_day:
        extra.append(f"The sector ranking needs {params['sectorSessions']} sessions, so nothing could trade before "
                     f"{'the end of the range' if ready is None else 'the day after ' + str(ready)}.")
    if lot_step:
        extra.append("'Lots grow' was ticked and is ignored: a position never uses more than Rs 10,000 of own money.")
    return out + [""] + idea_check.lines(trades, strategy["name"], "NIFTY", extra=extra)
