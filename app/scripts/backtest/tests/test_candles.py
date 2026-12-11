"""Trade candles (backtest/candles.py) on the stand-in archive and a stand-in Mongo.

  - only the stocks the desk traded that day, each with its whole 1-minute day: OHLC, volume, and
    the 21 EMA / 5-min ATR at each minute
  - each trade's own option contract, minute by minute
  - saved in trade_candles, one document per day, replaced on a re-run
  - no archive data for the day: saved with that status

    py -3.12 tests/test_candles.py
"""
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fake_archive import FakeArchive, Stock, at
from backtest import candles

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
        return Cursor([d for d in self.docs if all(d.get(k) == v for k, v in query.items())])

    def replace_one(self, flt, doc, upsert=False):
        self.docs = [d for d in self.docs if d.get("_id") != flt["_id"]] + [doc]


class Cursor(list):
    def sort(self, key, direction):
        return Cursor(sorted(self, key=lambda d: d.get(key)))


def chain_dict():
    return {float(k): (1000.0, 100.0) if k == 1020 else (100.0, 1000.0) if k == 980 else (500.0, 500.0)
            for k in range(900, 1121, 10)}


PRICES = {at(DAY, 9, m): 1000.0 + m for m in range(15, 60)}
WICKS = {at(DAY, 9, 20): (1025.0, 1015.0)}
PREM = {at(DAY, 9, m): (25.0, 26.0, 24.0, 25.5) for m in range(15, 60)}


def stock(symbol, prices):
    return Stock(symbol=symbol, ohlc=(1030.0, 970.0, 1000.0), chain=chain_dict(), prices=prices, seed=1000.0,
                 atm=1020.0, premium=PREM, history=((1010.0, 990.0, 1000.0),) * 14, seed_range=6.0,
                 skew_per_strike=0.0, wicks=WICKS)


archive = FakeArchive(DAY, [stock("M&M", PRICES), stock("OTHER", PRICES)])
trade = {"_id": "t1", "tradingDate": DAY.isoformat(), "symbol": "M&M", "openedAt": "a",
         "instrument": {"tradingsymbol": "M&M26OCT1020CE", "strike": 1020, "type": "CE",
                        "expiry": archive.expiry.isoformat()}}
mdb = {"strategy_trades": Coll([trade]), "paper_shadows": Coll([]), "live_orders": Coll([]),
       candles.COLLECTION: Coll()}

doc = candles.run(archive, mdb, DAY)
check("done, only the desk's stock (a symbol with & in it)", (doc["status"], doc["symbols"], doc["trades"]),
      ("done", ["M&M"], ["t1"]))
bars = doc["spot"][0]["bars"]
check("its whole day, minute by minute", (doc["spot"][0]["symbol"], len(bars), bars[0]["t"], bars[-1]["t"]),
      ("M&M", 45, "09:15", "09:59"))
check("each minute's open, high, low, close and volume", {k: bars[5][k] for k in ("t", "o", "h", "l", "c", "v")},
      {"t": "09:20", "o": 1020.0, "h": 1025.0, "l": 1015.0, "c": 1020.0, "v": 10000})
check("the EMA and the ATR at each minute", (bars[0]["ema"] is not None, bars[0]["atr"] is not None), (True, True))
check("the EMA moves only once a 5-min bar has closed: same 09:15-09:19, new at 09:20",
      (bars[0]["ema"] == bars[4]["ema"], bars[4]["ema"] == bars[5]["ema"]), (True, False))
opt = doc["options"][0]
check("the trade's own option contract", (opt["tradeId"], opt["contract"], len(opt["bars"])),
      ("t1", "M&M26OCT1020CE", 45))
check("its minutes", {k: opt["bars"][0][k] for k in ("t", "o", "h", "l", "c")},
      {"t": "09:15", "o": 25.0, "h": 26.0, "l": 24.0, "c": 25.5})
check("saved in trade_candles", [d["_id"] for d in mdb[candles.COLLECTION].docs], [DAY.isoformat()])
candles.run(archive, mdb, DAY)
check("a re-run replaces the day's document", len(mdb[candles.COLLECTION].docs), 1)
check("the summary prints", any("M&M26OCT1020CE" in line for line in candles.summary_lines(doc)), True)

empty = FakeArchive(DAY, [stock("M&M", {})])
doc = candles.run(empty, mdb, DAY)
check("no minutes for the day: saved as such", (doc["status"], "spot" in doc), ("no archive data for the day yet", False))
doc = candles.run(archive, {**mdb, "strategy_trades": Coll([])}, DAY)
check("no desk trades: nothing to fetch", doc["status"], "the desk traded nothing that day")

print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL  " + f)
sys.exit(1 if failed else 0)
