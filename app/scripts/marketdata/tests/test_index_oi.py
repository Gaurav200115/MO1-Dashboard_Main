"""NIFTY options with open interest, weekly + monthly, over NIFTY's own 5-year range (2026-11-30).

What this file pins down, with a stand-in database (no PostgreSQL, no Dhan, no NSE):

  - every option row carries Dhan's open interest (`oi`, last column); none when Dhan sent none
  - the insert fills `oi` in on rows already stored, and only where it is empty
  - each expiry in INDEX_EXPIRIES is asked for with its own flag and code
  - a day on which the monthly is the weekly is marked done for the monthly without a call
  - the NIFTY option days are NIFTY's own range (index_sessions), not the profile's
  - the one-time reset clears the NIFTY done markers once, never again
  - NIFTY spot covers NIFTY's range; stock spot keeps the profile's
  - the bhavcopy walk keeps only NIFTY's rows before the profile's range, and stops at 5 years
  - (2026-12-18) Dhan's IV is stored; the last INDEX_WIDE_YEARS get the strikes out to ATM+-10, only
    the extra ones are fetched, each expiry only if Dhan serves it (checked once, remembered)

    py -3.12 tests/test_index_oi.py
"""
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from marketdata import db, nse, pool
from marketdata.config import S
from marketdata.jobs import minute, nse_daily

passed, failed = 0, []


def check(name, got, want):
    global passed
    if got == want:
        passed += 1
    else:
        failed.append(f"{name}\n      got  {got}\n      want {want}")


def ist_epoch(d, h, m):
    return int(dt.datetime.combine(d, dt.time(h, m), tzinfo=dt.timezone(dt.timedelta(hours=5, minutes=30))).timestamp())


# ---------------- settings ----------------
check("weekly first (the one the backtest trades), then monthly", S.INDEX_EXPIRIES, [("WEEK", 1), ("MONTH", 1)])
check("NIFTY's range: 5 years", S.INDEX_YEARS, 5)
check("44 series a day: 2 expiries x 11 strikes x CE/PE", len(minute.index_series()), 44)
check("series names carry the expiry", (minute.index_series()[0][4], minute.index_series()[-1][4]),
      ("WEEK1:ATM-5:CALL", "MONTH1:ATM+5:PUT"))

# ---------------- rows carry open interest ----------------
D = dt.date(2026, 10, 15)
E = dt.date(2026, 10, 20)
t1, t2 = ist_epoch(D, 9, 15), ist_epoch(D, 9, 16)
body = {"data": {"ce": {"timestamp": [t1, t2], "open": [100, 101], "high": [102, 103], "low": [99, 100],
                        "close": [101, 102], "volume": [6500, 1300], "strike": [25000.0, 25000.0],
                        "spot": [25010.5, 25012.0], "oi": [1_300_000.0, 1_301_300.0], "iv": [12.0, 12.1]}}}
rows = minute._option_rows({("NIFTY", D): E}, "NIFTY", "CALL", "ATM")(body, D)
check("two rows, oi last, in shares", [(r[2], r[3], r[4], r[-1]) for r in rows],
      [(E, 2500000, "CE", 1_300_000), (E, 2500000, "CE", 1_301_300)])
check("the row matches OPTION_COLUMNS", len(rows[0]), len(minute.OPTION_COLUMNS))
check("Dhan's IV kept, just before oi", [r[minute.OPTION_COLUMNS.index("iv")] for r in rows], [12.0, 12.1])
zero_iv = {"data": {"ce": dict(body["data"]["ce"], iv=[0, 12.1])}}
check("an IV of 0 (nothing to read) is stored as None",
      [r[-2] for r in minute._option_rows({("NIFTY", D): E}, "NIFTY", "CALL", "ATM")(zero_iv, D)], [None, 12.1])
no_oi = {"data": {"ce": {k: v for k, v in body["data"]["ce"].items() if k != "oi"}}}
check("no oi from Dhan: None, not 0",
      [r[-1] for r in minute._option_rows({("NIFTY", D): E}, "NIFTY", "CALL", "ATM")(no_oi, D)], [None, None])
spot_body = {"timestamp": [t1], "open": [25000], "high": [25010], "low": [24990], "close": [25005], "volume": [0]}
check("spot rows unchanged by the oi key", minute._spot_rows("NIFTY", spot_body, D),
      [(minute._ts(t1), "NIFTY", 2500000, 2501000, 2499000, 2500500, 0)])


# ---------------- the insert fills oi on rows already stored ----------------
class Cursor:
    def __init__(self, log):
        self.log, self.rowcount = log, 0

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def copy(self, sql):
        self.log.append(sql)
        return self

    def write_row(self, r):
        pass

    def execute(self, sql, params=()):
        self.log.append(sql)


