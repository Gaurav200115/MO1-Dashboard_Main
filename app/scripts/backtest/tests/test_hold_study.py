"""The hold study (backtest/hold_study.py) on made-up bars, with the archive reads stubbed.

  - a long that closed strong and kept rising for 3 sessions: every number from C0, in daily ATRs
  - a short whose next morning opened 1.5 ATR against it: a 1-ATR stop fills at that open ("gap"),
    and a missing second session ends its horizon
  - a split inside the hold window, a bonus inside the ATR history, a signal day cut short and a
    stock with no daily history are skipped and counted; a later session cut short ends the horizon
  - relative volume at entry ignores the entry minute and after (a spike from 10:00 changes nothing)
  - a stop touched inside a session fills at the stop end to end; the same trade in two runs counts once
  - the trade's own option: priced, strike out of the archive's band, expired
  - held() fills at the stop or at a gapped open; daily_atr_pct ignores a split's gap
  - a run that is not finished is refused; the report, the CSV and the Mongo document are written

    py -3.12 tests/test_hold_study.py
"""
import datetime as dt
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backtest import hold_study as hs
from backtest.config import IST

DAY = dt.date(2026, 11, 19)                     # a Thursday: day 1 Fri, days 2-3 over the weekend
EARLIER = [dt.date(2026, 11, d) for d in (5, 6, 7, 10, 11, 12, 13, 14, 17, 18)]
FORWARD = [dt.date(2026, 11, 20), dt.date(2026, 11, 23), dt.date(2026, 11, 24)]
ALL_DAYS = EARLIER + [DAY] + FORWARD
passed, failed = 0, []


def check(name, got, want):
    global passed
    if got == want:
        passed += 1
    else:
        failed.append(f"{name}\n      got  {got}\n      want {want}")


def at(day, h, m):
    return dt.datetime.combine(day, dt.time(h, m), tzinfo=IST)


def ms(day, h, m, s=0):
    return int(at(day, h, m).timestamp() * 1000) + s * 1000


def session(day, path, vol=1000, until=(15, 29)):
    """1-min bars 09:15..`until`: bar i opens at path(i) and closes at path(i + 1), no wicks.
    `vol` is a number, or a function of the bar's time."""
    out, t, i = [], at(day, 9, 15), 0
    while t.time() <= dt.time(*until):
        p, q = path(i), path(i + 1)
        v = vol(t.time()) if callable(vol) else vol
        out.append({"at": t, "open": p, "high": max(p, q), "low": min(p, q), "close": q, "volume": v})
        t += dt.timedelta(minutes=1)
        i += 1
    return out


def flat(price):
    return lambda i: price


def up_day(i):                  # 1000 to 10:00, then up to 1010 by the 15:14 close, flat after
    return 1000.0 if i <= 45 else min(1010.0, 1000.0 + (i - 45) * 10 / 315)


def down_day(i):
    return 1000.0 if i <= 45 else max(990.0, 1000.0 - (i - 45) * 10 / 315)


def rising(lo, hi):
    return lambda i: lo + min(i, 360) * (hi - lo) / 360


NAMES = ("UPCO", "DOWNCO", "SPLITCO", "IDX", "BONUSCO", "STOPCO", "CUTCO", "CUT0CO")
BARS = {s: {d: session(d, flat(1000.0)) for d in EARLIER} for s in NAMES}
# 2x the usual volume before the 10:00 entry, 50x from it: the entry's relative volume must stay 2x
spike = lambda t: 2000 if t < dt.time(10, 0) else 50000
BARS["UPCO"].update({DAY: session(DAY, up_day, vol=spike), FORWARD[0]: session(FORWARD[0], rising(1016.0, 1020.0)),
                     FORWARD[1]: session(FORWARD[1], flat(1030.0)), FORWARD[2]: session(FORWARD[2], flat(1040.0))})
BARS["DOWNCO"].update({DAY: session(DAY, down_day), FORWARD[0]: session(FORWARD[0], flat(1020.0)),
                       FORWARD[2]: session(FORWARD[2], flat(1000.0))})       # no bars on day 2
for s in ("SPLITCO", "IDX", "BONUSCO"):
    BARS[s].update({d: session(d, flat(1000.0)) for d in [DAY] + FORWARD})
falling = lambda i: 1000.0 - min(i, 360) * 30 / 360            # 1000 -> 970 by 15:14
BARS["STOPCO"].update({DAY: session(DAY, flat(1000.0)), FORWARD[0]: session(FORWARD[0], falling),
                       FORWARD[1]: session(FORWARD[1], flat(970.0)), FORWARD[2]: session(FORWARD[2], flat(970.0))})
