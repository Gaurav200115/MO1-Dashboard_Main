"""Gamma Blast on NIFTY's expiry days - GB4, GB3, GB1400 (gamma_blast.py, 2026-12-27).

First that the backtest reads a day exactly as the live alert script does, then the entry, stop and exit
with numbers that can be worked out by hand, then whole runs through runner.run_range.

    py -3.12 tests/test_gamma_blast.py
"""
import datetime as dt
import json
import re
import sys
import types
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
for name in ("pymongo", "requests"):            # results.py / the alerts' Telegram call; nothing here connects
    try:
        __import__(name)
    except ImportError:
        sys.modules[name] = types.ModuleType(name)
        sys.modules[name].__dict__.update(MongoClient=object, UpdateOne=object, RequestException=OSError,
                                          ReturnDocument=SimpleNamespace(AFTER=True), Session=object)

from settings import GATE_FLOORS  # noqa: E402
from backtest import db as real_db, gamma_blast as G, results, runner, strategies as S  # noqa: E402
from backtest.ledger import Ledger  # noqa: E402
from gamma_alert import alerts, config as alert_config, greeks, runner as live, signals  # noqa: E402
from gamma_alert.providers.mock import Mock  # noqa: E402
from gamma_alert.store import Store  # noqa: E402

passed, failed = 0, []


def check(name, got, want):
    global passed
    if got == want:
        passed += 1
    else:
        failed.append(f"{name}\n      got  {got}\n      want {want}")


def near(name, got, want, tol=1e-6):
    check(name, want if got is not None and abs(got - want) <= tol else got, want)


GB4, GB3, GB1400 = (S.STRATEGIES[f"gamma-blast-{x}"] for x in ("4", "3", "1400"))
cfg = G.scoring_settings(GB4["params"])
m = G.minute_of

# ---------------- the same score as the live script ----------------
default = alert_config.load(Path(__file__).parent, {})
check("the scoring settings are the live script's defaults",
      {k: v for k, v in vars(cfg).items() if k not in ("env", "data_dir")},
      {k: v for k, v in vars(default).items() if k not in ("env", "data_dir")})
check("the live script's poll times", G.polls(cfg),
      [((t.hour - 9) * 60 + t.minute - 15, s) for t, s in live.poll_times(dt.date(2026, 12, 29), default)])
check("minutes", (m("09:15"), m("14:20"), m("15:20")), (0, 305, 365))

SAMPLE = Path(G._ALERTS) / "mock" / "sample_expiry_day.json"
data = json.loads(SAMPLE.read_text(encoding="utf-8"))
clock = live.SimClock(dt.datetime(2026, 12, 29, 12, 30, tzinfo=alert_config.IST))
printer = alerts.Printer(lambda t: None)
from_live = live.run_day(default, Mock(SAMPLE, clock), Store(":memory:"), printer, clock, lambda t: None)


def sample_day():
    """The live script's sample day as archive rows: each snapshot is the minute that ended with it."""
    rows, before = [], {}
    for snap in data["snapshots"]:
        for strike, legs in snap["strikes"].items():
            for side in ("ce", "pe"):
                oi, volume, ltp, bid, ask = legs[side]
                price = signals_price(oi, volume, ltp, bid, ask)
                key = (strike, side)
                rows.append((m(snap["time"]) - 1, float(strike), side.upper(), price, price, price, price,
                             volume - before.get(key, 0), oi, snap["spot"]))
                before[key] = volume
    spot = {m(t): (o, h, l, c) for t, o, h, l, c in data["minute_bars"]}
    for snap in data["snapshots"]:                       # the live poll's spot is the last minute's close
        k = m(snap["time"]) - 1
        o, h, l, _ = spot[k]
        spot[k] = (o, h, l, snap["spot"])
    return G.Day(dt.date(2026, 12, 29), 65, spot, rows, {})


def signals_price(*five):
    from gamma_alert.providers.base import Quote
    return Quote(*five).price


sample = sample_day()
mine = G.read_day(sample, cfg)
check("23 scored polls", (len(mine), len(from_live)), (23, 23))
check("every poll has the live script's score", [r.score for r in mine.values()], [r.score for r in from_live])
check("... and its points", [r.points for r in mine.values()], [r.points for r in from_live])
check("... and its walls", [(r.call_wall.strike, r.put_wall.strike, r.wall.direction) for r in mine.values()],
      [(r.call_wall.strike, r.put_wall.strike, r.wall.direction) for r in from_live])
