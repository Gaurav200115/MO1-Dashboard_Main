"""Trend-day study (2026-12-11, as Gaurav asked for it).

    python run.py trendstudy --from 2026-09-01            (to today)
    python run.py trendstudy --from 2026-09-01 --to 2026-12-10 --no-mongo

The question: some forward-test trades were stopped out (initial stop, trail, breakeven) on a
day the stock then kept going our way until the close - longs that rallied all day, shorts that
kept falling after midday. Which trades were those, and what did they have in common *at the
moment we entered* (volume, gap, NIFTY, sector, time, level ...)?

What it does, read-only on both databases:

  1. reads every closed desk paper trade (Mongo `strategy_trades`) in the range, with its ATR600
     shadow (`paper_shadows`);
  2. for each, reads the stock's 1-minute bars from the archive (that day + 10 sessions before,
     for volume baselines and the 5-min ATR), the NSE daily bhavcopy (ADR, previous days),
     NIFTY and India VIX that day, every stock's price at the entry minute (breadth and sector),
     and the desk's own option contract that day if the archive holds it;
  3. measures the trade two ways and keeps them apart:
       pre_*   only what was knowable at the entry minute (bars strictly before it) - these are
               the candidates for a filter;
       post_*  what happened after: the stop, then the rest of the day - these define the label;
  4. labels each trade:
       trend day      the stock closed >= 0.5 ADR past our entry in our direction AND finished in
                      the top 30% of the day's range (bottom 30% for a short)
       missed-runner  stopped out (stop / trail-stop / breakeven / backstop) on a trend day
       stop-right     stopped out and the stock closed on the wrong side of our entry
  5. writes trades.csv (one row per trade, every column) and report.txt into
     LOGS/trend-study-<from>_<to>/, and - unless --no-mongo - the same rows and report as ONE
     document in Mongo `trend_study` (id "<from>_<to>", replaced on a re-run). Nothing else is
     written; no run, trade or setting is touched.

Days or stocks the archive does not hold are skipped and counted in the report, never guessed.
Prices in the archive's spot table are Dhan's (Dhan back-adjusts a few stocks for corporate
actions); within one day and its last 10 sessions that only matters on an ex-date.
"""
import csv
import datetime as dt
import math
import statistics
from collections import Counter, defaultdict

from . import db
from .config import IST, LOGS

COLLECTION = "trend_study"
STOPPED = {"stop", "trail-stop", "breakeven", "backstop"}
BASE_SESSIONS = 10          # sessions of volume history for the relative-volume baselines
ATR_SEED_SESSIONS = 3       # sessions before the day that seed the 5-min ATR, as the desk does
ATR_PERIOD, ATR_MINUTES = 14, 5
ADR_SESSIONS = 14
TREND_ADR = 0.5             # trend day: closed this many ADRs past the entry, our way ...
TREND_LOC = 0.7             # ... and in the top 30% of the day's range (bottom for a short)
STRONG_ADR, STRONG_LOC = 1.0, 0.8
LAST_MINUTE = dt.time(15, 14)   # the archive's last bar on closing-auction days; the desk flattens 15:15
NOON = dt.time(12, 0)


# ---------------- small helpers ----------------

def _minute(ms):
    return dt.datetime.fromtimestamp(ms / 1000, IST).replace(second=0, microsecond=0)


def _hhmm(at):
    return at.strftime("%H:%M") if at else None


def _r(x, n=3):
    return None if x is None or (isinstance(x, float) and math.isnan(x)) else round(float(x), n)


def _div(a, b):
    return None if a is None or b in (None, 0) else a / b


def _pct(a, b):
    """a vs b in percent."""
    return None if a is None or not b else (a / b - 1.0) * 100.0


def _sg(x, s):
    return None if x is None else x * s


def _loc(price, low, high, s):
    """Where `price` sits in [low, high], 1 = the end that is good for the trade."""
    if None in (price, low, high) or high <= low:
        return None
    x = (price - low) / (high - low)
    return x if s > 0 else 1.0 - x


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def _median(xs):
    xs = [x for x in xs if x is not None]
    return statistics.median(xs) if xs else None


# ---------------- archive reads (read-only) ----------------

