"""The quant ideas of 2026-12-25 - IDEA0, A1, A1-PB, B1, B2 (/-D1/-D3), B3, C1, C1-PUT, C1-WARN.

Everything runs through runner.run_range over a stand-in for the archive's functions, with prices whose
answers can be worked out by hand.

    py -3.12 tests/test_ideas.py
"""
import datetime as dt
import math
import re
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

from settings import GATE_FLOORS
from backtest import (charges, costs, daily_ideas as D, db as real_db, edge_test as E, hold_study, hour_swing,
                      idea_check as C, results, runner, stock_ideas as I, strategies as S, trend_study)
from backtest.levels import ConfirmedLevel, SymbolPlan
from backtest.position import Position

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
passed, failed = 0, []


def check(name, got, want):
    global passed
    if got == want:
        passed += 1
    else:
        failed.append(f"{name}\n      got  {got}\n      want {want}")


def near(name, got, want, tol=1e-6):
    check(name, got if got is None or abs(got - want) > tol else want, want)


def at(day, h, m):
    return dt.datetime.combine(day, dt.time(h, m), tzinfo=IST)


def bar(t, o, h=None, l=None, c=None):
    h, l, c = o if h is None else h, o if l is None else l, o if c is None else c
    return {"at": t, "open": o, "high": h, "low": l, "close": c, "volume": 100000}


# ---------------- the rules ----------------

desk_long, desk_short = S.BREAKOUT_RETRACE_21EMA, S.BREAKDOWN_RETRACE_21EMA
for idea in (S.IDEA_0, S.IDEA_B2, S.IDEA_B2_D1, S.IDEA_B2_D3, S.IDEA_B3, S.IDEA_C1, S.IDEA_C1_PUT, S.IDEA_C1_WARN):
    p = idea["params"]
    check(f"{idea['setups'][0]}: the signal params are the desk's long v14",
          {k: p.get(k) for k in desk_long["params"]}, desk_long["params"])
    check(f"{idea['setups'][0]}: and short v10", {k: p.get(k) for k in desk_short["params"]}, desk_short["params"])
check("sessions held, the entry day counted", [s["params"]["holdSessions"] for s in
                                              (S.IDEA_B2_D1, S.IDEA_B2, S.IDEA_B2_D3, S.IDEA_C1)], [2, 3, 4, 1])
check("each idea is a book of its own", len({S.book_of(s) for s in S.IDEAS}), len(S.IDEAS))


def refused(ids):
    try:
        S.selection(ids)
        return False
    except SystemExit:
        return True


check("one idea a run", refused(["B2", "B2-D1"]) and refused(["B2", "B"]) and refused(["A1", "B1"]), True)
check("the desk is untouched", S.check_against_registry(), [])
check("the desk's three still run together", S.selection(["A", "B", "C"])[0],
      ["breakdown-retrace-21ema", "breakout-retrace-21ema"])
check("every idea names its engine", [S.engine_of(s) for s in S.IDEAS],
      ["edge", "daily", "daily", "daily"] + ["intraday"] * 7)
check("no other rule has one, but Gamma Blast and the MTF swing their own",
      ({S.engine_of(s) for s in S.ALL_STRATEGIES if s not in S.IDEAS + S.GAMMAS + S.MTFS}, {S.engine_of(s) for s in S.GAMMAS},
       {S.engine_of(s) for s in S.MTFS}), ({None}, {"gamma"}, {"mtf"}))

# ---------------- a stock sold short ----------------


def pos(side, product, entry=1000.0, out=990.0, qty=35, **ctx):
    p = Position("X", "C1", "2026-10-12", "idea-c1-short", 1, "EQ", None, None, qty, entry,
                 at(dt.date(2026, 10, 12), 10, 0), 1.0, False, 0.0, 0.0,
                 context=dict({"cash": {"side": side, "product": product}, "idea": {}}, **ctx))
    p.exit_price, p.exit_at, p.exit_reason = out, at(dt.date(2026, 10, 12), 15, 14), "time-exit"
    return p


short = pos("SHORT", "MIS")
near("a short earns the fall", short.profit, 350.0)
near("... and pays intraday charges, STT on the sale at the entry", charges.of_position(short),
     charges.round_trip(990 * 35, 1000 * 35, charges.EQUITY_INTRADAY_RATES))
