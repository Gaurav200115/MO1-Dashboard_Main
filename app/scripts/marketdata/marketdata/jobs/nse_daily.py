"""NSE daily files: F&O bhavcopy (also the trading calendar), CM bhavcopy, corporate actions,
F&O ban list. One file per trading day; a finished day is never fetched again."""
import datetime as dt
import time

from .. import db, nse
from ..config import PROFILE, S, end_date, today_ist
from ..context import say
from .minute import stock_days

PAUSE = 0.4     # seconds between NSE downloads
INDEX_DATASET = "fo_bhavcopy_index"   # done markers of older days' NIFTY rows (long_walk)
STOCK_DATASET = "fo_bhavcopy_stocks"  # done markers of older days' stock rows (long_walk)


def fo_bhavcopy(ctx):
    """Walk back from END_DATE, downloading each day's F&O bhavcopy, until the profile's number of
    trading days is found - plus RANK_DAYS more when options are downloaded, so the first month can be
    ranked on the days before it. Weekends are tried too: NSE holds the odd weekend session. A missing
    file on a past day marks it a holiday."""
    conn, n = ctx.conn, PROFILE["trading_days"]
    rank = S.RANK_DAYS if "options_1min" in S.DATASETS else 0

    def enough(found):
        """n trading days for the range, then RANK_DAYS more before the first month of the range starts
        (the first month is often partial, and it is ranked on the days before the month)."""
        if len(found) < n:
            return False
        if not rank:
            return True
        month_start = found[n - 1].replace(day=1)          # `found` runs newest first
        return sum(1 for x in found if x < month_start) >= rank

    want = n + rank + 25                                    # bound for the walk below
    cal, done = db.calendar(conn), db.done_keys(conn, "fo_bhavcopy")
    s, sessions, d, end = nse.session(), [], end_date(), end_date()
    fetched = holidays = 0
    while not enough(sessions) and (end - d).days < 3 * want + 30:
        if cal.get(d) is True and ("*", "", d) in done:
            sessions.append(d)
        elif cal.get(d) is not False:
            content, took = nse.get(s, nse.fo_url(d))
            if content is None:
                if d < today_ist():
                    db.set_calendar(conn, d, False)
                    holidays += d.weekday() < 5
                ctx.log("fo_bhavcopy", "NSE F&O bhavcopy", str(d), 404, 0, took)
            else:
                rows = nse.fo_rows(content, d)
                db.insert_rows(conn, "fo_bhavcopy", nse.FO_COLUMNS, rows)
                db.set_calendar(conn, d, True)
                db.mark_done(conn, "fo_bhavcopy", "*", "", d, len(rows))
                ctx.log("fo_bhavcopy", "NSE F&O bhavcopy", str(d), 200, len(rows), took)
                sessions.append(d)
                fetched += 1
            conn.commit()
            time.sleep(PAUSE)
        d -= dt.timedelta(days=1)
    ctx.all_sessions = sorted(sessions)              # including the ranking days before the range
    ctx.sessions = ctx.all_sessions[-n:]
    say(f"F&O bhavcopy: {len(ctx.sessions)} trading days {ctx.start} -> {ctx.end}"
        + (f" (+{len(ctx.all_sessions) - len(ctx.sessions)} before it for the liquidity ranking)"
           if len(ctx.all_sessions) > len(ctx.sessions) else "")
        + f" | downloaded {fetched}, weekday holidays found {holidays}")
    if index_first(ctx) or stock_first(ctx):
        long_walk(ctx, s)


def _years_back(end, years):
    return end - dt.timedelta(days=round(365.25 * years)) + dt.timedelta(days=1)


def index_first(ctx):
    """First day of NIFTY's own range (INDEX_YEARS), or None when NIFTY options are not downloaded."""
    if not (S.INDEX_YEARS and "index_options_1min" in S.DATASETS):
        return None
    return _years_back(ctx.end, S.INDEX_YEARS)


def stock_first(ctx):
    """First day of the stocks' own range (STOCK_YEARS), or None when it is the profile's."""
    return _years_back(ctx.end, S.STOCK_YEARS) if S.STOCK_YEARS else None


