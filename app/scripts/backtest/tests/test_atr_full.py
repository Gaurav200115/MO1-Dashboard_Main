"""ATR600 with the full ATR as the stop - A-ATRF, B-ATRF, C-ATRF. Backtest only.

What this file pins down:

  - the definition: -ATR600 exactly (entries, cost at +900, Rs 600 ladder) but atrStopDivisor 1
  - whole sessions: the same entries as -ATR600; the stop the full 5-min ATR off the premium -
    three times ATR600's distance - and R in rupees three times too; the ladder still Rs 600
  - one book; the dashboard lists the same three legs

    py -3.12 tests/test_atr_full.py
"""
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fake_archive import FakeArchive, Stock, at
from settings import GATE_FLOORS
from backtest import strategies as S
from backtest.runner import replay_session
from backtest.strategies import risk_of, selection

DAY = dt.date(2026, 10, 15)
passed, failed = 0, []


def check(name, got, want):
    global passed
    if got == want:
        passed += 1
    else:
        failed.append(f"{name}\n      got  {got}\n      want {want}")


FL, FS = S.BREAKOUT_RETRACE_21EMA_ATRF, S.BREAKDOWN_RETRACE_21EMA_ATRF
BL, BS = S.BREAKOUT_RETRACE_21EMA_ATR600, S.BREAKDOWN_RETRACE_21EMA_ATR600

check("setups and book", (FL["setups"], FS["setups"], FL["book"], FS["book"]),
      (["A-ATRF", "B-ATRF"], ["C-ATRF"], "atr600-full", "atr600-full"))
check("entries exactly -ATR600's", (FL["params"] == BL["params"], FS["params"] == BS["params"]), (True, True))
# Besides the stop: the monthly top-up (tests/test_monthly_topup.py), a ledger setting, not a trade one.
OWN = ("atrStopDivisor", "monthlyTopUpRupees")
check("risk = -ATR600's with the full ATR (divisor 1) and the monthly top-up, nothing else",
      ({k: v for k, v in FL["risk"].items() if k not in OWN} ==
       {k: v for k, v in BL["risk"].items() if k not in OWN},
       FL["risk"]["atrStopDivisor"], BL["risk"]["atrStopDivisor"], FS["risk"] == FL["risk"]),
      (True, 1, 3, True))
check("every leg trades it (no per-leg overrides)",
      [risk_of(FL, "A-ATRF") == FL["risk"], risk_of(FL, "B-ATRF") == FL["risk"], risk_of(FS, "C-ATRF") == FS["risk"]],
      [True, True, True])
check("cost at +900 and the Rs 600 ladder kept", (FL["risk"]["breakevenAtR"], FL["risk"]["rupeesPerTrade"],
                                                   FL["risk"]["ladderBasis"]), (1.5, 600, "fixed"))
try:
    selection(["A-ATRF", "A-ATR600"])
    mixed = False
except SystemExit:
    mixed = True
check("one book: the three -ATRF legs together, not with -ATR600",
      (selection(["A-ATRF", "B-ATRF", "C-ATRF"])[0], mixed),
      (["breakdown-retrace-21ema-atr600-full", "breakout-retrace-21ema-atr600-full"], True))


def chain_dict():
    return {float(k): (1000.0, 100.0) if k == 1020 else (100.0, 1000.0) if k == 980 else (500.0, 500.0)
            for k in range(900, 1121, 10)}


def prices(spec):
    out = {}
    for h, first, last, price in spec:
        for m in range(first, last + 1):
            out[at(DAY, h, m)] = float(price)
    return out


FLAT = {at(DAY, 9, m): (25.0, 25.0, 25.0, 25.0) for m in range(15, 60)}
ALPHA = prices([(9, 15, 19, 1000), (9, 20, 24, 1024), (9, 25, 25, 1005.5), (9, 26, 26, 1008),
                (9, 27, 27, 1004.5), (9, 28, 59, 1006.5)])
SHORT = prices([(9, 15, 19, 978), (9, 20, 20, 972), (9, 21, 24, 970), (9, 25, 25, 974), (9, 26, 59, 971)])


def stock(sym, spot, seed, atm):
    return Stock(symbol=sym, ohlc=(1030.0, 970.0, 1000.0), chain=chain_dict(), prices=spot, seed=seed, atm=atm,
                 premium=FLAT, history=((1010.0, 990.0, 1000.0),) * 14, seed_range=6.0, skew_per_strike=0.0)


def run(setups):
    ids, chosen = selection(setups)
    trades, _ = replay_session(FakeArchive(DAY, [stock("ALPHA", ALPHA, 1000.0, 1020.0),
                                                 stock("SHORTY", SHORT, 975.0, 970.0)]),
                               DAY, [S.STRATEGIES[s] for s in ids], GATE_FLOORS, setups=chosen)
    return sorted(trades, key=lambda p: (p.symbol, p.entry_at))


full = run(["A-ATRF", "B-ATRF", "C-ATRF"])
base = run(["A-ATR600", "B-ATR600", "C-ATR600"])
check("trades to compare: ALPHA's B (its A is then blocked - one trade a stock) and SHORTY's C",
      sorted(p.setup for p in full), ["B-ATRF", "C-ATRF"])
check("the same entries as -ATR600 (setup leg, stock, minute, fill)",
      [(p.setup[0], p.symbol, p.entry_at, p.entry) for p in full],
      [(p.setup[0], p.symbol, p.entry_at, p.entry) for p in base])
for f, b in zip(full, base):
    fa, ba = f.context["atrStop"], b.context["atrStop"]
    check(f"{f.symbol} {f.setup}: SL = the full ATR off the premium (3 x ATR600's distance)",
          (fa["divisor"], round(f.entry - fa["stop"], 6), round((f.entry - fa["stop"]) / (b.entry - ba["stop"]), 6)),
          (1, round(fa["atr"], 6), 3.0))
    check(f"{f.symbol} {f.setup}: R in rupees 3x; the ladder still Rs 600",
          (round(fa["rupees"] / ba["rupees"], 6), fa["ladderRupees"]), (3.0, 600))

text = (Path(__file__).resolve().parents[3] / "src" / "lib" / "backtest" / "setups.ts").read_text(encoding="utf-8")
for strategy in (FL, FS):
    for setup in strategy["setups"]:
        body = text.split(f'setup: "{setup}"', 1)
        body = body[1].split("}", 1)[0] if len(body) == 2 else ""
        check(f"setups.ts lists {setup}", (f'strategy: "{strategy["id"]}"' in body, "version: 1," in body,
                                           'book: "atr600-full"' in body), (True, True, True))

print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL  " + f)
sys.exit(1 if failed else 0)
