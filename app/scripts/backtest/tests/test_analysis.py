"""The Trade analytics engine (backtest/analysis.py), on the desk's own A.

The frozen copy A/B/C-U14 it was first built on was removed on 2026-12-13 (Gaurav); the desk's
plain A / B / C carry the same rule and are matched against the desk's paper trades of their version.

  - one session through the engine: the card's MFE / MAE / giveback, the exit replayed where the
    run put it, a take-profit / stop / break-even / rung change replayed, the summary, compliance,
    Monte Carlo, the market labels and the desk match

    py -3.12 tests/test_analysis.py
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
        stub.MongoClient = stub.UpdateOne = object
        stub.ReturnDocument = types.SimpleNamespace(AFTER=True)
        sys.modules["pymongo"] = stub

from fake_archive import FakeArchive, Stock, at
from settings import GATE_FLOORS
from backtest import analysis, costs, results
from backtest import strategies as S
from backtest.runner import replay_session
from backtest.strategies import selection

DAY = dt.date(2026, 10, 15)
passed, failed = 0, []


def check(name, got, want):
    global passed
    if got == want:
        passed += 1
    else:
        failed.append(f"{name}\n      got  {got}\n      want {want}")


# ---------------- one session ----------------
def chain_dict():
    return {float(k): (1000.0, 100.0) if k == 1020 else (100.0, 1000.0) if k == 980 else (500.0, 500.0)
            for k in range(900, 1121, 10)}


def prices(spec):
    return {at(DAY, h, m): float(p) for h, a, b, p in spec for m in range(a, b + 1)}


# A, way 1: break 1,022.92, back through the EMA, re-break at 09:40 (test_atr600u.py's WAY1).
SPOT = [(9, 15, 19, 1000), (9, 20, 24, 1024), (9, 25, 39, 1000), (9, 40, 59, 1025)] + \
       [(h, 0, 59, 1025) for h in (10, 11, 12, 13, 14)] + [(15, 0, 30, 1025)]


def premium():
    out = {}
    for h in range(9, 16):
        for m in range(60):
            if (h == 9 and m < 15) or (h == 15 and m > 30):
                continue
            t = at(DAY, h, m)
            if t <= at(DAY, 9, 50):
                p = 25.0
            elif t <= at(DAY, 10, 10):
                p = 30.5                      # up 5.5 points: 1,375 at 250 = 1.375R of the Rs 1,000 stop
            elif t <= at(DAY, 10, 20):
                p = 26.5                      # under the +1u lock at 27.40: out on the trailing stop
            else:
                p = 20.0
            out[t] = (p, p, p, p)
    return out


stock = Stock(symbol="ALPHA", ohlc=(1030.0, 970.0, 1000.0), chain=chain_dict(), prices=prices(SPOT), seed=1000.0,
              atm=1020.0, premium=premium(), history=((1010.0, 990.0, 1000.0),) * 14, seed_range=6.0,
              skew_per_strike=0.0, lot=250)


def replay(setups):
    ids, chosen = selection(setups)
    out, _ = replay_session(FakeArchive(DAY, [stock]), DAY, [S.STRATEGIES[s] for s in ids], GATE_FLOORS,
                            setups=chosen)
    return out


costs.configure(1)
try:
    positions = replay(["A"])
finally:
    costs.configure(0)
check("one trade, out on the trailing stop", [(p.setup, p.exit_reason) for p in positions], [("A", "trail-stop")])
docs = [results.trade_document(p, "run1") for p in positions]
check("the stored trade keeps the spread it paid", docs[0]["trigger"]["spread"]["ticks"], 1)


class Coll:
    def __init__(self, docs):
        self.docs = docs

    def find(self, query=None, projection=None):
        def ok(doc):
            for key, want in (query or {}).items():
                got = doc.get(key)
                if isinstance(want, dict):
                    if "$in" in want and got not in want["$in"]:
                        return False
                    if "$gte" in want and not got >= want["$gte"]:
                        return False
                    if "$lte" in want and not got <= want["$lte"]:
                        return False
                elif got != want:
                    return False
            return True
        return Cursor([d for d in self.docs if ok(d)])


class Cursor(list):
    def sort(self, key, direction):
        return Cursor(sorted(self, key=lambda d: d[key], reverse=direction < 0))


desk_trade = dict(docs[0], _id="desk1", strategyId="breakout-retrace-21ema", strategyVersion=14, setup="A",
                  buy={"price": docs[0]["buy"]["price"] + 0.2, "at": docs[0]["buy"]["at"]}, profit=500.0)
mdb = {"backtest_trades": Coll(docs), "strategy_trades": Coll([desk_trade]),
       "live_orders": Coll([{"tradeId": "desk1", "entry": {"status": "filled"}, "profit": 420.0}])}
run = {"_id": "run1", "from": DAY.isoformat(), "to": DAY.isoformat(), "setups": ["A"],
       "capitalRupees": 70000, "spreadTicks": 1, "fixedCapital": True}
nifty = {DAY - dt.timedelta(days=1): (25000.0, 25100.0, 24900.0, 25000.0), DAY: (25100.0, 25300.0, 25050.0, 25280.0)}
vix = {DAY - dt.timedelta(days=1): (12.0, 12.5, 11.8, 12.0), DAY: (12.6, 13.0, 12.4, 12.8)}
vix.update({DAY - dt.timedelta(days=i): (10.0 + i % 10, 0, 0, 0) for i in range(2, 300)})
analysis.index_days = lambda conn, symbol, start, end: nifty if symbol == "NIFTY" else vix
old = dict(docs[0], trigger={k: v for k, v in docs[0]["trigger"].items() if k != "spread"})
try:
    analysis.analyse(None, dict(mdb, backtest_trades=Coll([old])), run)
    check("a run made before stored spreads is refused", "analysed", "refused")
except ValueError:
    check("a run made before stored spreads is refused", "refused", "refused")
res = analysis.analyse(FakeArchive(DAY, [stock]), mdb, run)
c = res["cards"][0]

check("B2: R on the Rs 1,000 capped ATR stop", c["r"], round(docs[0]["profit"] / 1000, 2))
check("B2: best while open +5.5 pts = 1.375R", c["mfeR"], 1.38)
check("B2: never under the entry", c["maeR"], 0.0)
check("B1: the replay lands where the run put it - no flags", c["flags"], [])
check("B1: nothing flagged in the run", (res["compliance"]["checked"], res["compliance"]["flagged"]), (1, 0))
check("B3: one trade, its net", (res["summary"]["all"]["trades"], res["summary"]["all"]["net"]), (1, round(c["net"])))
check("B3: low sample flagged", res["summary"]["all"]["lowSample"], True)
check("B4: by leg", [g["key"] for g in res["breakdowns"]["leg"]], ["A"])
check("B5: reached 1R, not 1.5R", (res["reach"]["reached"]["1"], res["reach"]["reached"]["1.5"]), (1, 0))

tables = res["whatIf"]["tables"]


def row(group, label):
    return next(r for r in tables[group] if r["label"] == label)


now_net = row("target", "none")["all"]["net"]
check("W: the 'now' rows are the run's own result", (now_net, row("stop", "1x")["all"]["net"]), (round(c["net"]),) * 2)
check("W1: a 2u take-profit (+4.8 = 29.80) beats the trail at 27.40", row("target", "2u")["all"]["net"] > now_net, True)
check("W1: 'none' is now for leg A", row("target", "none")["nowFor"], ["A"])
check("W3: break-even now at 1.5u for A", row("breakeven", "1.5u")["nowFor"], ["A"])
check("W3: a 2x rung (Rs 1,200) never locks at +5.5 - only the break-even at cost, out at 20 later",
      row("rung", "2x")["all"]["net"] < now_net, True)
check("W: every trade replayed", (res["whatIf"]["replayed"], res["whatIf"]["notReplayed"]), (1, 0))

g = res["whatIf"]["grid"]
cell = {(x["stop"], x["target"]): x for x in g["cells"]}
check("W4: 5 stops x 7 targets", (len(g["cells"]), len(analysis.GRID_CELLS)), (35, 35))
check("W4: only 1x / none is now", [k for k, x in cell.items() if x["now"]], [(1, None)])
check("W4: now = the run's result", cell[(1, None)]["full"]["all"]["net"], now_net)
check("W4: the 1x stop column = W1", cell[(1, 2)]["full"]["all"]["net"], row("target", "2u")["all"]["net"])
check("W4: the no-target row = W2", cell[(0.5, None)]["full"]["A"]["net"], row("stop", "0.5x")["A"]["net"])
check("W4: one day -> it is the check part, the pick part is empty",
      (g["checkFrom"], cell[(1, None)]["pick"]["all"]["trades"], cell[(1, None)]["check"]["all"]["trades"]),
      (DAY.isoformat(), 0, 1))
check("W4: nothing picked from an empty pick part", g["picks"]["A"], {"bestExpectancy": None, "bestAtGoal": None})

# grid() on its own: 60 days, 2 legs; the 0.5u target wins small often, the rule's own exit wins big rarely.
days = [(dt.date(2026, 1, 1) + dt.timedelta(days=i)).isoformat() for i in range(60)]


def nets(i):
    out = []
    for s, t in analysis.GRID_CELLS:
        if t == 0.5:
            net = 300 if i % 3 else -600              # 2 in 3 win: 67%, +0 a trade
        elif t is None and s == 1:
            net = 2400 if i % 4 == 0 else -600        # 1 in 4 wins: 25%, +150 a trade
        else:
            net = -100
        out.append((net, i))
    return out


rows = [("A" if i % 2 else "C", d, nets(i)) for i, d in enumerate(days)]
gg = analysis.grid(rows, ["A", "C"])
pick = gg["picks"]["all"]
check("W4: the split is at 2/3 of the days", gg["checkFrom"], days[40])
check("W4: pick + check = full", gg["cells"][0]["pick"]["all"]["trades"] + gg["cells"][0]["check"]["all"]["trades"], 60)
check("W4: best per trade on the pick part = the rule as it is",
      analysis.GRID_CELLS[pick["bestExpectancy"]], (1, None))
check("W4: no pair reaches 55% with a positive per trade (0.5u breaks even)", pick["bestAtGoal"], None)
check("W4: per leg: 20 pick trades a leg is too few to pick", gg["picks"]["A"], {"bestExpectancy": None, "bestAtGoal": None})
check("W4: no rows -> no grid", analysis.grid([], []), None)

check("A3: one trade is too few for Monte Carlo", res["monteCarlo"], None)
mc = analysis.monte_carlo([100, -50, 80, -50, -50, 120], capital=70000)
check("A3: percentiles ordered", mc["drawdown"]["p99"] <= mc["drawdown"]["p95"] <= mc["drawdown"]["p50"] <= 0, True)

labels = {k: [g["key"] for g in v] for k, v in res["market"]["groups"].items()}
check("A4: gap +0.4% up, trend day up, VIX +5% at the open",
      (labels["gap"], labels["dayType"], labels["vixChange"]), (["gap up"], ["trend up"], ["VIX up at open"]))

dm = res["deskMatch"]
check("A6: matched against the desk's v14 paper trade, and its live fill",
      (dm["totals"]["matched"], dm["totals"]["liveFilled"], dm["totals"]["livePnl"]), (1, 1, 420))
check("A6: the desk paid 0.20 more per unit", dm["days"][0]["entryGap"], 0.2)

print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL  " + f)
sys.exit(1 if failed else 0)
