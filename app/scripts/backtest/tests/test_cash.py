"""The ATR600 rule on the stock itself - A-EQ, B-EQ, C-EQ (cash.py). Backtest only.

What this file pins down:

  - the definition: -ATR600's entries; the stock bought (long) or sold short (short) intraday at 5x
  - the size: min(650 / stop, 2.5 lakh / price, free margin x 5 / price); the stop the 5-min ATR
    per share, never under 0.3% of price; under 1 share skipped
  - the capital: Rs 20,000 (the ledger's balance when the run has one); a second trade gets only
    the margin the first left
  - a whole session long and short: entry at the stock's close, P&L per share x shares, the Rs 600
    ladder on the whole position, the short's mirrored prices turned back in the trade document
  - equity intraday charges (Python and charges.ts agree); STT on the sale, stamp on the purchase

    py -3.12 tests/test_cash.py
"""
import datetime as dt
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fake_archive import FakeArchive, Stock, at
from settings import GATE_FLOORS
from backtest import cash, charges
from backtest import strategies as S
from backtest.ledger import Ledger, premium_of
try:                                     # results.py imports pymongo; the VPS has it, a laptop may not
    import pymongo  # noqa: F401
except ImportError:
    import types
    sys.modules["pymongo"] = types.SimpleNamespace(MongoClient=None, ReturnDocument=None, UpdateOne=None)
from backtest.results import trade_document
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


L, SH = S.BREAKOUT_RETRACE_21EMA_EQ, S.BREAKDOWN_RETRACE_21EMA_EQ
R = L["risk"]

# ---------------- the definition ----------------
check("setups and book", (L["setups"], SH["setups"], L["book"], SH["book"]),
      (["A-EQ", "B-EQ"], ["C-EQ"], "atr600-cash", "atr600-cash"))
check("entries: -ATR600's params + the stock itself",
      {k: v for k, v in L["params"].items() if k != "underlying"}, S.BREAKOUT_RETRACE_21EMA_ATR600["params"])
check("underlying cash on both", (L["params"]["underlying"], SH["params"]["underlying"]), ("cash", "cash"))
check("his numbers", {k: R[k] for k in ("riskRupees", "atrStopDivisor", "minStopPct", "leverage",
                                       "cashCapitalRupees", "rupeesPerTrade", "breakevenAtR", "atrPeriod",
                                       "atrIntervalMinutes")},
      {"riskRupees": 650, "atrStopDivisor": 1, "minStopPct": 0.3, "leverage": 5, "cashCapitalRupees": 20000,
       "rupeesPerTrade": 600, "breakevenAtR": 1.5, "atrPeriod": 14, "atrIntervalMinutes": 5})


def refused(setups):
    try:
        selection(setups)
    except SystemExit:
        return True
    return False


check("the three -EQ legs are one run; not with -ATR600", (refused(["A-EQ", "B-EQ", "C-EQ"]),
                                                           refused(["A-EQ", "A-ATR600"])), (False, True))

# ---------------- the size ----------------
check("unlimited margin: 650 / stop (ATR 4 under the 0.3% floor 4.50 on 1,500 -> 4.50)",
      cash.size(1500.0, 4.0, R, 1e9), (144, 4.5, "risk"))
check("ATR over the floor: the ATR itself", cash.size(1500.0, 8.0, R, 1e9), (81, 8.0, "risk"))
check("Rs 20,000 at 5x = Rs 1 lakh: 66 shares of a 1,500 stock - the margin binds",
      cash.size(1500.0, 8.0, R, 20000.0), (66, 8.0, "margin"))
check("no margin left: 0 shares", cash.size(1500.0, 8.0, R, 0.0)[0], 0)
check("the 0.3% floor caps a position at 650 / 0.3% = 2.17 lakh, under the 2.5 lakh cap",
      cash.size(2000.0, 0.5, R, 1e9), (108, 6.0, "risk"))
check("a mirrored bar: high and low swap", cash.mirror_bar({"open": 101, "high": 103, "low": 99, "close": 102}, 200),
      {"open": 99, "high": 101, "low": 97, "close": 98})


# ---------------- whole sessions ----------------
def chain_dict():
    return {float(k): (1000.0, 100.0) if k == 1020 else (100.0, 1000.0) if k == 980 else (500.0, 500.0)
            for k in range(900, 1121, 10)}


