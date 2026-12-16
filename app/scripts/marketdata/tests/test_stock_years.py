"""The stocks' own 5-year range and the monthly ranking by volume, top 60 (2026-12-15).

What this file pins down, with a stand-in database (no PostgreSQL, no Dhan, no NSE):

  - before the profile's range the F&O bhavcopy keeps every stock future and each stock's
    nearest-expiry options, under its own done markers (fo_bhavcopy_stocks)
  - one walk serves both longer ranges: a day both want is downloaded once; a day kept for NIFTY
    alone is downloaded again only for the stock rows; a day kept for both is not downloaded
  - the walk goes on RANK_DAYS trading days before the stock range's first month, for its ranking
  - the CM bhavcopy, corporate actions and ban list cover the stocks' range; older CM days keep
    only this run's stocks
  - stock spot covers the stocks' range, oldest window first, compressed as the run goes
  - the ranking: by contracts traded (not turnover), the top OPTION_STOCKS; on old-format rows the
    price comes from the CM close and the lot size from turnover; a month already ranked keeps its
    ranking (nothing deleted); the rule is stored with each row
  - stock options: the profile's range first, then the older years oldest first

    py -3.12 tests/test_stock_years.py
"""
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from marketdata import db, nse, pool, progress
from marketdata.config import S
from marketdata.jobs import liquidity, minute, nse_daily

passed, failed = 0, []


def check(name, got, want):
    global passed
    if got == want:
        passed += 1
    else:
        failed.append(f"{name}\n      got  {got}\n      want {want}")


def weekdays(a, b):
    out, d = [], a
    while d <= b:
        if d.weekday() < 5:
            out.append(d)
        d += dt.timedelta(days=1)
    return out


# ---------------- settings ----------------
check("stocks' range: 5 years", S.STOCK_YEARS, 5)
check("top 60 a month", S.OPTION_STOCKS, 60)
check("ranked by volume", S.RANK_BY, "volume")

# ---------------- which F&O rows the stocks keep ----------------
D0 = dt.date(2021, 11, 15)
N1, N2 = dt.date(2021, 11, 25), dt.date(2021, 12, 30)
rows = [(D0, "OPTSTK", "RELIANCE", N1), (D0, "OPTSTK", "RELIANCE", N2), (D0, "FUTSTK", "RELIANCE", N1),
        (D0, "FUTSTK", "RELIANCE", N2), (D0, "OPTSTK", "SBIN", N2), (D0, "OPTIDX", "NIFTY", N1),
        (D0, "OPTSTK", "TCS", dt.date(2021, 11, 11))]          # an expired contract: not the nearest
kept = nse_daily.nearest_stock_rows(rows, D0)
check("every stock future + each stock's nearest options, no index rows", kept,
      [rows[0], rows[2], rows[3], rows[4]])


# ---------------- the walk: both longer ranges ----------------
class WalkCtx:
    def __init__(self, all_sessions):
        self.all_sessions = list(all_sessions)
        self.sessions = list(all_sessions)
        self.conn = type("C", (), {"commit": lambda self: None})()
        self.logged = []

    @property
    def end(self):
        return self.sessions[-1]

    def time_up(self):
        return False

    def log(self, *a):
        self.logged.append(a)


END = dt.date(2026, 11, 27)
got, inserted, marks, cal_set = [], [], [], {}


def fake_rows(content, d):
    exp = dt.date(d.year + (d.month == 12), d.month % 12 + 1, 1) - dt.timedelta(days=1)   # month end
    return [(d, "OPTIDX", "NIFTY", exp), (d, "FUTIDX", "NIFTY", exp), (d, "OPTSTK", "RELIANCE", exp),
            (d, "OPTSTK", "RELIANCE", exp + dt.timedelta(days=28)), (d, "FUTSTK", "RELIANCE", exp)]


done_store = {}
orig = (nse.get, nse.fo_rows, db.calendar, db.done_keys, db.insert_rows, db.set_calendar, db.mark_done,
        nse_daily.PAUSE, nse_daily.today_ist, S.INDEX_YEARS, S.STOCK_YEARS)
