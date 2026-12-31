"""Entries until (2026-12-31, Gaurav: "open the gates of backtesting for A, B and C for all the time ...
previously we have a time constraint of 1 PM, now it should be till 3:15 PM"). Backtest only.

  - the setting: "HH:MM" from 09:16 to the 15:15 flatten; the rule's own 13:00 is no setting (a 13:00 run
    keeps the id it always had); refused for the 1-hour swing and the MTF swing, which have their own times
  - the run id: joins it only when set (|until=15:15) - key.ts pins the same ids (test-ledger-ts.mjs)
  - the replay: a signal at 13:20 is refused at 13:00 and taken till 15:15; strictly before the time, as the
    13:00 always was; the last entry is the 15:14 close and it is flat at 15:15
  - the analysis's rule check reads the run's time, so a 14:00 entry of a 15:15 run is not a "break"
  - the live desk's mirror keeps 13:00

    py -3.12 tests/test_entry_until.py
"""
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fake_archive import FakeArchive, Stock, at
from settings import GATE_FLOORS
from backtest import analysis
from backtest import strategies as S
from backtest.runner import entry_until_for, fingerprint, replay_session, run_key, run_range
from backtest.strategies import selection

DAY = dt.date(2026, 10, 15)
passed, failed = 0, []


def check(name, got, want):
    global passed
    if got == want:
        passed += 1
    else:
        failed.append(f"{name}\n      got  {got}\n      want {want}")


def refused(fn):
    try:
        fn()
    except SystemExit:
        return True
    return False


# ---------------- the setting ----------------
check("none, empty and the rule's own 13:00 are no setting",
      [entry_until_for(["A", "B", "C"], v) for v in (None, "", "13:00", " 13:00 ")], [None, None, None, None])
check("15:15 and any time in between are kept",
      [entry_until_for(["B"], v) for v in ("15:15", "14:30", "09:16", "12:00")], ["15:15", "14:30", "09:16", "12:00"])
check("the same for every desk variant and NIFTY's",
      [entry_until_for([s], "15:15") for s in ("A-ATR600", "B-ATR600", "A-ATR600U", "B-BATR", "B-NBATR")],
      ["15:15"] * 5)
check("after the 15:15 flatten, at or before the open, or not a time: refused",
      [refused(lambda v=v: entry_until_for(["B"], v)) for v in ("15:16", "15:30", "09:15", "9:30", "25:00", "3pm")],
      [True] * 6)
check("the 1-hour swing and the MTF swing refuse it (their own entry times)",
      (refused(lambda: entry_until_for(["A-H1", "B-H1"], "15:15")), refused(lambda: entry_until_for(["MTF-1M"], "15:15"))),
      (True, True))
check("... but not when it is left out", (entry_until_for(["A-H1"], None), entry_until_for(["MTF-1M"], "")), (None, None))
check("every desk-family rule's own cutoff is 13:00 (key.ts / entryUntil.ts read 13:00 as no setting)",
      {s["params"]["entryCutoffIst"] for s in S.ALL_STRATEGIES if not S.is_hour_swing(s) and not S.engine_of(s)},
      {"13:00"})
check("the live desk's mirror keeps 13:00 and matches registry.ts",
      (S.BREAKOUT_RETRACE_21EMA["params"]["entryCutoffIst"], S.BREAKDOWN_RETRACE_21EMA["params"]["entryCutoffIst"],
       S.check_against_registry()), ("13:00", "13:00", []))

# ---------------- the run id ----------------
legs = ["A", "B", "C"]
base = run_key(legs, "2025-10-23", "2026-11-12", 35000, None, 1, True, None)
check("no setting: the id every run had", run_key(legs, "2025-10-23", "2026-11-12", 35000, None, 1, True, None, None, None),
      base)
check("entries until 15:15: its own id (key.ts pins the same)",
      run_key(legs, "2025-10-23", "2026-11-12", 35000, None, 1, True, None, None, "15:15"), "82491163ed69e0e3")
check("with top 15 and a daily limit: limit, top, then the time (key.ts pins the same)",
      run_key(legs, "2025-10-23", "2026-11-12", 35000, None, 1, True, 2500, 15, "15:15"), "5160cf1cd2bf9a6f")
fp13 = fingerprint(legs, "2025-10-23", "2026-11-12", GATE_FLOORS, "rev", 35000, None, 1, True, None, None, "13:00")
fp15 = fingerprint(legs, "2025-10-23", "2026-11-12", GATE_FLOORS, "rev", 35000, None, 1, True, None, None, "15:15")
check("the fingerprint: 13:00 is the old run, 15:15 its own and on the record",
      (fp13[0], "entryUntilIst" in fp13[1], fp15[0], fp15[1]["entryUntilIst"]),
      (base, False, run_key(legs, "2025-10-23", "2026-11-12", 35000, None, 1, True, None, None, "15:15"), "15:15"))