BARS["CUTCO"].update({DAY: session(DAY, flat(1000.0)), FORWARD[0]: session(FORWARD[0], flat(1000.0), until=(12, 0)),
                      FORWARD[1]: session(FORWARD[1], flat(1000.0)), FORWARD[2]: session(FORWARD[2], flat(1000.0))})
BARS["CUT0CO"].update({DAY: session(DAY, flat(1000.0), until=(12, 0)),
                       **{d: session(d, flat(1000.0)) for d in FORWARD}})
# (symbol, ex-date, factor): a split on day 2, a bonus inside the ATR history, a dividend on day 1
ACTIONS = [("SPLITCO", FORWARD[1], 0.5), ("BONUSCO", EARLIER[4], 0.8), ("UPCO", FORWARD[0], 0.995)]
# 15 sessions of 990-1010 around a 1000 close: true range 20 = 2% -> 20 rupees at a 1000 spot
DAILY = [(dt.date(2026, 10, 20) + dt.timedelta(days=i), 1000.0, 1010.0, 990.0, 1000.0, 100000) for i in range(15)]


def opt_day(price):
    return {at(FORWARD[0], 9, 15) + dt.timedelta(minutes=i): {"close": price} for i in range(375)}


OPTIONS = {(FORWARD[0], "UPCO"): ({1000.0: opt_day(30.0)}, {}),
           (FORWARD[1], "UPCO"): ({1100.0: opt_day(5.0)}, {}),          # our strike left the band
           (FORWARD[2], "UPCO"): ({1000.0: opt_day(45.0)}, {})}


class Coll:
    def __init__(self, docs):
        self.docs = docs

    def find_one(self, q):
        return next((d for d in self.docs if d["_id"] == q["_id"]), None)

    def find(self, q, projection=None):
        return [d for d in self.docs if all(d.get(k) == v for k, v in q.items())]

    def replace_one(self, flt, doc, upsert=False):
        self.docs[:] = [d for d in self.docs if d.get("_id") != flt["_id"]] + [doc]


def trade(_id, sym, side, typ, expiry, buy, sell, spot=1000.0):
    return {"_id": _id, "runId": "r1", "tradingDate": DAY.isoformat(), "symbol": sym, "side": side,
            "setup": "A" if side == "LONG" else "C", "strategyId": "gone-rule", "status": "closed",
            "qty": 100, "charges": 50.0, "profit": (sell - buy) * 100,
            "instrument": {"strike": 1000, "type": typ, "expiry": expiry},
            "buy": {"price": buy, "at": ms(DAY, 10, 0, 20)},
            "sell": {"price": sell, "at": ms(DAY, 11, 0, 5), "reason": "target"},
            "trigger": {"spot": spot}}


TRADES = [trade("t1", "UPCO", "LONG", "CE", FORWARD[2].isoformat(), 20.0, 22.0),
          trade("t5", "BONUSCO", "LONG", "CE", FORWARD[2].isoformat(), 20.0, 21.0),
          trade("t6", "STOPCO", "LONG", "CE", FORWARD[2].isoformat(), 20.0, 21.0),
          trade("t7", "CUTCO", "LONG", "CE", FORWARD[2].isoformat(), 20.0, 21.0),
          trade("t8", "CUT0CO", "LONG", "CE", FORWARD[2].isoformat(), 20.0, 21.0),
          trade("t2", "DOWNCO", "SHORT", "PE", DAY.isoformat(), 20.0, 19.0),
          trade("t3", "SPLITCO", "LONG", "CE", FORWARD[2].isoformat(), 20.0, 21.0),
          trade("t4", "IDX", "LONG", "CE", FORWARD[2].isoformat(), 20.0, 21.0)]
COPY = dict(TRADES[0], _id="r3:copy-of-t1", runId="r3")          # the same signal in another run
MDB = {hs.RUNS: Coll([{"_id": "r1", "status": "done"}, {"_id": "r2", "status": "running"},
                      {"_id": "r3", "status": "done"}]),
       hs.TRADES: Coll(list(TRADES) + [COPY]), hs.COLLECTION: Coll([])}
seen = {}


