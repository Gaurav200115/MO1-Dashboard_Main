"""Dhan 1-minute bars: spot, live futures, options. Saved per symbol per day; only 09:15-15:29 IST."""
import datetime as dt
import time
from collections import Counter
from functools import partial

from .. import db, pool
from ..config import S, today_ist
from ..context import say
from ..nse import paise

INTRADAY = "/charts/intraday"
ROLLING = "/charts/rollingoption"
SPOT_WINDOW = 85           # Dhan allows 90 days per intraday call
OPTION_FIELDS = ["open", "high", "low", "close", "iv", "volume", "strike", "oi", "spot"]   # iv stored from 2026-12-18
SIDE = {"CALL": ("ce", "CE"), "PUT": ("pe", "PE")}
NOT_YET = "Dhan had no bars for today yet - fetched again later"
SPOT_COLUMNS = ["ts", "symbol", "open_paise", "high_paise", "low_paise", "close_paise", "volume"]


def _arrays(body, key=None):
    data = (body or {}).get("data") if key else body
    block = (data or {}).get(key) if key else (data or {})
    return block if block and block.get("timestamp") else None


def _handle(ctx, dataset, symbol, series, job_days, results, rows_for_day, table, columns, workers, fill=None):
    """Write one job's answers: rows + done markers per day in one transaction; gaps for failures."""
    conn = ctx.conn
    for days, status, body, took, err in results:
        saved = 0
        if status == 200:
            for d in days:
                rows = rows_for_day(body, d)
                if rows is None:                      # cannot be stored (e.g. no expiry) - a gap
                    db.add_gap(conn, dataset, symbol, series, d, "no expiry for this day in the F&O bhavcopy")
                    continue
                if not rows and d == today_ist():     # today's minutes may not be on Dhan yet: never
                    db.add_gap(conn, dataset, symbol, series, d, NOT_YET)   # mark today done empty
                    continue
                if fill:
                    db.insert_rows(conn, table, columns, rows, fill=fill, key=OPTION_KEY)
                else:
                    db.insert_rows(conn, table, columns, rows)
                db.mark_done(conn, dataset, symbol, series, d, len(rows))
                saved += len(rows)
        elif not (err or "").endswith(pool.SPLIT):          # a split's halves follow in `results`
            for d in days:
                db.add_gap(conn, dataset, symbol, series, d, f"HTTP {status} {err}")
        ctx.log(dataset, f"{symbol} {series}", f"{days[0]}..{days[-1]}", status, saved, took, workers, err)
    conn.commit()


def _todo(ctx, dataset, symbol, series, days=None):
    """Trading days still to fetch: not done, and not given up after MAX_ATTEMPTS failed tries."""
    done = ctx._done_cache.setdefault(dataset, db.done_keys(ctx.conn, dataset))
    gave_up = ctx._done_cache.setdefault(f"{dataset}:gave_up", db.given_up(ctx.conn, dataset, S.MAX_ATTEMPTS))
    return [d for d in (ctx.sessions if days is None else days)
            if (symbol, series, d) not in done and (symbol, series, d) not in gave_up]


def _bars_by_day(block):
    """{date: [(epoch, o, h, l, c, v, ...)]} for the minutes 09:15-15:29."""
    out = {}
    keys = [k for k in ("open", "high", "low", "close", "volume", "strike", "spot", "oi", "iv") if k in block]
    for i, ep in enumerate(block["timestamp"]):
        if pool.in_session(ep):
            out.setdefault(pool.ist_day(ep), []).append((ep, *[block[k][i] for k in keys]))
    return out, keys


def _ts(ep):
    return dt.datetime.fromtimestamp(ep, dt.timezone.utc)


# ---------------------------------------------------------------- spot

