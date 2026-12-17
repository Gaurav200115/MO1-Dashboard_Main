"""The sector chain rebuilt from the archive and the -SEC1 / -SEC2 / -SEC6 filters (2026-12-16).

  - the chain: free-float weights off the previous close, the base day flat at 1,000, advances /
    declines, a >35% day dropped, NSE's adjusted previous close (a split is not a crash), the
    quorum, breadth on the adjusted path, turnover in crore
  - members: Financial Services split into Banks / ex-Banks; under 8 members -> no index
  - rotation: the quadrant at (100, 100); nothing before the windows fill
  - the check against the live chain: identical chains agree fully
  - the filters in a session: taken / refused per side and quadrant, no index refused, no quadrant
    refused, the quadrant read at the PREVIOUS session, the sector stored on the trade
  - the variants: the base rule + the filter, v1, own books, the ATR600 family pairing,
    setups.ts lists all 24
  - a sector run replays only sessions whose previous close has a quadrant (2026-12-17)

    py -3.12 tests/test_sector_filter.py
"""
import datetime as dt
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

if "pymongo" not in sys.modules:                 # results.py imports the driver; nothing here talks to Mongo
    try:
        import pymongo  # noqa: F401
    except ImportError:
        stub = types.ModuleType("pymongo")
        stub.MongoClient = stub.UpdateOne = stub.ReplaceOne = object
        stub.ReturnDocument = types.SimpleNamespace(AFTER=True)
        sys.modules["pymongo"] = stub

from fake_archive import FakeArchive, Stock, at
from settings import GATE_FLOORS
from backtest import results, sectors as X
from backtest import strategies as S
from backtest.runner import replay_session
from backtest.strategies import STRATEGIES, selection

passed, failed = 0, []


def check(name, got, want):
    global passed
    if got == want:
        passed += 1
    else:
        failed.append(f"{name}\n      got  {got}\n      want {want}")


def close(a, b, tol=1e-9):
    return abs(a - b) <= tol


# ---------------- members ----------------

check("Financial Services split", (X.effective_sector("HDFCBANK", "Financial Services"),
                                   X.effective_sector("BAJFINANCE", "Financial Services"),
                                   X.effective_sector("TCS", "Information Technology")),
      ("Banks", "Financial Services (ex-Banks)", "Information Technology"))

# 10 Metals, 10 Power, 4 Realty: 24 stocks, so the quorum is 20.
MEMBERS = [(f"M{i}", "Metals") for i in range(10)] + [(f"P{i}", "Power") for i in range(10)] + \
          [(f"R{i}", "Realty") for i in range(4)]
FLOATS = {s: (1.0, 1.0) for s, _ in MEMBERS}
FLOATS["M0"] = (3.0, 0.5)                        # 1.5x everyone else's free float at the same price

smap = X.sector_map(MEMBERS)
check("under 8 members: no index", (smap["M3"], smap["R1"]), ("Metals", None))
check("books: the benchmark first, then the sectors with 8+",
      [name for name, _ in X.books_of(MEMBERS, FLOATS)], ["Nifty 200", "Metals", "Power"])

check("the real members file loads: 200 stocks, Banks split out",
      (lambda m: (len(m), sum(1 for _, sec in m if sec == "Banks")))(X.load_universe()[0]), (200, 16))
real_members, real_floats = X.load_universe()
check("the real members file: most carry a float", len(real_floats) >= 190, True)

# ---------------- the chain ----------------

D = [dt.date(2026, 1, d) for d in (1, 2, 5, 6, 7)]


def day_rows(prices, prev_prices, turnover=1e7):
    return {s: (prices[s], prev_prices[s], turnover) for s in prices}


base = {s: 100.0 for s, _ in MEMBERS}
d2 = dict(base)
for i in range(10):
    d2[f"M{i}"] = 101.0                          # every Metals stock +1% ...
