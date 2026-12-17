"""Sector indices rebuilt from the archive - backtest only (2026-12-16).

Gaurav: rebuild the sector data from the VPS data, keep it in MongoDB as its own ("dummy") sector
data, show it in the app, and backtest the sector filters on it (-SEC1 / -SEC2 / -SEC6 in
strategies.py). The live desk's chain (`sector_index_daily`, built from Kite candles by
lib/sector/job.ts) is never read for a trade decision here and never written.

The method is the live desk's, line for line, so a filter that works here would behave the same on
the desk:

  - members      app/public/data/index.json, the same 200 stocks and NSE sector labels, with
                 Financial Services split into Banks and Financial Services (ex-Banks)
                 (lib/sectors.ts). A sector under 8 members carries no index.
  - weights      free-float market cap: shares (crore) x (1 - promoter %) x previous close, from
                 the same screener files (lib/float.ts). The current snapshot, applied backwards -
                 as the live chain does.
  - the day      level_t = level_t-1 x Sum(w x P_t / P_t-1) / Sum(w)   (lib/sector/series.ts)
  - benchmark    "Nifty 200" = the whole universe on the same method
  - rotation     RS = sector / benchmark x 100; RS-Ratio = 100 + z(RS, 50 sessions);
                 RS-Momentum = 100 + z(RS-Ratio - RS-Ratio 10 sessions back, 50 sessions);
                 population standard deviation; quadrant at (100, 100)  (lib/sector/rotation.ts)

The one difference is the source of a day's return: NSE's cash bhavcopy instead of Kite's candles.
A stock's return is its official close over NSE's PREVIOUS close, and NSE adjusts the previous
close on an ex-date - so a split or a bonus is not a crash, the way Kite's adjusted candles are not.
For the 50- and 200-session averages behind the breadth counts, each stock's closes are chained
from those same returns, which is the adjusted price path up to a constant.

A trade on day D reads the quadrant at the close of the trading day BEFORE D - what the desk would
have known before the open.

Stored in Mongo `sector_index_vps`, one document per (date, sector), and a summary in
`backtest_meta` under "sector-vps" - including how closely this chain agrees with the live one
over the days both cover. Every build is a full rebuild of the last SECTOR_WINDOW_DAYS (one year) up to
the archive's latest day: a few seconds, and it can
never leave a chain with a hole in it.
"""
import datetime as dt
import json
import math
from collections import defaultdict
from pathlib import Path

from .config import ROOT, S

APP_DATA = ROOT.parents[1] / "public" / "data"          # app/public/data, beside this code in the repo

COLLECTION = "sector_index_vps"
LIVE_COLLECTION = "sector_index_daily"
META = "backtest_meta"
META_ID = "sector-vps"
# Bump when the method changes, so every stored chain is rebuilt before a run reads it.
BUILD_VERSION = 2                        # v2 (2026-12-17): the rolling one-year window

BENCHMARK = "Nifty 200"
BASE_LEVEL = 1000.0
MIN_CONSTITUENTS = 8
QUORUM = 0.6
MAX_DAILY_MOVE = 0.35
FAST_MA, SLOW_MA = 50, 200
RS_WINDOW = 50
MOM_LOOKBACK = 10
QUADRANTS = ("leading", "improving", "weakening", "lagging")

NSE_FINANCIALS = "Financial Services"
SECTOR_BANKS = "Banks"
SECTOR_FIN_EX_BANKS = "Financial Services (ex-Banks)"
# lib/sectors.ts BANK_SYMBOLS: RBI-licensed banks in the Nifty 200 (AUBANK in, SBICARD out).
BANK_SYMBOLS = frozenset({
    "HDFCBANK", "ICICIBANK", "SBIN", "KOTAKBANK", "AXISBANK", "INDUSINDBK", "FEDERALBNK", "AUBANK",
    "IDFCFIRSTB", "YESBANK", "UNIONBANK", "PNB", "BANKBARODA", "CANBK", "INDIANB", "BANKINDIA",
})


# ---------------------------------------------------------------- members and weights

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