check("... IV, gamma, net GEX and OI change too",
      [(round(r.atm_iv, 6), round(r.atm_gamma, 9), round(r.net_gex, 3), r.wall.oi_change_pct, r.atm_strike) for r in mine.values()],
      [(round(r.atm_iv, 6), round(r.atm_gamma, 9), round(r.net_gex, 3), r.wall.oi_change_pct, r.atm_strike) for r in from_live])
heads = [t.split(" - ")[0].split()[1] for t in printer.sent[1:]]
check("GB3 buys where the live script sent a message", [k for *_, k in G.orders(mine, GB3["params"], cfg)],
      ["blast" if h == "GAMMA" else "watch" for h in heads])
check("GB4 buys the one Gamma Blast, a call, seen at 14:20",
      [(p, side, kind) for p, _, side, kind in G.orders(mine, GB4["params"], cfg)], [(305, "CE", "blast")])
check("GB1400 buys both at 14:00", [(p, side) for p, _, side, _ in G.orders(mine, GB1400["params"], cfg)], [(285, "CE"), (285, "PE")])


# ---------------- a made-up archive day, priced by the option formula ----------------
STEP, LOT = 50, 65


def spot_path(jump=0.0, at=m("14:15"), morning=60.0, quiet=16.0, then=0.0):
    """25,000 all day: `morning` wide till 12:15, then `quiet`; from `at` it moves `jump` in 5 minutes and
    drifts `then` a minute."""
    out = {}
    for k in range(375):
        half = (morning if k < 180 else quiet) / 2
        mid = 25000 + (0 if k < at else jump * min(1, (k - at + 1) / 5) + max(0, k - at - 4) * then)
        half = half if k < at else 2
        out[k] = (mid, mid + half, mid - half, mid)
    return out


def rows_of(spot, vol=lambda k: 0.27 if k >= 240 else 0.24, wall=(25100, "CE"), unwind=None, band=10, last=374):
    """Each minute's ATM+-band. `wall` holds 200,000 lots, everything else 20,000; from minute `unwind` it
    loses 1% a minute and trades three times as fast."""
    out = []
    for k in range(last + 1):
        s = spot[k][3]
        atm, t = round(s / STEP) * STEP, greeks.years(374 - k + 1)
        for strike in range(atm - band * STEP, atm + band * STEP + 1, STEP):
            for side in ("CE", "PE"):
                price = max(0.05, round(greeks.black76(side, s, strike, t, vol(k)), 2))
                oi, volume = 20000 * LOT, 1000
                if (strike, side) == wall:
                    left = 1 if unwind is None or k < unwind else 0.99 ** min(20, k - unwind + 1)
                    oi, volume = int(200000 * left) * LOT, 1000 if left == 1 else 3000
                out.append((k, float(strike), side, price, price, price, price, volume, oi, s))
    return out


def day_of(spot, rows, yesterday=None, date=dt.date(2026, 11, 3)):
    return G.Day(date, LOT, spot, rows, yesterday or {})


blast_path = spot_path(jump=40, then=2)
blast_rows = rows_of(blast_path, unwind=m("14:15"))
blast = day_of(blast_path, blast_rows)
readings = G.read_day(blast, cfg)
r = readings[m("14:20")]
check("the 14:20 poll scores 4", (r.score, r.wall.direction, r.wall.strike, r.spot), (4, "UP", 25100.0, 25040.0))
near("the wall's OI over 5 minutes", r.wall.oi_change_pct, (int(200000 * .99 ** 5) / 200000 - 1) * 100)
near("its volume", r.wall.volume_x, 3.0)
check("nothing scores 4 before it", [p for p, x in readings.items() if x.score == 4][0], m("14:20"))

check("the trigger's parts, at 14:20 and before it", (G._trigger_parts(r.wall, cfg), G._trigger_parts(readings[m("14:15")].wall, cfg), G._trigger_parts(None, cfg)),
      ((True, True, True), (False, False, False), (False, False, False)))

future = {k: (v if k < m("14:20") else (1.0, 1.0, 1.0, 1.0)) for k, v in blast_path.items()}
later = [row if row[0] < m("14:20") else row[:3] + (9.0, 9.0, 9.0, 9.0, 10 ** 9, 1, 1.0) for row in blast_rows]
blind = day_of(future, later)
a, b = blast.chain(m("14:20")), blind.chain(m("14:20"))
check("a poll cannot see its own minute or any later one", (a.spot, a.strikes, blind.bars_before(305)),
      (b.spot, b.strikes, blast.bars_before(305)))
