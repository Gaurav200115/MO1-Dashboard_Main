"""The MTF swing of 2026-12-29 (MTF-1M, MTF-3M): sectors, range, cross, volume price, order, stop, trail, charges.

Prices whose answers can be worked out by hand, the whole run through runner.run_range over a stand-in for
the archive's functions, and the signals checked against a second, slow, separately written version.

    py -3.12 tests/test_mtf_swing.py
"""
import datetime as dt
import random
import re
import sys
import types
from collections import defaultdict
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

from backtest import charges, costs, mtf_swing as M, results, runner, sector_returns as R, strategies as S
from backtest.ledger import Ledger, premium_of

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
passed, failed = 0, []


def check(name, got, want):
    global passed
    if got == want:
        passed += 1
    else:
        failed.append(f"{name}\n      got  {got}\n      want {want}")


def near(name, got, want, tol=1e-6):
    check(name, want if got is not None and abs(got - want) <= tol else got, want)


def at(day, h, m=0):
    return dt.datetime.combine(day, dt.time(h, m), tzinfo=IST)


def weekdays(first, count):
    out, d = [], first
    while len(out) < count:
        if d.weekday() < 5:
            out.append(d)
        d += dt.timedelta(days=1)
    return out


ONE = S.STRATEGIES["mtf-swing-1m"]
P1 = ONE["params"]
APP = Path(__file__).resolve().parents[3]

# ---------------- the rule, as he answered it ----------------

check("the numbers of the rule", {k: P1[k] for k in P1 if k != "engine"},
      {"topSectors": 3, "sectorSessions": 21, "candleMinutes": 15, "rangeSessionsMin": 5, "rangeSessionsMax": 10,
       "rangeLow": "S1", "rangeHigh": "R2", "emaFast": 55, "emaSlow": 144, "profileRows": 24, "orderSessions": 2,
       "maxOpenTrades": 5, "holdSessions": 10, "exitIst": "15:15"})
check("the money", (ONE["risk"]["ownMoneyRupees"], ONE["risk"]["leverage"], ONE["risk"]["budgetRupees"]), (10000, 4, 60000))
three = S.STRATEGIES["mtf-swing-3m"]
check("3M differs from 1M in the look-back alone", ({k: v for k, v in three["params"].items() if v != P1[k]}, three["risk"]),
      ({"sectorSessions": 63}, ONE["risk"]))
check("the lent share is what 4x lends", charges.MTF_RATES["fundedPct"], 100 * (1 - 1 / ONE["risk"]["leverage"]))


def refused(ids):
    try:
        S.selection(ids)
        return False
    except SystemExit:
        return True


check("one version a run", refused(["MTF-1M", "MTF-3M"]) and refused(["MTF-1M", "B"]) and not refused(["MTF-1M"]), True)
check("the live desk is untouched", S.check_against_registry(), [])

TS = (APP / "src" / "lib" / "backtest" / "setups.ts").read_text(encoding="utf-8")
for s in S.MTFS:
    entry = re.search(r'\["%s", "([^"]+)", "([^"]+)"' % s["setups"][0], TS)
    check(f"{s['setups'][0]}: setups.ts has the same id and name", entry and entry.groups(), (s["id"], s["name"]))

check("the picker always shows them", 'book.startsWith("mtf-")' in
      (APP / "src" / "components" / "Backtest.tsx").read_text(encoding="utf-8"), True)
check("picking one fills in Rs 1,20,000: half of it is the Rs 60,000 budget",
      int(re.search(r"account: (\d+),", TS).group(1)), 2 * ONE["risk"]["budgetRupees"])

# ---------------- the sectors ----------------

sectors, shares = R.load_universe()
counts = defaultdict(int)
for sec in sectors.values():
    counts[sec] += 1
check("12 sectors have an index, 173 stocks in them", (len(counts), len(sectors), min(counts.values()) >= 8), (12, 173, True))
ts_banks = (APP / "src" / "lib" / "sectors.ts").read_text(encoding="utf-8")
ts_banks = ts_banks[ts_banks.index("BANK_SYMBOLS"):]
check("the banks are lib/sectors.ts's", set(re.findall(r'"([A-Z&-]+)"', ts_banks[:ts_banks.index("]);")])), set(R.BANK_SYMBOLS))