def spot_1min(ctx):
    ctx._done_cache = {}
    symbols = list(S.INDEX_SPOT) + [s for s in ctx.universe if s in ctx.security_id]
    jobs = []
    for sym in symbols:
        index = sym in S.INDEX_SPOT
        seg, inst = ("IDX_I", "INDEX") if index else ("NSE_EQ", "EQUITY")
        # An index's spot covers NIFTY's own range (INDEX_YEARS), so the NIFTY backtests have
        # their levels and EMA on every day the NIFTY options cover; a stock's, the stocks' range.
        for days in pool.windows(_todo(ctx, "spot_1min", sym, "1m", index_days(ctx) if index else stock_days(ctx)),
                                 SPOT_WINDOW):
            jobs.append((sym, seg, inst, ctx.security_id[sym], days))
    # Oldest window first, so the weeks every symbol has finished can be compressed as the run goes:
    # five years of 200 stocks is ~90 million rows, ~8 GB until compressed.
    jobs.sort(key=lambda j: (j[4][0], j[0]))
    starts = Counter(j[4][0] for j in jobs)
    t0 = time.monotonic()

    def fetch(job):
        sym, seg, inst, sid, days = job
        return pool.fetch_split(ctx.dhan, INTRADAY, _spot_payload(sid, seg, inst), days)

    def handle(job, results):
        sym = job[0]
        _handle(ctx, "spot_1min", sym, "1m", job[4], results, partial(_spot_rows, sym), "spot_1min",
                SPOT_COLUMNS, S.WORKERS)
        starts[job[4][0]] -= 1

    def compress_finished(_pending):
        open_starts = [d for d, n in starts.items() if n > 0]
        if open_starts:                               # the last 8 days stay open, as in backfill._compress
            db.compress_before(ctx.conn, "spot_1min", min(min(open_starts) - dt.timedelta(days=1),
                                                          today_ist() - dt.timedelta(days=8)))

    pool.run(jobs, fetch, handle, S.WORKERS, every=compress_finished, stop=ctx.time_up, tick=ctx.tick)
    say(f"spot 1-minute: {len(symbols)} symbols, {len(jobs)} calls planned, {time.monotonic() - t0:.0f} s")


def _spot_payload(sid, seg, inst):
    def payload(a, b):               # from 09:00: a 09:15 start time drops the 09:15 bar (measured)
        return {"securityId": str(sid), "exchangeSegment": seg, "instrument": inst, "interval": S.INTERVAL,
                "oi": False, "fromDate": f"{a} 09:00:00", "toDate": f"{b} 15:30:00"}
    return payload


def _spot_rows(sym, body, d):
    block = _arrays(body)
    if not block:
        return []
    by_day, keys = _bars_by_day(block)
    return [(_ts(ep), sym, paise(o), paise(h), paise(l), paise(c), int(v or 0))
            for ep, o, h, l, c, v, *_ in by_day.get(d, [])]


# ---------------------------------------------------------------- India VIX

def vix_days(ctx):
    """The days to fetch India VIX for: the last VIX_YEARS years up to the run's last day. Inside the
    bhavcopy's trading calendar only its trading days; before it every calendar day (a holiday or a
    weekend comes back empty and is saved as done with 0 bars - it costs no extra calls)."""
    known = getattr(ctx, "all_sessions", None) or ctx.sessions
    first = ctx.end - dt.timedelta(days=round(365.25 * S.VIX_YEARS)) + dt.timedelta(days=1)
    before = [first + dt.timedelta(days=i) for i in range((known[0] - first).days)]
    return before + [d for d in known if d >= first]


def vix_1min(ctx):
    """India VIX 1-minute -> spot_1min (symbol settings.VIX), done markers as dataset vix_1min."""
    ctx._done_cache = {}
    jobs = pool.windows(_todo(ctx, "vix_1min", S.VIX, "1m", vix_days(ctx)), SPOT_WINDOW)
    payload = _spot_payload(ctx.security_id[S.VIX], "IDX_I", "INDEX")
    t0 = time.monotonic()

    def handle(days, results):
        _handle(ctx, "vix_1min", S.VIX, "1m", days, results, partial(_spot_rows, S.VIX), "spot_1min",
                SPOT_COLUMNS, S.WORKERS)

    pool.run(jobs, lambda days: pool.fetch_split(ctx.dhan, INTRADAY, payload, days), handle, S.WORKERS,
             stop=ctx.time_up, tick=ctx.tick)
    say(f"India VIX 1-minute: {len(jobs)} calls planned, {time.monotonic() - t0:.0f} s")