check("no chain without a spot price", day_of({}, [x[:9] + (None,) for x in blast_rows[:50]]).chain(1), None)
check("an index minute the archive lacks comes from the option rows", day_of({}, blast_rows).spot[100][3], blast_path[100][3])

# ---- strikes outside ATM+-10 ----
far = day_of(blast_path, blast_rows, {26000.0: {"CE": 300000 * LOT}, 25100.0: {"CE": 900000 * LOT}})
chain = far.chain(m("14:20"))
check("yesterday's OI for a strike never seen today", (chain.strikes[26000.0]["CE"].oi, chain.strikes[26000.0]["CE"].ltp), (300000 * LOT, 0))
check("... never for one seen today", chain.strikes[25100.0]["CE"].oi < 200000 * LOT, True)
got = G.read_day(far, cfg)[m("14:20")]
check("a bigger wall far away is the wall, as live: no blast, the score falls back on the put side",
      (got.call_wall.strike, got.call_wall.near, got.call_wall.trigger, got.wall.side, got.score), (26000.0, False, False, "PE", 3))
check("... and no change is read off its old figure", any("not in the last poll" in n for n in got.notes), True)
left = day_of(blast_path, [x for x in blast_rows if (x[1], x[2]) != (25100.0, "CE") or x[0] < 200])
c = left.chain(m("14:20"))
check("a strike that left the band keeps its last OI of today, no price", (c.strikes[25100.0]["CE"].oi, c.strikes[25100.0]["CE"].ltp), (200000 * LOT, 0.0))
check("no OI stored", round(day_of(blast_path, [x[:8] + (None, x[9]) for x in blast_rows]).oi_share), 0)

# ---------------- the trade, by hand ----------------
RISK, OUT = GB4["risk"], m("15:20")


def contract(bars, start=300, strike=25000.0, side="CE", spot=None, band=(24500.0, 25500.0)):
    """A day holding one contract: bars from `start`, one a minute; None = no bar that minute."""
    rows = [(start + i, strike, side, *b, 100, 1000, 25000.0) for i, b in enumerate(bars) if b]
    for k in range(375):
        rows += [(k, x, "PE" if side == "CE" else "CE", 1.0, 1.0, 1.0, 1.0, 1, 1, 25000.0) for x in band]
    return day_of(spot or {k: (25000.0,) * 4 for k in range(375)}, rows)


def played(bars, **kw):
    d = contract(bars, **kw)
    return G.play(d, kw.get("strike", 25000.0), kw.get("side", "CE"), kw.get("start", 300), RISK, OUT)


flat = lambda x: (x, x, x, x)  # noqa: E731
g = played([(30, 31, 29, 30), (30, 30, 14, 20)])
check("half the premium gone: out at the stop", (g.entry, g.exit, g.exit_minute, g.reason), (30, 15, 301, "stop"))
g = played([(30, 31, 29, 30), (12, 13, 11, 12)])
check("opened under the stop: out at that open", (g.exit, g.reason), (12, "stop"))
g = played([(30, 31, 14, 30)])
check("the entry minute itself can stop it", (g.exit, g.exit_minute), (15, 300))
g = played([(30, 59, 29, 58), (58, 58, 16, 20), (20, 20, 15, 15)])
check("not doubled: the stop stays at half the entry", (g.exit, g.exit_minute, g.steps), (15, 302, []))
g = played([(30, 60, 29, 58), (58, 58, 29, 40)])
check("doubled: out at the entry price", (g.exit, g.reason, g.steps), (30, "breakeven", [(300, 2, 30)]))
g = played([(30, 60, 29, 58), (58, 120, 50, 110), (110, 130, 50, 70)])
check("then half of the highest premium", (g.exit, g.reason, g.peak), (60, "trail-stop", 120))
check("one ladder line for every multiple reached", g.steps, [(300, 2, 30), (301, 3, 60), (301, 4, 60)])
g = played([(30, 60, 29, 58), (58, 200, 20, 150)])
check("a minute that does both is a stop at the old level", (g.exit, g.peak), (30, 60))
g = played([(30, 31, 29, 30)] + [flat(33)] * 64 + [(35, 90, 1, 80)])
check("out at the first price of 15:20", (g.exit, g.exit_minute, g.reason), (35, 365, "eod-flatten"))
g = played([(30, 31, 29, 30), flat(33)])
check("no more prices: out at the last one", (g.exit, g.exit_minute, g.reason), (33, 301, "eod-flatten"))
g = played([(30, 31, 14, 20)] + [flat(150)] * 65)
check("what came after our exit is still known", (g.exit, g.best, g.held), (15, 150, 15))
g = played([(30, 70, 29, 60), (60, 60, 20, 25)] + [flat(50)] * 65)
check("... and what the first stop alone would have made", (g.exit, g.held), (35, 50))
g = played([None, None, flat(20)])
check("no price at once: the first within 3 minutes", (g.entry, g.minute), (20, 302))
check("none in 3 minutes: no trade", played([None, None, None, flat(20)]), None)
check("a worthless option is not bought", played([flat(0.05)]), None)

