"""Quant ideas A1 and B1: decided once a day at the close, bought at the next open, in delivery (2026-12-25).

  A1     signal: today's close is the highest close of the last 250 sessions. Buy the next open.
         Stop: 3 daily ATR under the highest close since entry, only ever up. A close under it -> sell at
         the next open. No target. Shares = Rs 600 / (3 daily ATR), so a first stop costs about Rs 600.
  A1-PB  the same breakout, then a pullback and a fresh break: the level is the 250-session highest close
         that the breakout took out. Once a later day's low touches the 21-day EMA, the first close over
         the level is the signal. Every new 250-session high close before that moves the level up to the
         high it took out; a level older than 250 sessions is dropped.
  B1     close over the 200-day average and 6-month (126-session) return in the top half of the list; of
         those, the 3 weakest over 3 sessions. Buy the next open, Rs 35,000 each, 3 open at most. Sell at
         the next open after a close over the 5-day average, or after 5 sessions. Emergency stop 3 daily
         ATR under the entry, in the market all day.

Prices are NSE's official daily ones (cm_bhavcopy) with every split, bonus and dividend put back in, so a
profit includes the dividends. A trade's exit price is written on the scale of its entry.

What the archive cannot give, and what is done about it:
  - No dated NIFTY 200 lists: only today's list, so weak stocks that were dropped are missing and every
    result here reads too well (survivorship bias). Each trade is therefore also measured against the
    average of the same list over the same days (`listPct`), which carries the same bias.
  - No results calendar: B1's "skip if results are due in 5 days" is not applied.

When more stocks signal than there is room or money for, the most traded come first (median rupees traded
over 20 sessions) - a neutral choice that says nothing about which will do better.
"""
import datetime as dt
import statistics
from collections import defaultdict

from . import costs, db, idea_check
from .config import IST, S
from .ledger import Ledger
from .position import Position, close_position

INDEX = "NIFTY"
OPEN_AT, CLOSE_AT = dt.time(9, 15), dt.time(15, 29)
WARM_UP_DAYS = 420              # calendar days read before the range: 250 sessions and some
BREAK_MOVE = 0.40               # a day-to-day close move past this is not a market move but an action the
                                # archive has no factor for (a demerger): the stock's history starts again
ATR_SESSIONS = 14
LIQUID_SESSIONS = 20


class Series:
    """One stock's daily candles on one scale, and what the two rules read off them.

    Every list has one value a session the stock traded; `i` maps a date to its place. A value that
    needs more history than there is reads None.
    """

    def __init__(self, rows, actions=()):
        self.dates = [r[0] for r in rows]
        self.i = {d: k for k, d in enumerate(self.dates)}
        # factor[k] turns a raw price of session k into today's scale: every action after it.
        self.factor, f, left = [1.0] * len(rows), 1.0, sorted(actions, reverse=True)
        for k in reversed(range(len(rows))):
            while left and left[0][0] > self.dates[k]:
                f *= left.pop(0)[1]
            self.factor[k] = f
        self.open, self.high, self.low, self.close = (
            [r[c] * f for r, f in zip(rows, self.factor)] for c in (1, 2, 3, 4))
        self.traded = [r[4] * r[5] for r in rows]
        # Where each session's unbroken history begins.
        self.start, begin = [], 0
        for k in range(len(rows)):
            if k and abs(self.close[k] / self.close[k - 1] - 1) > BREAK_MOVE:
                begin = k
            self.start.append(begin)
        self.atr = [self._atr(k) for k in range(len(rows))]

    def has(self, k, sessions):
        return k - self.start[k] + 1 >= sessions

    def average(self, k, n):
        return sum(self.close[k - n + 1:k + 1]) / n if self.has(k, n) else None

    def change(self, k, n):
        return self.close[k] / self.close[k - n] - 1 if self.has(k, n + 1) else None

    def highest(self, k, n):
        """The highest close of the n sessions ending on k."""
        return max(self.close[k - n + 1:k + 1]) if self.has(k, n) else None

    def _atr(self, k, n=ATR_SESSIONS):
        if not self.has(k, n + 1):
            return None
        return sum(max(self.high[j] - self.low[j], abs(self.high[j] - self.close[j - 1]),
                       abs(self.low[j] - self.close[j - 1])) for j in range(k - n + 1, k + 1)) / n

    def ema(self, n):
        """The n-session EMA of the closes, seeded with their average; it starts again after a break."""
        out, value = [], None
        for k, c in enumerate(self.close):
            if self.start[k] == k:
                value = None
            value = self.average(k, n) if value is None else c * 2 / (n + 1) + value * (1 - 2 / (n + 1))
            out.append(value)
        return out

    def median_traded(self, k):
        return statistics.median(self.traded[max(self.start[k], k - LIQUID_SESSIONS + 1):k + 1])