d2["M0"] = 104.0                                 # ... except M0 +4%
d2["P0"] = 160.0                                 # +60%: a corporate action, not a price
d2["P1"] = 99.0
by_date = {D[0]: day_rows(base, base), D[1]: day_rows(d2, base)}
# Day 3: M1 splits 1:2. NSE's previous close is adjusted to 50.5 - the 51.0 close is +0.99%.
d3 = dict(d2)
d3["M1"] = 51.0
prev3 = dict(d2)
prev3["M1"] = 50.5
by_date[D[2]] = day_rows(d3, prev3)
# Day 4: only 5 stocks report - not a session.
by_date[D[3]] = {s: (100.0, 100.0, 1e7) for s in list(base)[:5]}

dates, chains, dropped, rejected = X.build_chain(by_date, MEMBERS, FLOATS)
check("the quorum drops a 5-stock date", (dates, rejected), (D[:3], [D[3]]))
check("the base day: flat at 1,000", (chains["Metals"][0]["level"], chains["Metals"][0]["changePct"]), (1000.0, 0.0))
# Metals day 2: weights 1.5 (M0) and 1 x 9; returns 1.04 and 1.01 -> (1.5*1.04 + 9*1.01) / 10.5
want = (1.5 * 1.04 + 9 * 1.01) / 10.5
check("Metals day 2: free-float weighted", close(chains["Metals"][1]["level"], 1000 * want), True)
check("Metals day 2: 10 advances", (chains["Metals"][1]["advances"], chains["Metals"][1]["declines"]), (10, 0))
# Power: P0's +60% is dropped; P1 -1%; the other 8 flat
check("Power day 2: the +60% dropped, P1's -1% in", close(chains["Power"][1]["changePct"], -1 / 9), True)
check("Power day 2: 9 priced, 1 decline", (chains["Power"][1]["priced"], chains["Power"][1]["declines"]), (9, 1))
check("the dropped day counted once (benchmark)", dropped, 1)
# Weights are free float x the PREVIOUS close: M0 1.5 x 104, M1 50.5 (its adjusted previous close), 8 x 101.
w3 = (1.5 * 104, 50.5, 8 * 101.0)
check("the split day is +0.99% for M1, not -50%", close(chains["Metals"][2]["changePct"],
      (w3[0] * 1.0 + w3[1] * (51.0 / 50.5) + w3[2] * 1.0) / sum(w3) * 100 - 100), True)
check("turnover in crore: 10 stocks x Rs 1 crore", close(chains["Metals"][1]["turnover"], 10.0), True)
check("Realty carries no index", "Realty" in chains, False)
bench_w = 1.5 + 23                             # every stock but P0 (dropped) and M0's 1.5
bench_r = (1.5 * 1.04 + 9 * 1.01 + 1 * 0.99 + 8 * 1.0 + 4 * 1.0) / (1.5 + 9 + 1 + 8 + 4)
check("the benchmark: the whole universe on the same method", close(chains["Nifty 200"][1]["changePct"],
                                                                     (bench_r - 1) * 100), True)

# Breadth on the adjusted path: with a 2-session average, M1's split day is above (not 50% below).
real_fast = X.FAST_MA
X.FAST_MA = 2
try:
    _, ch, _, _ = X.build_chain(by_date, MEMBERS, FLOATS)
    check("breadth on day 3 with a 2-session average: all 10 Metals above (the split is no fall)",
          ch["Metals"][2]["above50"], 10)
    check("breadth: none before the average has 2 sessions", ch["Metals"][1]["above50"], None)
finally:
    X.FAST_MA = real_fast

# ---------------- rotation ----------------

check("quadrants at (100, 100)", [X.quadrant_of(101, 101), X.quadrant_of(101, 99), X.quadrant_of(99, 99),
                                   X.quadrant_of(99, 101), X.quadrant_of(100, 100)],
      ["leading", "weakening", "lagging", "improving", "leading"])
n = 140
ds = [f"d{i:03d}" for i in range(n)]
import math
chains2 = {"Nifty 200": [{"date": d, "level": 1000.0} for d in ds],
           "Up": [{"date": d, "level": 1000.0 * (1 + 0.002 * i + 0.01 * math.sin(i / 5))} for i, d in enumerate(ds)]}