def bars_by_day(conn, symbols, first_day, last_day):
    """{symbol: {date: [bar]}} 1-minute OHLCV, IST, for every session from first_day to last_day."""
    start = dt.datetime.combine(first_day, dt.time(0, 0), tzinfo=IST)
    end = dt.datetime.combine(last_day, dt.time(0, 0), tzinfo=IST) + dt.timedelta(days=1)
    rows = conn.execute(
        "SELECT symbol, ts, open_paise, high_paise, low_paise, close_paise, volume "
        "FROM spot_1min WHERE symbol = ANY(%s) AND ts >= %s AND ts < %s ORDER BY symbol, ts",
        (list(symbols), start, end))
    out = defaultdict(lambda: defaultdict(list))
    for sym, ts, o, h, l, c, vol in rows:
        if None in (o, h, l, c):
            continue
        at = ts.astimezone(IST)
        out[sym][at.date()].append({"at": at, "open": o / 100.0, "high": h / 100.0, "low": l / 100.0,
                                    "close": c / 100.0, "volume": vol or 0})
    return out


def daily_rows(conn, symbols, upto, sessions):
    """{symbol: [(date, open, high, low, close, volume)]} NSE bhavcopy, oldest first, last
    `sessions` rows on or before `upto`."""
    since = upto - dt.timedelta(days=max(60, sessions * 3))
    rows = conn.execute(
        "SELECT symbol, trade_date, open_paise, high_paise, low_paise, close_paise, volume FROM cm_bhavcopy "
        "WHERE series = 'EQ' AND symbol = ANY(%s) AND trade_date > %s AND trade_date <= %s "
        "ORDER BY symbol, trade_date",
        (list(symbols), since, upto))
    out = defaultdict(list)
    for sym, d, o, h, l, c, vol in rows:
        if None in (h, l, c):
            continue
        out[sym].append((d, (o or 0) / 100.0 or None, h / 100.0, l / 100.0, c / 100.0, vol))
    return {s: v[-sessions:] for s, v in out.items()}


def day_opens(conn, day):
    """{symbol: official open} for every EQ stock that day - the base for breadth and sector moves."""
    rows = conn.execute(
        "SELECT symbol, open_paise FROM cm_bhavcopy WHERE trade_date = %s AND series = 'EQ' "
        "AND open_paise IS NOT NULL", (day,))
    return {s: o / 100.0 for s, o in rows if o}


def closes_at(conn, minutes):
    """{minute: {symbol: close}} for every stock in the archive at each of `minutes`."""
    if not minutes:
        return {}
    rows = conn.execute(
        "SELECT ts, symbol, close_paise FROM spot_1min WHERE ts = ANY(%s) AND close_paise IS NOT NULL",
        (list(minutes),))
    out = defaultdict(dict)
    for ts, sym, c in rows:
        out[ts.astimezone(IST)][sym] = c / 100.0
    return out


def industries(conn):
    try:
        return {s: ind for s, ind in conn.execute("SELECT symbol, industry FROM stocks") if ind}
    except Exception:          # an archive without the stocks table: no sector columns
        conn.rollback()
        return {}


# ---------------- pure measurement ----------------

def five_minute(bars):
    """1-minute bars -> closed 5-minute candles [(start, high, low, close)], bucketed on the clock."""
    out, cur = [], None
    for b in bars:
        at = b["at"]
        start = at.replace(minute=at.minute - at.minute % ATR_MINUTES)
        if cur is None or cur[0] != start:
            if cur is not None:
                out.append(tuple(cur))
            cur = [start, b["high"], b["low"], b["close"]]
        else:
            cur[1] = max(cur[1], b["high"])
            cur[2] = min(cur[2], b["low"])
            cur[3] = b["close"]
    if cur is not None:
        out.append(tuple(cur))
    return out


def atr_before(seed_bars, day_bars, entry):
    """Wilder ATR(14) of 5-min candles CLOSED before `entry` (the desk's atrOf), seeded with the
    sessions before. A candle still forming at the entry minute does not count."""
    candles = five_minute(seed_bars) + [c for c in five_minute([b for b in day_bars if b["at"] < entry])
                                        if c[0] + dt.timedelta(minutes=ATR_MINUTES) <= entry]
    value, prev, first = None, None, []
    for _, h, l, c in candles:
        tr = h - l if prev is None else max(h - l, abs(h - prev), abs(l - prev))
        prev = c
        if value is None:
            first.append(tr)
            if len(first) == ATR_PERIOD:
                value = sum(first) / ATR_PERIOD
        else:
            value = (value * (ATR_PERIOD - 1) + tr) / ATR_PERIOD
    return value


def _cum_volume(bars, upto_time, from_time=dt.time(9, 15)):
    """Volume of bars with from_time <= minute < upto_time (clock times, so sessions compare)."""
    return sum(b["volume"] for b in bars if from_time <= b["at"].time() < upto_time)


def rel_volume(today, history, upto_time, from_time=dt.time(9, 15)):
    """Today's volume in a clock window over the mean of the same window in earlier sessions."""
    base = [_cum_volume(bars, upto_time, from_time) for bars in history if bars]
    base = [v for v in base if v > 0]
    mean = _mean(base)
    return _div(_cum_volume(today, upto_time, from_time), mean)