class Conn:
    def __init__(self):
        self.log = []

    def execute(self, sql, params=()):
        self.log.append(sql)

    def cursor(self):
        return Cursor(self.log)


c = Conn()
db.insert_rows(c, "option_1min", minute.OPTION_COLUMNS, rows, fill=minute.OPTION_FILL, key=minute.OPTION_KEY)
ins = next(q for q in c.log if q.startswith("INSERT INTO option_1min"))
check("option insert: upsert on the primary key, oi filled only where empty",
      ins.endswith("ON CONFLICT (symbol, expiry_date, strike_paise, option_type, ts) DO UPDATE SET oi = EXCLUDED.oi, "
                   "iv = EXCLUDED.iv WHERE (option_1min.oi IS NULL AND EXCLUDED.oi IS NOT NULL) OR "
                   "(option_1min.iv IS NULL AND EXCLUDED.iv IS NOT NULL)"), True)
c2 = Conn()
db.insert_rows(c2, "spot_1min", minute.SPOT_COLUMNS, [(1,)])
check("every other insert: unchanged, ON CONFLICT DO NOTHING",
      next(q for q in c2.log if q.startswith("INSERT INTO")).endswith("ON CONFLICT DO NOTHING"), True)
check("payload: the expiry's own flag and code",
      {k: minute._option_payload(13, "ATM", "CALL", D, D, instrument="OPTIDX", flag="MONTH", code=1)[k]
       for k in ("expiryFlag", "expiryCode", "instrument", "requiredData")},
      {"expiryFlag": "MONTH", "expiryCode": 1, "instrument": "OPTIDX", "requiredData": minute.OPTION_FIELDS})
check("oi is asked for", "oi" in minute.OPTION_FIELDS, True)


# ---------------- planning the NIFTY option download ----------------
class Ctx:
    def __init__(self, sessions, index_sessions=None):
        self.sessions = sessions
        if index_sessions is not None:
            self.index_sessions = index_sessions
        self.security_id = {"NIFTY": 13, "RELIANCE": 2885}
        self.universe = ["RELIANCE"]
        self.conn = FakeConn()
        self.meta = {}

    def time_up(self):
        return False

    def tick(self):
        pass

    @property
    def start(self):
        return self.sessions[0]

    @property
    def end(self):
        return self.sessions[-1]


class FakeConn:
    def __init__(self):
        self.deleted = 0

    def execute(self, sql, params=()):
        class R:
            rowcount = 0
        if sql.startswith("DELETE FROM done WHERE dataset = 'index_options_1min'"):
            self.deleted += 1
            R.rowcount = 4400
        return R()

    def commit(self):
        pass


# Two weeks: weekly expiries Tue 14 Oct and Tue 21 Oct; monthly Tue 28 Oct. Days 13-24 Oct.
days = [dt.date(2026, 10, d) for d in (13, 14, 15, 16, 17, 20, 21, 22, 23, 24)]
days = [d for d in days if d.weekday() < 5]
weekly = {("NIFTY", d): (dt.date(2026, 10, 14) if d <= dt.date(2026, 10, 14) else dt.date(2026, 10, 21)
                         if d <= dt.date(2026, 10, 21) else dt.date(2026, 10, 28)) for d in days}
monthly = {("NIFTY", d): dt.date(2026, 10, 28) for d in days}

marked, planned, meta = [], [], {}
orig = (minute._expiry_of, db.mark_done, db.done_keys, db.given_up, db.get_meta, db.set_meta, pool.run)
minute._expiry_of = lambda ctx, inst, syms, flag, code, start=None, end=None: (
    weekly if flag == "WEEK" else monthly)
db.mark_done = lambda conn, ds, sym, series, d, n: marked.append((ds, series, d, n))
db.done_keys = lambda conn, ds, symbol=None: set()
db.given_up = lambda conn, ds, n: set()
db.get_meta = lambda conn, key: meta.get(key)
db.set_meta = lambda conn, key, value: meta.__setitem__(key, value)
pool.run = lambda jobs, fetch, handle, workers, **kw: planned.extend(jobs)

profile_days = days[-3:]                       # the profile's range: the last 3 days only
orig_wide, S.INDEX_WIDE_YEARS = S.INDEX_WIDE_YEARS, 0     # the +-5 plan alone; the wide band is tested below
ctx = Ctx(profile_days, index_sessions=days)
minute.index_options_1min(ctx)
check("the reset ran once: done markers cleared, remembered", (ctx.conn.deleted, minute.INDEX_OI_RESET in meta),
      (1, True))
week_days = sorted({d for j in planned if j[1] == "WEEK" for d in j[6]})
check("weekly: every day of NIFTY's range, not just the profile's", week_days, days)
month_days = sorted({d for j in planned if j[1] == "MONTH" for d in j[6]})
check("monthly: none of the days its contract is the weekly's (22, 23 Oct: both 28 Oct)",
      month_days, [d for d in days if d < dt.date(2026, 10, 22)])