def load_universe(data_dir=APP_DATA):
    """[(symbol, effective sector)], {symbol: (shares crore, float)} - lib/float.ts's table.
    A stock with no company file or no share count carries no weight, as on the desk."""
    index = json.loads((Path(data_dir) / "index.json").read_text(encoding="utf-8"))
    members, floats = [], {}
    for company in index["companies"]:
        symbol = company["symbol"]
        members.append((symbol, effective_sector(symbol, company["sector"])))
        try:
            detail = json.loads((Path(data_dir) / "companies" / f"{symbol}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        shares = detail.get("shares")
        if not isinstance(shares, (int, float)) or not math.isfinite(shares) or shares <= 0:
            continue
        promoter = _latest_promoter_pct(detail)
        # No Promoters row is not missing data: ICICIBANK, ITC and others have no promoter.
        free = 1.0 if promoter is None else min(1.0, max(0.0, 1 - promoter / 100))
        floats[symbol] = (float(shares), free)
    return members, floats


def books_of(members, floats):
    """[(index name, [member symbols])]: the benchmark first, then every sector with 8+ members."""
    groups = defaultdict(list)
    for symbol, sector in members:
        groups[sector].append(symbol)
    universe = [s for s, _ in members if s in floats]
    indexed = [(name, syms) for name, syms in groups.items() if len(syms) >= MIN_CONSTITUENTS]
    return [(BENCHMARK, universe)] + sorted(indexed)


def sector_map(members):
    """{symbol: its sector with an index, or None} - what a trade's filter reads."""
    counts = defaultdict(int)
    for _, sector in members:
        counts[sector] += 1
    return {s: (sector if counts[sector] >= MIN_CONSTITUENTS else None) for s, sector in members}


# ---------------------------------------------------------------- the chain

def read_bhavcopy(conn, symbols, start, end):
    """{date: {symbol: (close, prev_close, turnover rupees)}} - EQ, or BE where a stock has no EQ row."""
    rows = conn.execute(
        "SELECT trade_date, symbol, series, close_paise, prev_close_paise, turnover FROM cm_bhavcopy "
        "WHERE symbol = ANY(%s) AND series IN ('EQ', 'BE') AND trade_date BETWEEN %s AND %s "
        "ORDER BY trade_date",
        (list(symbols), start, end)).fetchall()
    out = defaultdict(dict)
    for day, symbol, series, close, prev, turnover in rows:
        if close is None or prev is None or close <= 0 or prev <= 0:
            continue
        held = out[day].get(symbol)
        if held is not None and series != "EQ":
            continue
        out[day][symbol] = (close / 100.0, prev / 100.0, float(turnover) if turnover is not None else None)
    return out


def _tail_mean(values, n):
    return sum(values[-n:]) / n if len(values) >= n else None


def build_chain(by_date, members, floats):
    """The chained indices. Pure: by_date is read_bhavcopy's shape.

    Returns (dates, {index: [bar dict]}, dropped outliers, rejected dates). The first session is the
    base, published flat at 1,000; every later one chains on the one before.
    """
    books = books_of(members, floats)
    counted = {s for s, _ in members if s in floats}
    quorum = max(20, math.floor(len(counted) * QUORUM))
    all_dates = sorted(by_date)
    sessions = [d for d in all_dates if sum(1 for s in by_date[d] if s in counted) >= quorum]
    kept = set(sessions)
    rejected = [d for d in all_dates if d not in kept]

    out = {name: [] for name, _ in books}
    level = {name: BASE_LEVEL for name, _ in books}
    path = {}                       # symbol -> its adjusted closes (last SLOW_MA), oldest first
    last_adj = {}
    dropped = 0
    first = True

    for day in sessions:
        row = {s: v for s, v in by_date[day].items() if s in counted}
        # Each stock's return today, and its close on the adjusted path.
        ret = {}
        for symbol, (close, prev, _) in row.items():
            r = close / prev
            if not math.isfinite(r) or r <= 0:
                continue
            ret[symbol] = r

        for name, symbols in books:
            if first:
                out[name].append({"date": day, "level": BASE_LEVEL, "changePct": 0.0,
                                  "priced": sum(1 for s in symbols if s in row), "members": len(symbols),
                                  "advances": 0, "declines": 0, "above50": None, "above200": None,
                                  "turnover": None})
                continue
            weight_sum = weighted = 0.0
            priced = advances = declines = 0
            above50 = above200 = deep50 = deep200 = 0
            turnover, saw_volume = 0.0, False
            for symbol in symbols:
                r = ret.get(symbol)
                if r is None:
                    continue
                if abs(r - 1) > MAX_DAILY_MOVE:
                    if name == BENCHMARK:
                        dropped += 1
                    continue
                shares, free = floats[symbol]
                prev = row[symbol][1]
                weight = shares * free * prev
                if not math.isfinite(weight) or weight <= 0:
                    continue
                weight_sum += weight
                weighted += weight * r
                priced += 1
                if r > 1:
                    advances += 1
                elif r < 1:
                    declines += 1
                history = path.get(symbol)
                if history and symbol in last_adj:
                    today_adj = last_adj[symbol] * r
                    fast = _tail_mean(history, FAST_MA)
                    if fast is not None:
                        deep50 += 1
                        above50 += today_adj > fast
                    slow = _tail_mean(history, SLOW_MA)
                    if slow is not None:
                        deep200 += 1
                        above200 += today_adj > slow
                value = row[symbol][2]
                if value is not None and value > 0:
                    turnover += value / 1e7          # rupees -> rupees crore
                    saw_volume = True
            ratio = weighted / weight_sum if weight_sum > 0 else 1.0
            level[name] *= ratio
            out[name].append({"date": day, "level": level[name], "changePct": (ratio - 1) * 100,
                              "priced": priced, "members": len(symbols), "advances": advances,
                              "declines": declines, "above50": above50 if deep50 else None,
                              "above200": above200 if deep200 else None,
                              "turnover": turnover if saw_volume else None})

        # The adjusted path advances after the bars, so a stock's own close is never inside the
        # average it is compared against (series.ts does the same).
        for symbol, (close, _, _) in row.items():
            r = ret.get(symbol)
            if symbol not in last_adj:
                last_adj[symbol] = close
            elif r is not None:
                last_adj[symbol] *= r
            history = path.setdefault(symbol, [])
            history.append(last_adj[symbol])
            if len(history) > SLOW_MA:
                history.pop(0)
        first = False

    return sessions, out, dropped, rejected


# ---------------------------------------------------------------- rotation

def _z_at(values, i, window):
    if i < window - 1:
        return None
    win = values[i - window + 1:i + 1]
    if any(v is None or not math.isfinite(v) for v in win):
        return None
    mean = sum(win) / window
    sd = math.sqrt(sum((v - mean) ** 2 for v in win) / window)
    if not math.isfinite(sd) or sd == 0:
        return 0.0
    return (values[i] - mean) / sd


def quadrant_of(ratio, momentum):
    if ratio >= 100:
        return "leading" if momentum >= 100 else "weakening"
    return "improving" if momentum >= 100 else "lagging"


def rotation(dates, chains):
    """{sector: [{rsRatio, rsMomentum, quadrant, distance, sessionsInQuadrant} or None per date]}.

    Every value at a date reads only that date and the ones before it (trailing windows), so the
    quadrant stored for a day is exactly what rotation.ts would have shown at that day's close.
    """
    bench = {b["date"]: b["level"] for b in chains.get(BENCHMARK, [])}
    bench_levels = [bench.get(d) for d in dates]
    out = {}
    for name, bars in chains.items():
        if name == BENCHMARK:
            continue
        own = {b["date"]: b["level"] for b in bars}
        levels = [own.get(d) for d in dates]
        rs = [None if s is None or b is None or b <= 0 else s / b * 100 for s, b in zip(levels, bench_levels)]
        ratio = [None if (z := _z_at(rs, i, RS_WINDOW)) is None else 100 + z for i in range(len(dates))]
        roc = [None if i < MOM_LOOKBACK or ratio[i] is None or ratio[i - MOM_LOOKBACK] is None
               else ratio[i] - ratio[i - MOM_LOOKBACK] for i in range(len(dates))]
        momentum = [None if (z := _z_at(roc, i, RS_WINDOW)) is None else 100 + z for i in range(len(dates))]
        rows, run, last = [], 0, None
        for r, m in zip(ratio, momentum):
            if r is None or m is None:
                rows.append(None)
                run, last = 0, None
                continue
            q = quadrant_of(r, m)
            run = run + 1 if q == last else 1
            last = q
            rows.append({"rsRatio": r, "rsMomentum": m, "quadrant": q,
                         "distance": math.hypot(r - 100, m - 100), "sessionsInQuadrant": run})
        out[name] = rows
    return out


# ---------------------------------------------------------------- the check against the live chain

def _corr(xs, ys):
    n = len(xs)
    if n < 3:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    sy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if sx == 0 or sy == 0:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / (sx * sy)


def compare(vps_dates, vps_chains, vps_rot, live_docs):
    """How closely this chain agrees with the live one on the days both hold.

    Per index: days in common, the correlation of the daily % change, the mean gap between the two
    daily changes (percentage points), and on the days both have a quadrant, how often it is the
    same one. Pure: live_docs are `sector_index_daily` documents.
    """
    live = defaultdict(dict)
    for doc in live_docs:
        live[doc["sector"]][doc["date"]] = doc
    live_dates = sorted({d for by in live.values() for d in by})
    live_chains = {name: [{"date": d, "level": by[d]["level"]} for d in sorted(by)] for name, by in live.items()}
    live_rot = rotation(live_dates, live_chains)
    live_q = {name: {d: (row or {}).get("quadrant") for d, row in zip(live_dates, rows)}
              for name, rows in live_rot.items()}
    vps_q = {name: {d: (row or {}).get("quadrant") for d, row in zip(vps_dates, rows)}
             for name, rows in vps_rot.items()}

    per, total_days, total_same, total_q = [], 0, 0, 0
    all_x, all_y = [], []
    for name in sorted(vps_chains):
        mine = {b["date"]: b for b in vps_chains[name]}
        theirs = live.get(name, {})
        # Each chain's own base day is published flat at 1,000 - not a return, so left out.
        common = sorted(d for d in mine if d in theirs and d != vps_dates[0] and d != live_dates[0])
        xs = [mine[d]["changePct"] for d in common]
        ys = [theirs[d]["changePct"] for d in common]
        both_q = [d for d in common if vps_q.get(name, {}).get(d) and live_q.get(name, {}).get(d)]
        same = sum(1 for d in both_q if vps_q[name][d] == live_q[name][d])
        gap = sum(abs(x - y) for x, y in zip(xs, ys)) / len(xs) if xs else None
        per.append({"sector": name, "days": len(common), "corr": _corr(xs, ys), "meanGapPct": gap,
                    "quadrantDays": len(both_q), "quadrantSame": same,
                    "quadrantSamePct": (100 * same / len(both_q)) if both_q else None})
        if name != BENCHMARK:
            total_q += len(both_q)
            total_same += same
        total_days = max(total_days, len(common))
        all_x += xs
        all_y += ys
    return {"from": next((d for d in vps_dates if d in set(live_dates)), None),
            "to": max((d for d in vps_dates if d in set(live_dates)), default=None),
            "days": total_days, "corr": _corr(all_x, all_y),
            "quadrantDays": total_q, "quadrantSamePct": (100 * total_same / total_q) if total_q else None,
            "bySector": per}


# ---------------------------------------------------------------- build, store, read

def _mongo():
    from . import results                    # pymongo lives there; imported late so tests need no driver
    client = results.client()
    return client, results.database(client)


def latest_bhavcopy(conn):
    row = conn.execute("SELECT max(trade_date) FROM cm_bhavcopy WHERE series = 'EQ'").fetchone()
    return row[0] if row else None


def window_start(end):
    """The first calendar day of the one-year window that ends on `end`."""
    return end - dt.timedelta(days=S.SECTOR_WINDOW_DAYS)


def build(conn, database, log=print):
    """Rebuilds the last year of the chain, up to the archive's latest day, and stores it - dropping
    every stored day that has fallen out of the window. Returns the stored summary."""
    end = latest_bhavcopy(conn)
    if end is None:
        raise SystemExit("cm_bhavcopy is empty - nothing to build the sectors from")
    start = window_start(end)
    members, floats = load_universe()
    by_date = read_bhavcopy(conn, [s for s, _ in members], start, end)
    dates, chains, dropped, rejected = build_chain(by_date, members, floats)
    if len(dates) < 2:
        raise SystemExit(f"only {len(dates)} sessions in cm_bhavcopy between {start} and {end}")
    rot = rotation(dates, chains)
    date_str = [d.isoformat() if hasattr(d, "isoformat") else str(d) for d in dates]

    docs = []
    for name, bars in chains.items():
        rows = rot.get(name)
        for i, bar in enumerate(bars):
            day = date_str[i]
            doc = dict(bar, date=day, sector=name, _id=f"{day}:{name}")
            r = rows[i] if rows else None
            doc.update({"rsRatio": r["rsRatio"] if r else None, "rsMomentum": r["rsMomentum"] if r else None,
                        "quadrant": r["quadrant"] if r else None, "distance": r["distance"] if r else None,
                        "sessionsInQuadrant": r["sessionsInQuadrant"] if r else None})
            docs.append(doc)

    live_docs = list(database[LIVE_COLLECTION].find({}, {"_id": 0, "date": 1, "sector": 1, "level": 1,
                                                          "changePct": 1}))
    vps_for_compare = {name: [dict(b, date=date_str[i]) for i, b in enumerate(bars)] for name, bars in chains.items()}
    check = compare(date_str, vps_for_compare, rot, live_docs) if live_docs else None

    from pymongo import ReplaceOne
    col = database[COLLECTION]
    for i in range(0, len(docs), 500):
        col.bulk_write([ReplaceOne({"_id": d["_id"]}, d, upsert=True) for d in docs[i:i + 500]], ordered=False)
    # A rebuild from a later start must not leave the earlier days behind.
    col.delete_many({"$or": [{"date": {"$lt": date_str[0]}}, {"date": {"$gt": date_str[-1]}}]})
    col.create_index([("date", 1), ("sector", 1)])

    ready = next((date_str[i] for i in range(len(dates))
                  if any(rows[i] for rows in rot.values())), None)
    summary = {
        "_id": META_ID, "buildVersion": BUILD_VERSION, "builtAt": dt.datetime.now(dt.timezone.utc),
        "windowDays": S.SECTOR_WINDOW_DAYS,
        "from": date_str[0], "to": date_str[-1], "sessions": len(dates), "quadrantsFrom": ready,
        "sectors": sorted(n for n in chains if n != BENCHMARK), "benchmark": BENCHMARK,
        "universe": sum(1 for s, _ in members if s in floats), "members": len(members),
        "noIndex": sorted({sec for s, sec in members if sector_map(members)[s] is None}),
        "droppedOutliers": dropped, "rejectedDates": [str(d) for d in rejected],
        "source": "cm_bhavcopy (NSE official close / NSE previous close)",
        "method": "Free-float market-cap weighted, chained daily; membership, sectors and float factors "
                  "are the desk's current snapshot applied backwards. Quadrants as lib/sector/rotation.ts.",
        "check": check,
    }
    database[META].replace_one({"_id": META_ID}, summary, upsert=True)
    if log:
        log(f"sectors: {len(dates)} sessions {date_str[0]} .. {date_str[-1]}, {len(chains) - 1} sectors, "
            f"quadrants from {ready}, {dropped} outlier days dropped, {len(rejected)} dates under quorum")
        if check:
            log(f"sectors: vs the live chain {check['from']} .. {check['to']}: daily-change correlation "
                f"{_fmt(check['corr'], 3)}, same quadrant on {_fmt(check['quadrantSamePct'], 1)}% of "
                f"{check['quadrantDays']} sector-days")
    return summary


def _fmt(value, places):
    return "-" if value is None else f"{value:.{places}f}"


def needs_build(conn, database):
    """True when nothing is stored, the method or the window changed, or the archive has a newer day
    (which also moves the one-year window forward)."""
    meta = database[META].find_one({"_id": META_ID})
    if not meta or meta.get("buildVersion") != BUILD_VERSION or meta.get("windowDays") != S.SECTOR_WINDOW_DAYS:
        return True
    latest = latest_bhavcopy(conn)
    return latest is not None and str(latest) > meta.get("to", "")


class SectorBook:
    """What a run's sector filter reads: each stock's sector, and each sector's quadrant by date."""

    def __init__(self, sectors_by_symbol, quadrants, meta=None):
        self.sector_of = dict(sectors_by_symbol)          # symbol -> sector with an index, or None
        self.quadrants = dict(quadrants)                  # (date str, sector) -> stored row
        self.meta = meta or {}

    def quadrant_dates(self):
        """The closes that carry a quadrant: a session can trade only when the close before it is one."""
        return {d for d, _ in self.quadrants}

    def lookup(self, symbol, as_of):
        """(sector or None, row or None) for `symbol` at the close of `as_of`."""
        sector = self.sector_of.get(symbol)
        if sector is None:
            return None, None
        return sector, self.quadrants.get((str(as_of), sector))


def load_book(database, members=None):
    members = members if members is not None else load_universe()[0]
    rows = database[COLLECTION].find({"quadrant": {"$ne": None}},
                                     {"_id": 0, "date": 1, "sector": 1, "quadrant": 1, "rsRatio": 1,
                                      "rsMomentum": 1, "sessionsInQuadrant": 1})
    quadrants = {(r["date"], r["sector"]): r for r in rows if r["sector"] != BENCHMARK}
    meta = database[META].find_one({"_id": META_ID}, {"_id": 0, "from": 1, "to": 1, "builtAt": 1,
                                                      "quadrantsFrom": 1, "buildVersion": 1})
    return SectorBook(sector_map(members), quadrants, meta)


def needed(strategies):
    return any(st["params"].get("sectorFilter") for st in strategies)


def for_run(conn, strategies, log=print):
    """The run's SectorBook - rebuilt first when the archive has moved on - or None when no strategy
    in the run filters on sectors."""
    if not needed(strategies):
        return None
    client, database = _mongo()
    try:
        if needs_build(conn, database):
            build(conn, database, log=log)
        return load_book(database)
    finally:
        client.close()
