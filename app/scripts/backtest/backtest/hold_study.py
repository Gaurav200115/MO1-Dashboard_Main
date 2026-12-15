"""Hold study: what if we had held? (2026-12-15, as Gaurav asked for it)

    python run.py holdstudy --run <runId>                    one finished backtest run
    python run.py holdstudy --run <runId> <runId> --no-mongo  several runs together, files only

The question: should some intraday trades be kept for 2-3 days (a swing leg beside the desk)?
Before building anything, this study measures what each backtest trade's STOCK did after the
signal day. It reads only the stock's own prices, which the archive holds for years, plus the
trade's own option on the later days where the archive still has that strike.

The swing decision is made at the close, so everything is measured from the signal day's 15:14
close (C0), the last minute the desk is still in. The study treats each trade as a position
opened there and held:

  d1..d3        the stock's 15:14 close 1, 2 and 3 sessions later, against C0
  gap           each next morning's open against the previous session's last price: the move
                no stop can protect against
  best / worst  the furthest the stock went our way / against us from C0 up to day k
  stop 0.5 / 1  held to day k's 15:14 close with a stop 0.5 or 1 daily ATR from C0; a morning
                that opens past the stop fills at that open, not at the stop (the gap cost)
  option        the trade's own contract on day k at 15:14, against the price the trade
                actually exited at (theta and IV included); not priced if the strike has left
                the archive's ATM +-3 band, or the contract has expired by then

All stock moves are in daily ATR units and signed: + is our way (up for a long, down for a short).
Daily ATR = mean true range of the 14 sessions before the signal day, as % of the previous close,
applied to the entry spot; percent first, so the bhavcopy and the minute table never need to be
on the same price scale.

At-close features (known at 15:14, so a real swing rule could use them): the trade's own result,
where the stock closed in its day range, how far past our entry it closed, relative volume.

Read-only on both databases. Writes LOGS/hold-study-<runs>/trades.csv and report.txt and,
unless --no-mongo, ONE Mongo document in `hold_study` (replaced on a re-run). Trades the archive
cannot measure are skipped and counted, never guessed: no daily history (e.g. NIFTY, an index),
no minute bars, or a split / bonus between the signal day and day 3 (prices unadjusted).
"""
import csv
import hashlib
import datetime as dt
import re
from collections import Counter, defaultdict

from . import db
from . import trend_study
from .config import LOGS
from .strategies import STRATEGIES, leg_of

COLLECTION = "hold_study"
RUNS, TRADES = "backtest_runs", "backtest_trades"
HORIZONS = (1, 2, 3)
STOPS = (0.5, 1.0)                  # daily ATRs from C0
ATR_SESSIONS = 14
MIN_ATR_SESSIONS = 5
BASE_SESSIONS = 10                  # sessions of minute volume behind the relative volume
ACTION_TOLERANCE = 0.02             # an adjust factor further than this from 1 (split, bonus) skips the trade
LAST_MINUTE = trend_study.LAST_MINUTE   # 15:14 - the desk's last minute in a trade
PICK_SHARE = 2 / 3
LOW_SAMPLE = 30
MAX_ROWS_IN_MONGO = 5000            # a Mongo document is capped at 16 MB; above this the rows stay in the CSV
FORWARD_CALENDAR_DAYS = 14          # enough calendar to find 3 sessions past any holiday run
CLOSE_FROM = dt.time(15, 10)        # a session whose last bar by 15:14 is earlier is cut short in the archive
OPEN_BY = dt.time(9, 20)            # a session whose first bar is later started late in the archive

# The archive reads, as module names so a test can stub them.
bars_by_day = trend_study.bars_by_day
daily_rows = trend_study.daily_rows
rel_volume = trend_study.rel_volume
_r, _div, _mean, _median, _loc, _fmt, _minute = (trend_study._r, trend_study._div, trend_study._mean,
                                                  trend_study._median, trend_study._loc, trend_study._fmt,
                                                  trend_study._minute)


# ---------------- pure measurement ----------------

