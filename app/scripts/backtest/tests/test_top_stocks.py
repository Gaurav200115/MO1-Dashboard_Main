"""Top stocks (run_range / replay_session `top_stocks`) - 2026-12-30. Backtest only.

Only the first N stocks of each month's liquid list (liquidity_rank, in its `rank` order) are replayed.
What this file pins down, on the desk's own long rule:

  - no setting: every stock of the month's list, exactly as before
  - N=2: exactly the first two by rank - not the first two by name or by anything else - and a signal on
    stock #3 is never taken, because stock #3 is never replayed at all
  - N at or above the list's length changes no trade
  - the month boundary re-picks: each day reads its own month's list, and the run records each month's stocks
  - the run id gains |top=N only when set (key.ts pins the same id)
  - the 1-hour swing and the rules with their own replay refuse it instead of ignoring it

    py -3.12 tests/test_top_stocks.py
"""
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fake_archive import FakeArchive, Result, Stock, at
from settings import GATE_FLOORS
from backtest import strategies as S
from backtest.runner import fingerprint, replay_session, run_key, run_range
from backtest.strategies import engine_of, is_hour_swing, selection

OCT, NOV = dt.date(2026, 10, 15), dt.date(2026, 11, 16)
passed, failed = 0, []


def check(name, got, want):
    global passed
    if got == want:
        passed += 1
    else:
        failed.append(f"{name}\n      got  {got}\n      want {want}")


class Ranked(FakeArchive):
    """The stand-in archive with each month's liquid list in its own rank order, and every query that names
    its stocks answered for those stocks only, as PostgreSQL does (the plain stand-in answers for all)."""

    def __init__(self, day, stocks, ranks):
        super().__init__(day, stocks)
        self.ranks = ranks                              # {first of the month: [symbols, rank 1 first]}

    def execute(self, sql, params=()):
        q = " ".join(sql.split())
        if "FROM liquidity_rank WHERE selected" in q:
            assert "ORDER BY rank" in q, q
            return Result([(s,) for s in self.ranks[params[0]]])
        result = super().execute(sql, params)
        named = next((p for p in params if isinstance(p, list)), None)
        if named is not None and "symbol = ANY" in q:
            result = Result([row for row in result.rows if row[0] in named])
        return result


class Days:
    """Several sessions, each its own archive: the calendar, and each session's queries sent to its own."""

    def __init__(self, archives):
        self.archives, self.now = archives, None

    def execute(self, sql, params=()):
        q = " ".join(sql.split())
        if "FROM trading_calendar" in q and "BETWEEN" in q:
            return Result([(d,) for d in sorted(self.archives) if params[0] <= d <= params[1]])
        if "FROM trading_calendar" in q and params[0] in self.archives:   # a session's first question
            self.now = self.archives[params[0]]
        return self.now.execute(sql, params)


# The stand-in of test_costs.py / test_day_loss_limit.py: R1 1022.92 breaks at 09:20, the stock comes back
# to its EMA and A-ATR600 enters at 09:28. Every stock here does the same, so each one is a trade.
CHAIN = {float(k): (1000.0, 100.0) if k == 1020 else (100.0, 1000.0) if k == 980 else (500.0, 500.0)
         for k in range(900, 1121, 10)}