# ---------------------------------------------------------------- futures (live contracts only)

def live_futures(ctx):
    """[(underlying, Dhan ID, expiry)] for the live stock futures of this run's F&O stocks."""
    sm = ctx.instruments()
    fut = sm[(sm.SEM_EXM_EXCH_ID == "NSE") & (sm.SEM_INSTRUMENT_NAME == "FUTSTK")].copy()
    fut["underlying"] = fut.SEM_TRADING_SYMBOL.astype(str).str.rsplit("-", n=2).str[0]       # RELIANCE-Oct2026-FUT
    fut["expiry"] = fut.SEM_EXPIRY_DATE.astype(str).str[:10]
    return [(r.underlying, int(r.SEM_SMST_SECURITY_ID), dt.date.fromisoformat(r.expiry))
            for r in fut[fut.underlying.isin(ctx.fno)].itertuples(index=False)]


def futures_1min(ctx):
    """Dhan serves intraday bars only for futures that are still trading (expired: empty, measured);
    end-of-day for every contract is in fo_bhavcopy."""
    ctx._done_cache = {}
    jobs = []
    for sym, sid, expiry in live_futures(ctx):
        series = f"FUT:{expiry}"
        for days in pool.windows(_todo(ctx, "futures_1min", sym, series), SPOT_WINDOW):
            jobs.append((sym, sid, expiry, series, days))
    t0 = time.monotonic()

    def fetch(job):
        _, sid, _, _, days = job
        def payload(a, b):
            return {"securityId": str(sid), "exchangeSegment": "NSE_FNO", "instrument": "FUTSTK",
                    "interval": S.INTERVAL, "oi": False, "fromDate": f"{a} 09:00:00", "toDate": f"{b} 15:30:00"}
        return pool.fetch_split(ctx.dhan, INTRADAY, payload, days)

    def handle(job, results):
        sym, _, expiry, series, days = job

        def rows_for_day(body, d):
            block = _arrays(body)
            if not block:
                return []
            by_day, _ = _bars_by_day(block)
            return [(_ts(ep), sym, expiry, paise(o), paise(h), paise(l), paise(c), int(v or 0))
                    for ep, o, h, l, c, v, *_ in by_day.get(d, [])]
        _handle(ctx, "futures_1min", sym, series, days, results, rows_for_day, "futures_1min",
                ["ts", "symbol", "expiry_date", "open_paise", "high_paise", "low_paise", "close_paise", "volume"],
                S.WORKERS)

    pool.run(jobs, fetch, handle, S.WORKERS, stop=ctx.time_up, tick=ctx.tick)
    say(f"futures 1-minute: {len(jobs)} calls planned for live contracts, {time.monotonic() - t0:.0f} s")


# ---------------------------------------------------------------- options

def _offsets(n):
    return [f"ATM-{k}" for k in range(n, 0, -1)] + ["ATM"] + [f"ATM+{k}" for k in range(1, n + 1)]


def _offset_int(label):
    return 0 if label == "ATM" else int(label[3:])


def _option_payload(sid, offset, opt, a, b, instrument="OPTSTK", flag=S.EXPIRY_FLAG, code=S.EXPIRY_CODE):
    return {"exchangeSegment": "NSE_FNO", "interval": S.INTERVAL, "securityId": sid, "instrument": instrument,
            "expiryFlag": flag, "expiryCode": code, "strike": offset, "drvOptionType": opt,
            "requiredData": OPTION_FIELDS, "fromDate": str(a), "toDate": str(b)}


OPTION_COLUMNS = ["ts", "symbol", "expiry_date", "strike_paise", "option_type", "strike_offset", "open_paise",
                  "high_paise", "low_paise", "close_paise", "volume", "spot_paise", "iv", "oi"]
OPTION_KEY = ["symbol", "expiry_date", "strike_paise", "option_type", "ts"]   # option_1min's primary key
OPTION_FILL = ["oi", "iv"]   # filled in on rows stored before open interest / IV were kept