near("a long loses the same fall", pos("LONG", "CNC").profit, -350.0)
near("delivery still pays delivery charges", charges.of_position(pos("LONG", "CNC")),
     charges.round_trip(1000 * 35, 990 * 35, charges.EQUITY_DELIVERY_RATES))
costs.configure(1)
p = pos("SHORT", "MIS")
got = costs.on_close(p, 990.0)
check("the spread costs a short both ways: sold lower, bought back higher", (p.entry, got), (999.95, 990.05))
costs.configure(0)
TS = (Path(__file__).resolve().parents[3] / "src" / "lib" / "strategy" / "charges.ts").read_text(encoding="utf-8")
block = TS[TS.index("BACKTEST_EQUITY_INTRADAY_RATES = {"):]
check("the intraday rates match charges.ts",
      {k: float(v) for k, v in re.findall(r"(\w+):\s*([\d.]+)", block[:block.index("} as const")])},
      {k: float(v) for k, v in charges.EQUITY_INTRADAY_RATES.items()})

# ---------------- the marks ----------------

r = C.costed(pos("LONG", "CNC", 1000.0, 1012.0))
near("the report's B2 example: Rs 420 gross", r["gross"], 420.0)
near("delivery: DP 23.60 + slippage 0.05% a side", r["dp"] + r["slip"], 23.6 + (35000 + 35420) * 0.0005)
near("net", r["net"], 420 - charges.round_trip(35000, 35420, charges.EQUITY_DELIVERY_RATES) - 23.6 - 35.21)
near("a spread already in the run is not counted twice",
     C.costed(pos("LONG", "CNC", 1000.05, 1011.95, spread={"entryLast": 1000.0, "exitLast": 1012.0}))["net"], r["net"])
near("NIFTY's rise counts against a short",
     C.costed(pos("SHORT", "MIS", idea={"niftyPct": 0.5}))["marketPct"], -0.5)
near("t = average x root n / deviation", C.t_stat([1.0, 2.0, 3.0]), 2 * math.sqrt(3) / 1.0)


def many(gain, n=60):
    out = []
    for k in range(n):
        q = pos("LONG", "CNC", 1000.0, 1000.0 + gain + (k % 3) * 3, idea={"niftyPct": 0.1})
        q.trading_date = (dt.date(2026, 1, 1) + dt.timedelta(days=k)).isoformat()
        out.append(q)
    return out


check("a steady winner passes every mark", [x for x in C.lines(many(15), "X", "NIFTY") if x.startswith("RESULT")][0][:14],
      "RESULT: PASSED")
check("a gain smaller than the costs does not", any("FAIL  above zero after costs" in x for x in C.lines(many(-1), "X", "NIFTY")), True)
check("a handful of trades is not judged", any("too few" in x for x in C.lines(many(15, 5), "X", "NIFTY")), True)
check("no trades at all still gives lines", len(C.lines([], "X", "NIFTY")), 2)

# ---------------- B2, B3, C1 over a stand-in archive ----------------

DAYS = [dt.date(2026, 10, 5) + dt.timedelta(days=i) for i in range(40)]
SEED = [dt.date(2026, 9, 1) + dt.timedelta(days=i) for i in range(34)]
CAL = SEED + DAYS


def level(pivot, value, kind):
    return ConfirmedLevel(pivot, value, kind, value, 100.0, 1000.0, 0.0, 1.0)


def plan(symbol, close=1000.0):
    sup, res = level("S1", 990.0, "support"), level("R1", 1020.0, "resistance")
    return SymbolPlan(symbol, close, 250, 10.0, None, sup, [sup, res], 2.0)


