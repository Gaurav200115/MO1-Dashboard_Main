"""The day check (backtest/daycheck.py) on the stand-in archive and a stand-in Mongo.

  - the stocks are the ones the desk traded that day; the rule replays only those
  - each desk trade is checked against the archive: spot, EMA, ATR at the signal minute, the
    option's real minutes at the fill, and the first minute its low reached each stop
  - the trace says what the rule saw on each stock; the document is saved in day_checks
  - no archive data for the day: saved with that status, nothing replayed

    py -3.12 tests/test_daycheck.py
"""
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fake_archive import FakeArchive, Stock, at
from settings import GATE_FLOORS
from backtest import daycheck

DAY = dt.date(2026, 10, 15)
passed, failed = 0, []


def check(name, got, want):
    global passed
    if got == want:
        passed += 1
    else:
        failed.append(f"{name}\n      got  {got}\n      want {want}")


class Coll:
    def __init__(self, docs=()):
        self.docs = list(docs)

    def find(self, query=None):
        query = query or {}
        rows = [d for d in self.docs if all(d.get(k) == v for k, v in query.items())]
        return Cursor(rows)

    def replace_one(self, flt, doc, upsert=False):
        self.docs = [d for d in self.docs if d.get("_id") != flt["_id"]] + [doc]


class Cursor(list):
    def sort(self, key, direction):
        return Cursor(sorted(self, key=lambda d: d.get(key)))


def chain_dict():
    return {float(k): (1000.0, 100.0) if k == 1020 else (100.0, 1000.0) if k == 980 else (500.0, 500.0)
            for k in range(900, 1121, 10)}


def prices(spec):
    out = {}
    for h, first, last, price in spec:
        for m in range(first, last + 1):
            out[at(DAY, h, m)] = float(price)
    return out


PREM = {at(DAY, h, m): (25.0, 26.0, 24.0, 25.0) for h in (9, 10, 11, 12, 13) for m in range(60)
        if not (h == 9 and m < 15)}
WAY1 = [(9, 15, 19, 1000), (9, 20, 24, 1024), (9, 25, 39, 1000), (9, 40, 59, 1025)]
ALPHA = Stock(symbol="ALPHA", ohlc=(1030.0, 970.0, 1000.0), chain=chain_dict(), prices=prices(WAY1), seed=1000.0,
              atm=1020.0, premium=PREM, history=((1010.0, 990.0, 1000.0),) * 14, seed_range=6.0,
              skew_per_strike=0.0)
OTHER = Stock(symbol="OTHER", ohlc=(1030.0, 970.0, 1000.0), chain=chain_dict(), prices=prices(WAY1), seed=1000.0,
              atm=1020.0, premium=PREM, history=((1010.0, 990.0, 1000.0),) * 14, seed_range=6.0,
              skew_per_strike=0.0)
archive = FakeArchive(DAY, [ALPHA, OTHER])


def ms(h, m, s=0):
    return int(dt.datetime.combine(DAY, dt.time(h, m, s), tzinfo=daycheck.IST).timestamp() * 1000)


trade = {"_id": "t1", "tradingDate": DAY.isoformat(), "symbol": "ALPHA", "setup": "A", "side": "LONG", "qty": 250,
         "instrument": {"tradingsymbol": "ALPHA26OCT1020CE", "strike": 1020, "type": "CE",
                        "expiry": archive.expiry.isoformat(), "lotSize": 250},
         "buy": {"price": 25.1, "at": ms(9, 41, 0)}, "sell": {"price": 23.9, "at": ms(9, 50, 5), "reason": "stop"},
         "stop": 24.0, "riskPerUnit": 1.1, "profit": -300.0, "openedAt": "a",
         "trigger": {"spot": 1025.0, "ema": 1001.0, "level": {"pivot": "R1", "value": 1022.92}}}
shadow = {"tradeId": "t1", "tradingDate": DAY.isoformat(), "atr": 6.0, "stopPoints": 2.0, "profit": -500.0,
          "exit": {"price": 23.1, "reason": "stop"}}
mdb = {"strategy_trades": Coll([trade]), "paper_shadows": Coll([shadow]), "live_orders": Coll([]),
       daycheck.COLLECTION: Coll()}

doc = daycheck.run(archive, mdb, DAY, floors=GATE_FLOORS)
check("status done; only the desk's stock", (doc["status"], doc["symbols"]), ("done", ["ALPHA"]))
check("desk headline", (doc["desk"]["trades"], doc["desk"]["net"], doc["desk"]["shadowNet"]), (1, -300.0, -500.0))
c = doc["deskChecks"][0]
check("the signal minute is the minute before the fill", (c["signalMinute"], c["filledAt"], c["exitAt"]),
      ("09:40", "09:41", "09:50"))
check("archive spot at the signal minute; desk spot beside it", (c["archive"]["spotClose"], c["desk"]["spot"]),
      (1025.0, 1025.0))
check("archive EMA and ATR present", (c["archive"]["ema"] is not None, c["archive"]["atr"] is not None), (True, True))
check("archive major resistance = R1 1,022.92", c["archive"]["majorLevel"], {"pivot": "R1", "value": 1022.92})
o = c["archiveOption"]
check("the option's real minute at the fill", o["fillMinute"]["open"], 25.0)
check("the archive's low (24) reached the desk stop (24.0) at the fill minute; the shadow stop (23.1) never",
      (o["stopHits"]["deskStop"]["firstMinute"], o["stopHits"]["shadowStop"]["firstMinute"]), ("09:41", None))
rule = doc["rule"]
check("ATR600U replayed on ALPHA only (OTHER moved the same, not the desk's)",
      sorted({r["symbol"] for r in rule["trades"]}), ["ALPHA"])
check("its trade: A re-break at 09:40", [(r["setup"], r["path"], r["entryAt"]) for r in rule["trades"]],
      [("A-ATR600U", "re-break", "09:40")])
r = rule["trades"][0]
check("its stop: capped at Rs 1,000 on lot 250 = 4.00 points", (r["capped"], r["slPoints"], r["slRupees"]),
      (True, 4.0, 1000.0))
check("net = gross - charges", round(rule["gross"] - rule["charges"], 2), rule["net"])
ev = doc["trace"]["ALPHA"]["events"]
check("the trace ends A on the signal", [e for e in ev if e.get("signal")][0]["at"], "09:40")
check("the trace names the levels", doc["trace"]["ALPHA"]["resistance"], {"pivot": "R1", "value": 1022.92})
check("saved in day_checks", [d["_id"] for d in mdb[daycheck.COLLECTION].docs], [DAY.isoformat()])
check("the summary prints", any("A-ATR600U" in line for line in daycheck.summary_lines(doc)), True)

# no archive data for the day
empty = FakeArchive(DAY, [Stock(symbol="ALPHA", ohlc=(1030.0, 970.0, 1000.0), chain=chain_dict(), prices={},
                                seed=1000.0, atm=1020.0, premium=PREM)])
doc = daycheck.run(empty, mdb, DAY, floors=GATE_FLOORS)
check("no minutes for the day: saved as such, nothing replayed", (doc["status"], "rule" in doc),
      ("no archive data for the day yet", False))

print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL  " + f)
sys.exit(1 if failed else 0)
