"""The Trade analytics engine (backtest/analysis.py), on the desk's own A.

The frozen copy A/B/C-U14 it was first built on was removed on 2026-12-13 (Gaurav); the desk's
plain A / B / C carry the same rule and are matched against the desk's paper trades of their version.

  - one session through the engine: the card's MFE / MAE / giveback, the exit replayed where the
    run put it, a take-profit / stop / break-even / rung change replayed, the summary, compliance,
    Monte Carlo, the market labels and the desk match
  - W5 exit shapes on hand-made option minutes (target, stop, stop before target in one minute, the
    W2 / W3 steps, the flatten) and their table; the A/C filters (NIFTY's clock, room to the next
    pivot, way 1 / 2, unknowns) and every combination's table

    py -3.12 tests/test_analysis.py
"""
import bisect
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

from fake_archive import FakeArchive, Result, Stock, at
from settings import GATE_FLOORS
from backtest import analysis, costs, results
from backtest import strategies as S
from backtest.levels import fib_pivots
from backtest.position import Position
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
# NIFTY's 5-minute clock for the A/C filters: the fake archive holds no NIFTY minutes. Closed above its EMA.
real_nifty_marks = analysis.nifty_marks
analysis.nifty_marks = lambda conn, day, prev: ([at(DAY, 9, 15)], [(None, None), (25100.0, 25000.0)])
old = dict(docs[0], trigger={k: v for k, v in docs[0]["trigger"].items() if k != "spread"})
try:
    analysis.analyse(None, dict(mdb, backtest_trades=Coll([old])), run)
    check("a run made before stored spreads is refused", "analysed", "refused")
except ValueError:
    check("a run made before stored spreads is refused", "refused", "refused")
res = analysis.analyse(FakeArchive(DAY, [stock]), mdb, run)
analysis.nifty_marks = real_nifty_marks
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

# ---------------- W5: exit shapes ----------------
# The session's trade: bought at 25 with a 4.00 stop (Rs 1,000 at 250), so T2 / W2 sit at 33 and T3 / W3 at
# 37 - never reached (best 30.5). Without the ladder every shape holds to the stop at 21, hit at 20.
xs = res["exitShapes"]
check("W5: 5 shapes in order", [s["shape"] for s in xs["shapes"]], ["now", "T2", "T3", "W2", "W3"])
check("W5: now = the run's result", xs["shapes"][0]["full"]["all"]["net"], round(c["net"]))
check("W5: T2 / T3 / W2 / W3 all out on the stop, below now",
      len({s["full"]["all"]["net"] for s in xs["shapes"][1:]}) == 1 and xs["shapes"][1]["full"]["all"]["net"] < now_net,
      True)
check("W5: same split as the grid", xs["checkFrom"], g["checkFrom"])

EXP = DAY + dt.timedelta(days=13)
RISK_A = S.risk_of(S.STRATEGIES["breakout-retrace-21ema"], "A")      # break-even at 1.5u, ladder 2 / 2 / 1
SESSION = [at(DAY, 10, 1) + dt.timedelta(minutes=k) for k in range(329)]   # 10:01 .. 15:29


def shape_exit(shape, path, late=None):
    """A call bought at 20 at 10:00, stop 16 (own R = 4), ladder unit 2 (Rs 200 at 100) - so T2 / W2 sit
    at 28 and T3 / W3 at 32, the desk ladder's first rung at 24 and its break-even at 23. `path`: the
    option's (open, high, low, close) a minute from 10:01, then flat on its last close; `late`
    {minute: bar} on top. Returns (exit price, minute, reason)."""
    pos = Position(symbol="X", setup="A", trading_date=DAY.isoformat(), strategy_id="breakout-retrace-21ema",
                   strategy_version=14, option_type="CE", expiry=EXP, strike=1000.0, qty=100, entry=20.0,
                   entry_at=at(DAY, 10, 0), risk_per_unit=4.0, risk_capped=False, stop=16.0, target=24.0,
                   ladder_unit=2.0)
    bars = {m: dict(zip(("open", "high", "low", "close"), path[k] if k < len(path) else (path[-1][3],) * 4))
            for k, m in enumerate(SESSION)}
    bars.update({m: dict(zip(("open", "high", "low", "close"), b)) for m, b in (late or {}).items()})
    done = analysis.simulate(pos, dict(RISK_A, rupeesPerTrade=200), dict(analysis.SHAPES)[shape], {1000.0: bars},
                             {m: (990.0, 1010.0) for m in SESSION}, SESSION, dt.time(15, 15))
    return done.exit_price, done.exit_at.strftime("%H:%M"), done.exit_reason


