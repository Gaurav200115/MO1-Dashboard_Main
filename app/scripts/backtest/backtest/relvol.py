"""Relative volume at the signal minute - backtest only, for the -RV / -RVX / -RVR variants.

From the trend-day study (trend_study.py, run on the forward test 1 Sep - 11 Dec 2026): of the
desk's paper trades, those taken when the stock had already traded at least twice its usual
volume were trend days - the stock still going our way at the close - about four times as often
(25% against 6%). Gaurav asked (2026-12-11) for three backtest variants built on it.

    relative volume = the stock's volume from 09:15 up to and including the signal minute, today
                      / the mean of the same clock window over the 10 sessions before
                        (sessions with no volume in the window are left out of the mean)

Exactly the study's `pre_rvolToEntry`: the desk decides on a minute's close and buys at the start
of the next, so the study's "bars before the entry minute" is this "up to the signal minute".
No history for the stock (a new listing, a gap in the archive) -> None, never a guess.

The earlier sessions' minutes are read once per stock per session, and only for a stock that
produced a signal.
"""
import datetime as dt

from . import db
from .config import IST

OPEN = dt.time(9, 15)


def history(conn, day, symbol, sessions):
    """{date: [(time, volume)]} of `symbol` over the `sessions` trading days before `day`."""
    days = [d for d in db.trading_days(conn, day - dt.timedelta(days=sessions * 3 + 10),
                                       day - dt.timedelta(days=1)) if d < day][-sessions:]
    if not days:
        return {}
    start = dt.datetime.combine(days[0], dt.time(0, 0), tzinfo=IST)
    end = dt.datetime.combine(days[-1], dt.time(0, 0), tzinfo=IST) + dt.timedelta(days=1)
    rows = conn.execute(
        "SELECT ts, volume FROM spot_1min WHERE symbol = %s AND ts >= %s AND ts < %s "
        "AND volume IS NOT NULL ORDER BY ts", (symbol, start, end))
    out = {}
    for ts, vol in rows:
        at = ts.astimezone(IST)
        out.setdefault(at.date(), []).append((at.time(), vol or 0))
    return out


def ratio(today_bars, earlier, minute):
    """Today's volume 09:15..minute over the mean of the same window in `earlier` sessions.

    `today_bars` is {minute: bar} for today; `earlier` is history()'s output."""
    t = minute.time()
    base = [sum(v for at, v in rows if OPEN <= at <= t) for rows in earlier.values()]
    base = [b for b in base if b > 0]
    if not base:
        return None
    today = sum(b.get("volume") or 0 for at, b in today_bars.items() if OPEN <= at.time() <= t)
    return today / (sum(base) / len(base))


class RelVol:
    """One session's relative-volume reader; history cached per stock."""

    def __init__(self, conn, day, sessions):
        self.conn, self.day, self.sessions = conn, day, sessions
        self._hist = {}

    def at(self, symbol, today_bars, minute):
        if symbol not in self._hist:
            self._hist[symbol] = history(self.conn, self.day, symbol, self.sessions)
        return ratio(today_bars, self._hist[symbol], minute)