class Fake:
    """`path(symbol, day, h, m)` -> a price or (open, high, low, close)."""

    def __init__(self, path, symbols=("TEST",), actions=None, option=None):
        self.path, self.symbols, self.actions, self.option = path, symbols, actions or {}, option

    def __getattr__(self, name):                    # pure helpers come from the real module
        return getattr(real_db, name)

    def trading_days(self, conn, start, end):
        return [d for d in CAL if start <= d <= end]

    def previous_trading_day(self, conn, day):
        return max((d for d in CAL if d < day), default=None)

    def corporate_actions(self, conn, symbols, after, upto):
        return {s: [a for a in v if after < a[0] <= upto] for s, v in self.actions.items()
                if s in symbols and any(after < a[0] <= upto for a in v)}

    def option_universe(self, conn, day):
        return list(self.symbols)

    def spot_bars(self, conn, day, symbols):
        out = {}
        for s in symbols:
            rows = []
            for n in range(9 * 60 + 15, 15 * 60 + 15):
                v = 20000.0 if s == "NIFTY" else self.path(s, day, n // 60, n % 60)
                if v is not None:
                    rows.append(bar(at(day, n // 60, n % 60), *(v if isinstance(v, tuple) else (v,))))
            out[s] = rows
        return out

    def levels_expiry(self, conn, session, symbol, instrument="OPTSTK"):
        return dt.date(2026, 11, 24)

    def entry_expiry(self, conn, day, symbol):
        return dt.date(2026, 11, 24)

    def option_day(self, conn, day, symbol, expiry, side):
        by_strike, band = {}, {}
        for n in range(9 * 60 + 15, 15 * 60 + 15):
            t = at(day, n // 60, n % 60)
            for k in (980.0, 990.0, 1000.0):
                by_strike.setdefault(k, {})[t] = dict(bar(t, self.option(n // 60, n % 60)), strike=k,
                                                      offset=int((k - 990) // 10), spot=985.0)
            band[t] = (980.0, 1000.0)
        return by_strike, band

    def strike_day_stats(self, *a, **k):
        return {"open_interest": 1e6, "contracts": 5000.0}

    def chain_max_oi(self, *a, **k):
        return 1e6

    def liquidity_row(self, *a, **k):
        return {"turnover_median": 1e9, "atm_oi_lots": 1e5}


def run(setup, fake, start=DAYS[0], end=DAYS[0], **kw):
    """runner.run_range with the archive, the levels, the EMA seed and the daily history stood in."""
    modules = (runner, I, D, E, hour_swing)
    kept = [m.db for m in modules], runner._session_plans, runner._seed_closes, trend_study.daily_rows
    for m in modules:
        m.db = fake
    runner._session_plans = lambda conn, day, prev, strategies, universe: {
        st["id"]: {s: plan(s) for s in universe} for st in strategies}
    runner._seed_closes = lambda conn, day, prev, symbols, period, interval: {s: [1000.0] * 84 for s in symbols}
    trend_study.daily_rows = lambda conn, symbols, upto, n: {
        s: [(upto, 1000.0, 1010.0, 990.0, 1000.0, 1)] * n for s in symbols}          # daily ATR 2%
    try:
        return runner.run_range(None, [setup], start, end, GATE_FLOORS, **kw)
    finally:
        for m, d in zip(modules, kept[0]):
            m.db = d
        runner._session_plans, runner._seed_closes, trend_study.daily_rows = kept[1:]


def b_path(later):
    """B fires at 09:40 on the first day at 1025 (over R1 1020, holding S1 990); `later(day, h, m)` after."""
    def path(s, d, h, m):
        if d == DAYS[0] and (h, m) < (9, 40):
            return 1010.0
        if d == DAYS[0] and (h, m) == (9, 40):
            return 1025.0
        return later(d, h, m)
    return path


up = b_path(lambda d, h, m: 1026.0 + DAYS.index(d))
trades, rep = run("B2", Fake(up))
t = trades[0]
check("B2 buys B's signal in the stock", (len(trades), t.setup, t.entry_at, t.entry, t.qty),
      (1, "B2", at(DAYS[0], 9, 40), 1025.0, 34))
near("stop one daily ATR (2% of 1025) under", t.stop, 1025 * 0.98)
check("out at the last price of day 2", (t.exit_at, t.exit_price, t.exit_reason),
      (at(DAYS[2], 15, 14), 1028.0, "time-exit"))
check("one trade in the run's summary, delivery charges", (rep["summary"]["trades"], rep["summary"]["charges"]),
      (1, round(charges.of_position(t), 2)))
check("NIFTY over the same time is on the trade", t.context["idea"]["niftyPct"], 0.0)
check("the marks come with the run", rep["ideaCheck"][0], "CHECK OF Idea B2: B's signal held to day 2 (stock)")
check("before / from 10:00 are shown apart", sum("10:00 " in x and "entered" in x for x in rep["ideaCheck"]), 2)
for setup, last in (("B2-D1", 1), ("B2-D3", 3)):
    check(f"{setup} is out on day {last}", run(setup, Fake(up))[0][0].exit_at, at(DAYS[last], 15, 14))

gap = run("B2", Fake(b_path(lambda d, h, m: 1025.0 if d == DAYS[0] else 950.0)))[0][0]
check("a morning under the stop fills at the open, not the stop", (gap.exit_price, gap.exit_reason, gap.exit_at),
      (950.0, "stop", at(DAYS[1], 9, 15)))
hit = run("B2", Fake(b_path(lambda d, h, m: (1025.0, 1025.0, 1000.0, 1010.0) if (h, m) == (11, 0) else 1025.0)))[0][0]
near("a dip through the stop fills at the stop", hit.exit_price, 1025 * 0.98)

# A 1:2 split and a dividend on day 1 while held.
split = {"TEST": [(DAYS[1], 0.5)]}
t = run("B2", Fake(b_path(lambda d, h, m: 1025.0 if d == DAYS[0] else 515.0), actions=split))[0][0]
near("a split while held: the exit is written on the entry's scale", t.exit_price, 1030.0)
t = run("B2", Fake(b_path(lambda d, h, m: 1025.0 if d == DAYS[0] else 1030.0), actions=split))[0][0]
near("... and when the minute data was already adjusted, it is left alone", t.exit_price, 1030.0)
t = run("B2", Fake(b_path(lambda d, h, m: 1025.0 if d == DAYS[0] else 1015.0),
                   actions={"TEST": [(DAYS[1], 0.99)]}))[0][0]
near("a dividend while held is part of the profit", t.exit_price, 1015 / 0.99)

four = Fake(up, symbols=("AA", "BB", "CC", "DD"))
trades, rep = run("B2", four)
check("three open at most", (len(trades), rep["rejected"]), (3, {"book full": 1}))
trades, rep = run("B2", four, capital=70000)
check("Rs 70,000 in the account carries one position", (len(trades), rep["ledger"]["skipped"]), (1, 3))
both = run("B2", Fake(lambda s, d, h, m: 1010.0 if (h, m) < (9, 40) else 1025.0), end=DAYS[1])
check("no second position in a stock already held", (len(both[0]), both[1]["rejected"]),
      (1, {"already holding the stock": 1}))
doc = results.trade_document(t, "run")
check("stored as a delivery trade in the stock", (doc["side"], doc["instrument"]["type"], doc["instrument"]["product"]),
      ("LONG", "EQ", "CNC"))
check("with its ATR and NIFTY's move", sorted(doc["trigger"]["idea"]), ["atr", "holdUntil", "niftyIn", "niftyOut", "niftyPct", "stop"])


# C: under S1 990 at 09:20 (away below the EMA), a close at the EMA later -> short there.
def c_path(after):
    def path(s, d, h, m):
        if (h, m) < (9, 20):
            return 1000.0
        if (h, m) < (10, 0):
            return 970.0
        return 989.0 if (h, m) == (10, 0) else after(h, m)
    return path


fall = Fake(c_path(lambda h, m: 970.0), option=lambda h, m: 20.0 if (h, m) <= (10, 0) else 30.0)
t = run("C1", fall)[0][0]
check("C1 sells short at C's signal and buys back the same day",
      (t.entry_at, t.entry, t.qty, t.exit_at, t.exit_price, t.exit_reason),
      (at(DAYS[0], 10, 0), 989.0, 35, at(DAYS[0], 15, 14), 970.0, "time-exit"))
near("its profit is the fall", t.profit, 19 * 35)
doc = results.trade_document(t, "run")
check("stored as an intraday short", (doc["side"], doc["instrument"]["product"], doc["profit"]), ("SHORT", "MIS", 665.0))
near("a stored short is re-priced the same", charges.of_position(results._stored_position(
    dict(doc, openedAt=None, closedAt=None))), charges.of_position(t))
t = run("C1", Fake(c_path(lambda h, m: (1000.0, 1020.0, 1000.0, 1015.0) if (h, m) == (11, 0) else 989.0)))[0][0]
near("its stop is one daily ATR over the entry", t.exit_price, 989 * 1.02)
check("... as a loss", (t.exit_reason, t.profit < 0), ("stop", True))

t = run("C1-PUT", fall)[0][0]
check("C1-PUT buys the ATM put, 1 lot", (t.option_type, t.strike, t.qty, t.entry), ("PE", 990.0, 250, 20.0))
check("out at 15:15 on the premium", (t.exit_price, t.exit_reason, t.profit), (30.0, "time-exit", 2500.0))
near("its slippage is 1% of the premium a side", C.costed(t)["slip"], (5000 + 7500) * 0.01)
rise = Fake(c_path(lambda h, m: 1015.0 if (h, m) >= (11, 0) else 989.0), option=lambda h, m: 20.0 if (h, m) < (11, 0) else 12.0)
t = run("C1-PUT", rise)[0][0]
check("out when the STOCK reaches the stop, at the put's price then", (t.exit_at, t.exit_price, t.exit_reason),
      (at(DAYS[0], 11, 0), 12.0, "stop"))


# C1-WARN: C fires at 10:00, then the stock turns and B fires.
def turn(s, d, h, m):
    if d != DAYS[0]:
        return 1010.0
    return c_path(lambda hh, mm: 1025.0 if (hh, mm) >= (11, 0) else 985.0)(s, d, h, m)


check("B2 buys that turn", len(run("B2", Fake(turn))[0]), 1)
trades, rep = run("C1-WARN", Fake(turn))
check("C1-WARN does not: C had fired", (len(trades), rep["rejected"]), (0, {"C fired in this stock today": 1}))
check("without a C signal it is B2", len(run("C1-WARN", Fake(up))[0]), 1)

# ---------------- B3's formula ----------------

spec = S.IDEA_B3["params"]["score"]
score = I.Score(spec)
day0 = dt.date(2026, 1, 1)
for k in range(99):
    score.learn(day0, [k % 10, 0.0, None, 0.0, 5], k % 10 >= 5)
score.start_day(dt.date(2026, 2, 1))
check("99 finished signals: no score yet", score.chance([9, 0, 0, 0, 5]), None)
score.learn(dt.date(2026, 2, 1), [9, 0, None, 0, 5], True)
score.start_day(dt.date(2026, 2, 1))
check("one that finished today cannot be learnt from today", score.chance([9, 0, 0, 0, 5]), None)
score.start_day(dt.date(2026, 2, 2))
check("the 100th makes it", score.trained, 100)
check("it learnt the fact that matters", (score.chance([9, 0, 0, 0, 5]) > 0.9, score.chance([0, 0, 0, 0, 5]) < 0.1), (True, True))
near("a missing fact counts as average", score.chance([None, 0, 0, 0, 5]), score.chance([score.centre[0], 0, 0, 0, 5]))
before = score.weights
score.learn(dt.date(2026, 2, 2), [0, 0, 0, 0, 5], True)
score.start_day(dt.date(2026, 2, 3))
check("refitted once a month, not daily", score.weights is before, True)
score.start_day(dt.date(2026, 3, 2))
check("... and then on the next month's first session", (score.weights is before, score.trained), (False, 101))
# The fit is the maximum: its slope is zero there (ridge included).
rows = [(score._scaled(x), float(y)) for _, x, y in score.examples]
slope = [sum((I._chance(score.weights, x) - y) * x[j] for x, y in rows) + (score.weights[j] if j else 0) for j in range(6)]
check("the formula is the best fit", max(abs(s) for s in slope) < 1e-6, True)


def coin(s, d, h, m):
    """B fires daily: by 09:40 on even days and the stock then rises, by 12:00 on odd days and it falls."""
    even = d.toordinal() % 2 == 0
    if (h, m) < ((9, 40) if even else (12, 0)):
        return 1010.0
    return 1025.0 if (h, m) == ((9, 40) if even else (12, 0)) else 1050.0 if even else 1021.0


small = dict(S.IDEA_B3, params=dict(S.IDEA_B3["params"], holdSessions=1, score=dict(spec, minTrained=10)))
kept, S.STRATEGIES["idea-b3-scored"] = S.STRATEGIES["idea-b3-scored"], small
try:
    trades, rep = run("B3", Fake(coin), end=DAYS[29])
finally:
    S.STRATEGIES["idea-b3-scored"] = kept
check("B3 takes nothing while learning", min(p.trading_date for p in trades) > DAYS[9].isoformat(), True)
check("then only the kind that wins", ({p.entry_at.hour for p in trades}, rep["rejected"]["score under 50%"] > 5), ({9}, True))
check("the score is stored on the trade", trades[0].context["idea"]["winChance"] >= 0.5, True)
check("and the report shows taken against skipped", sum("score 50% or more" in x or "score under 50%" in x for x in rep["ideaCheck"]), 2)

# ---------------- A1, A1-PB, B1 ----------------

WEEK = [dt.date(2024, 1, 1) + dt.timedelta(days=i) for i in range(900)]
WEEK = [d for d in WEEK if d.weekday() < 5]


def daily(prices):
    """Rows whose open, high, low, close come from `prices(k)` -> close or (o, h, l, c)."""
    out = []
    for k, d in enumerate(WEEK):
        v = prices(k)
        if v is not None:
            o, h, l, c = v if isinstance(v, tuple) else (v, v + 10, v - 10, v)
            out.append((d, float(o), float(h), float(l), float(c), 1000.0))
    return out


class Daily(Fake):
    def __init__(self, stocks, actions=None):
        super().__init__(None, tuple(stocks), actions)
        self.stocks = {s: daily(f) for s, f in stocks.items()}

    def trading_days(self, conn, start, end):
        return [d for d in WEEK if start <= d <= end]

    def nifty200_members(self, conn):
        return sorted(self.stocks)

    def daily_ohlcv(self, conn, symbols, since, upto):
        return {s: [r for r in v if since <= r[0] <= upto] for s, v in self.stocks.items()}

    def index_open_close(self, conn, symbol, since, upto):
        return {d: (20000.0, 20000.0) for d in WEEK}


N = 290                                     # the session the range starts on (the warm-up lies before)


def flat_then(after):
    """1000 with a true range of 20 till session N+1; `after(j)` is session N+1+j."""
    return lambda k: 1000.0 if k <= N else after(k - N - 1)


def go(setup, stocks, last=N + 20, **kw):
    return run(setup, Daily(stocks, kw.pop("actions", None)), WEEK[N], WEEK[last], **kw)


# The close of N+1 (1005) is a new 250-day high; bought at N+2's open.
rise = flat_then(lambda j: [1005.0, 1015.0, 1100.0, 1200.0, (1190, 1195, 1090, 1095), (1105, 1110, 1090, 1100)][j] if j < 6 else 1100.0)
trades, rep = go("A1", {"UP": rise})
t = trades[0]
check("A1 buys the open after a 250-day high close", (t.trading_date, t.entry), (WEEK[N + 2].isoformat(), 1015.0))
atr0 = (20 * 13 + 20) / 14
check("shares = Rs 600 / (3 daily ATR)", t.qty, int(600 // (3 * atr0)))
x = D.Series(daily(rise))
stops = [1015 - 60]
for k in (N + 2, N + 3, N + 4, N + 5):
    stops.append(max(stops[-1], max(x.close[N + 2:k + 1]) - 3 * x.atr[k]))
near("the stop trails 3 ATR under the highest close, never down", t.stop, stops[-1])
first_under = next(k for k, s in zip(range(N + 2, N + 6), stops[1:]) if x.close[k] < s)
check("out at the next open after a close under it", (t.exit_at.date(), t.exit_price),
      (WEEK[first_under + 1], x.open[first_under + 1]))
check("a flat stock never signals", go("A1", {"FLAT": lambda k: 1000.0})[0], [])
check("a stock still held at the end is closed on the last close",
      go("A1", {"UP": flat_then(lambda j: 1005.0 + j)}, last=N + 6)[0][0].exit_reason, "eod-flatten")
check("under 250 sessions of history: nothing", go("A1", {"NEW": lambda k: None if k < 100 else 1000.0 + k})[0], [])
trades, rep = go("A1", {"UP": rise, "FLAT": lambda k: 1000.0})
entry_k, exit_k = N + 2, first_under + 1
near("measured against the whole list over the same days", trades[0].context["idea"]["listPct"],
     (x.open[exit_k] / x.open[entry_k] - 1) * 100 / 2)
check("the run says whose list it used", any("TODAY's NIFTY 200 list" in s for s in rep["ideaCheck"]), True)

halved = lambda k: rise(k) if k <= N + 2 else tuple(v / 2 for v in (rise(k) if isinstance(rise(k), tuple) else (rise(k), rise(k) + 10, rise(k) - 10, rise(k))))
t2 = go("A1", {"UP": halved}, actions={"UP": [(WEEK[N + 3], 0.5)]})[0][0]
check("a split while held changes nothing", (t2.qty, round(t2.exit_price, 6), t2.exit_at), (t.qty, round(t.exit_price, 6), t.exit_at))
cut = flat_then(lambda j: 1005.0 + j if j < 5 else 500.0)
t3 = go("A1", {"UP": cut})[0][0]
check("a fall of half with no factor on file is an action: out at the close before",
      (t3.exit_price, t3.exit_reason), (1009.0, "corporate-action"))

# A1-PB: 1050 breaks the old high 1000; then the low touches the EMA; then a close over 1000.
pull = [1050.0, 1040.0, (1030, 1035, 990, 995), (995, 1000, 985, 998), 1010.0, 1012.0, 1011.0]
trades, _ = go("A1-PB", {"UP": flat_then(lambda j: pull[j] if j < len(pull) else 1012.0)})
check("A1-PB waits for the pullback and the fresh close over the level", (trades[0].trading_date, trades[0].entry),
      (WEEK[N + 1 + 5].isoformat(), 1012.0))
near("its level is the old high", trades[0].context["pivotValue"], 1000.0)
run_away = flat_then(lambda j: 1050.0 + 30 * j)
check("no pullback, no trade", (go("A1-PB", {"UP": run_away})[0], len(go("A1", {"UP": run_away})[0])), ([], 1))

# B1: five stocks; three rise over the long run. Of those, "DIP" falls over the last 3 sessions.
slow = lambda k: 500.0 + k


def dipper(k):
    if k <= N:
        return 500.0 + k
    j = k - N - 1
    return [780.0, 770.0, 760.0, 765.0, 800.0][j] if j < 5 else 800.0


stocks = {"DIP": dipper, "UP1": lambda k: 500 + 0.5 * k, "DN1": lambda k: 1500.0 - k, "DN2": lambda k: 1400.0 - k, "UP2": lambda k: 300 + 0.1 * k}
x = {s: D.Series(daily(f)) for s, f in stocks.items()}
picks = D.dip_picks(S.IDEA_B1["params"], x, WEEK[N + 3])
check("B1 picks the weakest first, only from the strong half over its 200-day average", [s for s, _ in picks], ["DIP", "UP1"])
trades, rep = go("B1", stocks, last=N + 9)
t = next(p for p in trades if p.symbol == "DIP")
check("Rs 35,000 at the next open", (t.entry, t.qty), (x["DIP"].open[x["DIP"].i[dt.date.fromisoformat(t.trading_date)]], int(35000 // t.entry)))
check("out at the open after a close over the 5-day average", (t.exit_reason, t.exit_at.date(), t.exit_price),
      ("target", WEEK[N + 6], 800.0))
check("it says that results days are not skipped", any("results calendar" in s for s in rep["ideaCheck"]), True)


def sinking(j):
    return 780.0 - 6 * j


t = [p for p in go("B1", dict(stocks, DIP=flat_then(sinking) if False else (lambda k: 500.0 + k if k <= N else sinking(k - N - 1))), last=N + 12)[0]
     if p.symbol == "DIP"][0]
sessions = WEEK.index(t.exit_at.date()) - WEEK.index(dt.date.fromisoformat(t.trading_date))
check("never over the average: out at the open after 5 sessions", (t.exit_reason, sessions), ("time-exit", 5))
crash = lambda k: 500.0 + k if k <= N else [780.0, 770.0, 760.0][k - N - 1] if k <= N + 3 else (650, 660, 600, 610)
t = [p for p in go("B1", dict(stocks, DIP=crash))[0] if p.symbol == "DIP"][0]
check("a crash at the open takes the emergency stop at that open", (t.exit_reason, t.exit_price), ("stop", 650.0))
trades, rep = go("B1", stocks, last=N + 9, capital=70000)
overlap = max(sum(q.entry_at <= p.entry_at and q.exit_at > p.entry_at for q in trades) for p in trades)
check("Rs 70,000 in the account carries one at a time", overlap, 1)

# ---------------- the edge test ----------------


def edge_path(s, d, h, m):
    """GOOD jumps over R1 at 09:40 and keeps rising all day; the next days it is quiet at 1010."""
    if d.toordinal() % 4:
        return 1010.0
    return 1010.0 if (h, m) < (9, 40) else 1025.0 + ((h * 60 + m) - 580) * 0.05


few = dict(S.IDEA_0, params=dict(S.IDEA_0["params"], repeats=200, levelSets=3))
kept, S.STRATEGIES["idea-0-edge-test"] = S.STRATEGIES["idea-0-edge-test"], few
logs, wrote = E.write_csv, []
E.write_csv = lambda tally, start, end: wrote.append(tally)
fake = Fake(edge_path)
fake.adjust_factors = lambda conn, symbols, after, upto: {}
fake.session_ohlc = lambda conn, session, symbols: {s: (1010.0, 990.0, 1000.0) for s in symbols}
try:
    trades, rep = run("IDEA0", fake, end=DAYS[30])
    again = run("IDEA0", fake, end=DAYS[30])[1]
finally:
    E.write_csv, S.STRATEGIES["idea-0-edge-test"] = logs, kept
tally = wrote[0]
fired = [d for d in DAYS[:31] if d.toordinal() % 4 == 0]
check("the edge test trades nothing", (trades, rep["summary"]["trades"]), ([], 0))
check("it lists every B signal, first of the day", [(r[0], r[2]) for r in tally.rows["B"]], [(d, 25) for d in fired])
end = 1025.0 + (E.LAST - 25) * 0.05
near("moved to 15:14, NIFTY flat", tally.rows["B"][0][-1][2], (end / 1025 - 1) * 100)
near("30 minutes on", tally.rows["B"][0][-1][0], 1.5 / 1025 * 100)
near("the next open", tally.rows["B"][0][-1][3], (1010 / 1025 - 1) * 100)
average, beats = tally.beaten("random day", "B", 2)
check("a signal on the day it runs beats random days", (average < tally.rows["B"][0][-1][2], beats), (True, 100.0))
average, _ = tally.beaten("later minute", "B", 2)
check("acting later in the hour earns less of a steady rise", 0 < average < tally.rows["B"][0][-1][2], True)
check("the report judges B at 15:14 and day 2", sum(x.startswith(("  15:14: ", "  day 2: ")) for x in rep["ideaCheck"][:]) >= 1, True)
check("the same run gives the same report", rep["ideaCheck"], again["ideaCheck"])
import random
moved = E.moved_plan(plan("X"), random.Random(1))
check("a random level keeps its side and stays at a similar distance",
      all((a.pivot_value - 1000) * (b.pivot_value - 1000) > 0 and 0.49 < (a.pivot_value - 1000) / (b.pivot_value - 1000) < 1.51
          and abs(a.pivot_value - b.pivot_value) > 1 for a, b in zip(moved.marked, plan("X").marked)), True)
check("the major is the moved level itself", moved.major_support is moved.marked[0], True)
bare = E.bare_plan("X", (1010.0, 990.0, 1004.0))
check("without OI every pivot is a level, the nearest the major", (len(bare.marked), bare.major_resistance.pivot, bare.major_support.pivot),
      (7, "R1", "P"))
tapes = [E.Tape(d, {"X": [bar(at(d, 9, 15), 100.0), bar(at(d, 15, 14), 110.0)], "NIFTY": [bar(at(d, 9, 15), 100.0), bar(at(d, 15, 14), 105.0)]}) for d in DAYS[:4]]
got = E.moves(tapes, 0, "X", 0, 1)
near("NIFTY's move is taken off", got[2], 5.0)
near("for C a fall is a gain", E.moves(tapes, 0, "X", 0, -1)[2], -5.0)
near("a dividend is put back", E.moves(tapes, 0, "X", 0, 1, lambda s, a, b: 0.99)[4], (110 / 99 - 1.05) * 100)
check("a split in the window drops the signal", E.moves(tapes, 0, "X", 0, 1, lambda s, a, b: 0.5), None)
check("too near the end of the data: dropped", E.moves(tapes, 1, "X", 0, 1), None)

# ---------------- the dashboard's list ----------------

ts = (Path(__file__).resolve().parents[3] / "src" / "lib" / "backtest" / "setups.ts").read_text(encoding="utf-8")
rows = re.findall(r'\["([\w-]+)", "(idea-[\w-]+)", "([^"]+)", "(LONG|SHORT|BOTH)", "(stock|option|study)"', ts)
check("setups.ts lists the same ideas", sorted(r[:4] for r in rows),
      sorted((s["setups"][0], s["id"], s["name"], s["sides"][s["setups"][0]]) for s in S.IDEAS))
screen = (Path(__file__).resolve().parents[3] / "src" / "components" / "Backtest.tsx").read_text(encoding="utf-8")
check("the picker always shows them", 'startsWith("idea-")' in screen, True)

print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL " + f)
sys.exit(1 if failed else 0)