def stub():
    hs.db.trading_days = lambda conn, a, b: [d for d in ALL_DAYS if a <= d <= b]
    hs.db.previous_trading_day = lambda conn, d: max(x for x in ALL_DAYS if x < d)
    hs.bars_by_day = lambda conn, syms, a, b: {s: {d: v for d, v in BARS[s].items() if a <= d <= b} for s in syms}

    def daily_rows(conn, syms, upto, n):
        seen["dailyUpto"] = upto
        return {s: DAILY[-n:] for s in syms if s != "IDX"}
    hs.daily_rows = daily_rows
    def adjust_factors(conn, syms, after, upto):             # ex-date in (after, upto], compounded
        out = {}
        for sym, ex, f in ACTIONS:
            if sym in syms and after < ex <= upto:
                out[sym] = out.get(sym, 1.0) * f
        return out
    hs.db.adjust_factors = adjust_factors
    hs.db.option_day = lambda conn, d, sym, exp, typ: OPTIONS.get((d, sym), ({}, {}))


stub()
rows, skipped, total = hs.run(object(), MDB, ["r1"], log=lambda *_: None)
by = {r["id"]: r for r in rows}
up, dn = by["t1"], by["t2"]

check("all read", (total, len(rows)), (8, 8))
check("skipped", dict(skipped), {"corporate action in the hold window": 1, "too little daily history": 1,
                                 "corporate action in the ATR / volume history": 1,
                                 "signal day cut short in the archive": 1, "no next session in the archive": 1})
check("a dividend-sized factor is not a skip", up["status"], "ok")
check("a later session cut short ends the horizon at once", ("d1_fromC0" in by["t7"], by["t7"]["status"]),
      (False, "ok"))
check("daily history ends the session before", seen["dailyUpto"], EARLIER[-1])
check("statuses", [by[i]["status"] for i in ("t1", "t2")], ["ok", "ok"])
check("atr 2% of 1000", (up["atrPct"], up["atrRs"]), (2.0, 20.0))
check("leg falls back to the setup for a removed rule", (up["leg"], dn["leg"]), ("A", "C"))
check("won after charges", (up["won"], dn["won"]), (True, False))

# the long: C0 = 1010, entry spot 1000
check("long C0", up["c0"], 1010.0)
check("long closed at the top of its range", up["d0_closeLoc"], 1.0)
check("long close from entry", up["d0_closeFromEntry"], 0.5)
check("long close from exit", up["d0_closeFromExit"], round((1010.0 - up_day(106)) / 20, 3))
check("rel volume 2x at entry, the 10:00 spike not seen", up["rvolToEntry"], 2.0)
check("whole-day rel volume sees the spike", up["rvolDay"] > 10, True)
check("long gap day 1 (1010 -> 1016)", up["d1_gap"], 0.3)
check("long day 1/2/3 from C0", (up["d1_fromC0"], up["d2_fromC0"], up["d3_fromC0"]), (0.5, 1.0, 1.5))
check("long day 3 from entry", up["d3_fromEntry"], 2.0)
check("long best / worst to day 3", (up["d3_best"], up["d3_worst"]), (1.5, 0.0))
check("long stops never hit", (up["d3_stop1"], up["d3_stop1How"], up["d3_stop0.5How"]), (1.5, "close", "close"))
check("long dates", (up["d1_date"], up["d3_date"]), (FORWARD[0].isoformat(), FORWARD[2].isoformat()))
check("option day 1 priced", (up["d1_option"], up["d1_optionClose"], up["d1_optionVsExitRs"]), ("ok", 30.0, 800.0))
check("option day 2 strike out of band", (up["d2_option"], "d2_optionClose" in up), ("strike not in archive", False))
check("option day 3 (expiry day) priced", (up["d3_optionVsExitRs"], up["d3_optionVsEntryRs"]), (2300.0, 2500.0))

# the short: C0 = 990, day 1 opens 1020 (30 against = 1.5 ATR)
check("short close from entry", dn["d0_closeFromEntry"], 0.5)
check("short gap against", dn["d1_gap"], -1.5)
check("short 1-ATR stop filled at the gapped open", (dn["d1_stop1"], dn["d1_stop1How"]), (-1.5, "gap"))
check("short 0.5-ATR stop too", (dn["d1_stop0.5"], dn["d1_stop0.5How"]), (-1.5, "gap"))
check("short horizon ends at the missing day 2", ("d1_fromC0" in dn, "d2_fromC0" in dn, "d3_fromC0" in dn),
      (True, False, False))
check("short option expired", dn["d1_option"], "expired")
check("short best / worst day 1 (low 990 = 0, high 1020 = -1.5)", (dn["d1_best"], dn["d1_worst"]), (0.0, -1.5))

# a long whose next day slides 1000 -> 970: both stops touched inside the session, filled at the stop
st = by["t6"]
check("intraday stop fills at the stop", (st["d1_stop1"], st["d1_stop1How"], st["d1_stop0.5"], st["d1_stop0.5How"]),
      (-1.0, "stop", -0.5, "stop"))