dups = sorted({(series.split(":")[0], d, n) for ds, series, d, n in marked})
check("those days are marked done for the monthly series without a call, 0 rows",
      dups, [("MONTH1", dt.date(2026, 10, 22), 0), ("MONTH1", dt.date(2026, 10, 23), 0)])
check("22 monthly series marked on each such day", len(marked), 2 * 22)
check("windows of at most 2 calendar days", max((j[6][-1] - j[6][0]).days for j in planned) <= 1, True)
check("each job knows its expiry's flag and code", {(j[1], j[2]) for j in planned}, {("WEEK", 1), ("MONTH", 1)})

planned.clear()
minute.index_options_1min(Ctx(profile_days, index_sessions=days))
ctx_again = Ctx(profile_days, index_sessions=days)
minute.index_options_1min(ctx_again)
check("the reset never runs a second time", ctx_again.conn.deleted, 0)
check("without index_sessions: the profile's days", minute.index_days(Ctx(profile_days)), profile_days)
S.INDEX_WIDE_YEARS = orig_wide

# ---------------- the wide band: ATM+-10 over the last year (the option chain) ----------------
check("settings: ATM+-10 over the last 1 year", (S.INDEX_WIDE_BAND, S.INDEX_WIDE_YEARS), (10, 1))
old_day = days[-1] - dt.timedelta(days=400)
span = [old_day] + days                         # one day older than a year, then the two weeks
check("wide days: only the last year", minute.wide_days(span), days)
S.INDEX_WIDE_YEARS = 0
check("0 years: off", minute.wide_days(span), [])
S.INDEX_WIDE_YEARS = orig_wide

# Dhan serves +-10 for the weekly, not for the monthly (as remembered from the band check)
meta.clear()
meta[minute.INDEX_OI_RESET] = "done"
meta["index_band:NIFTY:WEEK1:10"] = 10
meta["index_band:NIFTY:MONTH1:10"] = 5
planned.clear()
marked.clear()
minute.index_options_1min(Ctx(profile_days, index_sessions=span))
series_days = {}
for j in planned:
    for d in j[6]:
        series_days.setdefault(j[5], set()).add(d)
check("+-5 strikes: every day, the old one too", sorted(series_days["WEEK1:ATM+5:CALL"]), span)
check("ATM+6..ATM+10 weekly: the last year only", sorted(series_days["WEEK1:ATM+10:PUT"]), days)
check("the weekly's 20 extra series planned", len({s for s in series_days if s.startswith("WEEK1:")}), 42)
check("the monthly stays at +-5 (Dhan does not serve +-10 for it)",
      len({s for s in series_days if s.startswith("MONTH1:")}), 22)
check("no extra series for the monthly", any(s.startswith("MONTH1:ATM+6") for s in series_days), False)

# the band check itself: two calls, ATM+5 against ATM+10, remembered
class Dhan:
    def __init__(self, wider):
        self.wider, self.calls = wider, []

    def post(self, path, payload):
        self.calls.append(payload["strike"])
        k = int(payload["strike"][4:])
        strike = 25000 + 50 * (k if self.wider or k <= 5 else 5)
        return 200, {"data": {"ce": {"timestamp": [t1, t2], "strike": [strike, strike]}}}, 0.1, ""


class BandCtx(Ctx):
    def log(self, *a):
        pass


meta.clear()
bctx = BandCtx(profile_days, index_sessions=days)
bctx.dhan = Dhan(wider=True)
check("served: +-10, after two calls", (minute.index_band(bctx, "NIFTY", "WEEK", 1), bctx.dhan.calls),
      (10, ["ATM+5", "ATM+10"]))
check("remembered: no call the second time", (minute.index_band(bctx, "NIFTY", "WEEK", 1), len(bctx.dhan.calls)),
      (10, 2))
bctx.dhan = Dhan(wider=False)
check("not served (ATM+10 comes back as ATM+5's strike): +-5", minute.index_band(bctx, "NIFTY", "MONTH", 1), 5)

# spot: NIFTY over NIFTY's range, a stock over the profile's
spot_jobs = []
pool.run = lambda jobs, fetch, handle, workers, **kw: spot_jobs.extend(jobs)
orig_index_spot = S.INDEX_SPOT
minute.spot_1min(Ctx(profile_days, index_sessions=days))
by = {}
for sym, seg, inst, sid, window in spot_jobs:
    by.setdefault(sym, []).extend(window)
check("NIFTY spot: NIFTY's range; RELIANCE: the profile's",
      (sorted(by["NIFTY"]), sorted(by["RELIANCE"])), (days, profile_days))