nse.get = lambda s, url, want_zip=True: (got.append(url) or ("zip", 0.1))
nse.fo_rows = fake_rows
weekend = {d: False for d in (END - dt.timedelta(days=i) for i in range(400)) if d.weekday() >= 5}
db.calendar = lambda conn: dict(weekend)
db.done_keys = lambda conn, ds, symbol=None: set(done_store.get(ds, set()))
db.insert_rows = lambda conn, table, cols, rows, **kw: inserted.extend(rows)
db.set_calendar = lambda conn, d, v: cal_set.__setitem__(d, v)
db.mark_done = lambda conn, ds, sym, series, d, n: marks.append((ds, d, n))
nse_daily.PAUSE = 0
nse_daily.today_ist = lambda: END + dt.timedelta(days=3)
S.INDEX_YEARS, S.STOCK_YEARS = 0.02, 0.1        # NIFTY ~7 days, the stocks ~37 days

wctx = WalkCtx([END])
nse_daily.long_walk(wctx, s=object())
ifirst = END - dt.timedelta(days=round(365.25 * 0.02)) + dt.timedelta(days=1)
sfirst = END - dt.timedelta(days=round(365.25 * 0.1)) + dt.timedelta(days=1)
month_start = sfirst.replace(day=1)
index_marked = sorted(d for ds, d, _ in marks if ds == "fo_bhavcopy_index")
stock_marked = sorted(d for ds, d, _ in marks if ds == "fo_bhavcopy_stocks")
check("NIFTY rows for NIFTY's range only", index_marked, [d for d in weekdays(ifirst, END) if d < END])
check("index_sessions: NIFTY's range", wctx.index_sessions, weekdays(ifirst, END))
check("stock_sessions: the stocks' range", wctx.stock_sessions, weekdays(sfirst, END))
rank_days = [d for d in stock_marked if d < month_start]
check("the ranking's 20 trading days before the range's first month, then it stops",
      (len(rank_days), rank_days[-1] < month_start), (S.RANK_DAYS, True))
check("all_sessions: every day found, oldest first", wctx.all_sessions, sorted(set(stock_marked) | {END}))
check("one download a day, both ranges served by it", len(got), len(stock_marked))
nifty_days = {r[0] for r in inserted if r[2] == "NIFTY"}
check("NIFTY rows kept only on NIFTY's days", sorted(nifty_days), index_marked)
check("stock rows: the nearest expiry and the futures, never the next expiry",
      {(r[1], r[3] == fake_rows(None, r[0])[0][3]) for r in inserted if r[2] == "RELIANCE"},
      {("OPTSTK", True), ("FUTSTK", True)})