rot = X.rotation(ds, chains2)
first = next(i for i, r in enumerate(rot["Up"]) if r)
check("no quadrant until both 50-session windows and the 10-session lookback fill", first, 49 + 10 + 49)
check("every later day has one", all(rot["Up"][first:]), True)

# ---------------- the check against the live chain ----------------

live_docs = [{"date": b["date"], "sector": name, "level": b["level"],
              "changePct": 0.0 if i == 0 else (b["level"] / bars[i - 1]["level"] - 1) * 100}
             for name, bars in chains2.items() for i, b in enumerate(bars)]
vps = {name: [dict(b, changePct=d["changePct"]) for b, d in zip(bars, [x for x in live_docs if x["sector"] == name])]
       for name, bars in chains2.items()}
cmp_ = X.compare(ds, vps, rot, live_docs)
up = next(r for r in cmp_["bySector"] if r["sector"] == "Up")
check("identical chains: correlation 1, no gap, same quadrant every day",
      (round(up["corr"], 9), round(up["meanGapPct"], 9), up["quadrantSamePct"], up["days"]),
      (1.0, 0.0, 100.0, n - 1))

# ---------------- build -> Mongo -> the run's book, on stand-ins ----------------

class FakeCol:
    def __init__(self):
        self.docs = {}

    def find(self, query=None, projection=None):
        out = []
        for d in self.docs.values():
            ok = True
            for k, v in (query or {}).items():
                if isinstance(v, dict) and "$ne" in v:
                    ok &= d.get(k) != v["$ne"]
                elif not isinstance(v, dict):
                    ok &= d.get(k) == v
            if ok:
                out.append({k: x for k, x in d.items() if k != "_id"} if projection else dict(d))
        return out

    def find_one(self, query, projection=None):
        return self.docs.get(query["_id"])

    def replace_one(self, query, doc, upsert=False):
        self.docs[query["_id"]] = dict(doc)

    def bulk_write(self, ops, ordered=True):
        for op in ops:
            self.docs[op["_id"]] = op["doc"]

    def delete_many(self, query):
        lo, hi = query["$or"][0]["date"]["$lt"], query["$or"][1]["date"]["$gt"]
        for k in [k for k, d in self.docs.items() if d.get("date") and (d["date"] < lo or d["date"] > hi)]:
            del self.docs[k]

    def create_index(self, *a, **k):
        pass


class FakeDb(dict):
    def __missing__(self, name):
        self[name] = FakeCol()
        return self[name]


class BhavConn:
    """cm_bhavcopy for 24 stocks, one session a calendar day from 2025-01-01: Metals drifts up,
    Power down. Answers the date range it is asked for, as PostgreSQL would."""

    def __init__(self, sessions=130):
        self.days = [dt.date(2025, 1, 1) + dt.timedelta(days=i) for i in range(sessions)]
        self.asked_range = None

    def execute(self, sql, params=()):
        if "max(trade_date)" in sql:
            return types.SimpleNamespace(fetchone=lambda: (self.days[-1],))
        self.asked_range = (params[1], params[2])
        rows = []
        for i, day in enumerate(self.days):
            if not params[1] <= day <= params[2]:
                continue
            for s, sector in MEMBERS:
                drift = {"Metals": 1.002, "Power": 0.998}.get(sector, 1.0) * (1 + 0.004 * math.sin(i / 7 + len(s)))
                prev = 10000
                rows.append((day, s, "EQ", int(prev * drift), prev, 1e7))
        return types.SimpleNamespace(fetchall=lambda: rows)


