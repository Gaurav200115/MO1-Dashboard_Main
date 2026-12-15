"""The entry-filter variants -P15 / -RV5 / -RV3 (2026-12-15) on the stand-in archive.

  - relrank: today's 09:15..minute volume over the MEDIAN of the same window before; empty sessions
    left out; no history -> None; the place counts only stocks strictly higher; sessions read once
  - -P15: the desk's trade at a Rs 25 premium; refused at Rs 12
  - -RV5 / -RV3: the desk's trade when the stock is in the top N at >= 1.5x; refused 4th of 4 for
    top 3 (taken for top 5), under 1.5x, and without history; the ratio and place are stored
  - the variants are the desk's rule frozen at v1, one book each, never mixed with the desk's legs
  - setups.ts lists the nine setups on their books

    py -3.12 tests/test_entry_filters.py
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
from backtest import relrank, results
from backtest import strategies as S
from backtest.runner import replay_session
from backtest.strategies import STRATEGIES, selection

DAY = dt.date(2026, 10, 15)
PAST = [dt.date(2026, 10, d) for d in (5, 6, 7, 8, 9, 12, 13, 14)]
passed, failed = 0, []


def check(name, got, want):
    global passed
    if got == want:
        passed += 1
    else:
        failed.append(f"{name}\n      got  {got}\n      want {want}")


# ---------------- relrank on its own ----------------

check("minute index: 09:15 is 0, 15:29 is 374", (relrank.minute_index(at(DAY, 9, 15)),
                                                 relrank.minute_index(at(DAY, 15, 29))), (0, 374))
check("cumulative", relrank._cumulative([1, 2, 3]), [1, 3, 6])

conn = FakeArchive(DAY, [Stock(symbol="ALPHA", ohlc=(1, 1, 1), chain={}, prices={at(DAY, 9, 15): 1.0,
                                                                                  at(DAY, 9, 16): 1.0},
                               seed=1.0, atm=1.0, premium={})])
cache = {}
relrank._load(conn, ["ALPHA"], [DAY], cache)
check("load: the archive's 10,000 a minute, cumulative", cache[("ALPHA", DAY)][:3], [10_000, 20_000, 20_000])
asked = len(conn.asked)
relrank._load(conn, ["ALPHA"], [DAY], cache)
check("load: a cached session is not read again", len(conn.asked), asked)

# The ranking with its sessions handed in: 3 earlier sessions of 100 / 300 / 1,000 a minute for X
# (median 300), one of 200 and one empty for Y (median 200 - the empty one left out), none for Z.
real_db, real_load = relrank.db, relrank._load


def fake_sessions(per_minute):
    """per_minute: {symbol: [volume a minute in each earlier session, or 0 for an empty one]}."""
    def load(conn, symbols, days, cache):
        for s in symbols:
            vols = per_minute.get(s, [])
            for d, v in zip(days, vols):
                cache[(s, d)] = relrank._cumulative([v] * relrank.SESSION_MINUTES) if v else None
            for d in days[len(vols):]:
                cache[(s, d)] = None
    relrank.db = types.SimpleNamespace(trading_days=lambda conn, a, b: PAST + [DAY])
    relrank._load = load


fake_sessions({"X": [100, 300, 1000], "Y": [200, 0]})
class Conn:                                     # any connection the cache can hold weakly
    pass


rk = relrank.RelVolRank(Conn(), DAY, ["X", "Y", "Z"], 20)
for minute in range(3):                         # today: 600 a minute for X, 600 for Y, 600 for Z
    for s in ("X", "Y", "Z"):
        rk.push(s, {"volume": 600})
m = at(DAY, 9, 17)
check("ratio: 1,800 over the median 900 (300 x 3 minutes)", rk.ratio("X", m), 2.0)
check("ratio: the empty session left out - 1,800 / 600", rk.ratio("Y", m), 3.0)
check("no history -> None", (rk.ratio("Z", m), rk.rank("Z", m)), (None, None))
check("rank: Y first of the 2 with history, X second", (rk.rank("Y", m), rk.rank("X", m)), ((3.0, 1, 2), (2.0, 2, 2)))
relrank.db, relrank._load = real_db, real_load


# ---------------- the variants in a session ----------------

def chain_dict():
    return {float(k): (1000.0, 100.0) if k == 1020 else (100.0, 1000.0) if k == 980 else (500.0, 500.0)
            for k in range(900, 1121, 10)}


def prices(spec):
    return {at(DAY, h, m): float(p) for h, a, b, p in spec for m in range(a, b + 1)}


# A, way 1: break 1,022.92, back through the EMA, re-break at 09:40 (test_analysis.py's session).
SPOT = [(9, 15, 19, 1000), (9, 20, 24, 1024), (9, 25, 39, 1000), (9, 40, 59, 1025)] + \
       [(h, 0, 59, 1025) for h in (10, 11, 12, 13, 14)] + [(15, 0, 30, 1025)]
FLAT = [(h, 0, 59, 1000) for h in (10, 11, 12, 13, 14)] + [(9, 15, 59, 1000), (15, 0, 30, 1000)]


def stock(symbol, spot, level):
    """`level` the option's premium all day."""
    premium = {t: (level,) * 4 for t in prices(spot)}
    return Stock(symbol=symbol, ohlc=(1030.0, 970.0, 1000.0), chain=chain_dict(), prices=prices(spot), seed=1000.0,
                 atm=1020.0, premium=premium, history=((1010.0, 990.0, 1000.0),) * 14, seed_range=6.0,
                 skew_per_strike=0.0, lot=250)


