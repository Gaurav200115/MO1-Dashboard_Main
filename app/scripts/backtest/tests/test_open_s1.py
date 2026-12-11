"""Opened below P, 1-minute close below S1 -> ATM put (open_s1.py) - S1-0930 / S1-0945. Backtest only.

What this file pins down:

  - daily Fibonacci P and S1 from the previous session; the 09:15 open must be below P and above S1
  - the first 1-minute CLOSE below S1 buys the ATM put, 1 lot, at that minute's close; candles
    from 09:16 (v2) starting before 09:30 (S1-0930) / 09:45 (S1-0945) only
  - v2: no trade books more than -600 a lot, gap or spread included
  - stop Rs 600; +600 -> cost, +1,200 -> +600, every +600 more; no fixed target; trails after the cutoff
  - one trade a stock a day; no limit on trades open at once; flat 15:15; ledger can refuse
  - each version runs alone; the dashboard lists the same setups

    py -3.12 tests/test_open_s1.py
"""
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fake_archive import FakeArchive, Stock, at as at_day
from backtest import open_s1
from backtest import strategies as S
from backtest.config import ist_time
from backtest.ledger import Ledger
from backtest.levels import fib_pivots
try:                                     # results.py imports pymongo; the VPS has it, a laptop may not
    import pymongo  # noqa: F401
except ImportError:
    import types
    sys.modules["pymongo"] = types.SimpleNamespace(MongoClient=None, ReturnDocument=None, UpdateOne=None)
from backtest.results import trade_document
from backtest.runner import replay_session
from backtest.strategies import selection

passed, failed = 0, []


def check(name, got, want):
    global passed
    if got == want:
        passed += 1
    else:
        failed.append(f"{name}\n      got  {got}\n      want {want}")


DAY = dt.date(2026, 10, 15)
R930, R945 = S.OPEN_S1_0930, S.OPEN_S1_0945
FLOORS = {"entry_minute_lots_min": 0, "entry_minute_lots_clear": 0, "day_contracts_min": 0,
          "day_contracts_clear": 0, "turnover_median_min": 0, "turnover_median_clear": 0,
          "atm_oi_lots_min": 0, "atm_oi_lots_clear": 0}


def at(h, m):
    return at_day(DAY, h, m)


# Previous session 1,030 / 970 / 1,000: P = 1,000, S1 = 1,000 - 0.382 x 60 = 977.08.
OHLC = (1030.0, 970.0, 1000.0)
PIV = fib_pivots(*OHLC)


def path(points, end=(15, 29)):
    """[(hh, mm, value)] held minute to minute from 09:15 to `end`."""
    out, pts = {}, sorted(points)
    m = at(9, 15)
    while m <= at(*end):
        v = None
        for h, mm, x in pts:
            if m >= at(h, mm):
                v = float(x)
        out[m] = v
        m += dt.timedelta(minutes=1)
    return out


def premium(points, end=(15, 29)):
    """Option bars from a held path; a minute's low/high are its own close, unless the step
    into it trades through - then the minute runs from the previous close to the new one."""
    held = path(points, end)
    out, last = {}, None
    for m, c in held.items():
        o = last if last is not None else c
        out[m] = (o, max(o, c), min(o, c), c)
        last = c
    return out


def stock(symbol, spot, prem=None, lot=250, ohlc=OHLC, volume=5000):
    return Stock(symbol=symbol, ohlc=ohlc, chain={float(k): (500.0, 500.0) for k in range(900, 1121, 10)},
                 prices=path(spot), seed=1000.0, atm=980.0,
                 premium=premium(prem or [(9, 15, 25)]), lot=lot, skew_per_strike=0.0, volume=volume)


def run(stocks, rule=R930, ledger=None):
    return replay_session(FakeArchive(DAY, stocks), DAY, [rule], FLOORS, ledger=ledger)


def trades(stocks, rule=R930, ledger=None):
    return [(p.symbol, p.option_type, p.entry_at.strftime("%H:%M"), p.exit_reason, round(p.profit))
            for p in run(stocks, rule, ledger)[0]]