def daily_atr_pct(daily):
    """Mean true range of the last ATR_SESSIONS sessions, as % of each one's previous close.
    `daily` is [(date, o, h, l, c, vol)] oldest first, ending with the session before the signal.
    A day whose close moved more than 25% (a split the bhavcopy carries unadjusted) counts its
    own high - low, on its own close."""
    trs = []
    for (_, _, _, _, pc, _), (_, _, h, l, c, _) in zip(daily, daily[1:]):
        if not pc or h is None or l is None:
            continue
        if abs(c / pc - 1) > 0.25:                     # new price scale: the day's range on its own close
            trs.append((h - l) / c * 100.0)
        else:
            trs.append(max(h - l, abs(h - pc), abs(l - pc)) / pc * 100.0)
    trs = trs[-ATR_SESSIONS:]
    return sum(trs) / len(trs) if len(trs) >= MIN_ATR_SESSIONS else None


def held(path, c0, side, atr, stop_atr, close_k):
    """A position opened at c0, held along `path` to close_k, with a stop `stop_atr` daily ATRs
    away (None = no stop). Returns (result in ATR, how): how is "close", "stop", or "gap".

    A bar that OPENS past the stop fills at its open, not at the stop. That is "gap" only when the
    bar is a session's first (the overnight move no stop protects against); an ordinary minute
    that opens a little past it is still "stop"."""
    if stop_atr is not None:
        stop = c0 - side * stop_atr * atr
        prev_day = None
        for b in path:
            first = b["at"].date() != prev_day
            prev_day = b["at"].date()
            adverse = b["low"] if side > 0 else b["high"]
            if (adverse - stop) * side <= 0:
                if (b["open"] - stop) * side <= 0:
                    return (b["open"] - c0) * side / atr, "gap" if first else "stop"
                return (stop - c0) * side / atr, "stop"
    return (close_k - c0) * side / atr, "close"


def _trade_row(trade, leg):
    buy, sell = trade.get("buy") or {}, trade.get("sell") or {}
    inst = trade.get("instrument") or {}
    profit = trade.get("profit") or 0.0
    net = profit - (trade.get("charges") or 0.0)
    entry = _minute(buy["at"])
    row = {
        "id": str(trade.get("_id")), "run": trade.get("runId"), "date": trade.get("tradingDate"),
        "symbol": trade.get("symbol"), "side": trade.get("side"), "leg": leg, "setup": trade.get("setup"),
        "strategy": trade.get("strategyId"), "entry": entry.strftime("%H:%M"),
        "exit": _minute(sell["at"]).strftime("%H:%M") if sell.get("at") else None,
        "exitReason": sell.get("reason"), "qty": trade.get("qty"),
        "premiumIn": buy.get("price"), "premiumOut": sell.get("price"),
        "net": _r(net, 2), "won": net > 0, "weekday": entry.strftime("%a"),
        "expiry": inst.get("expiry"), "strike": inst.get("strike"), "optionType": inst.get("type"),
    }
    try:
        row["dte"] = (dt.date.fromisoformat(inst["expiry"]) - entry.date()).days
    except (KeyError, TypeError, ValueError):
        row["dte"] = None
    return row