check("run_range refuses it for the 1-hour swing before reading anything",
      refused(lambda: run_range(None, ["B-H1"], DAY, DAY, GATE_FLOORS, entry_until="15:15")), True)


# ---------------- whole sessions ----------------
# B: LONGY holds S1 (977.08) and crosses R1 (1,022.92) while over the 21 EMA - at the minute `cross`. Every
# minute is 6 wide (3 each side of its close), so the 5-min ATR is still alive in the afternoon - flat
# minutes would run it down to nothing and B-BATR's stop would fail the step-cost check.
def chain_dict():
    return {float(k): (1000.0, 100.0) if k == 1020 else (100.0, 1000.0) if k == 980 else (500.0, 500.0)
            for k in range(900, 1121, 10)}


def day_minutes():
    return [at(DAY, 9, 15) + dt.timedelta(minutes=i) for i in range(375)]          # 09:15 .. 15:29


def b_stock(cross):
    prices = {m: (1025.0 if m >= cross else 1000.0) for m in day_minutes()}
    premium = {m: (30.0, 30.0, 30.0, 30.0) for m in day_minutes()}
    return Stock(symbol="LONGY", ohlc=(1030.0, 970.0, 1000.0), chain=chain_dict(), prices=prices, seed=1000.0,
                 atm=1020.0, premium=premium, history=((1010.0, 990.0, 1000.0),) * 14, seed_range=6.0,
                 wicks={m: (v + 3.0, v - 3.0) for m, v in prices.items()})


def trades(cross, setups=("B",), until=None):
    ids, chosen = selection(list(setups))
    return replay_session(FakeArchive(DAY, [b_stock(cross)]), DAY, [S.STRATEGIES[s] for s in ids], GATE_FLOORS,
                          setups=chosen, entry_until=until)[0]


def hhmm(t):
    return t.strftime("%H:%M") if t else None


check("a 09:20 cross: taken either way (control)",
      ([hhmm(p.entry_at) for p in trades(at(DAY, 9, 20))], [hhmm(p.entry_at) for p in trades(at(DAY, 9, 20), until="15:15")]),
      (["09:20"], ["09:20"]))
late = at(DAY, 13, 20)
check("a 13:20 cross: refused under the rule's 13:00", trades(late), [])
check("... taken with entries until 15:15", [(p.setup, hhmm(p.entry_at)) for p in trades(late, until="15:15")],
      [("B", "13:20")])
check("... B-BATR too", [(p.setup, hhmm(p.entry_at)) for p in trades(late, ("B-BATR",), until="15:15")],
      [("B-BATR", "13:20")])
check("strictly before the time: until 13:20 refuses the 13:20 close, 13:21 takes it",
      (trades(late, until="13:20"), [hhmm(p.entry_at) for p in trades(late, until="13:21")]), ([], ["13:20"]))
last = trades(at(DAY, 15, 14), until="15:15")
# Flat at 15:15 = out at the last close before it, the 15:14 bar's - the close it was entered on. So the last
# minute's entry is in and out at once and pays only its costs: what "till 15:15" means with a 15:15 flatten.
check("the 15:14 close is the last entry, and the 15:15 flatten closes it on that same close",
      [(hhmm(p.entry_at), hhmm(p.exit_at), p.exit_reason, p.exit_price == p.entry) for p in last],
      [("15:14", "15:14", "eod-flatten", True)])
check("a 15:15 cross: nothing, even till 15:15", trades(at(DAY, 15, 15), until="15:15"), [])


# ---------------- the analysis's rule check ----------------
def doc(entry_hm):
    ms = lambda h, m: int(at(DAY, h, m).timestamp() * 1000)
    return {"strategyId": "breakout-retrace-21ema", "setup": "B", "trigger": {}, "symbol": "LONGY",
            "tradingDate": DAY.isoformat(), "qty": 250, "riskPerUnit": 2.2,
            "buy": {"at": ms(*entry_hm), "price": 30.0}, "sell": {"at": ms(15, 15), "price": 30.0}}


def flags(run):
    cards = [{"flags": []}]
    analysis.compliance([doc((14, 0))], cards, run)
    return cards[0]["flags"]


check("a 14:00 entry breaks the rule's 13:00", flags({}), ["entry 14:00 at or after the 13:00 cutoff"])
check("... and not a run's 15:15", flags({"entryUntilIst": "15:15"}), [])

print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL  " + f)
sys.exit(1 if failed else 0)