run_up = {k: (25000.0,) * 4 if k < 310 else (25600.0, 25610.0, 25590.0, 25600.0) for k in range(375)}
g = played([flat(30)] * 10, spot=run_up, band=(25100.0, 26100.0))
check("a call that left the stored strikes: spot less strike", (g.best, g.exit, g.reason, g.by_spot), (610.0, 600.0, "eod-flatten", True))
g = played([flat(30)] * 10, spot=run_up, side="PE", band=(25100.0, 26100.0))
check("a put left behind is worth nothing: stopped", (g.exit, g.exit_minute, g.reason), (0.05, 310, "stop"))
run_down = {k: (25000.0,) * 4 if k < 310 else (24400.0, 24420.0, 24390.0, 24400.0) for k in range(375)}
g = played([flat(30)] * 10, spot=run_down, side="PE", band=(23900.0, 24900.0))
check("a put deep in the money: strike less spot", (g.best, g.exit), (610.0, 600.0))
check("a hole inside the stored strikes is not guessed", contract([flat(30)]).price_bar(25000.0, "CE", 310), None)


# ---------------- a day's trades ----------------
def notes():
    from collections import defaultdict
    return {"signals": 0, "rejected": defaultdict(int), "bySetup": defaultdict(int)}


def traded(strategy, day, readings, ledger=None):
    n = notes()
    out = G.trade_day(day, readings, strategy, strategy["setups"][0], cfg, n, ledger)
    return out, dict(n["rejected"]), n["signals"]


trades, no, count = traded(GB4, blast, readings)
p = trades[0]
near("seen at 14:20, bought at the open of 14:21", p.entry, blast.legs[25050.0, "CE"][m("14:21")][0])
check("the ATM call, 1 lot", (p.option_type, p.strike, p.qty, p.entry_at.strftime("%H:%M"), p.expiry), ("CE", 25050.0, 65, "14:21", blast.day))
check("the first stop is half the premium", round(p.risk_per_unit / p.entry, 6), 0.5)
check("what the score saw is kept", {k: p.context["idea"][k] for k in ("poll", "score", "wallStrike", "alert")},
      {"poll": "14:20", "score": 4, "wallStrike": 25100.0, "alert": "blast"})
check("the wall is the trade's level", (p.context["pivot"], p.context["levelStrike"], p.context["levelKind"]), ("WALL", 25100.0, "resistance"))


def fake(score, direction="UP", strike=25100.0, poll=0):
    return SimpleNamespace(symbol="NIFTY", score=score, at=blast.at(poll, 5), spot=25040.0, atm_strike=25050.0, points={},
                           wall=SimpleNamespace(direction=direction, strike=strike, side="CE" if direction == "UP" else "PE",
                                                oi=1.0, distance_pct=0.2, oi_change_pct=-3.0, volume_x=2.0),
                           minutes_left=60, atm_iv=27.0, iv_low=25.0, atm_gamma=0.002, net_gex=1.0, flip=None,
                           range_recent=10.0, range_morning=60.0)


def script(*events):
    return {m(t): fake(score, d, k, m(t)) for t, score, d, k in events}