days5 = weekdays(dt.date(2026, 6, 1), 6)
two = {"A1": "X", "A2": "X", "B1": "Y"}
prices = {d: {"A1": (100.0, 100.0), "A2": (50.0, 50.0), "B1": (10.0, 10.0)} for d in days5}
prices[days5[2]] = {"A1": (110.0, 100.0), "A2": (50.0, 50.0), "B1": (10.1, 10.0)}
prices[days5[3]] = {"A1": (55.0, 55.0), "A2": (50.0, 50.0), "B1": (12.12, 10.1)}      # A1 split 1:2, flat that day
sess, levels = R.build(prices, two, {"A1": 1.0, "A2": 2.0, "B1": 5.0})
near("a sector is its stocks weighted by value: +10% on half of X", levels["X"][2], 1050.0)
near("a split is not a fall", levels["X"][3], 1050.0)
ranks = R.SectorRanks(sess, levels, 2)
check("a day reads the close before it", [r[0] for r in ranks.ranking(days5[3])], ["X", "Y"])
check("... so Y's jump of that day counts from the next", [r[0] for r in ranks.ranking(days5[4])], ["Y", "X"])
near("the return is over the look-back", ranks.place(days5[4], "Y")[1], (12.12 / 10 - 1) * 100)
check("no ranking before there is enough behind it", (ranks.ranking(days5[2]), ranks.place(days5[2], "X")), ([], None))
check("the first close that can be ranked", ranks.first_day(), days5[2])

# ---------------- the pivots, the stop level, the volume price ----------------

piv = {"R3": 120.0, "R2": 112.36, "R1": 107.64, "P": 100.0, "S1": 92.36, "S2": 87.64, "S3": 80.0}
check("at P the stop is S2 (his example)", M.second_pivot_below(piv, 100.0), ("S2", 87.64))
check("between P and R1 it is S1", M.second_pivot_below(piv, 103.0), ("S1", 92.36))
check("between R1 and R2 it is P", M.second_pivot_below(piv, 110.0), ("P", 100.0))
check("between S1 and P it is S2", M.second_pivot_below(piv, 95.0), ("S2", 87.64))
check("under S2 there is no second one", M.second_pivot_below(piv, 85.0), None)

near("the volume price is the middle of the heaviest of 24 rows",
     M.heaviest_price([(100, 100, 5), (124, 124, 5), (110.2, 110.8, 50)], 24, 124), 110.5)
near("a minute's volume is shared over the rows it touched",
     M.heaviest_price([(100, 124, 240), (105.1, 105.9, 11), (110, 112, 20)], 24, 124), 105.5)
near("of two equal rows, the one nearer to the price", M.heaviest_price([(100, 100, 9), (124, 124, 9)], 24, 120), 123.5)
check("no volume, no price", M.heaviest_price([(100, 101, 0)], 24, 100), None)
near("a price that never moved", M.heaviest_price([(100, 100, 5)], 24, 100), 100.0)
check("an order sits on a tick, never above the row", (M.tick_down(110.5), M.tick_down(110.53), M.tick_down(110.549999)), (110.5, 110.5, 110.5))

week = weekdays(dt.date(2026, 6, 1), 15)
daily = [(d, 100, 110, 90, 100, 1) for d in week[:5]] + [(d, 100, 105, 95, 100, 1) for d in week[5:]]
one = M.Prices("X", daily)
near("this week's pivots come from last week", one.pivots(week[5])["R2"], 100 + 0.618 * 20)
near("and hold all week", one.pivots(week[9])["S1"], 100 - 0.382 * 20)
near("next week has its own", one.pivots(week[10])["S1"], 100 - 0.382 * 10)
check("the first week has none", one.pivots(week[0]), None)
split = M.Prices("X", daily, [(week[7], 0.5)])
near("a split puts the week before on the new scale", split.pivots(week[5])["P"], 50.0)
check("the factor of a day", (split.factor(week[6]), split.factor(week[7])), (0.5, 1.0))

# ---------------- the signals ----------------