def measure(trade, leg, ctx):
    """One trade -> one flat row. `ctx` holds what the archive has for its stock:

        bars       the signal day's 1-minute bars (IST, ordered)
        forward    [(date, [bar])] the next sessions, oldest first, at most 3 (a day with no bars
                   ends the list)
        history    [[bar]] earlier sessions' minute bars, for relative volume
        daily      [(date, o, h, l, c, vol)] bhavcopy up to the session BEFORE the signal day
        factor     the compounded corporate-action adjust factor with an ex-date in (day, day 3]
        pastFactor the same with an ex-date inside the ATR / volume history, up to the signal day
        options    {k: ("ok", close) | (status, None)} the trade's own contract on day k
    """
    row = _trade_row(trade, leg)
    side = 1 if trade.get("side") == "LONG" else -1
    bars = ctx["bars"]
    entry = _minute(trade["buy"]["at"])
    exit_ = _minute(trade["sell"]["at"]) if (trade.get("sell") or {}).get("at") else None

    if abs(ctx.get("factor", 1.0) - 1.0) > ACTION_TOLERANCE:
        row["status"] = "corporate action in the hold window"
        return row
    if abs(ctx.get("pastFactor", 1.0) - 1.0) > ACTION_TOLERANCE:
        row["status"] = "corporate action in the ATR / volume history"
        return row
    if not bars:
        row["status"] = "no spot bars"
        return row
    atr_pct = daily_atr_pct(ctx["daily"])
    if atr_pct is None:
        row["status"] = "too little daily history"
        return row
    day = [b for b in bars if b["at"].time() <= LAST_MINUTE]
    pre = [b for b in bars if b["at"] < entry]
    spot = (trade.get("trigger") or {}).get("spot") or (pre[-1]["close"] if pre else bars[0]["open"])
    atr = atr_pct / 100.0 * spot
    if not day or not atr:
        row["status"] = "no bars before 15:15"
        return row
    if day[-1]["at"].time() < CLOSE_FROM:
        row["status"] = "signal day cut short in the archive"
        return row
    row["status"] = "ok"

    c0 = day[-1]["close"]
    hi, lo = max(b["high"] for b in day), min(b["low"] for b in day)
    spot_exit = next((b["close"] for b in reversed(day) if exit_ and b["at"] <= exit_), None)

    def atrs(a, b):
        return None if a is None or b is None else _r((a - b) * side / atr)

    row.update({
        "atrPct": _r(atr_pct), "atrRs": _r(atr, 2), "spotIn": _r(spot, 2), "spotOut": _r(spot_exit, 2),
        "c0": _r(c0, 2),
        "rvolToEntry": _r(rel_volume(pre, ctx["history"], entry.time()), 2),
        "rvolDay": _r(rel_volume(bars, ctx["history"], dt.time(15, 15)), 2),
        "d0_closeLoc": _r(_loc(c0, lo, hi, side)),
        "d0_closeFromEntry": atrs(c0, spot),
        "d0_closeFromExit": atrs(c0, spot_exit),
    })

    # ---- the next sessions, from C0 ----
    path = [b for b in bars if b["at"].time() > LAST_MINUTE]      # 15:15-15:29 of the signal day
    prev_last = bars[-1]["close"]
    fav = (lambda b: b["high"]) if side > 0 else (lambda b: b["low"])
    adv = (lambda b: b["low"]) if side > 0 else (lambda b: b["high"])
    for k, (d, fbars) in enumerate(ctx["forward"][:len(HORIZONS)], start=1):
        upto = [b for b in fbars if b["at"].time() <= LAST_MINUTE]
        if not upto or upto[-1]["at"].time() < CLOSE_FROM or fbars[0]["at"].time() > OPEN_BY:
            break                                                # a session cut short ends the horizon
        close_k = upto[-1]["close"]
        walk = path + upto
        row[f"d{k}_date"] = d.isoformat()
        row[f"d{k}_gap"] = atrs(fbars[0]["open"], prev_last)
        row[f"d{k}_fromC0"] = atrs(close_k, c0)
        row[f"d{k}_fromEntry"] = atrs(close_k, spot)
        row[f"d{k}_fromExit"] = atrs(close_k, spot_exit)
        row[f"d{k}_best"] = _r(max((fav(b) - c0) * side for b in walk) / atr)
        row[f"d{k}_worst"] = _r(min((adv(b) - c0) * side for b in walk) / atr)
        for s in STOPS:
            res, how = held(walk, c0, side, atr, s, close_k)
            row[f"d{k}_stop{s:g}"] = _r(res)
            row[f"d{k}_stop{s:g}How"] = how
        status, close = ctx["options"].get(k, ("not read", None))
        row[f"d{k}_option"] = status
        if close is not None:
            row[f"d{k}_optionClose"] = _r(close, 2)
            qty = trade.get("qty") or 0
            row[f"d{k}_optionVsExitRs"] = _r((close - trade["sell"]["price"]) * qty, 0)
            row[f"d{k}_optionVsEntryRs"] = _r((close - trade["buy"]["price"]) * qty, 0)
        path = path + fbars                                      # the whole session, into tomorrow
        prev_last = fbars[-1]["close"]
    return row


# ---------------- the run ----------------

def load_trades(mdb, run_ids):
    """(trades, runs) of finished runs; raises if a run is missing or not done."""
    runs = []
    for rid in run_ids:
        run = mdb[RUNS].find_one({"_id": rid})
        if not run:
            raise ValueError(f"no backtest run {rid}")
        if run.get("status") != "done":
            raise ValueError(f"run {rid} is not finished ({run.get('status')})")
        runs.append(run)
    trades = []
    for rid in run_ids:
        trades += [t for t in mdb[TRADES].find({"runId": rid, "status": "closed"}, {"ladder": 0, "whatIf": 0})
                   if (t.get("buy") or {}).get("at") and (t.get("sell") or {}).get("at")]
    return trades, runs