flat_day = day_of(spot_path(), rows_of(spot_path(), vol=lambda k: 0.27))
out, no, count = traded(GB4, flat_day, script(("13:30", 4, "UP", 25100.0), ("14:10", 4, "UP", 25150.0), ("15:15", 4, "DOWN", 24900.0)))
check("a trade still open: the next alert is not bought", (len(out), no), (1, {"a trade was still open": 1, "too late to enter": 1}))
check("the flat day decays to the first stop", (out[0].exit_reason, round(out[0].exit_price / out[0].entry, 3) <= 0.5), ("stop", True))
quick = [row if row[2] == "CE" or row[0] not in (262, 282) else row[:3] + (row[3], row[4], 0.05, row[6]) + row[7:] for row in rows_of(spot_path())]
out, no, count = traded(GB4, day_of(spot_path(), quick), script(("13:35", 4, "DOWN", 24900.0), ("13:55", 4, "DOWN", 24850.0), ("14:15", 4, "DOWN", 24850.0), ("14:30", 4, "DOWN", 24800.0), ("14:40", 4, "UP", 25100.0)))
check("the live repeat rule holds: 13:55 is within 30 minutes", [x.context["idea"]["poll"] for x in out], ["13:35", "14:15"])
check("2 a day", (count, no.get("2 trades taken today")), (3, 1))
out, _, _ = traded(GB3, flat_day, script(("13:30", 3, "DOWN", 24900.0)))
check("GB3 buys towards the wall", (out[0].option_type, out[0].context["idea"]["alert"]), ("PE", "watch"))
check("GB4 leaves a watchlist alert alone", traded(GB4, flat_day, script(("13:30", 3, "DOWN", 24900.0)))[0], [])
out, _, _ = traded(GB1400, flat_day, script(("14:00", 0, "UP", 25100.0)))
check("GB1400: call and put together", [(x.option_type, x.entry_at.strftime("%H:%M"), x.context["pivot"]) for x in out],
      [("CE", "14:01", "14:00"), ("PE", "14:01", "14:00")])

cost = out[0].entry * 65
book = Ledger(cost * 2 + 1)                               # half of it buys the call, nothing is left for the put
book.start_day(flat_day.day)
got, no, _ = traded(GB1400, flat_day, script(("14:00", 0, "UP", 25100.0)), book)
book.end_day()
check("the 2x account rule: the put does not fit beside the call", (len(got), no, book.days[0]["skipped"]), (1, {"not enough capital (ledger)": 1}, 1))
near("the balance after the trade", book.balance, cost * 2 + 1 + got[0].profit - got[0].context["ledger"]["charges"], 0.01)

# ---------------- whole runs ----------------
DATES = [dt.date(2026, 1, 6) + dt.timedelta(days=7 * i) for i in range(14)]
quiet = spot_path()
ARCHIVE = {}
for i, d in enumerate(DATES):
    kind = "blast" if i % 3 == 0 else "quiet"
    path = blast_path if kind == "blast" else quiet
    ARCHIVE[d] = (path, blast_rows if kind == "blast" else (rows_of(quiet) if i == 1 else ARCHIVE[DATES[1]][1]))
NO_LOT, NO_ROWS, NO_OI = DATES[2], DATES[4], DATES[5]


class FakeDb:
    INDEX_SERIES_PER_DAY, INDEX_DATASET = real_db.INDEX_SERIES_PER_DAY, real_db.INDEX_DATASET
    index_expiry_days = staticmethod(lambda conn, s, a, b: [d for d in DATES if a <= d <= b])
    index_lot_size = staticmethod(lambda conn, d, s, e: None if d == NO_LOT else 65)
    index_coverage = staticmethod(lambda conn, d, s: 0 if d == NO_ROWS else 22 if d == DATES[7] else 42)
    previous_trading_day = staticmethod(lambda conn, d: d - dt.timedelta(days=1))
    option_chain = staticmethod(lambda conn, prev, s, e, instrument: {})

    @staticmethod
    def index_option_minutes(conn, d, s, e):
        rows = ARCHIVE[d][1]
        return [x[:8] + (None, x[9]) for x in rows] if d == NO_OI else rows

    @staticmethod
    def spot_bars(conn, d, symbols):
        at = lambda k: dt.datetime.combine(d, dt.time(9, 15), tzinfo=G.IST) + dt.timedelta(minutes=k)  # noqa: E731
        return {"NIFTY": [{"at": at(k), "open": o, "high": h, "low": l, "close": c} for k, (o, h, l, c) in ARCHIVE[d][0].items()]}


G.db = FakeDb
seen, kept, read_day = [], {}, G.read_day


def read_once(day, settings):
    """The made-up days are only two different ones: read each once (the reading is the slow part)."""
    key = day.spot[m("14:20")]
    if key not in kept:
        kept[key] = read_day(day, settings)
    return kept[key]


G.read_day = read_once


def run(setup, **kw):
    return runner.run_range(None, [setup], DATES[0], DATES[-1], GATE_FLOORS, on_progress=lambda *a: seen.append(a), **kw)


