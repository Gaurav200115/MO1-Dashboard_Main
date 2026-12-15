"""Relative-volume rank at the signal minute - backtest only, for -RV5 / -RV3 (2026-12-15).

Gaurav, after the entry-filter research: fewer trades, only in the stocks that are most "in play".
A signal is taken only when its stock ranks in the top N of the stocks the desk is watching that
day by relative volume at that minute, and is at least `min` times its usual volume:

    relative volume = the stock's volume from 09:15 up to and including the signal minute, today
                      / the MEDIAN of the same clock window over the `sessions` trading days before
                        (sessions with no volume in that window are left out)

Same clock window, because volume is heavy at the open and close and light at lunch. The median,
so one earlier spike (results, a block deal) does not inflate the usual. Ranking rather than a
fixed line (Zarattini, Barbon & Aziz 2024 trade the top 20 by relative volume): on a day when
everything trades heavily - expiry, RBI - a fixed 2x lets most stocks through, a rank does not.

A stock with no volume history (a new listing, a gap in the archive) has no ratio: it is left out
of the ranking and its own signals are refused, never guessed.

Earlier sessions are read once per stock and day and kept for the rest of that run, so a run reads
about one new session a day. Every run starts empty (`forget`): a backfill between runs is seen.
"""
import datetime as dt
import statistics
import weakref

from . import db
from .config import IST

OPEN = dt.time(9, 15)
SESSION_MINUTES = 375                    # 09:15..15:29

# conn -> {(symbol, date): [cumulative volume at each minute from 09:15] or None (no volume that day)}
_CACHE = weakref.WeakKeyDictionary()


def forget(conn):
    """Drop what was cached for this connection. runner.run_range calls it at the start of every run:
    the worker keeps one connection for its whole life, and the downloader can backfill a day it
    had read as empty or partial, so a run must never reuse an earlier run's reads."""
    try:
        _CACHE.pop(conn, None)
    except TypeError:                   # a stand-in connection that cannot be weakly referenced
        pass


def minute_index(at):
    return (at.hour - OPEN.hour) * 60 + at.minute - OPEN.minute


def _cumulative(per_minute):
    out, total = [], 0
    for v in per_minute:
        total += v
        out.append(total)
    return out


def _load(conn, symbols, days, cache):
    """Reads the (symbol, day) sessions not cached yet, one query."""
    want = [(s, d) for s in symbols for d in days if (s, d) not in cache]
    if not want:
        return
    need = sorted({d for _, d in want})
    start = dt.datetime.combine(need[0], dt.time(0, 0), tzinfo=IST)
    end = dt.datetime.combine(need[-1], dt.time(0, 0), tzinfo=IST) + dt.timedelta(days=1)
    rows = conn.execute(
        "SELECT symbol, ts, volume FROM spot_1min WHERE ts >= %s AND ts < %s AND symbol = ANY(%s) "
        "AND volume IS NOT NULL ORDER BY symbol, ts", (start, end, sorted({s for s, _ in want})))
    minutes = {}
    for symbol, ts, vol in rows:
        at = ts.astimezone(IST)
        i = minute_index(at)
        if 0 <= i < SESSION_MINUTES:
            minutes.setdefault((symbol, at.date()), [0] * SESSION_MINUTES)[i] += vol or 0
    for key in want:
        got = minutes.get(key)
        cache[key] = _cumulative(got) if got and any(got) else None


class RelVolRank:
    """One session's ranking: the stocks watched today, against their own last `sessions` days."""

    def __init__(self, conn, day, symbols, sessions):
        days = [d for d in db.trading_days(conn, day - dt.timedelta(days=sessions * 3 + 10),
                                           day - dt.timedelta(days=1)) if d < day][-sessions:]
        cache = _CACHE.setdefault(conn, {})
        for key in [k for k in cache if k[1] < day - dt.timedelta(days=sessions * 3 + 30)]:
            del cache[key]                                  # a long run keeps only what it can still use
        _load(conn, symbols, days, cache)
        self.symbols = list(symbols)
        self._past = {s: [cache[(s, d)] for d in days if cache.get((s, d))] for s in symbols}
        self._today = {s: 0 for s in symbols}
        self._usual = {}                                    # (symbol, minute index) -> median

    def push(self, symbol, bar):
        """Today's minute, in the order the replay reads them."""
        self._today[symbol] += bar.get("volume") or 0

    def ratio(self, symbol, minute):
        i = minute_index(minute)
        if not 0 <= i < SESSION_MINUTES:
            return None
        key = (symbol, i)
        if key not in self._usual:
            base = [cum[i] for cum in self._past.get(symbol, ()) if cum[i] > 0]
            self._usual[key] = statistics.median(base) if base else None
        usual = self._usual[key]
        return None if usual is None else self._today[symbol] / usual

    def rank(self, symbol, minute):
        """(ratio, place - 1 is the highest, stocks ranked) for `symbol`, or None without history."""
        mine = self.ratio(symbol, minute)
        if mine is None:
            return None
        ratios = [r for r in (self.ratio(s, minute) for s in self.symbols) if r is not None]
        return mine, 1 + sum(r > mine for r in ratios), len(ratios)