# ---------------- the definition ----------------
check("pivots: P 1,000, S1 977.08", (round(PIV["P"], 2), round(PIV["S1"], 2)), (1000.0, 977.08))
check("two versions (v2): setups, 09:16 start, cutoffs, flat 15:15, ATM put, 1 lot, max loss 600",
      [(r["version"], r["setups"], r["sides"], r["params"]["firstEntryIst"], r["params"]["entryCutoffIst"],
        r["params"]["flattenIst"], r["risk"]["moneyness"], r["risk"]["lots"], r["risk"]["maxLossRupees"])
       for r in (R930, R945)],
      [(2, ["S1-0930"], {"S1-0930": "SHORT"}, "09:16", "09:30", "15:15", "ATM", 1, 600),
       (2, ["S1-0945"], {"S1-0945": "SHORT"}, "09:16", "09:45", "15:15", "ATM", 1, 600)])
check("risk: Rs 600, ladder 1:1 from +1R to cost", {k: R930["risk"][k] for k in
      ("rupeesPerTrade", "rewardMultiple", "trailStartMultiple", "trailLockMultiple", "trail")},
      {"rupeesPerTrade": 600, "rewardMultiple": 1, "trailStartMultiple": 1, "trailLockMultiple": 0,
       "trail": "ladder"})
check("each runs alone", (selection(["S1-0930"])[0], selection(["S1-0945"])[0]),
      (["open-below-p-s1-break-0930"], ["open-below-p-s1-break-0945"]))
for mix in (["S1-0930", "S1-0945"], ["S1-0930", "A"], ["S1-0945", "C-ATR600"]):
    try:
        selection(mix)
        refused = False
    except SystemExit:
        refused = True
    check(f"refused: {'+'.join(mix)}", refused, True)


# ---------------- the entry candle on its own ----------------
def bar(h, m, o, c):
    return {"at": at(h, m), "open": o, "high": max(o, c), "low": min(o, c), "close": c}


cut = ist_time("09:30")
check("close exactly on S1 is not below it",
      open_s1.find_signal([bar(9, 15, 990, 990), bar(9, 16, 990, 980), bar(9, 17, 980, 980)], 1000, 980, cut),
      (None, "no 1-min close below S1 before the cutoff"))
check("a wick under S1 that closes above is not a break",
      open_s1.find_signal([bar(9, 15, 990, 990), {"at": at(9, 16), "open": 990, "high": 990, "low": 970,
                                                   "close": 985}], 1000, 980, cut),
      (None, "no 1-min close below S1 before the cutoff"))
check("open exactly at P: no trade", open_s1.find_signal([bar(9, 15, 1000, 970)], 1000, 980, cut),
      (None, "opened at or above P"))
check("no 09:15 bar: open unknown", open_s1.find_signal([bar(9, 16, 990, 970)], 1000, 980, cut),
      (None, "no 09:15 bar - open unknown"))
first = ist_time("09:16")
check("v2: the 09:15 candle never enters", open_s1.find_signal([bar(9, 15, 990, 975)], 1000, 980, cut, first),
      (None, "no 1-min close below S1 before the cutoff"))
check("v2: 09:15 closes below S1 -> the next close below S1 from 09:16 enters",
      open_s1.find_signal([bar(9, 15, 990, 975), bar(9, 16, 975, 985), bar(9, 17, 985, 978)], 1000, 980, cut,
                          first)[0]["at"], at(9, 17))


# ---------------- whole sessions: who trades ----------------
DROP = [(9, 15, 990), (9, 20, 975)]                      # opens 990, closes under 977.08 at 09:20
check("opens 990 (P 1,000 / S1 977.08), close 975 at 09:20: ATM put at 09:20",
      trades([stock("ALPHA", DROP)]), [("ALPHA", "PE", "09:20", "eod-flatten", 0)])
pos = run([stock("ALPHA", DROP)])[0][0]
check("fill = the put's close that minute (ATM 970 at spot 975), qty 1 lot, stop 600/250 = 2.40 under",
      (pos.entry, pos.qty, round(pos.stop, 2), round(pos.risk_per_unit, 2), pos.strike), (25.0, 250, 22.6, 2.4, 970.0))
check("opens at 1,005 (above P): no trade", trades([stock("ALPHA", [(9, 15, 1005), (9, 20, 975)])]), [])
check("opens at 975 (gap under S1): no trade, even though it closes under S1",
      trades([stock("ALPHA", [(9, 15, 975), (9, 20, 970)])]), [])
check("v2: whole session - first close under S1 at 09:16: entry 09:16",
      trades([stock("ALPHA", [(9, 15, 990), (9, 16, 975)])]), [("ALPHA", "PE", "09:16", "eod-flatten", 0)])
check("never closes under S1: no trade", trades([stock("ALPHA", [(9, 15, 990), (9, 20, 978)])]), [])