# ---------------- the signals ----------------

class Breakout:
    """A1 and A1-PB, over every stock."""

    def __init__(self, params, series):
        self.n, self.pullback = params["highSessions"], params["pullbackEma"]
        self.ema = {s: x.ema(self.pullback) for s, x in series.items()} if self.pullback else {}
        self.waiting = {}                       # A1-PB: symbol -> [level, session it was set, pulled back?]

    def signal(self, symbol, x, k):
        """The level that was broken when session k's close is a signal, else None."""
        top = x.highest(k, self.n)
        if top is None or k == 0:
            self.waiting.pop(symbol, None)
            return None
        before = x.highest(k - 1, self.n - 1)
        new_high = x.close[k] > before
        if not self.pullback:
            return before if new_high else None

        wait = self.waiting.get(symbol)
        if wait:
            level, since, touched = wait
            if k - since >= self.n:
                del self.waiting[symbol]
            else:
                if x.low[k] <= self.ema[symbol][k]:
                    touched = wait[2] = True
                if touched and x.close[k] > level:
                    del self.waiting[symbol]
                    return level
        if new_high:
            self.waiting[symbol] = [before, k, False]
        return None


def dip_picks(params, series, day):
    """B1: today's picks, weakest first, as [(symbol, k)]."""
    today = [(s, x, x.i[day]) for s, x in series.items() if day in x.i]
    strength = {s: x.change(k, params["strengthSessions"]) for s, x, k in today}
    known = sorted(v for v in strength.values() if v is not None)
    if not known:
        return []
    middle = statistics.median(known)
    ranked = []
    for s, x, k in today:
        average, dip = x.average(k, params["trendAverage"]), x.change(k, params["dipSessions"])
        if average is None or strength[s] is None or dip is None:
            continue
        if x.close[k] > average and strength[s] > middle:
            ranked.append((dip, s, k))
    return [(s, k) for _, s, k in sorted(ranked)[:params["picks"]]]


# ---------------- the run ----------------