def prices(spec):
    out = {}
    for h, first, last, price in spec:
        for m in range(first, last + 1):
            out[at(DAY, h, m)] = float(price)
    return out


def premium(spec):
    out = {}
    for h, first, last, *bar in spec:
        for m in range(first, last + 1):
            out[at(DAY, h, m)] = tuple(float(x) for x in bar)
    return out


ALPHA_PRICES = prices([(9, 15, 19, 1000), (9, 20, 24, 1024), (9, 25, 25, 1005.5), (9, 26, 26, 1008),
                       (9, 27, 27, 1004.5), (9, 28, 59, 1006.5)])
SHORT_PRICES = prices([(9, 15, 19, 978), (9, 20, 20, 972), (9, 21, 24, 970), (9, 25, 25, 974), (9, 26, 59, 971)])
FLAT = premium([(9, 15, 59, 25, 25, 25, 25)])


def alpha(spot=ALPHA_PRICES, seed_range=6.0):
    return Stock(symbol="ALPHA", ohlc=(1030.0, 970.0, 1000.0), chain=chain_dict(), prices=spot, seed=1000.0,
                 atm=1020.0, premium=FLAT, history=((1010.0, 990.0, 1000.0),) * 14, seed_range=seed_range,
                 skew_per_strike=0.0)


def shorty(spot=SHORT_PRICES, seed_range=6.0):
    return Stock(symbol="SHORTY", ohlc=(1030.0, 970.0, 1000.0), chain=chain_dict(), prices=spot, seed=975.0,
                 atm=970.0, premium=FLAT, history=((1010.0, 990.0, 1000.0),) * 14, seed_range=seed_range,
                 skew_per_strike=0.0)


def run(stocks, setups, ledger=None):
    strategy_ids, chosen = selection(setups)
    return replay_session(FakeArchive(DAY, stocks), DAY, [S.STRATEGIES[s] for s in strategy_ids],
                          GATE_FLOORS, setups=chosen, ledger=ledger)


eq_a, _ = run([alpha()], ["A-EQ"])
opt_a, _ = run([alpha()], ["A-ATR600"])
check("A-EQ enters where A-ATR600 does", [p.entry_at for p in eq_a], [p.entry_at for p in opt_a])
p0 = eq_a[0]
c0 = p0.context["cash"]
check("long: the stock at the entry minute's close, side LONG, no mirror",
      (p0.entry, c0["side"], c0["mirror"], p0.option_type), (ALPHA_PRICES[p0.entry_at], "LONG", None, "EQ"))
want_q, want_stop, want_bound = cash.size(p0.entry, p0.context["atrStop"]["atr"], R, 20000.0)
check("shares and stop as size() gives them on Rs 20,000", (p0.qty, round(p0.risk_per_unit, 6), c0["sizedBy"]),
      (want_q, round(want_stop, 6), want_bound))
check("stop below the entry by the stop per share", round(p0.entry - p0.context["atrStop"]["stop"], 6),
      round(want_stop, 6))
check("the Rs 600 ladder on the whole position: 1:2 target at +Rs 1,200",
      round((p0.context["atrStop"]["target"] - p0.entry) * p0.qty, 6), 1200.0)
check("P&L = (exit - entry) x shares", round(p0.profit, 6), round((p0.exit_price - p0.entry) * p0.qty, 6))
check("no what-if shadows on a cash trade", "whatIf" in p0.context, False)

eq_c, _ = run([shorty()], ["C-EQ"])
opt_c, _ = run([shorty()], ["C-ATR600"])
check("C-EQ enters where C-ATR600 does", [p.entry_at for p in eq_c], [p.entry_at for p in opt_c])
ps = eq_c[0]
cs = ps.context["cash"]
real_exit = cash.real_price(ps, ps.exit_price)
check("short: mirrored around 2 x entry", (cs["side"], cs["mirror"]), ("SHORT", 2 * ps.entry))
check("short P&L = (entry - real exit) x shares", round(ps.profit, 6), round((ps.entry - real_exit) * ps.qty, 6))
doc = trade_document(ps, "test")
check("the trade document reads as a short: sold at entry, bought back at the real exit, stop above",
      (doc["side"], doc["instrument"]["type"], doc["buy"]["price"], round(doc["sell"]["price"], 6),
       doc["stop"] > doc["buy"]["price"], "mirror" in doc["trigger"]["cash"]),
      ("SHORT", "EQ", ps.entry, round(real_exit, 6), True, False))