LATE = [(9, 15, 990), (9, 35, 975)]
check("S1 close at 09:35: S1-0930 no trade", trades([stock("ALPHA", LATE)], R930), [])
check("... S1-0945 takes it at 09:35", trades([stock("ALPHA", LATE)], R945), [("ALPHA", "PE", "09:35", "eod-flatten", 0)])
check("09:29 candle is the last for S1-0930", trades([stock("ALPHA", [(9, 15, 990), (9, 29, 975)])]),
      [("ALPHA", "PE", "09:29", "eod-flatten", 0)])
check("09:30 candle is too late for S1-0930", trades([stock("ALPHA", [(9, 15, 990), (9, 30, 975)])]), [])
check("09:44 is the last for S1-0945, 09:45 too late",
      (trades([stock("ALPHA", [(9, 15, 990), (9, 44, 975)])], R945),
       trades([stock("ALPHA", [(9, 15, 990), (9, 45, 975)])], R945)),
      ([("ALPHA", "PE", "09:44", "eod-flatten", 0)], []))
check("went above P after the open, then under S1: still the open that counts",
      trades([stock("ALPHA", [(9, 15, 990), (9, 17, 1004), (9, 22, 975)])]),
      [("ALPHA", "PE", "09:22", "eod-flatten", 0)])

# ---------------- the stop and the 1:1 trail ----------------
check("premium falls 25 -> 22: stopped at 22.60, -600",
      trades([stock("ALPHA", DROP, [(9, 15, 25), (9, 40, 22)])]), [("ALPHA", "PE", "09:20", "stop", -600)])
check("+600 (27.40) moves the stop to cost; back to 24: out at cost, 'breakeven'",
      trades([stock("ALPHA", DROP, [(9, 15, 25), (9, 30, 27.4), (9, 50, 24)])]),
      [("ALPHA", "PE", "09:20", "breakeven", 0)])
check("+1,200 (29.80) locks +600 (27.40); back to 26: out at +600",
      trades([stock("ALPHA", DROP, [(9, 15, 25), (9, 30, 29.8), (9, 50, 26)])]),
      [("ALPHA", "PE", "09:20", "trail-stop", 600)])
check("+1,750 (32.00) is short of +1,800: the stop stays at +600",
      trades([stock("ALPHA", DROP, [(9, 15, 25), (9, 30, 32), (9, 50, 26)])]),
      [("ALPHA", "PE", "09:20", "trail-stop", 600)])
check("+1,800 (32.20) locks +1,200 (29.80)",
      trades([stock("ALPHA", DROP, [(9, 15, 25), (9, 30, 32.2), (9, 50, 26)])]),
      [("ALPHA", "PE", "09:20", "trail-stop", 1200)])
pos = run([stock("ALPHA", DROP, [(9, 15, 25), (9, 30, 32.2), (9, 50, 26)])])[0][0]
check("the ladder: cost at +600, +600 at +1,200, +1,200 at +1,800",
      [(s["step"], round(s["stop"], 2), s["locked"]) for s in pos.ladder], [(2, 25.0, 0), (3, 27.4, 600), (4, 29.8, 1200)])
check("a +1,200 jump in one minute clears both rungs",
      trades([stock("ALPHA", DROP, [(9, 15, 25), (9, 30, 29.8), (9, 31, 26)])]),
      [("ALPHA", "PE", "09:20", "trail-stop", 600)])
check("the trail keeps working after the cutoff (rungs at 11:00, out at 12:00)",
      trades([stock("ALPHA", DROP, [(9, 15, 25), (11, 0, 29.8), (12, 0, 26)])]),
      [("ALPHA", "PE", "09:20", "trail-stop", 600)])
check("still open at 15:15: squared off on the last price",
      [(p.exit_reason, p.exit_at.strftime("%H:%M"), round(p.profit)) for p in
       run([stock("ALPHA", DROP, [(9, 15, 25), (14, 0, 26)])])[0]], [("eod-flatten", "15:14", 250)])
# v2: never more than -600 a lot booked.
GAP = premium([(9, 15, 25)])
for h, m in [(9, 40 + i) for i in range(20)] + [(10, i) for i in range(60)]:
    GAP[at(h, m)] = (20.0, 20.0, 20.0, 20.0)                 # 09:40 OPENS at 20, under the 22.60 stop