import pymongo as _pm
real_replace = getattr(_pm, "ReplaceOne", None)
_pm.ReplaceOne = lambda f, d, upsert=False: {"_id": f["_id"], "doc": dict(d)}
real_universe = X.load_universe
X.load_universe = lambda data_dir=None: (MEMBERS, FLOATS)
try:
    fdb = FakeDb()
    summary = X.build(BhavConn(), fdb, log=None)
    check("build: 130 sessions, 2 sectors, quadrants after the windows fill",
          (summary["sessions"], summary["sectors"], summary["quadrantsFrom"]),
          (130, ["Metals", "Power"], "2025-04-19"))
    check("build: one document per session per index", len(fdb[X.COLLECTION].docs), 130 * 3)
    check("build: Realty listed as no index", summary["noIndex"], ["Realty"])
    check("build: no live chain -> no check", summary["check"], None)
    check("needs_build: nothing newer -> no", X.needs_build(BhavConn(), fdb), False)
    conn2 = BhavConn()
    conn2.days.append(dt.date(2025, 5, 11))
    check("needs_build: the archive has a newer day -> yes", X.needs_build(conn2, fdb), True)
    bk = X.load_book(fdb, MEMBERS)
    sec, row = bk.lookup("M4", "2025-05-10")
    check("the run's book: M4 -> Metals with a quadrant", (sec, row["quadrant"] in X.QUADRANTS), ("Metals", True))
    check("the run's book: R1 (no index)", bk.lookup("R1", "2025-05-10"), (None, None))
    check("the run's book: before the quadrants exist", bk.lookup("M4", "2025-02-01")[1], None)

    # The rolling year: 500 sessions in the archive -> only the last 365 days are read and kept, and a
    # rebuild drops what fell out of the window.
    long_conn = BhavConn(500)
    s2 = X.build(long_conn, fdb, log=None)
    last = long_conn.days[-1]
    check("the window: the last 365 days up to the archive's latest day",
          (long_conn.asked_range, s2["from"], s2["to"], s2["windowDays"]),
          ((last - dt.timedelta(days=365), last), str(last - dt.timedelta(days=365)), str(last), 365))
    check("the window: 366 sessions (one a day in this stand-in), quadrants only from session 109",
          (s2["sessions"], s2["quadrantsFrom"]), (366, str(last - dt.timedelta(days=365 - 108))))
    check("the rebuild dropped the days before the window",
          min(d["date"] for d in fdb[X.COLLECTION].docs.values()), str(last - dt.timedelta(days=365)))
    check("needs_build: the same archive -> no", X.needs_build(long_conn, fdb), False)
    real_window = X.S.SECTOR_WINDOW_DAYS
    X.S.SECTOR_WINDOW_DAYS = 300
    check("needs_build: the window setting changed -> yes", X.needs_build(long_conn, fdb), True)
    X.S.SECTOR_WINDOW_DAYS = real_window
finally:
    X.load_universe = real_universe
    if real_replace is not None:
        _pm.ReplaceOne = real_replace

# ---------------- the filters in a session ----------------

DAY = dt.date(2026, 10, 15)
PREV = dt.date(2026, 10, 14)


def chain_dict():
    return {float(k): (1000.0, 100.0) if k == 1020 else (100.0, 1000.0) if k == 980 else (500.0, 500.0)
            for k in range(900, 1121, 10)}


def prices(spec):
    return {at(DAY, h, m): float(p) for h, a, b, p in spec for m in range(a, b + 1)}


PREM = {at(DAY, h, m): (25.0,) * 4 for h in (9, 10, 11, 12, 13, 14, 15) for m in range(60)
        if not (h == 9 and m < 15) and not (h == 15 and m > 30)}
# A way 1 (test_atr600u.py): break 1,022.92, back to 1,000, re-break at 09:40; C is its mirror.
WAY1 = [(9, 15, 19, 1000), (9, 20, 24, 1024), (9, 25, 39, 1000), (9, 40, 59, 1025)] + \
       [(h, 0, 59, 1025) for h in (10, 11, 12, 13, 14)] + [(15, 0, 30, 1025)]


def stock(short):
    spec, seed = WAY1, 1000.0
    if short:
        spec, seed = [(h, a, b, round(2000 - x, 2)) for h, a, b, x in spec], 1000.0
    return Stock(symbol="SHORTY" if short else "ALPHA", ohlc=(1030.0, 970.0, 1000.0), chain=chain_dict(),
                 prices=prices(spec), seed=seed, atm=980.0 if short else 1020.0, premium=PREM,
                 history=((1010.0, 990.0, 1000.0),) * 14, seed_range=6.0, skew_per_strike=0.0, lot=250)