check("stopped stays stopped on day 3", (st["d3_stop1"], st["d3_fromC0"]), (-1.0, -1.5))

# the same signal in two runs is measured once
rows2, skipped2, total2 = hs.run(object(), MDB, ["r1", "r3"], log=lambda *_: None)
check("duplicate across runs counted once", (total2, len(rows2), skipped2["same trade in an earlier run"]), (9, 8, 1))

# held(): a stop touched intraday fills at the stop; a gap past it fills at the open
def bar(o, h, l, c, day=FORWARD[0], hh=10, mm=0):
    return {"at": at(day, hh, mm), "open": o, "high": h, "low": l, "close": c}


check("held: stop inside the bar", hs.held([bar(100, 101, 89, 95)], 100.0, 1, 10.0, 1.0, 95.0), (-1.0, "stop"))
check("held: a session's first bar opening past the stop is a gap",
      hs.held([bar(100, 100, 100, 100, DAY, 15, 29), bar(85, 86, 80, 84)], 100.0, 1, 10.0, 1.0, 84.0), (-1.5, "gap"))
check("held: a later minute opening past it fills at the open, but is not a gap",
      (lambda r: (round(r[0], 3), r[1]))(hs.held([bar(100, 100.5, 90.5, 90.6), bar(89.9, 90, 88, 89, mm=1)],
                                                 100.0, 1, 10.0, 1.0, 89.0)), (-1.01, "stop"))
check("held: no stop", hs.held([bar(85, 86, 80, 84)], 100.0, 1, 10.0, None, 84.0), (-1.6, "close"))
check("held: short side", hs.held([bar(100, 112, 99, 105)], 100.0, -1, 10.0, 1.0, 105.0), (-1.0, "stop"))

# daily ATR: a 1:2 split (close 1000 -> 500) counts that day's own range only
split = DAILY[:10] + [(dt.date(2026, 11, 10), 500.0, 505.0, 495.0, 500.0, 1)] + \
    [(dt.date(2026, 11, 11 + i), 500.0, 505.0, 495.0, 500.0, 1) for i in range(4)]
check("atr: split day not a 50% range", round(hs.daily_atr_pct(split), 3), 2.0)
check("atr: too few sessions", hs.daily_atr_pct(DAILY[:4]), None)

# refusals and the outputs
try:
    hs.run(object(), MDB, ["r2"], log=lambda *_: None)
    check("unfinished run refused", False, True)
except ValueError as e:
    check("unfinished run refused", "not finished" in str(e), True)
try:
    hs.run(object(), MDB, ["nope"], log=lambda *_: None)
    check("missing run refused", False, True)
except ValueError as e:
    check("missing run refused", "no backtest run" in str(e), True)

text = hs.report(rows, skipped, total, ["r1"])
check("report: the ALL line - n with day 1, n3 with day 3", [ln.split()[2:4] for ln in text.splitlines()
                                                             if ln.strip().startswith("ALL (few)")], [["3", "2"]])
check("report: groups present", all(g in text for g in ("CLOSE STRENGTH", "REL. VOLUME AT ENTRY", "TRADE RESULT",
                                                       "OPTION COVERAGE")), True)
check("report: option coverage", "expired 1" in text and "ok 1" in text, True)
four = hs._key(["r1", "r2", "r3", "r4"])
check("key", (hs._key(["a/b"]), four.startswith("r1+3more-"), four == hs._key(["r1", "r2", "r3", "r5"])),
      ("a_b", True, False))

with tempfile.TemporaryDirectory() as tmp:
    hs.LOGS = Path(tmp)
    folder = hs.save(rows, text, ["r1"], MDB)
    check("csv + report written", (folder / "trades.csv").exists() and (folder / "report.txt").exists(), True)
    check("csv rows", len((folder / "trades.csv").read_text(encoding="utf-8").strip().splitlines()), 9)
    doc = MDB[hs.COLLECTION].docs[0]
    check("mongo doc", (doc["_id"], doc["runs"], len(doc["rows"]), doc["rowsInCsvOnly"]), ("r1", ["r1"], 8, False))
    hs.MAX_ROWS_IN_MONGO = 7
    hs.save(rows, text, ["r1"], MDB)
    doc = MDB[hs.COLLECTION].docs[0]
    check("too many rows stay in the csv", (len(MDB[hs.COLLECTION].docs), doc["rows"], doc["rowsInCsvOnly"]),
          (1, None, True))

print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL", f)
sys.exit(1 if failed else 0)