gap = stock("ALPHA", DROP)
gap.premium = GAP
p = run([gap])[0][0]
check("v2: a minute that gaps through the stop (opens 20) is booked at -600, not -1,250",
      (p.exit_reason, round(p.exit_price, 2), round(p.profit, 2), p.context["lossCapped"]),
      ("stop", 22.6, -600.0, {"exitPrice": 20.0, "profit": -1250.0}))
from backtest import costs
costs.configure(1)
big = run([stock("ALPHA", DROP, [(9, 15, 25), (9, 40, 22)], lot=1250)])[0][0]
flat = run([stock("ALPHA", DROP, [(9, 15, 25), (9, 40, 24.6)], lot=1250)])[0][0]
win = run([stock("ALPHA", DROP, [(9, 15, 25), (9, 30, 29.8), (9, 50, 26)])])[0][0]
costs.configure(0)
check("v2: with 1 tick of spread, lot 1,250 - a stop is still -600 (spread would make it -725)",
      (big.exit_reason, round(big.profit, 2), big.context["lossCapped"]["profit"]), ("stop", -600.0, -725.0))
check("v2: a 15:15 square-off losing more than 600 after the spread is capped too",
      (flat.exit_reason, round(flat.profit, 2)), ("eod-flatten", -600.0))
check("v2: the cap never touches a winner (spread still paid: +600 -> +575)",
      (round(win.profit, 2), "lossCapped" in win.context), (575.0, False))
check("lot 1,250: stop 0.48 points under", round(run([stock("ALPHA", DROP, lot=1250)])[0][0].stop, 2), 24.52)

# ---------------- one a stock, no limit across stocks ----------------
check("stopped out, then closes under S1 again: no second trade",
      trades([stock("ALPHA", [(9, 15, 990), (9, 20, 975), (9, 22, 985), (9, 25, 975)],
                    [(9, 15, 25), (9, 21, 22)])]),
      [("ALPHA", "PE", "09:20", "stop", -600)])
FIVE = [stock(s, DROP) for s in ("AAA", "BBB", "CCC", "DDD", "EEE")]
check("five stocks signal together: all five taken (no open-trade limit)", len(run(FIVE)[0]), 5)
closed, notes = run(FIVE + [stock("FFF", [(9, 15, 1005)]), stock("GGG", [(9, 15, 975)])])
check("skips counted by reason",
      (notes["signals"], dict(notes["skipped"])),
      (5, {"stock-days opened at or above P": 1, "stock-days opened at or below S1": 1}))
check("the gate still applies: no volume at the entry minute -> rejected",
      (trades([stock("ALPHA", DROP, volume=0)]), dict(run([stock("ALPHA", DROP, volume=0)])[1]["rejected"])),
      ([], {"never-traded": 1}))

# ---------------- the capital ledger ----------------
ledger = Ledger(30000)
ledger.start_day(DAY)
closed, notes = run([stock(s, DROP) for s in ("AAA", "BBB", "CCC")], ledger=ledger)
check("Rs 30,000 (Rs 15,000 usable): two puts at 6,250 fit, the third is refused",
      (len(closed), notes["rejected"].get("not enough capital (ledger)")), (2, 1))

# ---------------- the stored trade ----------------
doc = trade_document(run([stock("ALPHA", DROP)])[0][0], "test")
check("trade stores the open, P, S1, signal close and cutoff",
      doc["trigger"]["openS1"], {"open": 990.0, "P": 1000.0, "S1": 977.08, "signalClose": 975.0, "cutoff": "09:30"})
check("trade level = S1 support", (doc["trigger"]["level"]["pivot"], doc["trigger"]["level"]["kind"]), ("S1", "support"))

# ---------------- the dashboard lists the same setups ----------------
root = Path(__file__).resolve().parents[3]
text = (root / "src" / "lib" / "backtest" / "setups.ts").read_text(encoding="utf-8")
for r in (R930, R945):
    setup = r["setups"][0]
    body = text.split(f'setup: "{setup}"', 1)
    body = body[1].split("}", 1)[0] if len(body) == 2 else ""
    check(f"setups.ts lists {setup}", (f'strategy: "{r["id"]}"' in body, "version: 2," in body,
                                       "standalone: true" in body, 'book: "open-s1"' in body,
                                       'side: "SHORT"' in body), (True, True, True, True, True))
picker = (root / "src" / "components" / "Backtest.tsx").read_text(encoding="utf-8")
check("pinned in the picker", '"open-s1"' in picker, True)

print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL  " + f)
sys.exit(1 if failed else 0)