def _shift(t, minutes):
    return (dt.datetime.combine(dt.date(2000, 1, 1), t) + dt.timedelta(minutes=minutes)).time()


def measure(trade, shadow, ctx):
    """One trade -> one flat row. `ctx` carries what the archive holds for its stock and day:

        bars          the day's 1-minute bars (IST, ordered)
        history       [bars] of the earlier sessions, oldest first (volume baselines)
        atr_seed      1-minute bars of the ATR seed sessions
        daily         [(date, o, h, l, c, vol)] bhavcopy up to the PREVIOUS session
        day_cm        (o, h, l, c, vol) bhavcopy of the day itself, or None
        nifty, vix    the day's 1-minute bars, or []
        breadth       {symbol: close} at the signal minute (entry minute - 1), every stock
        opens         {symbol: official open} that day
        industry      {symbol: industry}
        option        {minute: bar} of the desk's own contract that day, or {}
    """
    side = 1 if trade.get("side") == "LONG" else -1
    buy, sell = trade.get("buy") or {}, trade.get("sell") or {}
    trig = trade.get("trigger") or {}
    level = trig.get("level") or {}
    inst = trade.get("instrument") or {}
    bars = ctx["bars"]
    entry = _minute(buy["at"])
    exit_ = _minute(sell["at"]) if sell.get("at") else None
    signal = entry - dt.timedelta(minutes=1)
    pre = [b for b in bars if b["at"] < entry]
    reason = sell.get("reason")
    qty = trade.get("qty") or 0
    risk = (trade.get("riskPerUnit") or 0) * qty

    row = {
        "id": str(trade.get("_id")), "date": trade.get("tradingDate"), "symbol": trade.get("symbol"),
        "side": trade.get("side"), "setup": trade.get("setup"), "strategy": trade.get("strategyId"),
        "version": trade.get("strategyVersion"), "pivot": level.get("pivot"),
        "skew": _r(level.get("skew"), 2), "path": trig.get("path"),
        "industry": ctx["industry"].get(trade.get("symbol")),
        "entry": _hhmm(entry), "exit": _hhmm(exit_), "exitReason": reason,
        "stopped": reason in STOPPED, "premiumIn": buy.get("price"), "premiumOut": sell.get("price"),
        "qty": qty, "lotSize": inst.get("lotSize"), "riskRs": _r(risk, 0),
        "profit": _r(trade.get("profit"), 2), "rMultiple": _r(_div(trade.get("profit"), risk), 2),
        "holdMin": int((exit_ - entry).total_seconds() // 60) if exit_ else None,
        "weekday": entry.strftime("%a"),
        "shadowProfit": _r(shadow.get("profit"), 2) if shadow else None,
        "shadowExitReason": (shadow.get("exit") or {}).get("reason") if shadow else None,
    }
    try:
        row["dte"] = (dt.date.fromisoformat(inst["expiry"]) - entry.date()).days
    except (KeyError, TypeError, ValueError):
        row["dte"] = None

    daily = ctx["daily"]
    if not bars or len(daily) < 2:
        row["status"] = "no spot bars" if not bars else "too little daily history"
        return row
    row["status"] = "ok"

    # ---------- what was knowable at entry ----------
    prev_close = daily[-1][4]
    adr_pct = _mean([(h - l) / c * 100.0 for _, _, h, l, c, _ in daily[-ADR_SESSIONS:] if c])
    adr_rs = adr_pct * prev_close / 100.0 if adr_pct else None
    day_open = (ctx["day_cm"] or (None,))[0] or bars[0]["open"]
    spot = trig.get("spot") or (pre[-1]["close"] if pre else bars[0]["open"])
    _, _, h1, l1, c1, _ = daily[-1]
    _, _, h2, l2, c2, _ = daily[-2]
    ranges = [h - l for _, _, h, l, _, _ in daily[-7:]]
    look20 = daily[-20:]
    vols = [v for *_, v in daily[-20:] if v]
    hi_pre = max([b["high"] for b in pre] + [day_open])
    lo_pre = min([b["low"] for b in pre] + [day_open])

    row.update({
        "pre_minuteOfDay": int((entry - entry.replace(hour=9, minute=15)).total_seconds() // 60),
        "pre_adrPct": _r(adr_pct),
        "pre_gapPct": _r(_sg(_pct(day_open, prev_close), side)),
        "pre_gapAdr": _r(_sg(_div(day_open - prev_close, adr_rs), side)),
        "pre_prevDayRetPct": _r(_sg(_pct(c1, c2), side)),
        "pre_prevDayCloseLoc": _r(_loc(c1, l1, h1, side)),
        "pre_ret5dPct": _r(_sg(_pct(c1, daily[-6][4]), side)) if len(daily) >= 6 else None,
        "pre_prevRangeVsAdr": _r(_div(h1 - l1, adr_rs)),
        "pre_nr7": (h1 - l1) <= min(ranges) if len(ranges) == 7 else None,
        "pre_insideDay": h1 <= h2 and l1 >= l2,
        "pre_to20dExtremeAdr": _r(_div((max(h for _, _, h, _, _, _ in look20) - prev_close) if side > 0
                                       else (prev_close - min(l for _, _, _, l, _, _ in look20)), adr_rs)),
        "pre_moveOpenToEntryPct": _r(_sg(_pct(spot, day_open), side)),
        "pre_moveOpenToEntryAdr": _r(_sg(_div(spot - day_open, adr_rs), side)),
        "pre_rangeSoFarAdr": _r(_div(hi_pre - lo_pre, adr_rs)),
        "pre_locInRangeSoFar": _r(_loc(spot, lo_pre, hi_pre, side)),
        "pre_levelDistPct": _r(_sg(_pct(spot, level.get("value")), side)),
        "pre_emaDistPct": _r(_sg(_pct(spot, trig.get("ema")), side)),
        "pre_avgDailyVolume20": _r(_mean(vols), 0),
    })

    # VWAP and the opening range, from the bars before the entry minute
    pv = sum((b["high"] + b["low"] + b["close"]) / 3.0 * b["volume"] for b in pre)
    v = sum(b["volume"] for b in pre)
    vwap = pv / v if v else None
    row["pre_vwapDistPct"] = _r(_sg(_pct(spot, vwap), side))
    row["pre_aboveVwap"] = None if vwap is None else (spot - vwap) * side > 0
    or15 = [b for b in pre if b["at"].time() < dt.time(9, 30)]
    if len(or15) >= 15:
        orh, orl = max(b["high"] for b in or15), min(b["low"] for b in or15)
        row["pre_or15WidthAdr"] = _r(_div(orh - orl, adr_rs))
        row["pre_beyondOr15Adr"] = _r(_div((spot - orh) if side > 0 else (orl - spot), adr_rs))
    else:
        row["pre_or15WidthAdr"] = row["pre_beyondOr15Adr"] = None

    # relative volume - same clock windows in the earlier sessions
    et = entry.time()
    hist = ctx["history"]
    row["pre_rvolToEntry"] = _r(rel_volume(pre, hist, et), 2)
    row["pre_rvolFirst15"] = _r(rel_volume(bars, hist, dt.time(9, 30)), 2) if et >= dt.time(9, 30) else None
    row["pre_rvolLast15"] = _r(rel_volume(pre, hist, et, _shift(et, -15)), 2)
    row["pre_rvolLast5"] = _r(rel_volume(pre, hist, et, _shift(et, -5)), 2)
    # the signal minute's volume against the 20 minutes before it, today
    if len(pre) >= 6:
        row["pre_signalBarVolX"] = _r(_div(pre[-1]["volume"], _mean([b["volume"] for b in pre[-21:-1]])), 2)
    else:
        row["pre_signalBarVolX"] = None
    # bars before entry moving our way, and the last 15 minutes' move
    last15 = [b for b in pre if b["at"] >= entry - dt.timedelta(minutes=15)]
    row["pre_last15MovePct"] = _r(_sg(_pct(spot, last15[0]["open"]), side)) if last15 else None

    # 5-min ATR at entry, and how many ATRs of stock move the premium stop roughly allowed
    atr = atr_before(ctx["atr_seed"], bars, entry)
    row["pre_atr5"] = _r(atr)
    row["pre_atr5Pct"] = _r(_div(atr, spot) * 100.0) if atr else None
    # an ATM option moves about half the stock: premium points / 0.5 = stock points
    row["pre_stopStockAtr5"] = _r(_div((trade.get("riskPerUnit") or 0) / 0.5, atr))

    # NIFTY, VIX, breadth, sector - at the signal minute
    nifty_pre = [b for b in ctx["nifty"] if b["at"] < entry]
    if nifty_pre:
        n_open = ctx["nifty"][0]["open"]
        row["pre_niftyMovePct"] = _r(_sg(_pct(nifty_pre[-1]["close"], n_open), side))
        row["pre_niftyLast15Pct"] = _r(_sg(_pct(nifty_pre[-1]["close"],
                                                next((b["open"] for b in nifty_pre if b["at"] >= entry - dt.timedelta(minutes=15)),
                                                     n_open)), side))
        row["pre_stockVsNiftyPct"] = _r(None if row["pre_moveOpenToEntryPct"] is None
                                        else row["pre_moveOpenToEntryPct"] - row["pre_niftyMovePct"])
    else:
        row["pre_niftyMovePct"] = row["pre_niftyLast15Pct"] = row["pre_stockVsNiftyPct"] = None
    vix_pre = [b for b in ctx["vix"] if b["at"] < entry]
    row["pre_vixOpen"] = _r(ctx["vix"][0]["open"], 2) if ctx["vix"] else None
    row["pre_vixChgPct"] = _r(_pct(vix_pre[-1]["close"], ctx["vix"][0]["open"])) if vix_pre else None

    moves = {s: _pct(c, ctx["opens"].get(s)) for s, c in ctx["breadth"].items() if ctx["opens"].get(s)}
    if len(moves) >= 20:
        row["pre_breadthOurWayPct"] = _r(100.0 * sum(1 for m in moves.values() if m * side > 0) / len(moves), 1)
        ind = ctx["industry"].get(trade.get("symbol"))
        peers = [m for s, m in moves.items() if ind and ctx["industry"].get(s) == ind and s != trade.get("symbol")]
        row["pre_sectorMovePct"] = _r(_sg(_mean(peers), side)) if len(peers) >= 2 else None
        row["pre_sectorPeers"] = len(peers)
    else:
        row["pre_breadthOurWayPct"] = row["pre_sectorMovePct"] = row["pre_sectorPeers"] = None

    # ---------- what happened after ----------
    day = [b for b in bars if b["at"].time() <= LAST_MINUTE]
    if not day:
        row["status"] = "no bars before 15:15"
        return row
    eod = day[-1]["close"]
    hi_day, lo_day = max(b["high"] for b in day), min(b["low"] for b in day)
    held = [b for b in day if entry <= b["at"] <= (exit_ or day[-1]["at"])]
    after = [b for b in day if exit_ and b["at"] > exit_]
    exit_bar = next((b for b in reversed(day) if exit_ and b["at"] <= exit_), None)
    spot_exit = exit_bar["close"] if exit_bar else None
    fav = (lambda b: b["high"]) if side > 0 else (lambda b: b["low"])
    adv = (lambda b: b["low"]) if side > 0 else (lambda b: b["high"])

    row.update({
        "post_eodSpot": _r(eod, 2), "post_officialClose": _r((ctx["day_cm"] or (None,) * 4)[3], 2),
        "post_dayCloseLoc": _r(_loc(eod, lo_day, hi_day, side)),
        "post_dayTrend": _r(_sg(_div(eod - day_open, hi_day - lo_day), side)),
        "post_closeFromEntryAdr": _r(_sg(_div(eod - spot, adr_rs), side)),
        "post_closeFromEntryPct": _r(_sg(_pct(eod, spot), side)),
        "post_bestFromEntryAdr": _r(_sg(_div((max if side > 0 else min)(fav(b) for b in [b for b in day if b["at"] >= entry] or day) - spot, adr_rs), side)),
        "post_dayRangeAdr": _r(_div(hi_day - lo_day, adr_rs)),
        "post_dayVolumeX20": _r(_div((ctx["day_cm"] or (None,) * 5)[4], _mean(vols)), 2),
    })
    noon = next((b["close"] for b in day if b["at"].time() >= NOON), None)
    row["post_afternoonAdr"] = _r(_sg(_div(eod - noon, adr_rs), side)) if noon else None

    if held:
        row["post_maeHeldPct"] = _r(_sg(_pct((min if side > 0 else max)(adv(b) for b in held), spot), side))
        row["post_mfeHeldPct"] = _r(_sg(_pct((max if side > 0 else min)(fav(b) for b in held), spot), side))
    if spot_exit is not None:
        row["post_spotAtExit"] = _r(spot_exit, 2)
        row["post_exitMovePct"] = _r(_sg(_pct(spot_exit, spot), side))
        row["post_exitMoveAtr5"] = _r(_sg(_div(spot_exit - spot, atr), side))
        row["post_contFromExitPct"] = _r(_sg(_pct(eod, spot_exit), side))
    if after and spot_exit is not None:
        best = max(after, key=lambda b: fav(b) * side)
        worst = max(after, key=lambda b: -adv(b) * side)
        row["post_afterExitBestPct"] = _r(_sg(_pct(fav(best), spot_exit), side))
        row["post_afterExitBestAt"] = _hhmm(best["at"])
        row["post_afterExitWorstPct"] = _r(_sg(_pct(adv(worst), spot_exit), side))
        back = next((b for b in after if (b["close"] - spot) * side > 0), None)
        row["post_reclaimEntryAt"] = _hhmm(back["at"]) if back else None
        row["post_reclaimEntryMin"] = int((back["at"] - exit_).total_seconds() // 60) if back else None
        lv = level.get("value")
        lvl = next((b for b in after if lv and (b["close"] - lv) * side > 0), None) if lv else None
        row["post_reclaimLevelAt"] = _hhmm(lvl["at"]) if lvl else None

    # the desk's own option, had it been held to the 15:15 flatten
    opt = ctx["option"]
    if opt and buy.get("price") is not None:
        mins = sorted(m for m in opt if m.time() <= LAST_MINUTE)
        if mins:
            last = opt[mins[-1]]["close"]
            row["post_optionEod"] = _r(last, 2)
            row["post_holdToEodProfit"] = _r((last - buy["price"]) * qty, 0)
            if sell.get("price") is not None:
                row["post_missedRs"] = _r((last - sell["price"]) * qty, 0)
                later = [opt[m]["high"] for m in mins if exit_ and m > exit_]
                row["post_missedBestRs"] = _r((max(later) - sell["price"]) * qty, 0) if later else None

    # ---------- the labels ----------
    c_adr, loc = row["post_closeFromEntryAdr"], row["post_dayCloseLoc"]
    trend = c_adr is not None and loc is not None and c_adr >= TREND_ADR and loc >= TREND_LOC
    row["trendDay"] = trend
    row["strongTrendDay"] = c_adr is not None and loc is not None and c_adr >= STRONG_ADR and loc >= STRONG_LOC
    if row["stopped"]:
        row["group"] = ("missed-runner" if trend else
                        "stop-right" if c_adr is not None and c_adr <= 0 else "stopped-other")
    else:
        row["group"] = "not-stopped"
    return row


# ---------------- the run ----------------

def _shadows(mdb, start, end):
    out = {}
    for s in mdb["paper_shadows"].find({"tradingDate": {"$gte": start.isoformat(), "$lte": end.isoformat()}}):
        out[s.get("tradeId")] = s
    return out


def load_trades(mdb, start, end):
    q = {"tradingDate": {"$gte": start.isoformat(), "$lte": end.isoformat()}, "status": "closed"}
    return [t for t in mdb["strategy_trades"].find(q) if (t.get("buy") or {}).get("at") and t.get("sell")]


def run(conn, mdb, start, end, log=print):
    trades = load_trades(mdb, start, end)
    shadows = _shadows(mdb, start, end)
    inds = industries(conn)
    by_day = defaultdict(list)
    for t in trades:
        by_day[dt.date.fromisoformat(t["tradingDate"])].append(t)

    rows, skipped = [], Counter()
    for day in sorted(by_day):
        day_trades = by_day[day]
        symbols = sorted({t["symbol"] for t in day_trades})
        earlier = db.trading_days(conn, day - dt.timedelta(days=30), day - dt.timedelta(days=1))[-BASE_SESSIONS:]
        if not earlier:
            skipped["no earlier sessions in the archive"] += len(day_trades)
            continue
        bars = bars_by_day(conn, symbols, earlier[0], day)
        if not any(bars.get(s, {}).get(day) for s in symbols):
            skipped["day not in the spot archive"] += len(day_trades)
            log(f"{day}: no spot bars in the archive - {len(day_trades)} trades skipped")
            continue
        daily = daily_rows(conn, symbols, earlier[-1], 25)
        cm_today = {s: v[-1][1:] for s, v in daily_rows(conn, symbols, day, 1).items() if v and v[-1][0] == day}
        idx = db.spot_bars(conn, day, ["NIFTY", "INDIA VIX"])
        opens = day_opens(conn, day)
        signal_minutes = sorted({_minute(t["buy"]["at"]) - dt.timedelta(minutes=1) for t in day_trades})
        breadth = closes_at(conn, signal_minutes)
        options = {}
        for t in day_trades:
            inst = t.get("instrument") or {}
            key = (t["symbol"], inst.get("expiry"), inst.get("type"))
            if key in options or None in key:
                continue
            try:
                by_strike, _ = db.option_day(conn, day, t["symbol"], dt.date.fromisoformat(inst["expiry"]), inst["type"])
            except Exception:
                conn.rollback()
                by_strike = {}
            options[key] = by_strike

        for t in day_trades:
            sym, inst = t["symbol"], t.get("instrument") or {}
            per_day = bars.get(sym, {})
            ctx = {
                "bars": per_day.get(day, []),
                "history": [per_day.get(d, []) for d in earlier],
                "atr_seed": [b for d in earlier[-ATR_SEED_SESSIONS:] for b in per_day.get(d, [])],
                "daily": daily.get(sym, []),
                "day_cm": cm_today.get(sym),
                "nifty": idx.get("NIFTY", []), "vix": idx.get("INDIA VIX", []),
                "breadth": breadth.get(_minute(t["buy"]["at"]) - dt.timedelta(minutes=1), {}),
                "opens": opens, "industry": inds,
                "option": (options.get((sym, inst.get("expiry"), inst.get("type"))) or {}).get(
                    float(inst["strike"]) if inst.get("strike") is not None else None, {}),
            }
            row = measure(t, shadows.get(t["_id"]), ctx)
            if row["status"] != "ok":
                skipped[row["status"]] += 1
            rows.append(row)
        log(f"{day}: {len(day_trades)} trades measured")
    return rows, skipped, len(trades)


# ---------------- the report ----------------

PRE_NUMERIC = [
    "pre_minuteOfDay", "skew", "pre_adrPct", "pre_gapPct", "pre_gapAdr", "pre_prevDayRetPct",
    "pre_prevDayCloseLoc", "pre_ret5dPct", "pre_prevRangeVsAdr", "pre_to20dExtremeAdr",
    "pre_moveOpenToEntryPct", "pre_moveOpenToEntryAdr", "pre_rangeSoFarAdr", "pre_locInRangeSoFar",
    "pre_levelDistPct", "pre_emaDistPct", "pre_vwapDistPct", "pre_or15WidthAdr", "pre_beyondOr15Adr",
    "pre_rvolToEntry", "pre_rvolFirst15", "pre_rvolLast15", "pre_rvolLast5", "pre_signalBarVolX",
    "pre_last15MovePct", "pre_atr5Pct", "pre_stopStockAtr5", "pre_niftyMovePct", "pre_niftyLast15Pct",
    "pre_stockVsNiftyPct", "pre_vixOpen", "pre_vixChgPct", "pre_breadthOurWayPct", "pre_sectorMovePct",
    "premiumIn", "dte",
]
PRE_CATEGORICAL = ["side", "setup", "pivot", "weekday", "pre_aboveVwap", "pre_nr7", "pre_insideDay",
                   "industry", "entryHour", "version"]


def _quartile_table(rows, key, label="trendDay"):
    vals = sorted(((r[key], r) for r in rows if r.get(key) is not None), key=lambda kv: kv[0])
    if len(vals) < 12:
        return None
    n = len(vals)
    out = []
    for q in range(4):
        part = vals[q * n // 4:(q + 1) * n // 4]
        if not part:
            continue
        rate = 100.0 * sum(1 for _, r in part if r.get(label)) / len(part)
        pnl = sum((r.get("profit") or 0) for _, r in part)
        out.append((part[0][0], part[-1][0], len(part), rate, pnl))
    return out


def report(rows, skipped, total, start, end):
    ok = [r for r in rows if r.get("status") == "ok"]
    for r in rows:
        r["entryHour"] = (r.get("entry") or "")[:2]
    L = [f"TREND-DAY STUDY  {start} .. {end}   (desk paper trades, Mongo strategy_trades)",
         f"closed trades read: {total}   measured: {len(ok)}   skipped: {dict(skipped) or 0}",
         f"trend day = stock closed >= {TREND_ADR} ADR past our entry, our way, and in the best "
         f"{int(round((1 - TREND_LOC) * 100))}% of the day's range; strong = >= {STRONG_ADR} ADR and "
         f"{int(round((1 - STRONG_LOC) * 100))}%",
         ""]

    groups = defaultdict(list)
    for r in ok:
        groups[r["group"]].append(r)
    L.append("GROUPS")
    L.append(f"  {'group':<15}{'n':>5}{'profit':>11}{'shadow':>10}{'missed@eod':>12}{'strong':>8}")
    for g in ("missed-runner", "stop-right", "stopped-other", "not-stopped"):
        rs = groups.get(g, [])
        L.append(f"  {g:<15}{len(rs):>5}{sum(r.get('profit') or 0 for r in rs):>11,.0f}"
                 f"{sum(r.get('shadowProfit') or 0 for r in rs):>10,.0f}"
                 f"{sum(r.get('post_missedRs') or 0 for r in rs):>12,.0f}"
                 f"{sum(1 for r in rs if r.get('strongTrendDay')):>8}")
    trend_all = [r for r in ok if r.get("trendDay")]
    L.append(f"  trend days among ALL measured trades: {len(trend_all)} of {len(ok)}"
             f" ({100.0 * len(trend_all) / max(1, len(ok)):.0f}%), of them stopped: "
             f"{sum(1 for r in trend_all if r['stopped'])}")
    L.append("  missed@eod = option at 15:14 minus our exit price x qty, where the archive holds the contract")
    L.append("")

    L.append("MISSED RUNNERS (stopped out, the day kept going our way)")
    L.append(f"  {'date':<11}{'symbol':<12}{'side':<6}{'set':<4}{'piv':<4}{'in':<6}{'out':<6}{'reason':<11}"
             f"{'P&L':>7}{'closeADR':>9}{'loc':>5}{'reclaim':>8}{'missed':>8}{'rvol':>6}{'gapADR':>7}{'nifty%':>7}")
    for r in sorted(groups.get("missed-runner", []), key=lambda r: (r["date"], r["entry"])):
        L.append(f"  {r['date']:<11}{r['symbol']:<12}{r['side'][:5]:<6}{str(r['setup'])[:3]:<4}"
                 f"{str(r['pivot'] or '')[:3]:<4}{r['entry']:<6}{r['exit'] or '':<6}{r['exitReason'] or '':<11}"
                 f"{(r.get('profit') or 0):>7.0f}{_fmt(r.get('post_closeFromEntryAdr')):>9}"
                 f"{_fmt(r.get('post_dayCloseLoc'), 2):>5}{r.get('post_reclaimEntryAt') or '-':>8}"
                 f"{_fmt(r.get('post_missedRs'), 0):>8}{_fmt(r.get('pre_rvolToEntry'), 1):>6}"
                 f"{_fmt(r.get('pre_gapAdr'), 2):>7}{_fmt(r.get('pre_niftyMovePct'), 2):>7}")
    L.append("")

    mr, sr = groups.get("missed-runner", []), groups.get("stop-right", [])
    L.append("AT ENTRY: medians, missed-runner vs stop-right, and trend vs non-trend over ALL trades")
    L.append(f"  {'feature':<26}{'missed':>9}{'stopRight':>10}{'trendAll':>10}{'nonTrend':>10}")
    non = [r for r in ok if not r.get("trendDay")]
    for k in PRE_NUMERIC:
        L.append(f"  {k:<26}{_fmt(_median([r.get(k) for r in mr])):>9}{_fmt(_median([r.get(k) for r in sr])):>10}"
                 f"{_fmt(_median([r.get(k) for r in trend_all])):>10}{_fmt(_median([r.get(k) for r in non])):>10}")
    L.append("")

    L.append("QUARTILES over ALL measured trades: trend-day rate and total P&L in each quarter of a feature")
    for k in PRE_NUMERIC:
        tab = _quartile_table(ok, k)
        if not tab:
            continue
        cells = "  ".join(f"[{_fmt(lo, 2)}..{_fmt(hi, 2)}] n{n} {rate:.0f}% {pnl:+,.0f}" for lo, hi, n, rate, pnl in tab)
        L.append(f"  {k:<24}{cells}")
    L.append("")

    L.append("BY CATEGORY over ALL measured trades: n, trend-day %, missed-runner n, P&L")
    for k in PRE_CATEGORICAL:
        bucket = defaultdict(list)
        for r in ok:
            bucket[str(r.get(k))].append(r)
        cells = "  ".join(f"{name}: {len(rs)} {100.0 * sum(1 for r in rs if r.get('trendDay')) / len(rs):.0f}% "
                          f"m{sum(1 for r in rs if r['group'] == 'missed-runner')} {sum(r.get('profit') or 0 for r in rs):+,.0f}"
                          for name, rs in sorted(bucket.items(), key=lambda kv: -len(kv[1])))
        L.append(f"  {k}: {cells}")
    return "\n".join(L)


def _fmt(x, n=2):
    if x is None:
        return "-"
    if isinstance(x, bool):
        return "Y" if x else "N"
    return f"{x:.{n}f}"


def save(rows, text, start, end, mdb=None):
    folder = LOGS / f"trend-study-{start}_{end}"
    folder.mkdir(parents=True, exist_ok=True)
    keys = []
    for r in rows:
        for k in r:
            if k not in keys:
                keys.append(k)
    with open(folder / "trades.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        for r in rows:
            w.writerow(r)
    (folder / "report.txt").write_text(text, encoding="utf-8")
    if mdb is not None:
        doc = {"_id": f"{start}_{end}", "from": start.isoformat(), "to": end.isoformat(),
               "createdAt": dt.datetime.now(dt.timezone.utc), "rows": rows, "report": text,
               "thresholds": {"trendAdr": TREND_ADR, "trendLoc": TREND_LOC,
                              "strongAdr": STRONG_ADR, "strongLoc": STRONG_LOC}}
        mdb[COLLECTION].replace_one({"_id": doc["_id"]}, doc, upsert=True)
    return folder