def nearest_stock_rows(rows, d):
    """The rows the stocks need from one day's F&O bhavcopy: every stock future, and each stock's
    nearest-expiry options (its whole strike ladder) - the contract Dhan's expiry code 1 serves, the
    liquidity ranking scores and the History pages show. About a third of the day's rows."""
    near = {}
    for r in rows:
        if r[1] == "OPTSTK" and r[3] >= d and (r[2] not in near or r[3] < near[r[2]]):
            near[r[2]] = r[3]
    return [r for r in rows if r[1] == "FUTSTK" or (r[1] == "OPTSTK" and r[3] == near.get(r[2]))]


def long_walk(ctx, s=None):
    """Carry the walk on back past the profile's range, for the two longer ranges:
      NIFTY's (INDEX_YEARS) - the rows of the INDEX_OPTIONS symbols (NIFTY's options and futures),
                              done markers fo_bhavcopy_index; sets ctx.index_sessions
      the stocks' (STOCK_YEARS) - nearest_stock_rows, done markers fo_bhavcopy_stocks; sets
                              ctx.stock_sessions. With options on, RANK_DAYS more trading days before
                              the range's first month, so that month can be ranked.
    A day both ranges want is downloaded once. A day already kept for one range is downloaded again
    only if the other still needs it. ctx.all_sessions becomes every trading day found, oldest first.
    Stops cleanly at the end of the run window and carries on the next night."""
    conn, s = ctx.conn, s or nse.session()
    ifirst, sfirst = index_first(ctx), stock_first(ctx)
    rank = S.RANK_DAYS if sfirst and "options_1min" in S.DATASETS else 0
    month_start = sfirst.replace(day=1) if sfirst else None
    known = ctx.all_sessions
    cal = db.calendar(conn)
    full = db.done_keys(conn, "fo_bhavcopy")
    part = {INDEX_DATASET: db.done_keys(conn, INDEX_DATASET), STOCK_DATASET: db.done_keys(conn, STOCK_DATASET)}
    keep = set(S.INDEX_OPTIONS)
    older, fetched = [], 0
    rank_found = sum(1 for x in known if month_start and x < month_start)

    def wants_index(day):
        return bool(ifirst) and day >= ifirst

    def wants_stocks(day):                  # the ranking days: at most ~4 months more, should NSE lack files
        return bool(sfirst) and (day >= sfirst or (rank_found < rank and
                                                   day >= month_start - dt.timedelta(days=120)))

    d = known[0] - dt.timedelta(days=1)
    while (wants_index(d) or wants_stocks(d)) and not ctx.time_up():
        need = [ds for ds, wanted in ((INDEX_DATASET, wants_index(d)), (STOCK_DATASET, wants_stocks(d)))
                if wanted and ("*", "", d) not in full and ("*", "", d) not in part[ds]]
        found = False
        if cal.get(d) is False:
            pass
        elif not need:                      # kept already for every range that wants it
            found = True
        else:
            content, took = nse.get(s, nse.fo_url(d))
            what = "NSE F&O bhavcopy, " + " + ".join("NIFTY rows" if ds == INDEX_DATASET else "stock rows"
                                                    for ds in need)
            if content is None:
                if d < today_ist():
                    db.set_calendar(conn, d, False)
                ctx.log(need[0], what, str(d), 404, 0, took)
            else:
                rows = nse.fo_rows(content, d)
                kept = {ds: [r for r in rows if r[2] in keep] if ds == INDEX_DATASET else nearest_stock_rows(rows, d)
                        for ds in need}
                for ds in need:
                    db.insert_rows(conn, "fo_bhavcopy", nse.FO_COLUMNS, kept[ds])
                    db.mark_done(conn, ds, "*", "", d, len(kept[ds]))
                db.set_calendar(conn, d, True)
                ctx.log(need[0], what, str(d), 200, sum(len(kept[ds]) for ds in need), took)
                fetched += 1
                found = True
            conn.commit()
            time.sleep(PAUSE)
        if found:
            older.append(d)
            if month_start and d < month_start:
                rank_found += 1
        d -= dt.timedelta(days=1)
    stopped = ctx.time_up() and (wants_index(d) or wants_stocks(d))
    ctx.all_sessions = sorted(older) + list(known)
    if ifirst:
        ctx.index_sessions = [x for x in ctx.all_sessions if x >= ifirst]
    if sfirst:
        ctx.stock_sessions = [x for x in ctx.all_sessions if x >= sfirst]
    spans = [f"{name} {len(days)} trading days {days[0]} -> {days[-1]}"
             for name, days in (("NIFTY's", getattr(ctx, "index_sessions", None) if ifirst else None),
                                ("the stocks'", getattr(ctx, "stock_sessions", None) if sfirst else None))
             if days]
    say(f"F&O bhavcopy, longer ranges: {'; '.join(spans)} | downloaded {fetched} older day(s)"
        + (" - stopped for the run window, carries on next time" if stopped else ""))