def _leg(trade):
    s = STRATEGIES.get(trade.get("strategyId"))
    return leg_of(s, trade.get("setup")) if s else trade.get("setup")


def _option_days(conn, trade, forward, cache):
    """{k: (status, close at 15:14)} for the trade's own contract on each later session."""
    inst = trade.get("instrument") or {}
    out = {}
    if inst.get("type") not in ("CE", "PE") or inst.get("strike") is None or not inst.get("expiry"):
        return {k: ("not an option", None) for k in range(1, len(forward) + 1)}
    expiry = dt.date.fromisoformat(inst["expiry"])
    strike = float(inst["strike"])
    for k, (d, _) in enumerate(forward, start=1):
        if d > expiry:
            out[k] = ("expired", None)
            continue
        key = (d, trade["symbol"], expiry, inst["type"])
        if key not in cache:
            try:
                cache[key] = db.option_day(conn, d, trade["symbol"], expiry, inst["type"])
            except Exception:
                conn.rollback()
                cache[key] = ({}, {})
        by_strike, _band = cache[key]
        if not by_strike:
            out[k] = ("no option data", None)
            continue
        own = by_strike.get(strike)
        if not own:
            out[k] = ("strike not in archive", None)
            continue
        close = next((own[m]["close"] for m in sorted(own, reverse=True) if m.time() <= LAST_MINUTE), None)
        out[k] = ("ok", close) if close is not None else ("no option bar by 15:14", None)
    return out


def run(conn, mdb, run_ids, log=print):
    trades, _ = load_trades(mdb, run_ids)
    rows, skipped = [], Counter()
    by_day, seen = defaultdict(list), set()
    for t in trades:
        # The same signal in two runs (the desk's and a filtered copy) is one stock path: count it once.
        key = (t["symbol"], t["tradingDate"], t.get("side"), _minute(t["buy"]["at"]))
        if key in seen:
            skipped["same trade in an earlier run"] += 1
            continue
        seen.add(key)
        by_day[dt.date.fromisoformat(t["tradingDate"])].append(t)

    for day in sorted(by_day):
        day_trades = by_day[day]
        symbols = sorted({t["symbol"] for t in day_trades})
        earlier = db.trading_days(conn, day - dt.timedelta(days=30), day - dt.timedelta(days=1))[-BASE_SESSIONS:]
        forward = db.trading_days(conn, day + dt.timedelta(days=1),
                                  day + dt.timedelta(days=FORWARD_CALENDAR_DAYS))[:len(HORIZONS)]
        prev = earlier[-1] if earlier else db.previous_trading_day(conn, day)
        bars = bars_by_day(conn, symbols, earlier[0] if earlier else day, forward[-1] if forward else day)
        daily = daily_rows(conn, symbols, prev, ATR_SESSIONS + 1) if prev else {}
        factors = db.adjust_factors(conn, symbols, day, forward[-1]) if forward else {}
        starts = [v[0][0] for v in daily.values() if v] + ([earlier[0]] if earlier else [])
        past = db.adjust_factors(conn, symbols, min(starts), day) if starts else {}
        cache = {}
        for t in day_trades:
            sym = t["symbol"]
            per_day = bars.get(sym, {})
            fwd = []
            for d in forward:
                if not per_day.get(d):
                    break                                # a missing session ends the horizon
                fwd.append((d, per_day[d]))
            ctx = {"bars": per_day.get(day, []), "forward": fwd,
                   "history": [per_day.get(d, []) for d in earlier],
                   "daily": daily.get(sym, []), "factor": float(factors.get(sym, 1.0)) if factors else 1.0,
                   "pastFactor": float(past.get(sym, 1.0)) if past else 1.0,
                   "options": _option_days(conn, t, fwd, cache)}
            row = measure(t, _leg(t), ctx)
            if row["status"] != "ok":
                skipped[row["status"]] += 1
            elif "d1_fromC0" not in row:
                skipped["no next session in the archive"] += 1
            rows.append(row)
        log(f"{day}: {len(day_trades)} trades measured")
    return rows, skipped, len(trades)


# ---------------- the report ----------------

def _pct(xs, p):
    xs = sorted(x for x in xs if x is not None)
    return xs[min(len(xs) - 1, int(len(xs) * p))] if xs else None


def _share(xs, test):
    xs = [x for x in xs if x is not None]
    return 100.0 * sum(1 for x in xs if test(x)) / len(xs) if xs else None