RUN_UP = [(20, 28.2, 19.8, 28), (28, 28, 23, 23), (23, 33, 23, 33), (33, 36.5, 33, 36), (36, 36, 31, 31)]
check("W5 T2: out at the +2R target", shape_exit("T2", RUN_UP), (28.0, "10:01", "target"))
check("W5 T3: out at the +3R target, filled at it when the minute opened under it", shape_exit("T3", RUN_UP),
      (32.0, "10:03", "target"))
check("W5 W2: +2R puts the stop at +1R (24), hit the next minute", shape_exit("W2", RUN_UP), (24.0, "10:02", "trail-stop"))
check("W5 W3: +3R -> stop +2R, +4R -> stop +3R (32), hit at 10:05", shape_exit("W3", RUN_UP), (32.0, "10:05", "trail-stop"))
check("W5 T2: a minute that opens over the target fills at the open",
      shape_exit("T2", [(29, 29.5, 28.6, 29)]), (29.0, "10:01", "target"))
SHY = [(20, 27.9, 19.8, 27), (27, 27, 15, 15)]                    # +1.98R, then down through the stop
check("W5 W2: nothing moves under +2R - no break-even - out on the original stop", shape_exit("W2", SHY),
      (16.0, "10:02", "stop"))
check("W5 W3 / T2 on the same: the stop", (shape_exit("W3", SHY)[0], shape_exit("T2", SHY)), (16.0, (16.0, "10:02", "stop")))
check("W5 now on the same: the desk ladder (Rs 200 rungs) had locked +2u", shape_exit("now", SHY), (24.0, "10:02", "trail-stop"))
BOTH = [(20, 28.5, 15.5, 22)]                                      # stop and +2R in one minute
check("W5: stop and target in one minute = the stop", (shape_exit("T2", BOTH), shape_exit("W2", BOTH)),
      ((16.0, "10:01", "stop"),) * 2)
late = {m: (23, 40, 23, 40) for m in SESSION if m.time() >= dt.time(15, 15)}
check("W5: never reached -> the 15:15 flatten at the last price, the 15:15 spike unseen",
      [shape_exit(s, [(20, 27, 19, 23)], late) for s in ("T2", "T3", "W2", "W3")], [(23.0, "15:14", "eod-flatten")] * 4)

# exit_shapes() on its own: 60 days, one A and one B a day -> 40 pick trades a leg.
SHAPE_NET = {"A": lambda pick: [-100, 200 if pick else -300, -200, 100, -10],
             "B": lambda pick: [-100, -50, -200, 300, 250]}
shape_rows = [(leg, d, [(n, i) for n in SHAPE_NET[leg](i < 40)]) for i, d in enumerate(days) for leg in ("A", "B")]
es = analysis.exit_shapes(shape_rows, ["A", "B"])
check("W5 table: split at 2/3 of the days", es["checkFrom"], days[40])
check("W5 table: best on the pick part - A: T2, B: W2, all: W2 ((100 + 300) / 2)",
      [es["shapes"][es["best"][leg]]["shape"] for leg in ("A", "B", "all")], ["T2", "W2", "W2"])
check("W5 table: A's T2 then fails on the check part",
      (es["shapes"][1]["pick"]["A"]["expectancy"], es["shapes"][1]["check"]["A"]["expectancy"]), (200, -300))
check("W5 table: per leg stats carry PF, average win / loss and the drawdown",
      {k: es["shapes"][4]["full"]["B"][k] for k in ("trades", "winPct", "pf", "avgWin", "avgLoss", "maxDD")},
      {"trades": 60, "winPct": 100.0, "pf": None, "avgWin": 250, "avgLoss": None, "maxDD": 0})
check("W5 table: under 30 pick trades a leg is not picked",
      analysis.exit_shapes(shape_rows[:60], ["A", "B"])["best"], {"all": 3, "A": None, "B": None})
check("W5 table: no rows -> none", analysis.exit_shapes([], []), None)

# ---------------- F: the A/C filters ----------------
af = res["acFilters"]
trig = docs[0]["trigger"]
room = (1000 + 0.618 * 60 - trig["spot"]) / trig["atrStop"]["atr"]  # next pivot over 1,025: R2 1,037.08
check("F: the session's A is way 1, entered at 1,025", (trig["retracement"]["path"], trig["spot"]), ("re-break", 1025.0))
check("F: nothing unknown for it", af["unknown"], {"niftyAgrees": 0, "roomToRun": 0, "way1Only": 0})
check("F: 8 rows - no filter, then every combination", [x["filters"] for x in af["combos"]],
      [[], ["niftyAgrees"], ["roomToRun"], ["way1Only"], ["niftyAgrees", "roomToRun"], ["niftyAgrees", "way1Only"],
       ["roomToRun", "way1Only"], ["niftyAgrees", "roomToRun", "way1Only"]])