def _expiry_of(ctx, instrument, symbols, flag, code, start=None, end=None):
    """{(symbol, day): expiry} of the series Dhan serves for each symbol and day, from that day's F&O
    bhavcopy. MONTH keeps only the last expiry of each month; WEEK keeps them all. Over the run's
    range unless `start` / `end` say otherwise (NIFTY's own, longer range)."""
    exp_rows = ctx.conn.execute(
        "SELECT symbol, trade_date, array_agg(DISTINCT expiry_date ORDER BY expiry_date) FROM fo_bhavcopy "
        "WHERE instrument = %s AND symbol = ANY(%s) AND trade_date BETWEEN %s AND %s GROUP BY 1, 2",
        (instrument, sorted(symbols), start or ctx.start, end or ctx.end)).fetchall()
    expiry_of = {}
    for sym, d, exps in exp_rows:
        if flag == "MONTH":
            last = {}
            for e in exps:
                last[(e.year, e.month)] = e
            exps = sorted(last.values())
        later = [e for e in exps if e >= d]           # the expiring contract counts on its expiry day
        if len(later) >= code:
            expiry_of[(sym, d)] = later[code - 1]
    return expiry_of


def _option_rows(expiry_of, sym, opt, offset):
    """rows_for_day for one option series: its bars for day d, or None when d has no known expiry."""
    key, kind = SIDE[opt]
    off = _offset_int(offset)

    def rows_for_day(body, d):
        block = _arrays(body, key)
        if not block:
            return []
        expiry = expiry_of.get((sym, d))
        if expiry is None:
            return None
        by_day, keys = _bars_by_day(block)
        i = {k: n + 1 for n, k in enumerate(keys)}
        return [(_ts(b[0]), sym, expiry, paise(b[i["strike"]]), kind, off, paise(b[i["open"]]),
                 paise(b[i["high"]]), paise(b[i["low"]]), paise(b[i["close"]]), int(b[i["volume"]] or 0),
                 paise(b[i["spot"]]), _iv(b[i["iv"]]) if "iv" in i else None,
                 _oi(b[i["oi"]]) if "oi" in i else None) for b in by_day.get(d, [])]
    return rows_for_day


def _oi(value):
    """Open interest as whole shares, or None when Dhan sent none."""
    return None if value is None else int(round(value))


def _iv(value):
    """Dhan's implied volatility as it sends it, or None when it sent none (or a zero: no trade to read)."""
    return None if value is None or value == 0 else float(value)


def strike_band(ctx):
    """STRIKE_BAND if Dhan really serves it for stock options, else 3 (Dhan's documented limit).
    Decided once with two calls and remembered in the `meta` table."""
    want = S.STRIKE_BAND
    if want <= 3:                                     # within Dhan's documented limit - nothing to check
        return want
    key = f"strike_band:{S.EXPIRY_FLAG}{S.EXPIRY_CODE}:{want}"
    known = db.get_meta(ctx.conn, key)
    if known:
        return int(known)
    sym = sorted(ctx.fno)[0]
    d = ctx.end
    answers = {}
    for k in (3, want):
        status, body, took, err = ctx.dhan.post(ROLLING, _option_payload(ctx.security_id[sym], f"ATM+{k}", "CALL", d, d))
        ctx.log("options_1min", f"{sym} band check ATM+{k}", str(d), status, 0, took)
        block = _arrays(body, "ce") if status == 200 else None
        answers[k] = dict(zip(block["timestamp"], block["strike"])) if block else {}
    common = set(answers[3]) & set(answers[want])
    wider = sum(answers[want][t] > answers[3][t] for t in common)
    band = want if common and wider >= 0.9 * len(common) else 3
    db.set_meta(ctx.conn, key, band)
    ctx.conn.commit()
    say(f"strike band: Dhan {'serves' if band == want else 'does NOT serve'} ATM+-{want} for stock options "
        f"({wider}/{len(common)} minutes wider than ATM+3 on {sym}) -> using ATM+-{band}")
    return band