def _band(x, cuts, names):
    if x is None:
        return None
    for cut, name in zip(cuts, names):
        if x < cut:
            return name
    return names[-1]


GROUPS = {
    "leg": lambda r: r.get("leg"),
    "side": lambda r: r.get("side"),
    "trade result": lambda r: "won" if r.get("won") else "lost",
    "exit reason": lambda r: r.get("exitReason"),
    "rel. volume at entry": lambda r: _band(r.get("rvolToEntry"), (1, 1.5, 2), ("<1x", "1-1.5x", "1.5-2x", ">=2x")),
    "close strength": lambda r: _band(r.get("d0_closeLoc"), (0.3, 0.7), ("weak <0.3", "middle", "strong >=0.7")),
    "close vs entry": lambda r: _band(r.get("d0_closeFromEntry"), (0, 0.5), ("against us", "0-0.5 ATR", ">=0.5 ATR")),
    "day": lambda r: "Friday (weekend)" if r.get("weekday") == "Fri" else "Mon-Thu",
    "days to expiry": lambda r: _band(r.get("dte"), (4, 11), ("0-3", "4-10", "11+")),
}
TWO_WAY = ("close strength", "rel. volume at entry")

HEAD = (f"  {'group':<22}{'n':>5}{'n3':>5}{'toCls':>7}{'gap1':>6}{'gap1+%':>7}{'gap1p10':>8}{'d1':>6}{'d3':>6}"
        f"{'d3+%':>6}{'best3':>7}{'wrst3':>7}{'s1:d3':>7}{'s1win%':>7}{'s1gap%':>7}{'s1min':>7}"
        f"{'opt3Rs':>8}{'optN':>5}{'pick':>6}{'check':>6}")


def _line(name, rs, cut):
    d3 = [r.get("d3_fromC0") for r in rs]
    s1 = [r.get("d3_stop1") for r in rs]
    how = [r.get("d3_stop1How") for r in rs if r.get("d3_stop1How") in ("stop", "gap")]
    opt = [r.get("d3_optionVsExitRs") for r in rs if r.get("d3_optionVsExitRs") is not None]
    pick = [r.get("d3_fromC0") for r in rs if r["date"] < cut]
    check = [r.get("d3_fromC0") for r in rs if r["date"] >= cut]
    n3 = sum(1 for x in d3 if x is not None)
    few = " (few)" if n3 < LOW_SAMPLE else ""
    return (f"  {(name + few)[:22]:<22}{len(rs):>5}{n3:>5}"
            f"{_fmt(_mean([r.get('d0_closeFromExit') for r in rs])):>7}"
            f"{_fmt(_mean([r.get('d1_gap') for r in rs])):>6}"
            f"{_fmt(_share([r.get('d1_gap') for r in rs], lambda x: x > 0), 0):>7}"
            f"{_fmt(_pct([r.get('d1_gap') for r in rs], 0.1)):>8}"
            f"{_fmt(_mean([r.get('d1_fromC0') for r in rs])):>6}{_fmt(_mean(d3)):>6}"
            f"{_fmt(_share(d3, lambda x: x > 0), 0):>6}"
            f"{_fmt(_mean([r.get('d3_best') for r in rs])):>7}{_fmt(_mean([r.get('d3_worst') for r in rs])):>7}"
            f"{_fmt(_mean(s1)):>7}{_fmt(_share(s1, lambda x: x > 0), 0):>7}"
            f"{_fmt(_share(how, lambda h: h == 'gap'), 0):>7}{_fmt(min([x for x in s1 if x is not None], default=None)):>7}"
            f"{_fmt(_mean(opt), 0):>8}{len(opt):>5}{_fmt(_mean(pick)):>6}{_fmt(_mean(check)):>6}")