def replay(setups, stocks):
    ids, chosen = selection(setups)
    return replay_session(FakeArchive(DAY, stocks), DAY, [STRATEGIES[s] for s in ids], GATE_FLOORS, setups=chosen)


desk, _ = replay(["A"], [stock("ALPHA", SPOT, 25.0)])
check("the desk: one A trade at 09:40", [(p.setup, p.entry_at.strftime("%H:%M")) for p in desk], [("A", "09:40")])


def same(a, b):
    return [(p.entry_at, p.exit_at, p.exit_reason, round(p.entry, 2), round(p.exit_price, 2)) for p in a] == \
           [(p.entry_at, p.exit_at, p.exit_reason, round(p.entry, 2), round(p.exit_price, 2)) for p in b]


# -P15
got, _ = replay(["A-P15"], [stock("ALPHA", SPOT, 25.0)])
check("-P15 at Rs 25: the desk's trade, unchanged", (same(got, desk), [p.setup for p in got]), (True, ["A-P15"]))
got, notes = replay(["A-P15"], [stock("ALPHA", SPOT, 12.0)])
check("-P15 at Rs 12: refused", (got, notes["rejected"].get("premium under Rs 15")), ([], 1))
cheap, _ = replay(["A"], [stock("ALPHA", SPOT, 12.0)])
check("... which the desk takes", len(cheap), 1)

# -RV5 / -RV3. Today every stock trades 10,000 a minute (the stand-in archive); the earlier sessions
# set each one's ratio: ALPHA 5,000 -> 2x; B1..B3 2,500 -> 4x, above it; ALPHA is 4th of 4.
others = [stock(f"B{i}", FLAT, 25.0) for i in (1, 2, 3)]
fake_sessions({"ALPHA": [5000] * 20, "B1": [2500] * 20, "B2": [2500] * 20, "B3": [2500] * 20})
try:
    got, _ = replay(["A-RV5"], [stock("ALPHA", SPOT, 25.0)] + others)
    check("-RV5, 4th of 4 at 2x: the desk's trade", (same(got, desk), [p.setup for p in got]), (True, ["A-RV5"]))
    check("-RV5 stores the ratio and place", got[0].context["relVolRank"],
          {"ratio": 2.0, "rank": 4, "of": 4, "top": 5, "min": 1.5})
    check("... and the trade document carries it", results.trade_document(got[0], "r")["trigger"]["relVolRank"]["rank"], 4)
    got, notes = replay(["A-RV3"], [stock("ALPHA", SPOT, 25.0)] + others)
    check("-RV3, 4th of 4: refused", (got, notes["rejected"].get("not in the top 3 by relative volume")), ([], 1))
    got, _ = replay(["A-RV3"], [stock("ALPHA", SPOT, 25.0)] + others[:2])
    check("-RV3, 3rd of 3: taken", [p.context["relVolRank"]["rank"] for p in got], [3])

    fake_sessions({"ALPHA": [8000] * 20})
    got, notes = replay(["A-RV5"], [stock("ALPHA", SPOT, 25.0)])
    check("-RV5 at 1.25x, first of 1: refused under 1.5x", (got, notes["rejected"].get("relative volume under 1.5x")),
          ([], 1))
    fake_sessions({})
    got, notes = replay(["A-RV5"], [stock("ALPHA", SPOT, 25.0)])
    check("-RV5 with no history: refused", (got, notes["rejected"].get("no relative-volume history")), ([], 1))
finally:
    relrank.db, relrank._load = real_db, real_load


# ---------------- the registry ----------------

desk_long, desk_short = S.BREAKOUT_RETRACE_21EMA, S.BREAKDOWN_RETRACE_21EMA
for suffix, _, extra in S.FILTERS:
    for base in (desk_long, desk_short):
        rule = STRATEGIES[f"{base['id']}-{suffix.lower()}"]
        check(f"{rule['id']}: the desk's params + its filter, v1, own book",
              (rule["params"] == dict(base["params"], **extra), rule["version"], rule["book"], rule["backtestOnly"],
               rule["legRisk"] == base["legRisk"], rule["risk"] == base["risk"]),
              (True, 1, f"desk-{suffix.lower()}", True, True, True))
try:
    selection(["A", "B-RV5"])
    check("never mixed with the desk's legs", "mixed", "refused")
except SystemExit:
    check("never mixed with the desk's legs", "refused", "refused")

text = (Path(__file__).resolve().parents[3] / "src" / "lib" / "backtest" / "setups.ts").read_text(encoding="utf-8")
for suffix, name, _ in S.FILTERS:
    body = text.split(f'suffix: "{suffix}"', 1)
    body = body[1].split("}", 1)[0] if len(body) == 2 else ""
    check(f"setups.ts lists -{suffix} with the Python name", f'name: "{name}"' in body, True)
for base in (desk_long, desk_short):
    check(f"setups.ts builds on {base['id']}", f'strategy: "{base["id"]}"' in text, True)

# every run starts with an empty cache: a day the downloader backfilled since is read again
c = Conn()
relrank._CACHE[c] = {("X", dt.date(2026, 11, 20)): None}
relrank.forget(c)
check("forget drops the connection's cache", c in relrank._CACHE, False)
relrank.forget(object())                         # a stand-in that cannot be weakly referenced: no error
check("forget tolerates any stand-in", True, True)
check("run_range resets it", "relrank.forget(conn)" in (Path(__file__).resolve().parents[1] / "backtest" / "runner.py").read_text(encoding="utf-8"), True)

print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL  " + f)
sys.exit(1 if failed else 0)