def options_1min(ctx):
    ctx._done_cache = {}
    band = strike_band(ctx)
    flag, code = S.EXPIRY_FLAG, S.EXPIRY_CODE
    first = min((days[0] for days in ctx.option_days.values() if days), default=ctx.start)
    expiry_of = _expiry_of(ctx, "OPTSTK", ctx.option_days, flag, code, start=min(first, ctx.start))

    jobs = []                                         # only the months a stock was among the most liquid
    for sym, sym_days in sorted(ctx.option_days.items()):
        for offset in _offsets(band):
            for opt in S.OPTION_TYPES:
                series = f"{flag}{code}:{offset}:{opt}"
                for days in pool.windows(_todo(ctx, "options_1min", sym, series, sym_days), S.WINDOW_DAYS):
                    jobs.append((sym, offset, opt, series, days))
    # The profile's range first (each night's new day, so it never waits behind the older years),
    # then the older years oldest week first, so finished weeks can be compressed as the run goes.
    jobs.sort(key=lambda j: (j[4][0] < ctx.start, j[4][0], j[0]))
    series_days = sum(len(j[4]) for j in jobs)
    say(f"options: {len(ctx.option_days)} stocks (the most liquid, month by month) x ATM+-{band} x "
        f"{'/'.join(S.OPTION_TYPES)} = {len(_offsets(band)) * len(S.OPTION_TYPES)} series each, "
        f"{len(jobs)} jobs planned, {series_days} series-days left, {S.WORKERS} in parallel")
    t0 = time.monotonic()
    starts = Counter(j[4][0] for j in jobs)
    handled = [0]                                     # series-days actually fetched (a pause stops early)

    def fetch(job):
        sym, offset, opt, _, days = job
        return pool.fetch_split(ctx.dhan, ROLLING, partial(_option_payload, ctx.security_id[sym], offset, opt), days)

    def handle(job, results):
        sym, offset, opt, series, days = job
        _handle(ctx, "options_1min", sym, series, days, results, _option_rows(expiry_of, sym, opt, offset),
                "option_1min", OPTION_COLUMNS, S.WORKERS, fill=OPTION_FILL)
        starts[days[0]] -= 1
        handled[0] += len(days)

    def compress_finished(_pending):
        open_starts = [d for d, n in starts.items() if n > 0]
        if open_starts:
            db.compress_before(ctx.conn, "option_1min", min(open_starts) - dt.timedelta(days=1))

    pool.run(jobs, fetch, handle, S.WORKERS, every=compress_finished, stop=ctx.time_up, tick=ctx.tick)
    took = time.monotonic() - t0
    if handled[0]:                                    # added up over the main pass and the retry pass
        prev = db.get_meta(ctx.conn, f"speed:{ctx.run_id}")
        p_secs, p_sd = (float(prev.split("/")[0][:-1]), int(prev.split("/")[1][:-2])) if prev else (0.0, 0)
        db.set_meta(ctx.conn, f"speed:{ctx.run_id}", f"{p_secs + took:.1f}s/{p_sd + handled[0]}sd/{S.WORKERS}w")
        ctx.conn.commit()
    say(f"options: {len(jobs)} jobs planned, {handled[0]} series-days fetched, {took / 60:.1f} min"
        + (f", {took / handled[0]:.2f} s per series-day" if handled[0] else ""))


# ---------------------------------------------------------------- index options (NIFTY)

INDEX_OI_RESET = "index_options_oi_reset"     # meta key: the one-time re-fetch for open interest


def index_days(ctx):
    """NIFTY's trading days: the last INDEX_YEARS years up to the run's last day, as the F&O
    bhavcopy's walk found them (nse_daily.fo_bhavcopy). The run's own days when it found none."""
    return getattr(ctx, "index_sessions", None) or ctx.sessions


def stock_days(ctx):
    """The stocks' trading days: the last STOCK_YEARS years up to the run's last day, as the F&O
    bhavcopy's walk found them (nse_daily.long_walk). The run's own days when it found none."""
    return getattr(ctx, "stock_sessions", None) or ctx.sessions


def index_series(band=None):
    """[(flag, code, offset, opt, series)] - every NIFTY series downloaded each day (ATM+-INDEX_STRIKE_BAND)."""
    band = S.INDEX_STRIKE_BAND if band is None else band
    return [(flag, code, offset, opt, f"{flag}{code}:{offset}:{opt}")
            for flag, code in S.INDEX_EXPIRIES for offset in _offsets(band) for opt in S.OPTION_TYPES]