def book(quadrant, sector="Metals", as_of=PREV):
    row = None if quadrant is None else {"quadrant": quadrant, "rsRatio": 101.234, "rsMomentum": 99.5,
                                         "sessionsInQuadrant": 3}
    quads = {} if row is None else {(str(as_of), sector): row}
    return X.SectorBook({"ALPHA": sector, "SHORTY": sector}, quads)


def replay(setups, short, sector_book):
    ids, chosen = selection(setups)
    return replay_session(FakeArchive(DAY, [stock(short)], prev=PREV), DAY, [STRATEGIES[s] for s in ids],
                          GATE_FLOORS, setups=chosen, sector_book=sector_book)


plain_long, _ = replay(["A-ATR600U"], False, None)
plain_short, _ = replay(["C-ATR600U"], True, None)
check("the unfiltered rules trade (one A, one C)", (len(plain_long), len(plain_short)), (1, 1))


def same(a, b):
    key = lambda p: (p.entry_at, p.exit_at, p.exit_reason, round(p.entry, 2), round(p.exit_price, 2))
    return [key(p) for p in a] == [key(p) for p in b]


TABLE = (  # (setup, short?, sector quadrant, taken?)
    ("A-ATR600U-SEC1", False, "leading", True), ("A-ATR600U-SEC1", False, "improving", False),
    ("A-ATR600U-SEC1", False, "lagging", False), ("C-ATR600U-SEC1", True, "lagging", True),
    ("C-ATR600U-SEC1", True, "weakening", False), ("C-ATR600U-SEC2", True, "weakening", True),
    ("C-ATR600U-SEC2", True, "lagging", False), ("A-ATR600U-SEC2", False, "leading", True),
    ("A-ATR600U-SEC6", False, "improving", True), ("A-ATR600U-SEC6", False, "weakening", True),
    ("A-ATR600U-SEC6", False, "lagging", False), ("C-ATR600U-SEC6", True, "leading", True),
    ("C-ATR600U-SEC6", True, "lagging", True),
)
for setup, short, quadrant, taken in TABLE:
    got, notes = replay([setup], short, book(quadrant))
    plain = plain_short if short else plain_long
    if taken:
        check(f"{setup} in a {quadrant} sector: the base rule's trade", (same(got, plain), [p.setup for p in got]),
              (True, [setup]))
    else:
        side = "short" if short else "long"
        check(f"{setup} in a {quadrant} sector: refused", (got, notes["rejected"].get(f"{side} in a {quadrant} sector")),
              ([], 1))

got, _ = replay(["A-SEC1"], False, book("leading"))
check("the desk's A-SEC1 trades in a Leading sector", [p.setup for p in got], ["A-SEC1"])
got, notes = replay(["A-SEC6"], False, book("leading", sector=None))
check("no sector index: refused", (got, notes["rejected"].get("sector has no index")), ([], 1))
got, notes = replay(["A-SEC6"], False, book(None))
check("no quadrant for the day before: refused", (got, notes["rejected"].get("no sector quadrant for the day before")),
      ([], 1))
got, notes = replay(["A-SEC1"], False, book("leading", as_of=DAY))
check("the quadrant is read at the PREVIOUS session - today's is not looked at",
      (got, notes["rejected"].get("no sector quadrant for the day before")), ([], 1))

got, _ = replay(["A-ATR600U-SEC1"], False, book("leading"))
check("the sector is stored on the trade", got[0].context["sector"],
      {"sector": "Metals", "quadrant": "leading", "asOf": str(PREV), "rsRatio": 101.234, "rsMomentum": 99.5,
       "sessionsInQuadrant": 3})
check("... and in its document", results.trade_document(got[0], "r")["trigger"]["sector"]["quadrant"], "leading")

# ---------------- the variants ----------------