check("document profit = (entry - exit) x shares", round(doc["profit"], 6),
      round((doc["buy"]["price"] - doc["sell"]["price"]) * doc["qty"], 6))

# margin across two trades
tight, tn = run([alpha(), shorty()], ["A-EQ", "C-EQ"])
check("Rs 20,000: SHORTY's C at 09:26 takes ~Rs 99k of stock (all the margin); ALPHA's A at 09:28 "
      "cannot buy 1 share",
      ([p.setup for p in tight], dict(tn["rejected"]).get("not enough margin for 1 share")), (["C-EQ"], 1))
roomy = Ledger(300000)
both, _ = run([alpha(), shorty()], ["A-EQ", "C-EQ"], ledger=roomy)
first, second = sorted(both, key=lambda p: p.entry_at)[:2]
check("Rs 3 lakh (Rs 1.5 lakh usable): C is sized by its Rs 650 risk, A gets the margin C left",
      (first.setup, first.context["cash"]["sizedBy"], second.setup, first.exit_at > second.entry_at,
       round(second.context["cash"]["freeMarginAtEntry"], 2)),
      ("C-EQ", "risk", "A-EQ", True, round(150000 - first.context["cash"]["entryValue"] / 5, 2)))
check("margin of a cash trade = its value / 5 (also what the ledger holds back)",
      (round(cash.margin(first), 4), round(premium_of(first), 4)),
      (round(first.context["cash"]["entryValue"] / 5, 4),) * 2)
lg = Ledger(100000)
big, _ = run([alpha()], ["A-EQ"], ledger=lg)
check("a run with a ledger sizes on half its balance (Rs 1 lakh -> Rs 50,000 usable -> Rs 2.5 lakh at 5x)",
      big[0].context["cash"]["freeMarginAtEntry"], 50000.0)

# ---------------- equity intraday charges ----------------
long_c = charges.of_position(p0)
check("long: equity intraday on buy = entry, sell = exit", round(long_c, 6),
      round(charges.round_trip(p0.entry * p0.qty, p0.exit_price * p0.qty, charges.EQUITY_INTRADAY_RATES), 6))
check("short: STT on the sale at entry, stamp on the buy-back",
      round(charges.of_position(ps), 6),
      round(charges.round_trip(real_exit * ps.qty, ps.entry * ps.qty, charges.EQUITY_INTRADAY_RATES), 6))
check("equity intraday: STT 0.025% sell, NSE 0.00297%, stamp 0.003% buy, no brokerage, no GST",
      charges.EQUITY_INTRADAY_RATES, {"brokeragePerOrder": 0, "sttSellPct": 0.025, "exchangePct": 0.00297,
                                      "sebiPerCrore": 10, "stampBuyPct": 0.003, "gstPct": 0})
check("Rs 1 lakh in and out: about Rs 31", round(charges.round_trip(1e5, 1e5, charges.EQUITY_INTRADAY_RATES), 2),
      round(25 + 5.94 + 0.2 + 3, 2))
TS = (Path(__file__).resolve().parents[3] / "src" / "lib" / "strategy" / "charges.ts").read_text(encoding="utf-8")
start = TS.index("export const BACKTEST_EQUITY_INTRADAY_RATES = {")
block = TS[start:TS.index("} as const", start)]
check("charges.ts BACKTEST_EQUITY_INTRADAY_RATES matches", {k: float(v) for k, v in re.findall(r"(\w+):\s*([\d.]+)", block)},
      {k: float(v) for k, v in charges.EQUITY_INTRADAY_RATES.items()})

# ---------------- the dashboard lists the same legs ----------------
text = (Path(__file__).resolve().parents[3] / "src" / "lib" / "backtest" / "setups.ts").read_text(encoding="utf-8")
for strategy in (L, SH):
    for setup in strategy["setups"]:
        body = text.split(f'setup: "{setup}"', 1)
        body = body[1].split("}", 1)[0] if len(body) == 2 else ""
        check(f"setups.ts lists {setup} under {strategy['id']} v1",
              (f'strategy: "{strategy["id"]}"' in body, "version: 1," in body, 'book: "atr600-cash"' in body),
              (True, True, True))

print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL  " + f)
sys.exit(1 if failed else 0)