# A second run: NIFTY's days were kept for NIFTY only before this change -> fetched again for the
# stock rows; days kept for both -> no download.
older = [d for d in wctx.all_sessions if d < END]
both = set(older[: len(older) // 2])
done_store = {"fo_bhavcopy_index": {("*", "", d) for d in index_marked},
              "fo_bhavcopy_stocks": {("*", "", d) for d in both}}
cal_true = {d: True for d in older}
db.calendar = lambda conn: {**weekend, **cal_true}
got.clear(), inserted.clear(), marks.clear()
nse_daily.long_walk(WalkCtx([END]), s=object())
check("only the days the stock rows are missing on are downloaded", len(got), len(set(older) - both))
check("those days get stock rows only (NIFTY's were kept already)", {r[2] for r in inserted}, {"RELIANCE"})
check("and only the stock done marker", {ds for ds, _, _ in marks}, {"fo_bhavcopy_stocks"})

# STOCK_YEARS = 0: the stocks keep the profile's range, no stock rows, no ranking walk
S.STOCK_YEARS = 0
done_store, got = {}, []
db.calendar = lambda conn: dict(weekend)
nse.get = lambda s, url, want_zip=True: (got.append(url) or ("zip", 0.1))
inserted.clear(), marks.clear()
w0 = WalkCtx([END])
nse_daily.long_walk(w0, s=object())
check("STOCK_YEARS 0: NIFTY's walk alone", ({ds for ds, _, _ in marks}, hasattr(w0, "stock_sessions")),
      ({"fo_bhavcopy_index"}, False))

(nse.get, nse.fo_rows, db.calendar, db.done_keys, db.insert_rows, db.set_calendar, db.mark_done,
 nse_daily.PAUSE, nse_daily.today_ist, S.INDEX_YEARS, S.STOCK_YEARS) = orig


# ---------------- the NSE daily files over the stocks' range ----------------
class DayCtx:
    def __init__(self, sessions, stock_sessions, universe):
        self.sessions, self.stock_sessions, self.universe = sessions, stock_sessions, universe
        self.conn = type("C", (), {"commit": lambda self: None})()

    @property
    def start(self):
        return self.sessions[0]

    def time_up(self):
        return False

    def log(self, *a):
        pass


profile = weekdays(dt.date(2026, 11, 23), dt.date(2026, 11, 27))
stock_range = weekdays(dt.date(2026, 11, 9), dt.date(2026, 11, 27))
saved = []
orig_d = (nse.get, nse.cm_rows, db.done_keys, db.given_up, db.insert_rows, db.mark_done, nse_daily.PAUSE)
nse.get = lambda s, url, want_zip=True: ("zip", 0.1)
nse.cm_rows = lambda content, d: [(d, "RELIANCE"), (d, "SBIN"), (d, "SOMEOTHER")]
db.done_keys = lambda conn, ds, symbol=None: set()
db.given_up = lambda conn, ds, n: set()
db.insert_rows = lambda conn, table, cols, rows, **kw: saved.extend(rows)
db.mark_done = lambda conn, ds, sym, series, d, n: None
nse_daily.PAUSE = 0
nse_daily.cm_bhavcopy(DayCtx(profile, stock_range, ["RELIANCE", "SBIN"]))
check("CM bhavcopy: every day of the stocks' range", sorted({r[0] for r in saved}), stock_range)
check("older days: this run's stocks only; the profile's: the whole file",
      ({r[1] for r in saved if r[0] < profile[0]}, {r[1] for r in saved if r[0] >= profile[0]}),
      ({"RELIANCE", "SBIN"}, {"RELIANCE", "SBIN", "SOMEOTHER"}))
(nse.get, nse.cm_rows, db.done_keys, db.given_up, db.insert_rows, db.mark_done, nse_daily.PAUSE) = orig_d


# ---------------- stock spot over the stocks' range ----------------
class SpotCtx:
    def __init__(self):
        self.sessions = profile
        self.stock_sessions = weekdays(dt.date(2026, 6, 1), dt.date(2026, 11, 27))
        self.index_sessions = weekdays(dt.date(2026, 10, 1), dt.date(2026, 11, 27))
        self.universe = ["RELIANCE", "SBIN"]
        self.security_id = {"NIFTY": 13, "RELIANCE": 2885, "SBIN": 3045}
        self.conn = None
        self.dhan = None

    def time_up(self):
        return False

    def tick(self):
        pass


spot_jobs, compressed, every_fn = [], [], []
orig_s = (pool.run, db.done_keys, db.given_up, db.compress_before, minute.today_ist)
pool.run = lambda jobs, fetch, handle, workers, **kw: (spot_jobs.extend(jobs), every_fn.append((kw, handle)))
db.done_keys = lambda conn, ds, symbol=None: set()
db.given_up = lambda conn, ds, n: set()
db.compress_before = lambda conn, table, before: compressed.append((table, before))
minute.today_ist = lambda: dt.date(2026, 11, 28)
sctx = SpotCtx()
minute.spot_1min(sctx)
by = {}
for sym, seg, inst, sid, window in spot_jobs:
    by.setdefault(sym, []).extend(window)
check("stock spot: the stocks' range; NIFTY: NIFTY's",
      (sorted(by["RELIANCE"]), sorted(by["NIFTY"])), (sctx.stock_sessions, sctx.index_sessions))
check("oldest window first across symbols", [j[4][0] for j in spot_jobs], sorted(j[4][0] for j in spot_jobs))
kw, handle = every_fn[0]
check("spot compresses as it goes", "every" in kw, True)
first_jobs = [j for j in spot_jobs if j[4][0] == spot_jobs[0][4][0]]
db_handle = minute._handle
minute._handle = lambda *a, **k: None
for j in first_jobs:                                  # finish every job of the oldest window start
    handle(j, [])
kw["every"]([])
minute._handle = db_handle
second_start = min(j[4][0] for j in spot_jobs if j[4][0] > spot_jobs[0][4][0])
check("it compresses up to the oldest window still open", compressed[-1],
      ("spot_1min", second_start - dt.timedelta(days=1)))
(pool.run, db.done_keys, db.given_up, db.compress_before, minute.today_ist) = orig_s


# ---------------- the ranking: by volume, top N, old-format rows ----------------
class Result(list):
    def fetchall(self):
        return list(self)

    def fetchone(self):
        return self[0] if self else None


class RankConn:
    """Answers liquidity.run's queries from Python lists."""

    def __init__(self, fo, cm, fut, ranked):
        self.fo, self.cm, self.fut = fo, cm, fut
        self.rows = list(ranked)            # (month, symbol, selected)
        self.sql = []

    def execute(self, sql, args=()):
        self.sql.append(sql)
        if "SELECT DISTINCT month FROM liquidity_rank" in sql:
            return Result({(m,) for m, _, _ in self.rows})
        if "FROM stocks" in sql:
            return Result([("RELIANCE", 250), ("SBIN", 1500), ("TCS", 150)])
        if "instrument = 'OPTSTK'" in sql:
            a, b = args[1], args[2]
            return Result([r for r in self.fo if a <= r[0] <= b])
        if "instrument = 'FUTSTK'" in sql:
            return Result(self.fut)
        if "FROM cm_bhavcopy" in sql:
            return Result(self.cm)
        if "WHERE selected" in sql:
            months = set(args[0])
            return Result([(m, s) for m, s, sel in self.rows if sel and m in months])
        raise AssertionError(sql)

    def cursor(self):
        conn = self

        class Cur:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def executemany(self, sql, rows):
                conn.inserted = [list(r) for r in rows]
                conn.rows += [(r[0], r[1], r[9]) for r in rows]
        return Cur()

    def commit(self):
        pass


# Old-format rows (before 2024-07-08): no underlying, no lot size. Nov 2021, month M = Dec 2021.
rank_days = weekdays(dt.date(2021, 11, 1), dt.date(2021, 11, 30))[-20:]
exp = dt.date(2021, 11, 25)


def chain(d, sym, spot, step, lot, contracts_atm, premium=20.0):
    """A ladder of 11 strikes around `spot`, both sides; ATM trades contracts_atm, others a tenth.
    Turnover is NSE's notional: contracts x lot x (strike + premium)."""
    e = exp if d <= exp else dt.date(2021, 12, 30)
    out = []
    centre = round(spot / step) * step
    for k in range(-5, 6):
        strike = centre + k * step
        n = contracts_atm if k == 0 else contracts_atm // 10
        for t in ("CE", "PE"):
            out.append((d, sym, e, int(strike * 100), t, int(premium * 100), n, 600 * lot,
                        n * lot * (strike + premium), None, None))
    return out


fo = []
for d in rank_days:
    fo += chain(d, "RELIANCE", 2480, 20, 250, 9000)          # most contracts
    fo += chain(d, "SBIN", 495, 5, 1500, 7000)               # second by contracts
    fo += chain(d, "TCS", 3550, 50, 300, 6000, premium=60)   # fewest contracts, but the most rupees
cm = [("RELIANCE", d, 248000) for d in rank_days] + [("SBIN", d, 49500) for d in rank_days] + \
     [("TCS", d, 355000) for d in rank_days]
fut = [("RELIANCE", d, 260000) for d in rank_days]           # a future far off: the CM close must win
month = dt.date(2021, 12, 1)
earlier = dt.date(2021, 11, 1)
ranked_before = [(earlier, "TCS", True)]                     # a month already ranked (the old rule)


class RankCtx:
    def __init__(self, conn):
        self.conn = conn
        self.fno = {"RELIANCE", "SBIN", "TCS"}
        self.sessions = weekdays(dt.date(2021, 12, 1), dt.date(2021, 12, 31))
        self.stock_sessions = weekdays(dt.date(2021, 11, 15), dt.date(2021, 12, 31))
        self.all_sessions = weekdays(dt.date(2021, 10, 1), dt.date(2021, 12, 31))


orig_n, S.OPTION_STOCKS = S.OPTION_STOCKS, 2
rconn = RankConn(fo, cm, fut, ranked_before)
rctx = RankCtx(rconn)
liquidity.run(rctx)
S.OPTION_STOCKS = orig_n
new = {r[1]: r for r in rconn.inserted}
check("nothing deleted from liquidity_rank", any("DELETE" in s for s in rconn.sql), False)
check("only the month not ranked yet is ranked", {r[0] for r in rconn.inserted}, {month})
check("ranked by contracts: RELIANCE, SBIN selected; TCS (most rupees per contract) not",
      {s: (r[8], r[9]) for s, r in new.items()}, {"RELIANCE": (1, True), "SBIN": (2, True), "TCS": (3, False)})
check("TCS leads on turnover, so turnover would have ranked it in",
      max(new.values(), key=lambda r: r[5])[1], "TCS")
check("volume = median contracts on ATM-3..ATM+3, calls + puts", float(new["RELIANCE"][6]),
      2 * 9000 + 2 * 6 * 900)
check("ATM OI in lots, lot size read from turnover (old files carry none)", float(new["RELIANCE"][7]), 2 * 7 * 600)
check("the rule is stored", new["SBIN"][11], f"top 2 by volume, ATM+-3, ATM OI >= {S.MIN_ATM_OI_LOTS} lots, "
                                              f"{S.RANK_DAYS} days")
check("option days: the selected months, over the stocks' range",
      (sorted(rctx.option_days), rctx.option_days["RELIANCE"][0], rctx.option_days["TCS"][-1]),
      (["RELIANCE", "SBIN", "TCS"], dt.date(2021, 12, 1), dt.date(2021, 11, 30)))

# ATM from the CM close, not the far-off future: with the future (2600) the band would sit 6 strikes up
day = [r for r in fo if r[1] == "RELIANCE" and r[0] == rank_days[0]]
import pandas as pd  # noqa: E402
df = pd.DataFrame(day, columns=["trade_date", "symbol", "expiry_date", "strike_paise", "option_type", "close_paise",
                                "contracts", "open_interest", "turnover_rs", "underlying_paise", "lot_size"])
check("CM close picks the ATM band (ATM's 9000 contracts counted)", liquidity._day_scores(df, 248000)[0] >= 18000, True)
check("lot size from turnover: 250", round(liquidity._day_scores(df, 248000)[3]), 250)
check("no price at all: not scored", liquidity._day_scores(df, None), None)


# ---------------- stock options: the profile's range first ----------------
class OptCtx:
    def __init__(self):
        self.sessions = weekdays(dt.date(2026, 11, 23), dt.date(2026, 11, 27))
        self.option_days = {"RELIANCE": weekdays(dt.date(2021, 12, 1), dt.date(2021, 12, 10)) + self.sessions,
                            "SBIN": weekdays(dt.date(2022, 1, 3), dt.date(2022, 1, 7))}
        self.security_id = {"RELIANCE": 2885, "SBIN": 3045}
        self.conn = None
        self.run_id = "t"

    @property
    def start(self):
        return self.sessions[0]

    @property
    def end(self):
        return self.sessions[-1]

    def time_up(self):
        return False

    def tick(self):
        pass


opt_jobs, starts_seen = [], []
orig_o = (pool.run, db.done_keys, db.given_up, minute.strike_band, minute._expiry_of, db.get_meta)
pool.run = lambda jobs, fetch, handle, workers, **kw: opt_jobs.extend(jobs) or 0
db.done_keys = lambda conn, ds, symbol=None: set()
db.given_up = lambda conn, ds, n: set()
minute.strike_band = lambda ctx: 3
minute._expiry_of = lambda ctx, inst, syms, flag, code, start=None, end=None: starts_seen.append(start) or {}
db.get_meta = lambda conn, key: None
octx = OptCtx()
minute.options_1min(octx)
firsts = [j[4][0] for j in opt_jobs]
n_recent = sum(1 for d in firsts if d >= octx.start)
check("the profile's range first", all(d >= octx.start for d in firsts[:n_recent]), True)
check("then the older years, oldest first", firsts[n_recent:], sorted(firsts[n_recent:]))
check("expiries looked up from the oldest option day", starts_seen, [dt.date(2021, 12, 1)])
(pool.run, db.done_keys, db.given_up, minute.strike_band, minute._expiry_of, db.get_meta) = orig_o


# ---------------- progress: the plan over the stocks' range ----------------
class PlanCtx:
    def __init__(self):
        self.sessions = weekdays(dt.date(2026, 11, 2), dt.date(2026, 11, 27))
        self.stock_sessions = weekdays(dt.date(2026, 6, 1), dt.date(2026, 11, 27))
        self.index_sessions = weekdays(dt.date(2026, 10, 1), dt.date(2026, 11, 27))
        self.all_sessions = self.stock_sessions
        self.universe = ["RELIANCE", "SBIN"]
        self.security_id = {"NIFTY": 13, "RELIANCE": 2885, "SBIN": 3045}
        self.fno = {"RELIANCE", "SBIN"}
        self.option_days = {"RELIANCE": self.stock_sessions[:10]}

    @property
    def start(self):
        return self.sessions[0]

    @property
    def end(self):
        return self.sessions[-1]


pctx = PlanCtx()
p = progress.Progress(pctx)
p.set_plan(3, 0)
check("CM / ban / corporate actions: every day of the stocks' range",
      [p.plan[k][0] for k in ("cm_bhavcopy", "corporate_actions", "fo_ban")], [len(pctx.stock_sessions)] * 3)
check("the whole F&O file: the profile's range", p.plan["fo_bhavcopy"][0], len(pctx.sessions))
check("spot: NIFTY over its range, each stock over the stocks'", p.plan["spot_1min"][0],
      len(pctx.index_sessions) + 2 * len(pctx.stock_sessions))
check("options: their days x 14 series", p.plan["options_1min"][0], 10 * 14)
check("counted from the stocks' first day", (p.stock_from, p.spot_from), (pctx.stock_sessions[0], pctx.stock_sessions[0]))

# --- corporate actions: an unquoted comma in PURPOSE (NSE's PR210824.zip, 21 Aug 2024) ---
import io  # noqa: E402
import zipfile  # noqa: E402

bc_csv = ("SERIES,SYMBOL,SECURITY,RECORD_DT,BC_STRT_DT,BC_END_DT,EX_DT,ND_STRT_DT,ND_END_DT,PURPOSE\n"
          "EQ,SURYAROSNI,Surya Roshni Ltd,23/08/2024, , ,23/08/2024, , ,DIV - RS 2,50 PER SH\n"
          "EQ,TCS,Tata Consultancy,23/08/2024, , ,23/08/2024, , ,INTERIM DIVIDEND - RS 10 PER SHARE\n")
buf = io.BytesIO()
with zipfile.ZipFile(buf, "w") as z:
    z.writestr("Pd210824.csv", "x\n")
    z.writestr("Bc210824.csv", bc_csv)
ca = {r[0]: r for r in nse.corporate_action_rows(buf.getvalue(), dt.date(2024, 8, 21))}
check("a purpose with a stray comma is read whole", ca["SURYAROSNI"][2], "DIV - RS 2,50 PER SH")
check("... and its dividend is 2.50, not 2", ca["SURYAROSNI"][10], 2.5)
check("the next row is untouched", (ca["TCS"][2], ca["TCS"][10]), ("INTERIM DIVIDEND - RS 10 PER SHARE", 10.0))
check("dividend 'RS 2.50' still reads", nse.parse_purpose("DIVIDEND - RS 2.50 PER SHARE")[3], 2.5)
for label, files in (("an empty file", {"Pd010222.csv": "x\n", "Bc010222.csv": ""}),
                     ("a file of blank lines", {"Bc010222.csv": "\r\n\r\n"}),
                     ("no file at all", {"Pd010222.csv": "x\n"})):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n, body in files.items():
            z.writestr(n, body)
    check(f"corporate actions, {label}: no rows, no crash", nse.corporate_action_rows(buf.getvalue(), dt.date(2022, 2, 1)), [])

print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL  " + f)
sys.exit(1 if failed else 0)