STARTS = [(9 + (15 + 15 * i) // 60, (15 + 15 * i) % 60) for i in range(25)]
DAYS = weekdays(dt.date(2026, 3, 2), 60)
WIDE = [(d, 100, 110, 90, 100, 1) for d in DAYS]                     # every week: S1 92.36, P 100, R2 112.36


class Top:
    """A ranking that never changes."""
    def __init__(self, place=1):
        self.p = place

    def place(self, day, sector):
        return None if self.p is None else (self.p, 5.0)


def candles(price_of):
    return [(at(d, h, m), price_of(i, k)) for i, d in enumerate(DAYS) for k, (h, m) in enumerate(STARTS)]


def drift(i, k):
    """Falling slowly to 98, then rising from session 50: the 55 EMA crosses over the 144 soon after."""
    n = i * 25 + k
    return 102 - n * 4 / 1250 if i < 50 else 98 + (n - 1250) * 0.04


def signals(closes, place=1, volumes=None, daily=None, start=DAYS[45], end=DAYS[-1], actions=()):
    funnel, asked = defaultdict(int), []

    def vol(a, b):
        asked.append((a, b))
        return volumes(a, b) if volumes else [(a, 98.0, 98.0, 100), (a, 97.0, 97.0, 10), (a, 99.4, 99.4, 10)]
    got = M.find_signals(M.Prices("X", daily or WIDE, actions), closes, P1, "Sec", Top(place), start, end, funnel, vol)
    return got, funnel, asked


base = candles(drift)
got, funnel, asked = signals(base)
check("one cross in the range, one signal", (len(got), funnel["crosses"], funnel["all points met"]), (1, 1, 1))
sig = got[0]


def ema_path(closes, n):
    out, v = [], None
    for i in range(len(closes)):
        if i == n - 1:
            v = sum(c for _, c in closes[:n]) / n
        elif i >= n:
            v = v + (closes[i][1] - v) * 2 / (n + 1)
        out.append(v)
    return out


f, s = ema_path(base, 55), ema_path(base, 144)
k = next(i for i in range(144, len(base)) if f[i] > s[i] and f[i - 1] <= s[i - 1])
check("the signal is known when the cross candle closes", sig["at"], base[k][0] + dt.timedelta(minutes=15))
check("nothing after that minute is read for the volume", asked, [(at(DAYS[DAYS.index(sig["day"]) - 9], 9, 15), sig["at"])])
check("a range that never broke is read 10 sessions back, not more", (sig["rangeSessions"], sig["rangeFrom"]),
      (10, DAYS[DAYS.index(sig["day"]) - 9]))
near("the order sits at the heaviest price", sig["limit"], M.tick_down(M.heaviest_price([(98, 98, 100), (97, 97, 10), (99.4, 99.4, 10)], 24, 99)))
check("still waiting at the end: no cancel", sig["cancelAt"], None)

x = DAYS.index(sig["day"])


def with_close(session, candle, price):
    out = list(base)
    out[session * 25 + candle] = (out[session * 25 + candle][0], price)
    return out


got, funnel, _ = signals(with_close(x - 4, 0, 92.0))
check("one close under S1 in the 5th session back: no signal", (len(got), funnel["not in the range"]), (0, 1))
got, _, asked = signals(with_close(x - 5, 24, 92.0))
check("the last close of the 6th back is outside: 5 clean sessions are enough", [g["rangeSessions"] for g in got], [5])
check("... and the range starts right after it", asked[0][0], at(DAYS[x - 4], 9, 15))
got, _, asked = signals(with_close(x - 7, 11, 112.5))
check("a break in the middle of a day: the range starts with the next candle", (asked[0][0], got[0]["rangeSessions"]),
      (at(DAYS[x - 7], 12, 15), 8))
check("a sector in 3rd place counts, 4th does not", (len(signals(base, 3)[0]), len(signals(base, 4)[0])), (1, 0))
check("no ranking, no signal", (len(signals(base, None)[0]), signals(base, None)[1]["no sector ranking yet"]), (0, 1))
got, funnel, _ = signals(base, volumes=lambda a, b: [(a, 103.0, 103.0, 100), (a, 97.0, 97.0, 1)])
check("the price is under the volume price: no order", (len(got), funnel["price already under the high-volume price"]), (0, 1))
check("a signal before the range asked for is not taken", len(signals(base, start=DAYS[x + 1])[0]), 0)


def back_under(i, k):
    n = i * 25 + k
    return drift(i, k) if n < x * 25 + 25 else 94.0


got, _, _ = signals(candles(back_under))
f, s = ema_path(candles(back_under), 55), ema_path(candles(back_under), 144)
k2 = next(i for i in range(k + 1, len(base)) if f[i] < s[i])
check("the 55 back under the 144 cancels the order at that candle's close", got[0]["cancelAt"], base[k2][0] + dt.timedelta(minutes=15))

# A 1:2 split in the middle of the range: archive prices halve, the signal must not notice.
cut = DAYS[x - 3]
halved = [(t, c / 2 if t.date() >= cut else c) for t, c in base]
split_daily = [(d, 100, 110, 90, 100, 1) if d < cut else (d, 50, 55, 45, 50, 1) for d in DAYS]
got, _, _ = signals(halved, daily=split_daily, actions=[(cut, 0.5)],
                    volumes=lambda a, b: [(at(DAYS[x - 5], 10), 98.0, 98.0, 100), (at(cut, 10), 49.5, 49.5, 150), (at(cut, 11), 48.5, 48.5, 10)])
check("a split inside the range changes nothing but the scale", [(g["at"], g["scale"]) for g in got], [(sig["at"], 1.0)])
near("... and volume before it is counted in new shares (200 at 49 beat 150 at 49.5)", got[0]["limit"],
     M.tick_down(M.heaviest_price([(49, 49, 200), (49.5, 49.5, 150), (48.5, 48.5, 10)], 24, 49.5)))
jump = [(t, c * 0.5 if t.date() >= cut else c) for t, c in base]
check("the same fall without a factor restarts the averages: no signal out of it", len(signals(jump)[0]), 0)


# ---------------- the signals once more, written a second time, slowly ----------------

def slow_signals(closes, week_hlc, place_of, start, end):
    """Straight from the rules, looking everything up again at every candle."""
    fast, slow = ema_path(closes, 55), ema_path(closes, 144)
    all_days = sorted({t.date() for t, _ in closes})
    found = []
    for i in range(144, len(closes)):
        t = closes[i][0]
        if not (start <= t.date() <= end and fast[i] > slow[i] and fast[i - 1] <= slow[i - 1]):
            continue

        def inside(j):
            d = closes[j][0].date()
            monday = d - dt.timedelta(days=d.weekday())
            before = max((m for m in week_hlc if m < monday), default=None)
            if before is None:
                return False
            h, l, c = week_hlc[before]
            p = (h + l + c) / 3
            return p - 0.382 * (h - l) <= closes[j][1] <= p + 0.618 * (h - l)
        begin = i
        oldest = all_days[max(0, all_days.index(t.date()) - 9)]
        if not inside(i):
            continue
        while begin > 0 and closes[begin - 1][0].date() >= oldest and inside(begin - 1):
            begin -= 1
        fifth = all_days[all_days.index(t.date()) - 4] if all_days.index(t.date()) >= 4 else None
        first_of_fifth = min((q for q, _ in closes if q.date() == fifth), default=None)
        if first_of_fifth is None or closes[begin][0] > first_of_fifth:
            continue
        if place_of(t.date()) > 3:
            continue
        found.append((t + dt.timedelta(minutes=15), closes[begin][0]))
    return found


rng = random.Random(7)
total = agreed = 0
for trial in range(60):
    price, closes, by_week, rows = 100.0, [], {}, []
    for d in DAYS:
        day_prices = []
        for h, m in STARTS:
            if rng.random() < 0.02:
                continue                                                   # a candle that never traded
            price = max(20.0, price + rng.gauss(0, 0.22) + (100 - price) * 0.004)
            closes.append((at(d, h, m), round(price, 2)))
            day_prices.append(price)
        hi, lo, cl = max(day_prices) + 1.2, min(day_prices) - 1.2, day_prices[-1]
        rows.append((d, 0, hi, lo, cl, 1))
        monday = d - dt.timedelta(days=d.weekday())
        w = by_week.setdefault(monday, [hi, lo, cl])
        w[0], w[1], w[2] = max(w[0], hi), min(w[1], lo), cl
    places = {d: rng.randint(1, 6) for d in DAYS}
    ranks = types.SimpleNamespace(place=lambda day, sector, p=places: (p[day], 1.0))
    asked = []
    M.find_signals(M.Prices("X", rows), closes, P1, "S", ranks, DAYS[12], DAYS[-1], defaultdict(int),
                   lambda a, b: asked.append((b, a)) or [(a, 1.0, 1.0, 1)])
    want = slow_signals(closes, by_week, places.get, DAYS[12], DAYS[-1])
    total += len(want)
    agreed += asked == want
check("60 random stocks: the same signals and the same range starts as the slow version", agreed, 60)
check("... and there were enough of them to mean something", total >= 30, True)

# ---------------- the book, minute by minute ----------------

B = weekdays(dt.date(2026, 6, 1), 30)                # a Monday
BDAILY = [(d, 100, 110, 90, 100, 1) for d in weekdays(dt.date(2026, 5, 18), 45)]


def order(symbol="X", day=B[0], h=10, m=0, limit=100.0, place=1, cancel=None, scale=1.0):
    return {"symbol": symbol, "day": day, "at": at(day, h, m), "cancelAt": cancel, "limit": limit, "scale": scale,
            "close": 101.0, "emaFast": 100.5, "emaSlow": 100.4, "sector": "Sec", "sectorPlace": place,
            "sectorReturnPct": 4.0, "rangeFrom": day, "rangeSessions": 7}


def mins(day, *bars):
    """(hour, minute, open, high, low, close) -> archive minutes."""
    return [{"at": at(day, h, m), "open": o, "high": hi, "low": lo, "close": c, "volume": 1000} for h, m, o, hi, lo, c in bars]


def flat(day, h, m, p):
    return mins(day, (h, m, p, p, p, p))


def book(symbols=("X",), ledger=None, actions=None):
    return M.Book(ONE, {s: M.Prices(s, BDAILY, (actions or {}).get(s, ())) for s in symbols}, B, ledger)


b = book()
b.day(B[0], [order()], {"X": mins(B[0], (9, 59, 99, 99, 99, 99), (10, 0, 101, 101, 100.2, 101), (10, 1, 101, 101, 99.9, 100.5)),
                        "NIFTY": flat(B[0], 10, 1, 25000)})
p = b.open[0]
check("filled at the limit in the first minute that reaches it, not before the signal", (p.entry, p.entry_at), (100.0, at(B[0], 10, 1)))
check("Rs 40,000 of stock, Rs 10,000 of it his own", (p.qty, p.context["cash"]["ownMoney"], premium_of(p)), (400, 10000.0, 10000.0))
check("the stop at P is S2, on a tick", (p.stop, p.context["idea"]["stopPivot"]), (87.6, "S2"))
check("out by the 10th trading day", p.context["holdUntil"], B[9].isoformat())
r = p.risk_per_unit
near("R is the way to the stop", r, 12.4)

b.day(B[1], [], {"X": mins(B[1], (9, 15, 101, 100 + 1.99 * r, 101, 120))})
check("nothing moves before 2R", (p.stop, p.step), (87.6, 1))
b.day(B[2], [], {"X": mins(B[2], (9, 15, 120, 100 + 2 * r, 119.5, 124))})
near("at 2R the stop is at 1.5R", p.stop, 100 + 1.5 * r)
b.day(B[3], [], {"X": mins(B[3], (9, 15, 124, 100 + 2.99 * r, 120, 136))})
near("between 2R and 3R it stays there", p.stop, 100 + 1.5 * r)
b.day(B[4], [], {"X": mins(B[4], (9, 15, 136, 100 + 4.2 * r, 130, 150))})
near("a run past 4R puts it at 3.5R", p.stop, 100 + 3.5 * r)
check("the steps are kept", [(s["step"], round((s["stop"] - 100) / r, 2)) for s in p.ladder], [(2, 1.5), (4, 3.5)])
b.day(B[5], [], {"X": mins(B[5], (9, 15, 140, 141, 139, 140))})
check("a morning under the stop sells at the open", (p.exit_price, p.exit_reason, b.open), (140, "trail-stop", []))
check("days held and nights paid", (p.context["idea"]["daysHeld"], p.context["idea"]["interestDays"]), (6, 7))

b = book()
b.day(B[0], [order()], {"X": mins(B[0], (10, 0, 101, 130, 87, 88))})
check("a minute that fills and falls to the stop is a loss, whatever its high was",
      [(q.entry, q.exit_price, q.exit_reason) for q in b.closed], [(100.0, 87.6, "stop")])
b = book()
b.day(B[0], [order()], {"X": mins(B[0], (10, 0, 101, 130, 99, 100.5))})
check("the fill minute's high does not trail", b.open[0].stop, 87.6)
b.day(B[1], [], {"X": mins(B[1], (9, 15, 100, 130, 87.6, 120))})
check("a minute that touches the stop and 2R is a stop", (b.closed[0].exit_price, b.closed[0].exit_reason), (87.6, "stop"))

b = book()
b.day(B[0], [order()], {"X": flat(B[0], 15, 0, 101)})
b.day(B[1], [], {"X": mins(B[1], (9, 15, 98, 99, 97, 98))})
check("day 2 opens under the limit: bought at the open", (b.open[0].entry, b.open[0].trading_date), (98, B[1].isoformat()))
check("... with the stop counted from there: S1, then S2", b.open[0].context["idea"]["stopPivot"], "S2")
b = book()
for d in B[:3]:
    b.day(d, [order()] if d == B[0] else [], {"X": flat(d, 11, 0, 101 if d != B[2] else 99)})
check("not reached on day 1 or 2: gone on day 3", (b.open, dict(b.notes["skipped"])), ([], {"not filled in 2 days": 1}))
b = book()
b.day(B[0], [order(cancel=at(B[0], 11))], {"X": mins(B[0], (10, 59, 101, 101, 101, 101), (11, 0, 100, 100, 99, 99))})
check("cancelled at the close of the candle that crossed back", (b.open, sum(b.notes["skipped"].values())), ([], 1))
b = book()
b.day(B[4], [order(day=B[4])], {"X": flat(B[4], 15, 0, 101)})
b.prices["X"] = M.Prices("X", [x for x in BDAILY if x[0] < B[0]] + [(d, 100, 104, 98, 101, 1) for d in B[:5]])
b.day(B[5], [], {"X": flat(B[5], 9, 15, 99.9)})
near("bought on Monday: the stop is from the new week's pivots", b.open[0].stop, M.tick_down(101 - 0.618 * 6))

b = book()
b.day(B[0], [order()], {"X": flat(B[0], 10, 0, 100)})
for d in B[1:9]:
    b.day(d, [], {"X": flat(d, 10, 0, 103)})
check("still held on day 9", len(b.open), 1)
b.day(B[9], [], {"X": mins(B[9], (15, 14, 104, 104, 104, 104), (15, 15, 90, 90, 80, 80))})
check("sold on day 10 at the last price before 15:15", (b.closed[0].exit_price, b.closed[0].exit_reason, b.closed[0].context["idea"]["daysHeld"]),
      (104, "time-exit", 10))
b = book()
b.day(B[0], [order()], {"X": flat(B[0], 10, 0, 100)})
b.day(B[9], [], {"X": flat(B[9], 15, 14, 105)})
check("... also when the minutes end at 15:14 (closing auction)", (b.closed[0].exit_price, b.closed[0].exit_reason), (105, "time-exit"))
b = book(("X", "Y"))
b.day(B[0], [order()], {"X": flat(B[0], 10, 0, 100)})
b.day(B[9], [order("Y", B[9])], {"Y": flat(B[9], 15, 20, 101)})
check("no minutes of the stock on day 10: held until it trades again", len(b.open), 1)
b.day(B[10], [], {"X": flat(B[10], 9, 15, 97)})
check("... and out that day, at that day's price", (b.closed[0].exit_price, b.closed[0].exit_at), (97, at(B[10], 9, 15)))

names = [f"S{i}" for i in range(7)]
b = book(names)
b.day(B[0], [order(n, place=1 + (i == 0)) for i, n in enumerate(names)],
      {n: flat(B[0], 10, 0, 100) for n in names})
check("5 at most; in the same minute the stronger sector goes first", [q.symbol for q in b.open], ["S1", "S2", "S3", "S4", "S5"])
check("the others are missed trades", dict(b.notes["rejected"]), {"5 positions already open": 2})
b.day(B[1], [order("S0", B[1])], {**{n: flat(B[1], 9, 30, 100) for n in names[1:6]}, "S0": mins(B[1], (10, 1, 100, 100, 100, 100)),
                                  "S1": mins(B[1], (10, 0, 80, 80, 80, 80))})
check("a stop frees a place for the next order", [q.symbol for q in b.open], ["S2", "S3", "S4", "S5", "S0"])
b = book()
b.day(B[0], [order()], {"X": flat(B[0], 10, 0, 100)})
b.day(B[1], [order(day=B[1])], {"X": flat(B[1], 10, 0, 100)})
check("never two positions in one stock", (len(b.open), dict(b.notes["rejected"])), (1, {"already holding the stock": 1}))
b = book()
b.day(B[0], [order(limit=85.0)], {"X": flat(B[0], 10, 0, 85)})
check("no second pivot under the price: no trade", (b.open, dict(b.notes["rejected"])), ([], {"no second pivot under the entry": 1}))
b = book(("X",))
b.prices["X"] = M.Prices("X", [(d, 0, 55000, 45000, 50000, 1) for d, *_ in BDAILY])
b.day(B[0], [order(limit=50000.0)], {"X": flat(B[0], 10, 0, 50000)})
check("a share dearer than Rs 40,000 cannot be bought", dict(b.notes["rejected"]), {"one share is over the size of a trade": 1})

b = book(actions={"X": [(B[2], 0.5)]})
b.day(B[0], [order()], {"X": flat(B[0], 10, 0, 100)})
b.day(B[1], [], {"X": flat(B[1], 10, 0, 104)})
b.day(B[2], [], {"X": flat(B[2], 9, 15, 52.5)})
check("a split while held is not a fall to the stop", (len(b.open), b.open[0].last_price), (1, 105.0))
b.day(B[3], [], {"X": flat(B[3], 9, 15, 40)})
check("... and a real fall after it is, on the scale of the entry", (b.closed[0].exit_price, b.closed[0].profit), (80, -8000.0))
b = book()
b.day(B[0], [order()], {"X": flat(B[0], 10, 0, 100)})
b.day(B[1], [], {"X": flat(B[1], 9, 15, 55)})
check("a jump no factor explains closes at the price before it", (b.closed[0].exit_price, b.closed[0].exit_reason), (100, "corporate-action"))

led = Ledger(120000)
b = book(names, led)
b.day(B[0], [order(n) for n in names[:5]], {n: flat(B[0], 10, 0, 100) for n in names[:5]})
check("Rs 1,20,000 in the account holds all five", (len(b.open), led.skipped, round(led.free(b.open))), (5, 0, 10000))
led = Ledger(70000)
b = book(names, led)
b.day(B[0], [order(n) for n in names[:5]], {n: flat(B[0], 10, 0, 100) for n in names[:5]})
check("Rs 70,000 (the desk's default) would hold only three", (len(b.open), led.skipped), (3, 2))

# ---------------- a whole run ----------------


class Archive:
    """The functions of db.py the run asks, over one stock that signals and one that does not."""
    def __init__(self):
        self.spot = {}
        n = 0
        for i, d in enumerate(DAYS):
            for k, (h, m) in enumerate(STARTS):
                p, q = drift(i, k), drift(i, k + 1)
                for j in range(15):
                    t, v = at(d, h, m) + dt.timedelta(minutes=j), round(p + (q - p) * j / 15, 2)
                    if i == x + 1 and k >= 4:
                        v = round(v - min(1.5, ((k - 4) * 15 + j) * 0.02), 2)   # day 2 slides back to the volume
                    self.spot.setdefault(d, []).append({"at": t, "open": v, "high": v + 0.05, "low": v - 0.05, "close": v,
                                                        "volume": 5000 if abs(v - 98.6) < 0.15 else 100})
                    n += 1

    def patch(self):
        members = {"HERO": "Good", "DULL": "Good", "O1": "B", "O2": "C", "O3": "D", "O4": "E"}
        R.load_universe = lambda data_dir=None: (members, {s: 1.0 for s in members})
        R.read_closes = lambda conn, symbols, a, z: {
            d: {s: (101.0 if s in ("HERO", "DULL") else 100.0, 100.0) for s in members} for d in DAYS if a <= d <= z}
        db = M.db
        db.trading_days = lambda conn, a, z: [d for d in DAYS if a <= d <= z]
        db.corporate_actions = lambda conn, s, a, z: {}
        db.daily_ohlcv = lambda conn, s, a, z: {n: [w for w in WIDE if a <= w[0] <= z] for n in ("HERO", "DULL")}
        db.candle_closes = lambda conn, sym, a, z, minutes: [] if sym != "HERO" else [
            (t, [b for b in self.spot[t.date()] if b["at"] < t + dt.timedelta(minutes=15) and b["at"] >= t][-1]["close"])
            for t, _ in base if a <= t.date() <= z]
        db.minute_volumes = lambda conn, sym, a, z: [(b["at"], b["low"], b["high"], b["volume"])
                                                    for d in DAYS if a.date() <= d <= z.date() for b in self.spot[d] if a <= b["at"] < z]
        db.spot_bars = lambda conn, day, syms: {s: (self.spot[day] if s == "HERO" else flat(day, 9, 15, 25000 + DAYS.index(day)))
                                                for s in syms if s in ("HERO", "NIFTY")}


kept = {n: getattr(M.db, n) for n in ("trading_days", "corporate_actions", "daily_ohlcv", "candle_closes", "minute_volumes", "spot_bars")}
kept_r = (R.load_universe, R.read_closes)
Archive().patch()
seen = []
positions, rep = runner.run_range(None, ["MTF-1M"], DAYS[40], DAYS[56], {}, capital=120000, lot_step=35000, fixed_capital=True,
                                  spread_ticks=1, on_progress=lambda done, total, day: seen.append((done, total)))
check("one trade from end to end", (len(positions), rep["signals"], rep["sessions"]), (1, 1, 17))
t = positions[0]
idea = t.context["idea"]
check("bought on day 2, when it came back to the volume price", (t.trading_date, t.context["spread"]["entryLast"]),
      (DAYS[x + 1].isoformat(), idea["highVolumePrice"]))
check("with the 98.6 row the heaviest", abs(idea["highVolumePrice"] - 98.6) < 0.2, True)
check("its sector was first", (idea["sector"], idea["sectorPlace"]), ("Good", 1))
check("NIFTY is measured over the same days", idea["niftyPct"] is not None, True)
check("the run ran past its end only to close it", t.exit_reason in ("time-exit", "trail-stop", "eod-flatten"), True)
near("the balance is the capital plus the trade after MTF charges", rep["ledger"]["final"],
     round(120000 + t.profit - charges.of_position(t), 2), 0.011)
check("lots do not grow a Rs 10,000 position", (rep["ledger"]["lotStepRupees"], t.qty * t.context["spread"]["entryLast"] <= 40000), (None, True))
check("progress reaches the end", (seen[0], seen[-1]), ((0, 17), (17, 17)))
text = "\n".join(rep["ideaCheck"])
check("the check shows the funnel, the tables and the marks",
      all(w in text for w in ("HOW THE SIGNALS CAME ABOUT", "all points met", "By sector", "By year", "Marks", "RESULT", "0.041%")), True)
doc = results.trade_document(t, "run1")
check("stored as a stock bought on MTF", (doc["instrument"]["type"], doc["instrument"]["product"], doc["side"], doc["trigger"]["idea"]["sector"]),
      ("EQ", "MTF", "LONG", "Good"))
near("with its charges", doc["charges"], round(charges.of_position(t), 2))
check("and the spread left with the run", costs.spread_ticks(), 0)
positions, rep = runner.run_range(None, ["MTF-3M"], DAYS[40], DAYS[56], {})
check("3M needs 63 sessions of sectors: nothing here, and it says so",
      (len(positions), "The sector ranking needs 63 sessions" in "\n".join(rep["ideaCheck"])), (0, True))
for n, fn in kept.items():
    setattr(M.db, n, fn)
R.load_universe, R.read_closes = kept_r


# ---------------- what the archive is asked ----------------

class Asked:
    def __init__(self, rows):
        self.rows = rows

    def execute(self, sql, params=()):
        self.sql, self.params = " ".join(sql.split()), params
        return self.rows


utc = dt.timezone.utc
c = Asked([(dt.datetime(2026, 6, 1, 3, 45, tzinfo=utc), 10005)])
check("a candle comes back at its IST start, in rupees", M.db.candle_closes(c, "X", B[0], B[1]), [(at(B[0], 9, 15), 100.05)])
check("candles are counted from 09:15", c.params[1].timetz(), dt.time(9, 15, tzinfo=IST))
c = Asked([(dt.datetime(2026, 6, 1, 3, 45, tzinfo=utc), 9900, 10100, None)])
check("a minute's low, high and shares", M.db.minute_volumes(c, "X", at(B[0], 9, 15), at(B[0], 10)), [(at(B[0], 9, 15), 99.0, 101.0, 0)])
check("up to, not including, the signal's minute", ("ts < %s" in c.sql, c.params[2]), (True, at(B[0], 10)))

print(f"{passed} passed, {len(failed)} failed")
for line in failed:
    print("  FAIL  " + line)
sys.exit(1 if failed else 0)
