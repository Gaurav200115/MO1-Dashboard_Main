"""B on the ATR stop on NIFTY, A-NBATR / B-NBATR / C-NBATR (2026-12-31, Gaurav: "let's try this BATR in the
Nifty as well").

  - the definition: A-BATR / B-BATR / C-BATR exactly (the desk's long v14 / short v10, B on A's and C's ATR
    stop), with the NIFTY switches A/B/C-NIFTY used: NIFTY's weekly options, no per-stock or 15-a-day cap,
    the stock-liquidity checks skipped; no re-arm, so each setup at most once a day
  - whole sessions on NIFTY's stand-in archive (fake_nifty): B-NBATR buys the weekly ATM call, 1 lot of 65,
    with NIFTY's 5-min ATR stop capped at Rs 1,000 and the Rs 600 ladder; A fires once, not twice; A and B
    both trade the same day; expiry day trades the contract expiring that day; entries till 15:00 here too
  - runs alone or as the three, never with the stock legs; top stocks refused (one index)
  - setups.ts lists the same three legs on the NIFTY instrument

    py -3.12 tests/test_nifty_batr.py
"""
import datetime as dt
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fake_nifty import DAY, NiftyArchive, at, path
from settings import GATE_FLOORS
from backtest import atr_stop
from backtest import strategies as S
from backtest.runner import replay_session, run_range
from backtest.strategies import risk_of, selection

passed, failed = 0, []


def check(name, got, want):
    global passed
    if got == want:
        passed += 1
    else:
        failed.append(f"{name}\n      got  {got}\n      want {want}")


NL, NS = S.NIFTY_B_ATR_LONG, S.NIFTY_B_ATR_SHORT
BL, BS = S.B_ATR_LONG, S.B_ATR_SHORT

# ---------------- the definition ----------------
check("setups, legs, book, version, instrument",
      (NL["setups"], NS["setups"], NL["legs"], NS["legs"], NL["book"], NS["book"], NL["version"], NS["version"],
       NL["backtestOnly"], NL["instrument"], NS["instrument"]),
      (["A-NBATR", "B-NBATR"], ["C-NBATR"], {"A-NBATR": "A", "B-NBATR": "B"}, {"C-NBATR": "C"}, "nifty-b-atr",
       "nifty-b-atr", 1, 1, True, "NIFTY", "NIFTY"))
check("ids", (NL["id"], NS["id"]), ("nifty-breakout-retrace-21ema-batr", "nifty-breakdown-retrace-21ema-batr"))
check("entry params: -BATR's (the desk's live ones) with only the NIFTY switches changed",
      ({k: v for k, v in NL["params"].items() if k not in S.NIFTY_BATR_PARAMS},
       {k: v for k, v in NS["params"].items() if k not in S.NIFTY_BATR_PARAMS}),
      ({k: v for k, v in BL["params"].items() if k not in S.NIFTY_BATR_PARAMS},
       {k: v for k, v in BS["params"].items() if k not in S.NIFTY_BATR_PARAMS}))
check("the NIFTY switches", {k: NL["params"][k] for k in S.NIFTY_BATR_PARAMS},
      {"instrument": "NIFTY", "maxTradesPerDay": None, "maxTradesPerSymbolPerDay": None, "skipStockLiquidity": True})
check("no re-arm, no expiry-day skip, no shared daily cap (each setup once a day, expiry day traded)",
      [NL["params"].get(k) for k in ("rearmAfterSignal", "skipExpiryDay", "maxTradesPerDayBook")], [None, None, None])
check("the desk's ATR600U entry and wick rule for A and C, 13:00 as the desk",
      ({k: NL["params"][k] for k in S.U_ENTRY_PARAMS}, NL["params"]["entryCutoffIst"]), (S.U_ENTRY_PARAMS, "13:00"))
check("every leg's risk is -BATR's: the capped 5-min ATR, cost at +900, the Rs 600 ladder",
      [risk_of(NL, "A-NBATR"), risk_of(NL, "B-NBATR"), risk_of(NS, "C-NBATR")],
      [risk_of(BL, "A-BATR"), risk_of(BL, "B-BATR"), risk_of(BS, "C-BATR")])
check("... which for B is the desk's risk with U_STOP_RISK on top", risk_of(NL, "B-NBATR"),
      dict(S.SHARED_RISK, **S.U_STOP_RISK))
check("the ATR stop applies to all three", [atr_stop.applies(NL, "A-NBATR"), atr_stop.applies(NL, "B-NBATR"),
                                            atr_stop.applies(NS, "C-NBATR")], [True, True, True])
check("-BATR on stocks is untouched", (BL["params"].get("instrument"), BL["params"]["maxTradesPerSymbolPerDay"],
                                       BL["book"]), (None, 1, "desk-b-atr"))
check("the live desk's registry mirror is untouched", S.check_against_registry(), [])


def refused(fn):
    try:
        fn()
    except SystemExit:
        return True
    return False


check("A-NBATR B-NBATR C-NBATR run together", selection(["A-NBATR", "B-NBATR", "C-NBATR"])[0],
      ["nifty-breakdown-retrace-21ema-batr", "nifty-breakout-retrace-21ema-batr"])