class Run:
    def __init__(self, strategy, series, index, days, ledger):
        self.strategy, self.series, self.index, self.days, self.ledger = strategy, series, index, days, ledger
        self.params, self.risk = strategy["params"], strategy["risk"]
        self.setup = strategy["setups"][0]
        self.dip = self.params["daily"] == "dip"
        self.breakout = None if self.dip else Breakout(self.params, series)
        self.open, self.closed, self.orders = [], [], []
        self.notes = {"signals": 0, "rejected": defaultdict(int), "skipped": defaultdict(int),
                      "bySetup": defaultdict(int), "symbols": len(series), "incomplete": 0}
        self._list = {}

    # -- prices --
    def price(self, p, k, raw):
        """A price on the archive's adjusted scale, on the scale this trade was entered at."""
        return raw / p.context["scale"]

    def _list_level(self, d, when):
        """{symbol: adjusted price} of the whole list at a day's open or close."""
        if (d, when) not in self._list:
            self._list[(d, when)] = {s: (x.open if when == "open" else x.close)[x.i[d]]
                                     for s, x in self.series.items() if d in x.i}
        return self._list[(d, when)]

    def _market(self, p, d, when):
        """The list's average and NIFTY over the same hold, written on the trade."""
        entered = dt.date.fromisoformat(p.trading_date)
        a, b = self._list_level(entered, "open"), self._list_level(d, when)
        moves = [b[s] / a[s] - 1 for s in a if s in b
                 and self.series[s].start[self.series[s].i[d]] <= self.series[s].i[entered]]
        n0, n1 = self.index.get(entered), self.index.get(d)
        p.context["idea"].update(
            listPct=sum(moves) / len(moves) * 100 if moves else None, listStocks=len(moves),
            niftyPct=(n1[0 if when == "open" else 1] / n0[0] - 1) * 100 if n0 and n1 else None)

    # -- orders --
    def sell(self, p, d, price, when, reason):
        at = dt.datetime.combine(d, OPEN_AT if when == "open" else CLOSE_AT, tzinfo=IST)
        self._market(p, d, when)
        close_position(p, price, at, reason)
        self.open.remove(p)
        self.closed.append(p)
        if self.ledger is not None:
            self.ledger.close(p)

    def buy(self, d, symbol, level, signal_k):
        notes, x = self.notes, self.series[symbol]
        k = x.i.get(d)
        if k is None or x.start[k] == k:
            notes["skipped"]["no trading in the stock the next morning"] += 1
            return
        limit = self.params["maxOpenTrades"]
        if limit is not None and len(self.open) >= limit:
            notes["rejected"]["book full"] += 1
            return
        scale = x.factor[k]
        price, atr = x.open[k] / scale, x.atr[signal_k] / scale
        lots = self.ledger.lots_now() if self.ledger is not None else 1
        away = atr * self.risk["stopAtr" if self.dip else "trailAtr"]
        shares = int((self.risk["cashPerTradeRupees"] * lots) // price if self.dip
                     else (self.risk["riskRupees"] * lots) // away)
        if shares < 1:
            notes["rejected"]["one share is over the size of a trade"] += 1
            return
        p = Position(
            symbol=symbol, setup=self.setup, trading_date=d.isoformat(), strategy_id=self.strategy["id"],
            strategy_version=self.strategy["version"], option_type="EQ", expiry=None, strike=None, qty=shares,
            entry=price, entry_at=dt.datetime.combine(d, OPEN_AT, tzinfo=IST), risk_per_unit=away,
            risk_capped=False, stop=max(0.05, price - away), target=price,
            context={"pivot": "DIP" if self.dip else "52W", "pivotValue": level / scale, "levelStrike": None,
                     "levelKind": "support" if self.dip else "resistance", "skew": None, "gapPct": None,
                     "spotAtEntry": price, "emaAtEntry": None, "retracement": None, "scale": scale,
                     "tick": costs.TICK, "highest": price,
                     "cash": {"side": "LONG", "product": self.risk["product"], "leverage": 1,
                              "entryValue": round(price * shares, 2)},
                     "idea": {"atr": atr, "stop": max(0.05, price - away),
                              "signalDate": x.dates[signal_k].isoformat()}})
        if lots != 1:
            p.context["lots"] = lots
        if self.ledger is not None and not self.ledger.fits(self.open, p):
            notes["rejected"]["not enough capital (ledger)"] += 1
            self.ledger.skip()
            return
        self.open.append(p)

    # -- a session --
    def day(self, d, signals):
        """The open (yesterday's decisions), the day (B1's emergency stop), the close (today's)."""
        for p in list(self.open):
            x = self.series[p.symbol]
            k = x.i.get(d)
            if k is None:
                continue
            if x.start[k] == k:                          # no factor for what happened: out before it
                self.sell(p, x.dates[k - 1], self.price(p, k - 1, x.close[k - 1]), "close", "corporate-action")
            elif p.context.get("sell"):
                self.sell(p, d, self.price(p, k, x.open[k]), "open", p.context["sell"])
        for symbol, level, k in self.orders:
            if not any(p.symbol == symbol for p in self.open):
                self.buy(d, symbol, level, k)
        self.orders = []

        for p in list(self.open):
            x = self.series[p.symbol]
            k = x.i.get(d)
            if k is None:
                continue
            p.last_price = self.price(p, k, x.close[k])
            p.last_at = dt.datetime.combine(d, CLOSE_AT, tzinfo=IST)
            if self.dip:
                low, opened = self.price(p, k, x.low[k]), self.price(p, k, x.open[k])
                if low <= p.stop:
                    gap = opened <= p.stop
                    self.sell(p, d, min(opened, p.stop), "open" if gap else "close", "stop")
                    continue
                held = p.context["held"] = p.context.get("held", 0) + 1
                average = x.average(k, self.params["exitAverage"])
                if average is not None and x.close[k] > average:
                    p.context["sell"] = "target"
                elif held >= self.params["holdSessions"]:
                    p.context["sell"] = "time-exit"
                continue
            p.context["highest"] = max(p.context["highest"], p.last_price)
            stop = p.context["highest"] - self.risk["trailAtr"] * self.price(p, k, x.atr[k])
            if stop > p.stop + 1e-9:
                p.stop, p.step = stop, p.step + 1
                p.ladder.append({"at": p.last_at, "step": p.step, "stop": stop, "target": p.target,
                                 "locked": (stop - p.entry) * p.qty})
            if p.last_price < p.stop:
                p.context["sell"] = "trail-stop" if p.stop > p.entry else "stop"

        found = self.signals(d)                          # every day, so A1-PB's waiting never misses one
        if signals:
            self.notes["signals"] += len(found)
            self.notes["bySetup"][self.setup] += len(found)
            held = {p.symbol for p in self.open}
            self.notes["rejected"]["already holding the stock"] += sum(1 for o in found if o[0] in held)
            self.orders = [o for o in found if o[0] not in held]

    def signals(self, d):
        """Today's signals as (symbol, level, k), in the order they are bought."""
        if self.dip:
            return [(s, self.series[s].close[k], k) for s, k in dip_picks(self.params, self.series, d)]
        found = []
        for s, x in self.series.items():
            k = x.i.get(d)
            if k is not None:
                level = self.breakout.signal(s, x, k)
                if level is not None and x.atr[k]:
                    found.append((-x.median_traded(k), s, level, k))
        return [(s, level, k) for _, s, level, k in sorted(found)]


def run_range(conn, strategies, start, end, floors=None, on_progress=None, capital=None, lot_step=None,
              fixed_capital=False):
    """Replays [start, end] for one idea. Returns (positions, notes, ledger, sessions, check lines)."""
    strategy = strategies[0]
    since = start - dt.timedelta(days=WARM_UP_DAYS)
    days = db.trading_days(conn, start, end)
    if not days:
        raise SystemExit(f"no trading days between {start} and {end}")
    members = db.nifty200_members(conn)
    rows = db.daily_ohlcv(conn, members, since, end)
    actions = db.corporate_actions(conn, members, since, end)
    series = {s: Series(r, actions.get(s, ())) for s, r in rows.items() if r}
    ledger = Ledger(capital, lot_step, fixed_capital) if capital else None
    run = Run(strategy, series, db.index_open_close(conn, INDEX, since, end), days, ledger)

    # A1-PB may have broken out before the range: its waiting is carried in, no trade is.
    if run.breakout and run.breakout.pullback:
        for d in db.trading_days(conn, since, start - dt.timedelta(days=1)):
            run.signals(d)
    for i, d in enumerate(days, 1):
        if ledger is not None:
            ledger.start_day(d)
        run.day(d, signals=i < len(days))                # the last day's signal has no next open
        if ledger is not None:
            ledger.end_day()
        if on_progress and i % S.PROGRESS_EVERY == 0:
            on_progress(i, len(days), d)
    still = len(run.open)
    for p in list(run.open):
        run.sell(p, p.last_at.date(), p.last_price, "close", "eod-flatten")
    if not run.notes["rejected"]["already holding the stock"]:
        del run.notes["rejected"]["already holding the stock"]

    need = strategy["params"].get("highSessions") or strategy["params"]["trendAverage"]
    ready = min((x.dates[need - 1] for x in series.values() if len(x.dates) >= need), default=None)
    extra = [f"{still} trade(s) were still open on the last day and are counted at its close."] if still else []
    extra += ["Uses TODAY's NIFTY 200 list (the archive has no old lists), so stocks that were thrown out are "
              "missing",
              "and the rupee results read too well. 'The list' above has the same fault, so trust that comparison "
              "more."]
    if ready and ready > days[0]:
        extra.append(f"The rule needs {need} sessions of history, so nothing could trade before {ready}.")
    if run.dip:
        extra.append("The 'skip if results are due in 5 days' rule is NOT applied: there is no results calendar.")
    check = idea_check.lines(run.closed, strategy["name"], "the list", extra=extra)
    return run.closed, run.notes, ledger, len(days), check
