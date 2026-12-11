"""The trend-day study (backtest/trend_study.py) on made-up bars, with the archive reads stubbed.

  - a long stopped out at 10:10 on a stock that then rallied into the close -> missed-runner,
    with the reclaim time, the move after exit and the option money left on the table
  - a short stopped out on a stock that closed back above our entry -> stop-right
  - pre_* columns use only bars before the entry minute (changing a later bar changes no pre_*)
  - relative volume, gap, VWAP side and breadth come out as built
  - the report and the CSV are written

    py -3.12 tests/test_trend_study.py
"""
import datetime as dt
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backtest import trend_study as ts
from backtest.config import IST

DAY = dt.date(2026, 11, 20)
EARLIER = [dt.date(2026, 11, d) for d in (6, 9, 10, 11, 12, 13, 16, 17, 18, 19)]
passed, failed = 0, []


def check(name, got, want):
    global passed
    if got == want:
        passed += 1
    else:
        failed.append(f"{name}\n      got  {got}\n      want {want}")


def at(day, h, m):
    return dt.datetime.combine(day, dt.time(h, m), tzinfo=IST)


def ms(h, m, s=0):
    return int(dt.datetime.combine(DAY, dt.time(h, m, s), tzinfo=IST).timestamp() * 1000)


def session(day, path, vol=1000):
    """1-min bars 09:15..15:14 following `path(minute_index) -> price`."""
    out = []
    t = at(day, 9, 15)
    i = 0
    while t.time() <= dt.time(15, 14):
        p = path(i)
        q = path(i + 1)
        out.append({"at": t, "open": p, "high": max(p, q) + 0.2, "low": min(p, q) - 0.2, "close": q,
                    "volume": vol})
        t += dt.timedelta(minutes=1)
        i += 1
    return out


def up_path(i):
    # 1000 open, up to 1010 by 09:45, dips to 1003 by 10:10 (stops the long), then rallies to 1040
    if i <= 30:
        return 1000 + i / 3
    if i <= 55:
        return 1010 - (i - 30) * 7 / 25
    return 1003 + (i - 55) * 37 / 304


def chop_path(i):
    # falls from 1000 to 990 by 10:00, short enters ~10:00, rallies to 1004 and stays
    if i <= 45:
        return 1000 - i * 10 / 45
    if i <= 90:
        return 990 + (i - 45) * 14 / 45
    return 1004


BARS = {"UPCO": {d: session(d, lambda i: 1000.0) for d in EARLIER},
        "DOWNCO": {d: session(d, lambda i: 1000.0) for d in EARLIER}}
BARS["UPCO"][DAY] = session(DAY, up_path, vol=3000)   # 3x the usual volume all day
BARS["DOWNCO"][DAY] = session(DAY, chop_path)
DAILY = {s: [(d, 1000.0, 1010.0, 990.0, 1000.0, 375000) for d in EARLIER[-25:]] for s in BARS}
TODAY_CM = {"UPCO": (DAY, 1000.0, 1041.0, 1002.0, 1040.0, 1125000),
            "DOWNCO": (DAY, 1000.0, 1005.0, 989.0, 1004.0, 375000)}
OPTION = {at(DAY, 9, 15) + dt.timedelta(minutes=i): {"high": 22.0 + i * 0.05, "close": 20.0 + i * 0.05}
          for i in range(360)}


class Coll:
    def __init__(self, docs):
        self.docs = docs

    def find(self, q):
        lo, hi = q["tradingDate"]["$gte"], q["tradingDate"]["$lte"]
        return [d for d in self.docs if lo <= d["tradingDate"] <= hi
                and ("status" not in q or d.get("status") == q["status"])]

    def replace_one(self, flt, doc, upsert=False):
        self.docs[:] = [d for d in self.docs if d.get("_id") != flt["_id"]] + [doc]


def trade(_id, sym, side, setup, entry, exit_, reason, buy, sell, level):
    return {"_id": _id, "tradingDate": DAY.isoformat(), "symbol": sym, "side": side, "setup": setup,
            "strategyId": "x", "strategyVersion": 14, "status": "closed", "qty": 100, "riskPerUnit": 5.5,
            "instrument": {"tradingsymbol": sym + "CE", "strike": 1000, "type": "CE" if side == "LONG" else "PE",
                           "expiry": "2026-11-25", "lotSize": 100},
            "buy": {"price": buy, "at": ms(*entry, 20)}, "sell": {"price": sell, "at": ms(*exit_, 5), "reason": reason},
            "profit": (sell - buy) * 100,
            "trigger": {"level": {"pivot": "R1", "value": level, "skew": 6.0}, "spot": None, "ema": level}}


TRADES = [trade("t1", "UPCO", "LONG", "A", (9, 40), (10, 10), "stop", 20.0, 14.5, 1005.0),
          trade("t2", "DOWNCO", "SHORT", "C", (10, 0), (10, 20), "stop", 20.0, 14.5, 992.0)]