(minute._expiry_of, db.mark_done, db.done_keys, db.given_up, db.get_meta, db.set_meta, pool.run) = orig


# ---------------- the 5-year bhavcopy walk ----------------
class WalkCtx:
    def __init__(self, all_sessions, stop_after=None):
        self.all_sessions = all_sessions
        self.sessions = all_sessions
        self.conn = FakeConn()
        self.logged = []
        self.calls = 0
        self.stop_after = stop_after

    @property
    def end(self):
        return self.sessions[-1]

    def time_up(self):
        return self.stop_after is not None and self.calls >= self.stop_after

    def log(self, *a):
        self.logged.append(a)


inserted, cal, done_marks = [], {}, []
orig_w = (nse.get, nse.fo_rows, db.calendar, db.done_keys, db.insert_rows, db.set_calendar, db.mark_done,
          nse_daily.PAUSE, nse_daily.today_ist)
END = dt.date(2026, 11, 27)
wctx = WalkCtx([dt.date(2026, 11, 26), END])


def fake_get(s, url, want_zip=True):
    wctx.calls += 1
    return ("zip", 0.1)


def fake_rows(content, d):
    if d.weekday() >= 5:
        return []
    return [(d, "OPTIDX", "NIFTY"), (d, "FUTIDX", "NIFTY"), (d, "OPTSTK", "RELIANCE"), (d, "OPTIDX", "BANKNIFTY")]


nse.get = fake_get
nse.fo_rows = fake_rows
db.calendar = lambda conn: {d: False for d in (dt.date(2026, 11, 22), dt.date(2026, 11, 23))}
db.done_keys = lambda conn, ds, symbol=None: set()
db.insert_rows = lambda conn, table, cols, rows, **kw: inserted.extend(rows)
db.set_calendar = lambda conn, d, v: cal.__setitem__(d, v)
db.mark_done = lambda conn, ds, sym, series, d, n: done_marks.append((ds, d, n))
nse_daily.PAUSE = 0
nse_daily.today_ist = lambda: dt.date(2026, 11, 30)

orig_stock_years, S.STOCK_YEARS = S.STOCK_YEARS, 0   # NIFTY's range alone (the stocks': test_stock_years.py)
wctx.stop_after = 6
nse_daily.long_walk(wctx, s=object())
check("only NIFTY's rows kept before the profile's range", {r[2] for r in inserted}, {"NIFTY"})
check("NIFTY's options and futures both", {r[1] for r in inserted}, {"OPTIDX", "FUTIDX"})
check("its own done markers (fo_bhavcopy_index), never the full file's",
      {ds for ds, _, _ in done_marks}, {"fo_bhavcopy_index"})
check("6 downloads, then it stops for the run window; newest first; known holidays skipped, no call",
      sorted(cal), [dt.date(2026, 11, 18), dt.date(2026, 11, 19), dt.date(2026, 11, 20), dt.date(2026, 11, 21),
                    dt.date(2026, 11, 24), dt.date(2026, 11, 25)])
check("index_sessions: the older days found + the run's, oldest first",
      wctx.index_sessions[-2:], [dt.date(2026, 11, 26), END])

inserted.clear()
full = WalkCtx([END])
nse.get = lambda s, url, want_zip=True: ("zip", 0.1)
nse_daily.long_walk(full, s=object())
check("a full walk ends 5 years back: first day no earlier than END - 5 years + 1",
      full.index_sessions[0] >= END - dt.timedelta(days=round(365.25 * 5)) + dt.timedelta(days=1), True)
check("and reaches within a week of it", (full.index_sessions[0] - (END - dt.timedelta(days=round(365.25 * 5)))).days
      <= 7, True)
S.STOCK_YEARS = orig_stock_years

(nse.get, nse.fo_rows, db.calendar, db.done_keys, db.insert_rows, db.set_calendar, db.mark_done,
 nse_daily.PAUSE, nse_daily.today_ist) = orig_w

# ---------------- the .env switch for the contracts ----------------
from marketdata.config import _expiries  # noqa: E402
check("WEEK1 alone (1 year weekly first)", _expiries("WEEK1"), [("WEEK", 1)])
check("WEEK1,MONTH1 (later)", _expiries(" week1 , MONTH1 "), [("WEEK", 1), ("MONTH", 1)])


def refused(text):
    try:
        _expiries(text)
    except SystemExit:
        return True
    return False


check("refused: not starting with WEEK1, or nonsense", [refused(t) for t in ("MONTH1", "DAY1", "WEEK0", "", "WEEK")],
      [True, True, True, True, True])
weekly_only = [x for x in minute.index_series() if x[0] == "WEEK"]
check("weekly only = 22 series a day", len(weekly_only), 22)

print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL  " + f)
sys.exit(1 if failed else 0)