for suffix, _, allowed in S.SECTOR_FILTERS:
    for base, base_book in S.SECTOR_BASES:
        rule = STRATEGIES[f"{base['id']}-{suffix.lower()}"]
        check(f"{rule['id']}: the base's params + the filter, v1, own book",
              (rule["params"] == dict(base["params"], sectorFilter=allowed), rule["version"], rule["book"],
               rule["backtestOnly"], rule["risk"] == base["risk"], rule.get("legRisk") == base.get("legRisk"),
               [S.leg_of(rule, s) for s in rule["setups"]] == [S.leg_of(base, s) for s in base["setups"]]),
              (True, 1, f"{base_book}-{suffix.lower()}", True, True, True, True))
check("24 sector setups", sum(1 for s in S.SETUPS if s.split("-")[-1] in ("SEC1", "SEC2", "SEC6")), 24)
check("SEC6 shorts: every quadrant", sorted(S.SECTOR_FILTERS[2][2]["SHORT"]), sorted(X.QUADRANTS))


def refused(setups):
    try:
        selection(setups)
        return False
    except SystemExit:
        return True


check("never mixed with the unfiltered legs", refused(["A", "B-SEC1"]), True)
check("never two filters in one run", refused(["A-SEC1", "C-SEC2"]), True)
check("ATR600U-SEC1's A and C with ATR600-SEC1's B: one run", refused(["A-ATR600U-SEC1", "C-ATR600U-SEC1",
                                                                       "B-ATR600-SEC1"]), False)
check("... but not A twice", refused(["A-ATR600U-SEC1", "A-ATR600-SEC1"]), True)
check("... nor across filters", refused(["A-ATR600U-SEC1", "B-ATR600-SEC2"]), True)
check("the desk's -SEC with ATR600's: refused", refused(["A-SEC1", "B-ATR600-SEC1"]), True)

text = (Path(__file__).resolve().parents[3] / "src" / "lib" / "backtest" / "setups.ts").read_text(encoding="utf-8")
for suffix, name, allowed in S.SECTOR_FILTERS:
    body = text.split(f'suffix: "{suffix}"', 1)
    body = body[1].split("}", 1)[0] if len(body) == 2 else ""
    check(f"setups.ts lists -{suffix} with the Python name", f'name: "{name}"' in body, True)
for base, base_book in S.SECTOR_BASES:
    check(f"setups.ts builds on {base['id']} ({base_book})",
          f'strategy: "{base["id"]}"' in text and f'book: "{base_book}"' in text, True)
check("setups.ts pairs the -SEC ATR600 / ATR600U books as Python does",
      ("BOOK_FAMILY[`atr-stop-600-${s}`] = `atr600-${s}`" in text and "BOOK_FAMILY[`atr600-u-${s}`] = `atr600-${s}`" in text,
       all(S.BOOK_FAMILY[f"{b}-{x}"] == f"atr600-{x}" for b in ("atr-stop-600", "atr600-u") for x in ("sec1", "sec2", "sec6"))),
      (True, True))
check("runner reads the book once a run", "sector_book = sectors.for_run(conn, strategies, log=log or print)" in
      (Path(__file__).resolve().parents[1] / "backtest" / "runner.py").read_text(encoding="utf-8"), True)

# ---------------- a sector run covers the sector data's window only ----------------

from backtest import runner as R

_d = [dt.date(2026, 5, 25) + dt.timedelta(days=i) for i in range(6)]      # six sessions, calendar-free
_book = X.SectorBook({"TCS": "Information Technology"},
                     {(str(_d[1]), "Information Technology"): {"quadrant": "leading"},
                      (str(_d[2]), "Information Technology"): {"quadrant": "leading"},
                      (str(_d[3]), "Information Technology"): {"quadrant": "lagging"}})
_real_prev = R.db.previous_trading_day
try:
    R.db.previous_trading_day = lambda conn, day: day - dt.timedelta(days=1)
    check("only sessions after a quadrant close are replayed", R.sector_days(None, _d, _book), _d[2:5])
    check("a range wholly before the quadrants: nothing", R.sector_days(None, _d[:2], _book), [])
    check("an empty range stays empty", R.sector_days(None, [], _book), [])
finally:
    R.db.previous_trading_day = _real_prev
check("quadrant dates", sorted(_book.quadrant_dates()), [str(x) for x in _d[1:4]])

print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL  " + f)
sys.exit(1 if failed else 0)