check("F: kept by NIFTY (closed over its EMA) and way 1; F2 by its room",
      [x["full"]["all"]["trades"] for x in af["combos"]],
      [1, 1, int(room >= 2), 1, int(room >= 2), 1, int(room >= 2), int(room >= 2)])
check("F: its room bucket", [x["bucket"] for x in af["room"] if x["full"]["all"]["trades"]], [analysis.room_bucket(room)])
check("F: only leg A in the table", af["legs"], ["A"])

# room_to_run / room_bucket: ALPHA's pivots from (1030, 970, 1000) - P 1000, R1 1022.92, R2 1037.08, R3 1060.
PIV = fib_pivots(1030.0, 970.0, 1000.0)
check("F2: 0.5 ATR under R3 -> <1", analysis.room_bucket(analysis.room_to_run(PIV, 1059.5, 1, True)), "<1")
check("F2: exactly 1 ATR -> 1-2", analysis.room_bucket(analysis.room_to_run(PIV, 1059.0, 1, True)), "1-2")
check("F2: R1 21.92 over 1,001 in ATR 10 / 6 / 5 -> 2-3 / 3-4 / 4+",
      [analysis.room_bucket(analysis.room_to_run(PIV, 1001.0, a, True)) for a in (10, 6, 5)], ["2-3", "3-4", "4+"])
check("F2: a long over R3 / a short under S3 has unlimited room",
      (analysis.room_to_run(PIV, 1065.0, 5, True), analysis.room_bucket(analysis.room_to_run(PIV, 939.0, 5, False))),
      (float("inf"), "no level beyond"))
check("F2: a short reads the pivot under it - S1 977.08 from 999 in ATR 10",
      round(analysis.room_to_run(PIV, 999.0, 10, False), 3), round((999 - (1000 - 0.382 * 60)) / 10, 3))
check("F2: no ATR / no pivots -> unknown",
      (analysis.room_to_run(PIV, 1001.0, None, True), analysis.room_to_run(None, 1001.0, 5, True), analysis.room_bucket(None)),
      (None, None, None))


class FilterConn:
    """NIFTY's 1-minute closes and the stocks' previous sessions - the queries the filters make."""

    def __init__(self, closes, ohlc):
        self.closes, self.ohlc = closes, ohlc

    def execute(self, sql, params=()):
        q = " ".join(sql.split())
        if "FROM trading_calendar" in q:
            return Result([(params[0] - dt.timedelta(days=1),)])
        if "FROM corporate_actions" in q:
            return Result([])
        if "FROM cm_bhavcopy" in q:
            return Result([(s, *(round(v * 100) for v in hlc)) for s, hlc in self.ohlc.items() if s in params[1]])
        if "FROM spot_1min" in q:
            symbol, lo, hi = params
            return Result([(t, round(p * 100)) for t, p in sorted(self.closes.items()) if lo <= t < hi])
        raise AssertionError("unexpected query: " + q[:140])


# Three seed sessions flat at 25,000 (EMA 25,000), then DAY: 25,100 for 09:15-09:19, 24,900 for 09:20-09:24.
closes = {at(DAY - dt.timedelta(days=b), 9, 15) + dt.timedelta(minutes=m): 25000.0 for b in (1, 2, 3) for m in range(200)}
closes.update({at(DAY, 9, 15 + m): 25100.0 if m < 5 else 24900.0 if m < 10 else 25000.0 for m in range(15)})
conn = FilterConn(closes, {"ALPHA": (1030.0, 970.0, 1000.0)})
minutes, marks = analysis.nifty_marks(conn, DAY, DAY - dt.timedelta(days=1))
ema1 = 25000 + 100 * 2 / 22
ema2 = ema1 + (24900 - ema1) * 2 / 22


def mark(h, m):
    close, ema = marks[bisect.bisect_right(minutes, at(DAY, h, m))]
    return close, round(ema, 4)


check("F1 clock: seeded from the last 84 five-minute closes", mark(9, 17), (25000.0, 25000.0))
check("F1 clock: 09:19 is the 09:15 candle's last minute - not closed until 09:20 (the runner's way)",
      mark(9, 19), (25000.0, 25000.0))
check("F1 clock: at 09:20 the 09:15 candle (25,100) has closed", mark(9, 20), (25100.0, round(ema1, 4)))
check("F1 clock: at 09:25 the 09:20 candle (24,900)", mark(9, 25), (24900.0, round(ema2, 4)))
check("F1 clock: no NIFTY minutes that day -> nothing", analysis.nifty_marks(conn, DAY + dt.timedelta(days=1), DAY), ([], []))


def ftrade(day, leg, h, m, spot, atr, path):
    trigger = {"spot": spot, **({"atrStop": {"atr": atr}} if atr else {}),
               **({"retracement": {"path": path}} if path else {})}
    return ({"symbol": "ALPHA", "trigger": trigger, "buy": {"at": int(at(day, h, m).timestamp() * 1000)}},
            {"leg": leg, "day": day.isoformat(), "side": "SHORT" if leg == "C" else "LONG"})