trades, rep = run("GB4")
check("one trade on each day that blasts", [t.trading_date for t in trades], [d.isoformat() for i, d in enumerate(DATES) if i % 3 == 0])
check("days that cannot be read are counted", (rep["sessions"], rep["skipped"]),
      (11, {"no lot size in the NSE file (before July 2024)": 1, "options not downloaded": 1, "no minute open interest stored": 1}))
check("ATM+-5 days are counted", rep["incompleteStockDays"], 1)
check("progress over every expiry", (len(seen), seen[-1][:2]), (14, (14, 14)))
check("same day, same trade", len({(t.entry, t.exit_price, t.exit_reason) for t in trades}), 1)
doc = results.trade_document(trades[0], "run-1")
check("a trade is stored like a live one", (doc["setup"], doc["side"], doc["instrument"]["tradingsymbol"], doc["instrument"]["lotSize"], doc["sell"]["reason"]),
      ("GB4", "LONG", "NIFTY26JAN25050CE", 65, trades[0].exit_reason))
check("... with what the score saw", (doc["trigger"]["idea"]["score"], doc["trigger"]["level"]["pivot"], json.loads(json.dumps(doc["trigger"]))["idea"]["points"]),
      (4, "WALL", {"wall": True, "compression": True, "coil": True, "trigger": True}))
text = "\n".join(rep["ideaCheck"])
for part in ("11 expiry days, 2026-01-06 to 2026-04-07", "1 of them with ATM+-5 only", "5 trades on 5 days", "4/4: 5 days",
             "the trigger's three parts range broken", "With the first stop only", "first 70%", "RESULT: too few trades to judge"):
    check(f"the check says {part!r}", part in text, True)
print(text if "-v" in sys.argv else "", end="")

spread, two_ticks = run("GB4", spread_ticks=2)
near("the Spread box: 2 ticks more in, 2 less out", spread[0].entry - trades[0].entry, 0.10)
check("... and the marks do not count it twice", two_ticks["ideaCheck"], rep["ideaCheck"])
grown, big = run("GB4", capital=10_00_000, lot_step=35000)
check("lots grow with the balance", (grown[0].qty, grown[0].context["lots"]), (65 * 14, 14))
check("... and are compared per lot", [x for x in big["ideaCheck"] if "so the score added" in x], [x for x in rep["ideaCheck"] if "so the score added" in x])
check("the ledger runs over the expiry days", (len(big["ledger"]["days"]), big["ledger"]["accountMultiple"]), (11, 2))

many, rep3 = run("GB3")
check("GB3 trades at least where GB4 does", len(many) >= len(trades), True)
both, rep14 = run("GB1400")
check("GB1400: two on every day", (len(both), rep14["ideaCheck"][-1].startswith("This is the yardstick")), (22, True))

one = SimpleNamespace(date="a", plain={(300, "CE"): {"net": 100.0}})
two = SimpleNamespace(date="b", plain={(300, "CE"): {"net": -50.0}, (300, "PE"): {"net": 7.0}})
check("the same minute on the OTHER days", (G.same_minute([one, two], "a", 300, "CE"), G.same_minute([one, two], "a", 300, "PE"), G.same_minute([one], "a", 300, "CE")), (-50.0, 7.0, None))
try:
    runner.run_range(None, ["GB4"], dt.date(2020, 1, 1), dt.date(2020, 2, 1), GATE_FLOORS)
    check("an empty range says so", "no error", "SystemExit")
except SystemExit as e:
    check("an empty range says so", "no NIFTY expiry days" in str(e), True)
G.db, G.read_day = real_db, read_day

for pair in (["GB4", "GB3"], ["GB4", "A"], ["GB4", "IDEA0"]):
    try:
        S.selection(pair)
        check(f"{pair} in one run", "allowed", "refused")
    except SystemExit:
        check(f"{pair} in one run", "refused", "refused")

# ---------------- the dashboard's list ----------------
app = Path(__file__).resolve().parents[3] / "src"
ts = (app / "lib" / "backtest" / "setups.ts").read_text(encoding="utf-8")
listed = re.findall(r'\["(GB\w+)", "(gamma-[\w-]+)", "([^"]+)"', ts)
check("setups.ts lists the same rules", listed, [(s["setups"][0], s["id"], s["name"]) for s in S.GAMMAS])
check("the picker always shows them", 'startsWith("gamma-")' in (app / "components" / "Backtest.tsx").read_text(encoding="utf-8"), True)

print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL " + f[:1500])
sys.exit(1 if failed else 0)