def report(rows, skipped, total, run_ids):
    ok = [r for r in rows if r.get("status") == "ok" and "d1_fromC0" in r]
    days = sorted({r["date"] for r in ok})
    cut = days[min(len(days) - 1, int(len(days) * PICK_SHARE))] if days else ""
    L = [f"HOLD STUDY  runs {', '.join(run_ids)}",
         f"closed trades read: {total}   measured (with at least the next session): {len(ok)}   "
         f"skipped: {dict(skipped) or 0}",
         f"dates {days[0] if days else '-'} .. {days[-1] if days else '-'};  pick = before {cut}, check = from {cut}",
         "",
         "HOW TO READ - every number is the STOCK in daily ATRs, + = our way, from the signal day's 15:14 close (C0)",
         "  n / n3   trades with day 1 / with all 3 days in the archive; every d3, best3, wrst3, s1, opt3",
         "           and pick / check figure is over the n3 (the archive's last days have no day 3 yet)",
         "  toCls    15:14 close vs where the trade actually exited (what holding to the close alone added)",
         "  gap1     next morning's open vs the previous last price; gap1+% = share that opened our way;",
         "           gap1p10 = the worst 10% of gaps start here (the overnight risk no stop covers)",
         "  d1, d3   day 1 / day 3 15:14 close vs C0 (held, no stop);  d3+% = share above C0 on day 3",
         "  best3 / wrst3   furthest our way / against us from C0 to day 3",
         "  s1:*     held to day 3 with a stop 1 ATR from C0: mean result, win %, of the stopped trades the %",
         "           stopped by an overnight GAP (filled at a worse morning open), and the worst single result",
         "           (how far past -1 a gap can take you)",
         "  opt3Rs   the trade's own option on day 3 at 15:14 minus its actual exit price, x qty, Rs, per",
         "           priced trade (optN of them: strike still in the archive and not expired) - theta included.",
         "           BIASED: the archive keeps strikes near each day's price only, so the big movers - the",
         "           trades a swing leg is for - are the ones that drop out. Read the stock columns first.",
         "  rel. volume here = today 09:15..entry over the MEAN of the last 10 sessions (as the trend study);",
         "           not the -RV5 / -RV3 rank (median of 20 sessions), so its bands are not theirs",
         "  pick / check   d3 mean on the first 2/3 of days vs the last 1/3 - an edge should show in both",
         f"  (few) = under {LOW_SAMPLE} trades: too few to trust",
         "", HEAD, _line("ALL", ok, cut)]
    for title, key in GROUPS.items():
        bucket = defaultdict(list)
        for r in ok:
            v = key(r)
            if v is not None:
                bucket[str(v)].append(r)
        if not bucket:
            continue
        L += ["", title.upper()]
        L += [_line(name, rs, cut) for name, rs in sorted(bucket.items(), key=lambda kv: -len(kv[1]))]
    a, b = (GROUPS[k] for k in TWO_WAY)
    bucket = defaultdict(list)
    for r in ok:
        if a(r) is not None and b(r) is not None:
            bucket[f"{a(r)} | {b(r)}"].append(r)
    if bucket:
        L += ["", f"{TWO_WAY[0].upper()} x {TWO_WAY[1].upper()}"]
        L += [_line(name, rs, cut) for name, rs in sorted(bucket.items(), key=lambda kv: -len(kv[1]))]

    opt_rows = [r for r in ok if r.get("d1_option")]
    L += ["", "OPTION COVERAGE on day 1 / 3 (why a held option could or could not be priced)"]
    for k in (1, 3):
        c = Counter(r.get(f"d{k}_option") for r in opt_rows if r.get(f"d{k}_option"))
        L.append(f"  day {k}: " + ", ".join(f"{name} {n}" for name, n in c.most_common()))
    return "\n".join(L)


def _key(run_ids):
    # More than 3 runs: a short hash of all of them, so two different sets never share a folder.
    key = "+".join(run_ids) if len(run_ids) <= 3 else \
        f"{run_ids[0]}+{len(run_ids) - 1}more-{hashlib.sha1('|'.join(run_ids).encode()).hexdigest()[:8]}"
    return re.sub(r"[^A-Za-z0-9_.+-]", "_", key)


def save(rows, text, run_ids, mdb=None):
    key = _key(run_ids)
    folder = LOGS / f"hold-study-{key}"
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
        in_doc = len(rows) <= MAX_ROWS_IN_MONGO
        doc = {"_id": key, "runs": list(run_ids), "createdAt": dt.datetime.now(dt.timezone.utc),
               "rows": rows if in_doc else None, "rowsInCsvOnly": not in_doc, "report": text,
               "settings": {"horizons": list(HORIZONS), "stopsAtr": list(STOPS), "atrSessions": ATR_SESSIONS,
                            "pickShare": PICK_SHARE}}
        mdb[COLLECTION].replace_one({"_id": key}, doc, upsert=True)
    return folder