check("B-NBATR runs alone", selection(["B-NBATR"])[1], {"nifty-breakout-retrace-21ema-batr": {"B-NBATR"}})
check("never with the stock legs (desk, -BATR)",
      (refused(lambda: selection(["B-NBATR", "B-BATR"])), refused(lambda: selection(["A", "B-NBATR"]))), (True, True))
check("top stocks refused: one index",
      refused(lambda: run_range(None, ["B-NBATR"], DAY, DAY, GATE_FLOORS, top_stocks=15)), True)

ts = (Path(__file__).resolve().parents[3] / "src" / "lib" / "backtest" / "setups.ts").read_text(encoding="utf-8")
block = ts[ts.index("B on the ATR stop, on NIFTY (2026-12-31"):ts.index("The 1-hour swing (2026-12-24")]
rows = re.findall(r'\["([ABC])", "([\w-]+)", "[^"]*", "(LONG|SHORT)"\]', block)
check("setups.ts lists the same three legs, strategies and sides",
      sorted((f"{leg}-NBATR", f"nifty-{sid}-batr", side) for leg, sid, side in rows),
      sorted((s, m["strategy"], m["side"]) for s, m in S.SETUPS.items() if s.endswith("-NBATR")))
check("... at version 1 in book nifty-b-atr, on the NIFTY instrument",
      ('book: "nifty-b-atr"' in block, "version: 1," in block, 'instrument: "NIFTY"' in block), (True, True, True))


# ---------------- whole sessions ----------------
# fake_nifty: P 24000, R1 24229.20 (OI at 24250), S1 23770.80 (OI at 23750), lot 65, NIFTY's 5-min ATR 20.
# TWICE: R1 broken at 09:20, back under at 09:25, back over at 09:30, under again at 09:35 - the second
# re-break a re-armed leg (-NATR2) would also take. B crosses P and R1 at 09:20 holding S1, over the EMA.
TWICE = path([(15, 19, 24000), (20, 24, 24260), (25, 25, 24050), (26, 26, 24075),
              (27, 29, 24075), (30, 34, 24260), (35, 35, 24080), (36, 59, 24105)])


def run(prices, setups, until=None, **kw):
    ids, chosen = selection(list(setups))
    return replay_session(NiftyArchive(prices, **kw), DAY, [S.STRATEGIES[s] for s in ids], GATE_FLOORS,
                          setups=chosen, entry_until=until)


def hhmm(t):
    return t.strftime("%H:%M") if t else None


b, notes = run(TWICE, ["B-NBATR"])
check("B-NBATR: one trade, at the 09:20 cross", [(p.setup, hhmm(p.entry_at)) for p in b], [("B-NBATR", "09:20")])
t = b[0]
stop = t.context.get("atrStop") or {}
check("... NIFTY's weekly call, ATM (24250 for 24260), 1 lot of 65",
      (t.symbol, t.option_type, t.strike, t.qty), ("NIFTY", "CE", 24250.0, 65))
# The seed sessions put the 5-min ATR at 20; the flat minutes since the open take it to 18.57 by 09:20.
check("... NIFTY's 5-min ATR, 18.57 points, is Rs 1,207 a lot: capped at Rs 1,000 (15.35 points)",
      (round(stop.get("atr", 0), 2), stop.get("capped"), round(stop.get("points", 0), 6),
       round(t.risk_per_unit * t.qty, 6) <= 1000.0),
      (18.57, True, 15.35, True))
check("... the Rs 600 ladder; the first target +Rs 1,200", (stop.get("ladderRupees"),
                                                            round((t.target - t.entry) * t.qty, 6)), (600, 1200.0))

a, _ = run(TWICE, ["A-NBATR"])
check("A-NBATR: the 09:30 re-break once - no re-arm, so not the 09:34 one too",
      [(p.setup, hhmm(p.entry_at)) for p in a], [("A-NBATR", "09:30")])
both, _ = run(TWICE, ["A-NBATR", "B-NBATR"])
check("A and B on the same day: no cap across legs, each once",
      sorted((p.setup, hhmm(p.entry_at)) for p in both), [("A-NBATR", "09:30"), ("B-NBATR", "09:20")])

exp, notes = run(TWICE, ["B-NBATR"], expiry=DAY)
check("expiry day: traded, on the contract expiring that day",
      [(p.setup, hhmm(p.entry_at), p.expiry) for p in exp], [("B-NBATR", "09:20", DAY)])


def late(h, m):
    out = {}
    for i in range(375):
        minute = at(DAY, 9, 15) + dt.timedelta(minutes=i)
        out[minute] = 24260.0 if minute >= at(DAY, h, m) else 24000.0
    return out


check("a 13:20 cross: refused at the rule's 13:00, taken till 15:00 (every backtest's default)",
      (run(late(13, 20), ["B-NBATR"])[0], [hhmm(p.entry_at) for p in run(late(13, 20), ["B-NBATR"], until="15:00")[0]]),
      ([], ["13:20"]))

print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL  " + f)
sys.exit(1 if failed else 0)