DAY2 = DAY + dt.timedelta(days=1)                                 # no NIFTY minutes
pairs = [ftrade(DAY, "A", 9, 20, 1025.0, 5, "re-break"),           # R2 12.08 over: 2.4 ATR
         ftrade(DAY, "C", 9, 25, 975.0, 10, "ema-close"),          # S2 12.08 under: 1.2 ATR
         ftrade(DAY, "A", 9, 19, 1065.0, 5, "re-break"),           # over R3; NIFTY on its EMA
         ftrade(DAY, "B", 9, 20, 1025.0, 5, None),                 # B: not filtered
         ftrade(DAY2, "A", 9, 20, 1025.0, None, None)]             # nothing known
fm = analysis.filter_marks(conn, [p[0] for p in pairs], [p[1] for p in pairs])
check("F: A over NIFTY's EMA, 2.4 ATR of room, way 1", fm[0],
      {"niftyAgrees": True, "roomToRun": True, "way1Only": True, "room": "2-3"})
check("F: C under NIFTY's EMA, 1.2 ATR of room, way 2", fm[1],
      {"niftyAgrees": True, "roomToRun": False, "way1Only": False, "room": "1-2"})
check("F: NIFTY exactly on its EMA = dropped; no pivot over = room enough", fm[2],
      {"niftyAgrees": False, "roomToRun": True, "way1Only": True, "room": "no level beyond"})
check("F: B is not filtered", 3 in fm, False)
check("F: no NIFTY minutes / no ATR / no path -> unknown", fm[4],
      {"niftyAgrees": None, "roomToRun": None, "way1Only": None, "room": None})

# ac_filters() on its own: 60 days, 2 A + 2 C a day (80 pick trades a leg). Slot 0 has NIFTY agreeing
# (+300), slot 1 not (-200); room on even days only (-50 off on odd days); way 1 = A's slot 1 only.
# A's slot 0 on the last day: NIFTY unknown.
fcards, frows, fmarks = [], [], {}
for k, d in enumerate(days):
    for leg in ("A", "C"):
        for slot in (0, 1):
            agrees = None if (k, leg, slot) == (59, "A", 0) else slot == 0
            fmarks[len(fcards)] = {"niftyAgrees": agrees, "roomToRun": k % 2 == 0, "way1Only": leg == "A" and slot == 1,
                                   "room": "2-3" if k % 2 == 0 else "1-2"}
            frows.append(((300 if agrees else -200) - (0 if k % 2 == 0 else 50), k))
            fcards.append({"leg": leg, "day": d})
ft = analysis.ac_filters(fcards, frows, fmarks)
combo = {tuple(x["filters"]): x for x in ft["combos"]}
check("F table: no filter keeps all 240", combo[()]["full"]["all"]["trades"], 240)
check("F table: NIFTY keeps slot 0 less the unknown (A 59, C 60)",
      (combo[("niftyAgrees",)]["full"]["A"]["trades"], combo[("niftyAgrees",)]["full"]["C"]["trades"]), (59, 60))
check("F table: unknowns counted", ft["unknown"], {"niftyAgrees": 1, "roomToRun": 0, "way1Only": 0})
check("F table: NIFTY + room on the pick part: 20 A + 20 C at +300",
      (combo[("niftyAgrees", "roomToRun")]["pick"]["all"]["trades"], combo[("niftyAgrees", "roomToRun")]["pick"]["all"]["expectancy"]),
      (40, 300))
check("F table: way 1 + NIFTY never meet on A, C has no way 1",
      (combo[("niftyAgrees", "way1Only")]["full"]["all"]["trades"], combo[("way1Only",)]["full"]["C"]["trades"]), (0, 0))
check("F table: best per leg - A / C: NIFTY alone (NIFTY + room has 20 pick trades a leg); A+C: NIFTY + room",
      {leg: ft["combos"][i]["filters"] for leg, i in ft["best"].items()},
      {"all": ["niftyAgrees", "roomToRun"], "A": ["niftyAgrees"], "C": ["niftyAgrees"]})
check("F table: the pick's check figures - NIFTY + room on the last 1/3", combo[("niftyAgrees", "roomToRun")]["check"]["all"]["expectancy"], 300)
check("F table: split at 2/3 of the days", ft["checkFrom"], days[40])
check("F table: room buckets", {x["bucket"]: x["full"]["all"]["trades"] for x in ft["room"]},
      {"<1": 0, "1-2": 120, "2-3": 120, "3-4": 0, "4+": 0, "no level beyond": 0})
check("F table: no A or C trades -> none", analysis.ac_filters([], [], {}), None)

print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL  " + f)
sys.exit(1 if failed else 0)