MDB = {"strategy_trades": Coll(list(TRADES)), "paper_shadows": Coll([]), ts.COLLECTION: Coll([])}


def stub():
    ts.db.trading_days = lambda conn, a, b: [d for d in EARLIER if a <= d <= b]
    ts.bars_by_day = lambda conn, syms, a, b: {s: dict(BARS[s]) for s in syms}

    def daily_rows(conn, syms, upto, n):
        if upto == DAY:
            return {s: [TODAY_CM[s]] for s in syms}
        return {s: DAILY[s] for s in syms}
    ts.daily_rows = daily_rows
    ts.db.spot_bars = lambda conn, day, syms: {"NIFTY": session(DAY, lambda i: 25000 + i * 0.5),
                                               "INDIA VIX": session(DAY, lambda i: 12.0)}
    others = {f"S{i}": 100.0 for i in range(30)}
    ts.day_opens = lambda conn, day: dict(others, UPCO=1000.0, DOWNCO=1000.0)
    # 20 of 30 other stocks up at every signal minute
    ts.closes_at = lambda conn, mins: {m: {f"S{i}": (101.0 if i < 20 else 99.0) for i in range(30)} for m in mins}
    ts.industries = lambda conn: {"UPCO": "Metals", "S1": "Metals", "S2": "Metals", "S25": "Metals"}
    ts.db.option_day = lambda conn, day, sym, exp, typ: ({1000.0: OPTION}, {})


stub()
rows, skipped, total = ts.run(object(), MDB, DAY, DAY, log=lambda *_: None)
by = {r["id"]: r for r in rows}
up, dn = by["t1"], by["t2"]

check("both measured", (total, len(rows), dict(skipped)), (2, 2, {}))
check("long status", up["status"], "ok")
check("long group", up["group"], "missed-runner")
check("long trend day", (up["trendDay"], up["strongTrendDay"]), (True, True))
check("short group", dn["group"], "stop-right")
check("short not trend", dn["trendDay"], False)
check("long gap 0", up["pre_gapPct"], 0.0)
# 09:15..09:39 today at 3000/min vs 1000/min earlier -> 3x
check("rvol to entry", up["pre_rvolToEntry"], 3.0)
check("rvol first15 not yet (entry 09:40 is after 09:30)", up["pre_rvolFirst15"], 3.0)
check("long above vwap (rising morning)", up["pre_aboveVwap"], True)
check("breadth for long = % up", up["pre_breadthOurWayPct"], 66.7)
check("breadth for short = % down", dn["pre_breadthOurWayPct"], 33.3)
check("sector peers (S1, S2 up, S25 down)", up["pre_sectorPeers"], 3)
check("reclaim after exit found", up["post_reclaimEntryAt"] is not None, True)
check("continuation after exit positive", up["post_contFromExitPct"] > 3, True)
check("short closed on wrong side", dn["post_closeFromEntryAdr"] < 0, True)
check("option eod present", up["post_optionEod"], round(20.0 + 359 * 0.05, 2))
check("missed rupees = (eod - exit) * qty", up["post_missedRs"], round((20.0 + 359 * 0.05 - 14.5) * 100))
check("hold minutes", up["holdMin"], 30)
check("atr present", up["pre_atr5"] is not None and up["pre_atr5"] > 0, True)
check("nifty move signed (rising -> + for long, - for short)",
      (up["pre_niftyMovePct"] > 0, dn["pre_niftyMovePct"] < 0), (True, True))

# no look-ahead: change every bar from the entry minute on, the pre_* columns stay
before = {k: v for k, v in up.items() if k.startswith("pre_")}
BARS["UPCO"][DAY] = [b if b["at"] < at(DAY, 9, 40) else dict(b, close=b["close"] * 2, high=b["high"] * 2,
                                                                  low=b["low"] * 0.5, volume=99999)
                     for b in BARS["UPCO"][DAY]]
rows2, _, _ = ts.run(object(), MDB, DAY, DAY, log=lambda *_: None)
after = {k: v for k, v in next(r for r in rows2 if r["id"] == "t1").items() if k.startswith("pre_")}
check("pre_* unchanged by bars at/after entry", after, before)

text = ts.report(rows, skipped, total, DAY, DAY)
check("report lists the missed runner", "UPCO" in text.split("MISSED RUNNERS")[1].split("AT ENTRY")[0], True)
check("report has groups", "missed-runner" in text and "stop-right" in text, True)

with tempfile.TemporaryDirectory() as tmp:
    ts.LOGS = Path(tmp)
    folder = ts.save(rows, text, DAY, DAY, MDB)
    check("csv written", (folder / "trades.csv").exists() and (folder / "report.txt").exists(), True)
    check("csv rows", len((folder / "trades.csv").read_text(encoding="utf-8").strip().splitlines()), 3)
    check("mongo doc saved", [d["_id"] for d in MDB[ts.COLLECTION].docs], [f"{DAY}_{DAY}"])

print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL", f)
sys.exit(1 if failed else 0)
