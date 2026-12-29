"""Which sectors have gone up the most - for the MTF swing (mtf_swing.py, 2026-12-29).

Every sector of the NIFTY 200 gets its own index, rebuilt from NSE's daily prices with the live desk's
method (app/src/lib/sector/series.ts), and the sectors are ranked on that index's return over the last
N sessions:

  members   app/public/data/index.json, NSE's sector labels, Financial Services split into Banks and
            Financial Services (ex-Banks). A sector under 8 stocks has no index, so it never ranks.
  weights   free-float market value: shares x (1 - promoter %) x previous close
  the day   level = level before x Sum(weight x close / previous close) / Sum(weight)
            NSE adjusts the previous close on an ex-date, so a split is not a crash.
  return    level at the last close / level N sessions before it - 1

A trading day reads the ranking at the close BEFORE it, which is what was known that morning.

Two things it cannot know: the member list, the sector labels and the free float are today's, applied to
every old year. The index half of this file is the code of the sector filters removed on 2026-12-21
(archive/removed-strategies-2026-12-21, sectors.py), without their quadrants and their Mongo copy.
"""
import json
import math
from bisect import bisect_left
from collections import defaultdict
from pathlib import Path

from .config import ROOT

APP_DATA = ROOT.parents[1] / "public" / "data"          # app/public/data, beside this code in the repo

BASE_LEVEL = 1000.0
MIN_CONSTITUENTS = 8
QUORUM = 0.6                    # a day with fewer of the stocks than this is not a session
MAX_DAILY_MOVE = 0.35           # past this it is a corporate action NSE did not adjust, not a price

NSE_FINANCIALS = "Financial Services"
SECTOR_BANKS = "Banks"
SECTOR_FIN_EX_BANKS = "Financial Services (ex-Banks)"
# lib/sectors.ts BANK_SYMBOLS; tests/test_mtf_swing.py checks the two are the same.
BANK_SYMBOLS = frozenset({
    "HDFCBANK", "ICICIBANK", "SBIN", "KOTAKBANK", "AXISBANK", "INDUSINDBK", "FEDERALBNK", "AUBANK",
    "IDFCFIRSTB", "YESBANK", "UNIONBANK", "PNB", "BANKBARODA", "CANBK", "INDIANB", "BANKINDIA",
})


# ---------------- members and weights ----------------

def effective_sector(symbol, sector):
    if sector != NSE_FINANCIALS:
        return sector
    return SECTOR_BANKS if symbol in BANK_SYMBOLS else SECTOR_FIN_EX_BANKS


def _latest_promoter_pct(detail):
    rows = ((detail.get("series") or {}).get("shareholding") or {}).get("rows") or {}
    promoters = rows.get("Promoters")
    if not isinstance(promoters, list):
        return None
    for value in reversed(promoters):                    # newest last; the tail can be a pending null
        if isinstance(value, (int, float)) and math.isfinite(value):
            return float(value)
    return None


def load_universe(data_dir=None):
    """({symbol: its sector, only where the sector has an index}, {symbol: free-float shares, crore})."""
    data_dir = Path(data_dir or APP_DATA)
    index = json.loads((data_dir / "index.json").read_text(encoding="utf-8"))
    sectors, shares = {}, {}
    for company in index["companies"]:
        symbol = company["symbol"]
        sectors[symbol] = effective_sector(symbol, company["sector"])
        try:
            detail = json.loads((data_dir / "companies" / f"{symbol}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        count = detail.get("shares")
        if not isinstance(count, (int, float)) or not math.isfinite(count) or count <= 0:
            continue
        promoter = _latest_promoter_pct(detail)
        # No Promoters row is not missing data: ICICIBANK, ITC and others have no promoter.
        free = 1.0 if promoter is None else min(1.0, max(0.0, 1 - promoter / 100))
        shares[symbol] = float(count) * free
    members = defaultdict(int)
    for sector in sectors.values():
        members[sector] += 1
    return {s: sec for s, sec in sectors.items() if members[sec] >= MIN_CONSTITUENTS}, shares


# ---------------- the indices ----------------

def read_closes(conn, symbols, start, end):
    """{date: {symbol: (close, NSE's previous close)}} - the EQ row, or BE where a stock has no EQ row."""
    rows = conn.execute(
        "SELECT trade_date, symbol, series, close_paise, prev_close_paise FROM cm_bhavcopy "
        "WHERE symbol = ANY(%s) AND series IN ('EQ', 'BE') AND trade_date BETWEEN %s AND %s "
        "ORDER BY trade_date", (list(symbols), start, end))
    out, kept = defaultdict(dict), {}
    for day, symbol, series, close, prev in rows:
        if close is None or prev is None or close <= 0 or prev <= 0:
            continue
        if kept.get((day, symbol)) == "EQ":
            continue
        kept[(day, symbol)] = series
        out[day][symbol] = (close / 100.0, prev / 100.0)
    return dict(out)


def build(by_date, sectors, shares):
    """(sessions, {sector: [level per session]}). The first session is the base, 1,000."""
    counted = [s for s in sectors if s in shares]
    quorum = math.floor(len(counted) * QUORUM)
    sessions = [d for d in sorted(by_date) if sum(1 for s in counted if s in by_date[d]) >= max(1, quorum)]
    groups = defaultdict(list)
    for symbol in counted:
        groups[sectors[symbol]].append(symbol)
    levels = {sector: [] for sector in groups}
    for i, day in enumerate(sessions):
        row = by_date[day]
        for sector, symbols in groups.items():
            if i == 0:
                levels[sector].append(BASE_LEVEL)
                continue
            total = moved = 0.0
            for symbol in symbols:
                if symbol not in row:
                    continue
                close, prev = row[symbol]
                if abs(close / prev - 1) > MAX_DAILY_MOVE:
                    continue
                weight = shares[symbol] * prev
                total += weight
                moved += weight * close / prev
            levels[sector].append(levels[sector][-1] * (moved / total if total > 0 else 1.0))
    return sessions, levels


class SectorRanks:
    """The ranking a trading day opens with."""

    def __init__(self, sessions, levels, lookback):
        self.sessions, self.levels, self.lookback = sessions, levels, lookback
        self._day = {}

    def ranking(self, day):
        """[(sector, return %)], best first, at the last close before `day`. Empty until there are
        `lookback` sessions behind that close."""
        if day not in self._day:
            k = bisect_left(self.sessions, day) - 1
            if k < self.lookback:
                self._day[day] = []
            else:
                self._day[day] = sorted(
                    ((sector, (lv[k] / lv[k - self.lookback] - 1) * 100) for sector, lv in self.levels.items()),
                    key=lambda r: (-r[1], r[0]))
        return self._day[day]

    def place(self, day, sector):
        """(place from 1, return %) of a sector that morning, or None before the first ranking."""
        for i, (name, value) in enumerate(self.ranking(day), 1):
            if name == sector:
                return i, value
        return None

    def first_day(self):
        """The first session whose close can be ranked; the day after it is the first that can trade."""
        return self.sessions[self.lookback] if len(self.sessions) > self.lookback else None


def load(conn, sectors, shares, start, end, lookback):
    sessions, levels = build(read_closes(conn, sectors, start, end), sectors, shares)
    return SectorRanks(sessions, levels, lookback)