def wide_days(days):
    """The days of `days` that get the wide band (the option chain): the last INDEX_WIDE_YEARS years."""
    if not days or S.INDEX_WIDE_YEARS <= 0 or S.INDEX_WIDE_BAND <= S.INDEX_STRIKE_BAND:
        return []
    first = days[-1] - dt.timedelta(days=round(365.25 * S.INDEX_WIDE_YEARS)) + dt.timedelta(days=1)
    return [d for d in days if d >= first]


def index_band(ctx, sym, flag, code):
    """INDEX_WIDE_BAND if Dhan really serves it for this NIFTY expiry, else INDEX_STRIKE_BAND. Decided
    once with two calls (ATM+band vs ATM+wide on the latest day) and remembered in the `meta` table."""
    narrow, wide = S.INDEX_STRIKE_BAND, S.INDEX_WIDE_BAND
    if wide <= narrow:
        return narrow
    key = f"index_band:{sym}:{flag}{code}:{wide}"
    known = db.get_meta(ctx.conn, key)
    if known:
        return int(known)
    d = index_days(ctx)[-1]
    answers = {}
    for k in (narrow, wide):
        payload = _option_payload(ctx.security_id[sym], f"ATM+{k}", "CALL", d, d, instrument="OPTIDX",
                                  flag=flag, code=code)
        status, body, took, err = ctx.dhan.post(ROLLING, payload)
        ctx.log("index_options_1min", f"{sym} {flag}{code} band check ATM+{k}", str(d), status, 0, took)
        block = _arrays(body, "ce") if status == 200 else None
        answers[k] = dict(zip(block["timestamp"], block["strike"])) if block else {}
    common = set(answers[narrow]) & set(answers[wide])
    wider = sum(answers[wide][t] > answers[narrow][t] for t in common)
    band = wide if common and wider >= 0.9 * len(common) else narrow
    db.set_meta(ctx.conn, key, band)
    ctx.conn.commit()
    say(f"index band: Dhan {'serves' if band == wide else 'does NOT serve'} ATM+-{wide} for {sym} {flag}{code} "
        f"({wider}/{len(common)} minutes wider than ATM+{narrow} on {d}) -> ATM+-{band} for the last "
        f"{S.INDEX_WIDE_YEARS:g} year(s)")
    return band


def index_plan(ctx, sym, days):
    """[(flag, code, offset, opt, series, series_days)] for one index: ATM+-INDEX_STRIKE_BAND on every day,
    and the strikes out to the wide band (when Dhan serves it for that expiry) on the wide days only."""
    wide = wide_days(days)
    out = [(f, c, o, t, s, days) for f, c, o, t, s in index_series()]
    if not wide:
        return out
    for flag, code in S.INDEX_EXPIRIES:
        band = index_band(ctx, sym, flag, code)
        for k in range(S.INDEX_STRIKE_BAND + 1, band + 1):
            for offset in (f"ATM-{k}", f"ATM+{k}"):
                for opt in S.OPTION_TYPES:
                    out.append((flag, code, offset, opt, f"{flag}{code}:{offset}:{opt}", wide))
    return out


def same_as_first(expiries, sym, d, flag_code):
    """True when, on day d, the contract of (flag, code) is the first expiry's - the monthly in its
    expiry week is the weekly. Fetching it again would bring back the same rows."""
    first = S.INDEX_EXPIRIES[0]
    if flag_code == first:
        return False
    mine = expiries[flag_code].get((sym, d))
    return mine is not None and mine == expiries[first].get((sym, d))


def reset_for_oi(ctx):
    """Once: forget which NIFTY option days are done, so the days downloaded before open interest
    was kept are fetched again - their rows get `oi` filled in (OPTION_FILL), nothing else moves."""
    if db.get_meta(ctx.conn, INDEX_OI_RESET):
        return 0
    n = ctx.conn.execute("DELETE FROM done WHERE dataset = 'index_options_1min'").rowcount
    db.set_meta(ctx.conn, INDEX_OI_RESET, f"{n} done markers cleared {dt.date.today()}")
    ctx.conn.commit()
    say(f"index options: open interest is now kept - {n} NIFTY series-days already stored will be "
        f"fetched again to fill it in")
    return n