def stock(symbol, day):
    spec = [(15, 19, 1000), (20, 24, 1024), (25, 25, 1005.5), (26, 26, 1008), (27, 27, 1004.5), (28, 75, 1006.5)]
    prices = {at(day, 9 + m // 60, m % 60): float(p) for a, b, p in spec for m in range(a, b + 1)}
    premium = {at(day, 9 + m // 60, m % 60): (30.0,) * 4 for m in range(15, 76)}
    return Stock(symbol=symbol, ohlc=(1030.0, 970.0, 1000.0), chain=CHAIN, prices=prices, seed=1000.0,
                 atm=1020.0, premium=premium, history=((1010.0, 990.0, 1000.0),) * 14, seed_range=6.0,
                 skew_per_strike=0.0)


NAMES = ("ALPHA", "BRAVO", "CHARLIE")
ids, chosen = selection(["A-ATR600"])
RULES = [S.STRATEGIES[s] for s in ids]


def session(day, ranks, top=None):
    archive = Ranked(day, [stock(n, day) for n in NAMES], ranks)
    return replay_session(archive, day, RULES, GATE_FLOORS, setups=chosen, top_stocks=top)


def traded(positions):
    return sorted(p.symbol for p in positions)


# ---------------- one session ----------------
# CHARLIE is the month's most liquid, then ALPHA, then BRAVO: the rank order is neither the order by name nor
# the order the stocks were made in.
OCT_RANKS = {OCT.replace(day=1): ["CHARLIE", "ALPHA", "BRAVO"]}

plain, plain_notes = replay_session(FakeArchive(OCT, [stock(n, OCT) for n in NAMES]), OCT, RULES, GATE_FLOORS,
                                    setups=chosen)
everything, notes = session(OCT, OCT_RANKS)
check("control: every stock signals and is traded", (traded(plain), plain_notes["signals"]), (list(NAMES), 3))
check("no setting: the same trades as the plain archive, nothing recorded",
      ([(p.symbol, p.entry_at, p.exit_reason, round(p.profit, 2)) for p in everything],
       notes["symbols"], "universe" in notes),
      ([(p.symbol, p.entry_at, p.exit_reason, round(p.profit, 2)) for p in plain], 3, False))

two, two_notes = session(OCT, OCT_RANKS, top=2)
check("top 2: exactly the first two by rank are traded", traded(two), ["ALPHA", "CHARLIE"])
check("top 2: stock #3 is not replayed, so its signal never comes",
      (two_notes["symbols"], two_notes["signals"], two_notes["universe"]), (2, 2, ["CHARLIE", "ALPHA"]))
check("top 2: the two kept trade as they did without the setting",
      [(p.symbol, p.entry_at, round(p.profit, 2)) for p in two],
      [(p.symbol, p.entry_at, round(p.profit, 2)) for p in everything if p.symbol != "BRAVO"])
check("top 1: the month's most liquid only", traded(session(OCT, OCT_RANKS, top=1)[0]), ["CHARLIE"])
check("top 3 and top 15 of a 3-stock list: every trade as without it",
      (traded(session(OCT, OCT_RANKS, top=3)[0]), traded(session(OCT, OCT_RANKS, top=15)[0])),
      (list(NAMES), list(NAMES)))


# ---------------- a run over two months ----------------
# November's list is ranked afresh: BRAVO first, then CHARLIE, ALPHA last.
RANKS = {OCT.replace(day=1): ["ALPHA", "BRAVO", "CHARLIE"], NOV.replace(day=1): ["BRAVO", "CHARLIE", "ALPHA"]}


def run(top=None):
    days = Days({d: Ranked(d, [stock(n, d) for n in NAMES], RANKS) for d in (OCT, NOV)})
    return run_range(days, ["A-ATR600"], OCT, NOV, GATE_FLOORS, top_stocks=top)


def by_day(positions):
    return {str(d): traded([p for p in positions if p.entry_at.date() == d]) for d in (OCT, NOV)}


free, free_report = run()
check("control: both sessions trade every stock, nothing recorded",
      (by_day(free), "topStocksByMonth" in free_report), ({str(OCT): list(NAMES), str(NOV): list(NAMES)}, False))
top2, top2_report = run(2)
check("the month boundary re-picks: October's top two, then November's",
      by_day(top2), {str(OCT): ["ALPHA", "BRAVO"], str(NOV): ["BRAVO", "CHARLIE"]})
check("the run records each month's stocks, in rank order",
      top2_report["topStocksByMonth"], {"2026-10": ["ALPHA", "BRAVO"], "2026-11": ["BRAVO", "CHARLIE"]})
check("and its summary counts only those trades", top2_report["summary"]["trades"], 4)


# ---------------- the run id ----------------
legs = ["C-ATR600", "A-ATR600", "B-ATR600"]
check("no top stocks: the id is unchanged",
      run_key(legs, "2025-10-23", "2026-11-12", 35000, None, 1, True, None, None), "53b0c9b66fae9e3b")
check("top 15: its own id (key.ts pins the same)",
      run_key(legs, "2025-10-23", "2026-11-12", 35000, None, 1, True, None, 15), "d799f8b9cb2d6c22")
check("top 15 with a daily loss limit: both join, the limit first",
      run_key(legs, "2025-10-23", "2026-11-12", 35000, None, 1, True, 2500, 15), "7b76a94ec32adaca")
_, with_top = fingerprint(legs, "2025-10-23", "2026-11-12", GATE_FLOORS, "0@epoch", top_stocks=15)
_, without = fingerprint(legs, "2025-10-23", "2026-11-12", GATE_FLOORS, "0@epoch")
check("stored on the run's conditions only when set", (with_top.get("topStocks"), "topStocks" in without), (15, False))


# ---------------- who takes it ----------------
def takes_top(setup, top=15):
    try:
        run_range(None, [setup], OCT, OCT, GATE_FLOORS, top_stocks=top)
    except SystemExit as exc:
        return "top stocks" not in str(exc)
    except Exception:                                   # past the check: there is no archive here to read
        return True
    return True


desk = [f"{leg}{v}" for leg in "ABC" for v in ("", "-ATR600", "-ATR600U") if leg + v != "B-ATR600U"]
check("the desk's day trades on stocks take it", [s for s in desk if not takes_top(s)], [])
own = sorted(s for s in S.SETUPS
             if is_hour_swing(S.STRATEGIES[S.SETUPS[s]["strategy"]]) or engine_of(S.STRATEGIES[S.SETUPS[s]["strategy"]]))
check("the 1-hour swing and every rule with its own replay refuse it", [s for s in own if takes_top(s)], [])
check("a top below 1 is refused", takes_top("A-ATR600", -3), False)

print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL  " + f)
sys.exit(1 if failed else 0)