def _per_day(ctx, dataset, url_for, rows_for, table=None, columns=None, want_zip=True, keep_older=None):
    """Every trading day of the stocks' range (STOCK_YEARS; the profile's when that is off).
    `keep_older`: a row filter for the days before the profile's range."""
    conn = ctx.conn
    done = db.done_keys(conn, dataset)
    gave_up = db.given_up(conn, dataset, S.MAX_ATTEMPTS)
    s, fetched, missing = nse.session(), 0, []
    for d in stock_days(ctx):
        if ("*", "", d) in done or ("*", "", d) in gave_up:
            continue
        if ctx.time_up():
            break
        content, took = nse.get(s, url_for(d), want_zip=want_zip)
        if content is None:
            db.add_gap(conn, dataset, "*", "", d, "NSE has no file for this trading day")
            ctx.log(dataset, dataset, str(d), 404, 0, took)
            missing.append(str(d))
        else:
            rows = rows_for(content, d)
            if keep_older and d < ctx.start:
                rows = [r for r in rows if keep_older(r)]
            if table:
                db.insert_rows(conn, table, columns, rows)
            db.mark_done(conn, dataset, "*", "", d, len(rows))
            ctx.log(dataset, dataset, str(d), 200, len(rows), took)
            fetched += 1
        conn.commit()
        time.sleep(PAUSE)
    say(f"{dataset}: downloaded {fetched} day(s)"
        + (f", NSE had no file for {len(missing)}: {missing[:10]}{' ...' if len(missing) > 10 else ''}"
           if missing else ""))


def cm_bhavcopy(ctx):
    """Before the profile's range only this run's stocks are kept (~200 rows a day instead of ~2,000)."""
    universe = set(ctx.universe)
    _per_day(ctx, "cm_bhavcopy", nse.cm_url, nse.cm_rows, "cm_bhavcopy", nse.CM_COLUMNS,
             keep_older=lambda r: r[1] in universe)


CA_COLUMNS = ["symbol", "ex_date", "purpose_key", "series", "company", "record_date", "purpose_raw", "action_type",
              "ratio_from", "ratio_to", "dividend_amount", "first_seen"]


def corporate_actions(ctx):
    _per_day(ctx, "corporate_actions", nse.pr_url, nse.corporate_action_rows, "corporate_actions", CA_COLUMNS)
    # prices before the ex-date, then the adjust factor (multiply prices BEFORE ex_date by it).
    # Only once the trading day just before the ex-date has been downloaded - an action announced
    # ahead of the window waits, rather than taking an older close.
    conn = ctx.conn
    conn.execute("""
        UPDATE corporate_actions ca SET prev_close = (
            SELECT close_paise / 100.0 FROM cm_bhavcopy cm
            WHERE cm.symbol = ca.symbol AND cm.series = 'EQ' AND cm.trade_date = (
                SELECT max(d) FROM trading_calendar WHERE trading_day AND d < ca.ex_date))
        WHERE prev_close IS NULL
          AND ca.ex_date <= (SELECT max(d) FROM trading_calendar) + 1
          AND (SELECT max(d) FROM trading_calendar WHERE trading_day AND d < ca.ex_date)
              IN (SELECT trade_date FROM cm_bhavcopy WHERE symbol = ca.symbol)""")
    conn.execute("""
        UPDATE corporate_actions SET adjust_factor = round((
            CASE WHEN action_type IN ('SPLIT', 'FV_CHANGE') AND ratio_from > 0 THEN ratio_to / ratio_from
                 WHEN action_type = 'BONUS' AND ratio_from > 0 THEN ratio_to / (ratio_from + ratio_to)
                 ELSE 1 END)
          * (CASE WHEN dividend_amount IS NULL THEN 1
                  WHEN prev_close > 0 THEN (prev_close - dividend_amount) / prev_close END), 6)""")
    conn.commit()


def fo_ban(ctx):
    def rows(content, d):
        return [(d, sym) for sym in nse.ban_symbols(content)]
    _per_day(ctx, "fo_ban", nse.ban_url, rows, "fo_ban", ["trade_date", "symbol"], want_zip=False)