def index_options_1min(ctx):
    """NIFTY options -> option_1min (symbol NIFTY), with open interest and IV: every expiry in
    INDEX_EXPIRIES (the nearest weekly and the nearest monthly), ATM+-INDEX_STRIKE_BAND, calls and
    puts, every trading day of the last INDEX_YEARS years - and out to ATM+-INDEX_WIDE_BAND over the
    last INDEX_WIDE_YEARS years (the option chain, 2026-12-18).

    Done markers go under their own dataset name, so the stock-option counts (14 series a stock-day,
    chosen by liquidity) are not disturbed. A day on which the monthly is the weekly is marked done
    for the monthly series without a call: the weekly's rows are the same contract. No speed is
    recorded: an index call takes far longer than a stock one (15-19 s against ~0.1 s, measured),
    and mixing the two would wreck the stock options' ETA."""
    ctx._done_cache = {}
    missing = [s for s in S.INDEX_OPTIONS if s not in ctx.security_id]
    if missing:
        raise SystemExit(f"settings.py INDEX_OPTIONS: {missing} must also be in INDEX_SPOT")
    reset_for_oi(ctx)
    days = index_days(ctx)
    if not days:
        say("index options: no trading days known yet")
        return
    band = S.INDEX_STRIKE_BAND
    expiries = {(flag, code): _expiry_of(ctx, "OPTIDX", S.INDEX_OPTIONS, flag, code, days[0], days[-1])
                for flag, code in S.INDEX_EXPIRIES}

    jobs, same = [], 0
    for sym in S.INDEX_OPTIONS:
        for flag, code, offset, opt, series, series_days in index_plan(ctx, sym, days):
            todo = _todo(ctx, "index_options_1min", sym, series, series_days)
            dup = [d for d in todo if same_as_first(expiries, sym, d, (flag, code))]
            for d in dup:                         # the weekly's rows hold this contract already
                db.mark_done(ctx.conn, "index_options_1min", sym, series, d, 0)
            same += len(dup)
            dup = set(dup)
            for window in pool.windows([d for d in todo if d not in dup], S.WINDOW_DAYS):
                jobs.append((sym, flag, code, offset, opt, series, window))
    ctx.conn.commit()
    jobs.sort(key=lambda j: (j[6][0], j[0]))
    names = " + ".join(f"{f}{c}" for f, c in S.INDEX_EXPIRIES)
    wide = wide_days(days)
    say(f"index options: {'/'.join(S.INDEX_OPTIONS)} {names} x ATM+-{band} x {'/'.join(S.OPTION_TYPES)}, "
        f"{days[0]} -> {days[-1]}"
        + (f" (ATM+-{S.INDEX_WIDE_BAND} where Dhan serves it from {wide[0]})" if wide else "")
        + f", {len(jobs)} jobs planned, {sum(len(j[6]) for j in jobs)} series-days left"
        + (f" ({same} monthly series-days are the weekly's contract - no call)" if same else ""))
    t0 = time.monotonic()

    def fetch(job):
        sym, flag, code, offset, opt, _, window = job
        payload = partial(_option_payload, ctx.security_id[sym], offset, opt, instrument="OPTIDX",
                          flag=flag, code=code)
        return pool.fetch_split(ctx.dhan, ROLLING, payload, window)

    def handle(job, results):
        sym, flag, code, offset, opt, series, window = job
        _handle(ctx, "index_options_1min", sym, series, window, results,
                _option_rows(expiries[(flag, code)], sym, opt, offset),
                "option_1min", OPTION_COLUMNS, S.WORKERS, fill=OPTION_FILL)

    pool.run(jobs, fetch, handle, S.WORKERS, stop=ctx.time_up, tick=ctx.tick)
    say(f"index options: {len(jobs)} jobs, {(time.monotonic() - t0) / 60:.1f} min")
