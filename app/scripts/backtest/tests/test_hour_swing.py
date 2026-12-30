"""The 1-hour swing (A-H1 / B-H1 / C-H1) - hour_swing.py, Gaurav 2026-12-24 (A-H1EQ / B-H1EQ removed 2026-12-30).

  - 1-hour candles from 09:15, closing with their last minute; a missing last minute closes late
  - the 55 EMA and the ATR(14) on them, across sessions; a corporate action rescales both
  - the exit: SL = ATR / 2, cost at +1 ATR, then +1 ATR for every further ATR; a gap fills at the open
  - the rule: the desk's entry params exactly, but the 55 EMA on 1-hour candles; books kept apart
  - delivery charges (MTF's base, and stored stock runs), Python and charges.ts the same
  - whole runs over a stand-in archive: an option held 3 sessions to its time exit, one stopped on an
    overnight gap, one out on its expiry day, one position a stock

    py -3.12 tests/test_hour_swing.py
"""
import datetime as dt
import re
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from settings import GATE_FLOORS
from backtest import charges, hour_swing as H, runner
from backtest import strategies as S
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


def close(name, got, want, tol=1e-6):
    check(name, got is not None and abs(got - want) <= tol, True) if got is not None else check(name, got, want)
    if got is not None and abs(got - want) > tol:
        failed[-1] += f"  ({got} vs {want})"


def at(day, h, m):
    return dt.datetime.combine(day, dt.time(h, m), tzinfo=IST)


def mbar(t, o, h=None, l=None, c=None):
    h = o if h is None else h
    l = o if l is None else l
    c = o if c is None else c
    return {"at": t, "open": o, "high": h, "low": l, "close": c, "volume": 1000}


D0 = dt.date(2026, 10, 12)

# ---------------- candles ----------------

check("09:15 starts the first candle", H.hour_start(at(D0, 9, 15)), at(D0, 9, 15))
check("10:14 is still the 09:15 candle", H.hour_start(at(D0, 10, 14)), at(D0, 9, 15))
check("10:15 starts the next", H.hour_start(at(D0, 10, 15)), at(D0, 10, 15))
check("15:20 is the short 15:15 candle", H.hour_start(at(D0, 15, 20)), at(D0, 15, 15))
check("10:14 is a candle's last minute", H.is_last_minute(at(D0, 10, 14)), True)
check("10:13 is not", H.is_last_minute(at(D0, 10, 13)), False)
check("15:14 closes 14:15-15:14", H.is_last_minute(at(D0, 15, 14)), True)
check("15:29 does not close the 15:15 candle by itself", H.is_last_minute(at(D0, 15, 29)), False)

clock = H.HourClock(3, 2)
out = []
for m in range(15, 60):
    out += clock.push_minute(mbar(at(D0, 9, m), 100.0, 101.0, 99.0, 100.0))
for m in range(0, 14):
    out += clock.push_minute(mbar(at(D0, 10, m), 100.0, 103.0, 99.0, 102.0))
check("no candle closes before its last minute", out, [])
out = clock.push_minute(mbar(at(D0, 10, 14), 102.0, 102.0, 98.0, 101.0))
check("the 09:15 candle closes with 10:14", len(out), 1)
check("its open, high, low, close", (out[0]["open"], out[0]["high"], out[0]["low"], out[0]["close"]),
      (100.0, 103.0, 98.0, 101.0))
check("ATR(2) needs two candles", out[0]["atr"], None)
out = clock.push_minute(mbar(at(D0, 10, 15), 101.0, 104.0, 100.0, 103.0))
out += clock.push_minute(mbar(at(D0, 11, 20), 103.0, 103.0, 103.0, 103.0))
check("a candle whose last minute never printed closes late, when the next one starts", len(out), 1)
check("... it is the 10:15 candle", out[0]["start"], at(D0, 10, 15))
close("ATR(2) = mean of the first two true ranges (5, 4)", out[0]["atr"], 4.5)
last = clock.end_session()
check("end_session closes the open candle", last["start"], at(D0, 11, 15))
close("Wilder after that: (4.5 x 1 + TR 0) / 2", last["atr"], 2.25)
close("EMA(3) seeded by the mean of the first three closes", last["ema"], (101 + 103 + 103) / 3)
clock.rescale(0.5)
close("a 1:2 split halves the EMA", clock.ema.value, (101 + 103 + 103) / 6)
close("... and the ATR", clock.atr, 1.125)

# ---------------- the exit ----------------


def pos(entry=100.0, qty=10, opt="CE"):
    p = Position(symbol="X", setup="A-H1", trading_date="2026-10-12", strategy_id="s", strategy_version=1,
                 option_type=opt, expiry=None, strike=None, qty=qty, entry=entry, entry_at=at(D0, 10, 14),
                 risk_per_unit=0, risk_capped=False, stop=0, target=0)
    return H.arm(p, 4.0, S.H1_RISK)


p = pos()
check("SL = ATR / 2 under the entry", p.stop, 98.0)
check("R per unit = ATR / 2", p.risk_per_unit, 2.0)
check("first rung at +1 ATR", p.target, 104.0)
check("the ATR is recorded on the trade", (p.context["h1Atr"]["atr"], p.context["h1Atr"]["rupees"]), (4.0, 20.0))
H.apply_bar(p, mbar(at(D0, 10, 20), 101, 103.9, 100, 103), at(D0, 10, 20))
check("+0.97 ATR: nothing moves", p.stop, 98.0)
H.apply_bar(p, mbar(at(D0, 10, 21), 103, 104, 102, 104), at(D0, 10, 21))
check("+1 ATR: SL to cost", p.stop, 100.0)
check("... recorded as the break-even", "breakeven" in p.context, True)
H.apply_bar(p, mbar(at(D0, 10, 22), 104, 107.9, 104, 107), at(D0, 10, 22))
check("+1.97 ATR: still at cost", p.stop, 100.0)
H.apply_bar(p, mbar(at(D0, 10, 23), 107, 108, 106, 108), at(D0, 10, 23))
check("+2 ATR: SL to +1 ATR", p.stop, 104.0)
H.apply_bar(p, mbar(at(D0, 10, 24), 108, 113, 108, 112), at(D0, 10, 24))
check("a jump to +3.25 ATR walks every rung: SL +2 ATR", p.stop, 108.0)
check("three ladder moves, each locking its rupees", [s["locked"] for s in p.ladder], [0.0, 40.0, 80.0])
v = H.apply_bar(p, mbar(at(D0, 10, 25), 110, 110, 107, 107), at(D0, 10, 25))
check("back through the trailed SL: out at it", (v["action"], v["price"], v["reason"]), ("exit", 108.0, "trail-stop"))
p = pos()
v = H.apply_bar(p, mbar(at(D0, 10, 25), 95, 96, 94, 95), at(D0, 10, 25))
check("a session opening under the SL fills at its open, not the SL", (v["price"], v["reason"]), (95, "stop"))
p = pos()
H.apply_bar(p, mbar(at(D0, 10, 25), 104, 104, 104, 104), at(D0, 10, 25))
v = H.apply_bar(p, mbar(at(D0, 10, 26), 101, 101, 99, 99), at(D0, 10, 26))
check("back to cost after the break-even: out at cost", (v["price"], v["reason"]), (100.0, "breakeven"))
p = pos(entry=1.5, opt="CE")
check("an option's SL never under 0.05", (p.stop, p.risk_capped), (0.05, True))
v = H.apply_bar(pos(), mbar(at(D0, 10, 25), 99, 105, 97, 104), at(D0, 10, 25))
check("a minute that both stops and clears a rung is a stop at the old SL", (v["price"], v["reason"]), (98.0, "stop"))

# ---------------- the rule ----------------

desk = S.BREAKOUT_RETRACE_21EMA["params"]
mine = S.H1_LONG["params"]
check("entry params are the desk's live ones, but for the EMA and the 1-hour switches",
      {k: v for k, v in mine.items() if k not in ("emaPeriod", "emaIntervalMinutes", "hourSwing",
                                                  "signalBarMinutes", "holdSessions", "entryCutoffIst")},
      {k: v for k, v in desk.items() if k not in ("emaPeriod", "emaIntervalMinutes", "entryCutoffIst")})
check("v2: entries on any 1-hour close up to 15:14 (cutoff 15:15, strictly before)", mine["entryCutoffIst"], "15:15")
check("... the desk itself keeps 13:00", desk["entryCutoffIst"], "13:00")
check("v2 on both strategies", [st["version"] for st in (S.H1_LONG, S.H1_SHORT)], [2, 2])
check("55 EMA on 1-hour candles", (mine["emaPeriod"], mine["emaIntervalMinutes"], mine["signalBarMinutes"]),
      (55, 60, 60))
check("ATR(14) on 1-hour, / 2, cost at +1 ATR, steps of 1 ATR",
      tuple(S.H1_RISK[k] for k in ("atrPeriod", "atrIntervalMinutes", "atrStopDivisor", "breakevenAtAtr",
                                   "ladderStepAtr")), (14, 60, 2, 1, 1))
check("held up to 3 sessions", mine["holdSessions"], 3)
check("the option book has all three", sorted(S.H1_LONG["setups"] + S.H1_SHORT["setups"]),
      ["A-H1", "B-H1", "C-H1"])
check("A-H1 B-H1 C-H1 run together", S.selection(["A-H1", "B-H1", "C-H1"])[0],
      ["breakdown-retrace-55ema-h1", "breakout-retrace-55ema-h1"])


def refused(ids):
    try:
        S.selection(ids)
    except SystemExit:
        return True
    return False


check("the stock version is gone", [s for s in S.SETUPS if "H1EQ" in s], [])
check("nor the 1-hour swing with the desk", refused(["A-H1", "B"]), True)
check("nor with ATR600", refused(["C-H1", "B-ATR600"]), True)
check("the live desk's registry mirror is untouched", S.check_against_registry(), [])

ts = (Path(__file__).resolve().parents[3] / "src" / "lib" / "backtest" / "setups.ts").read_text(encoding="utf-8")
rows = re.findall(r'\["([ABC]-H1)", "([\w-]+)", "[^"]*", "(LONG|SHORT)", "([\w-]+)"\]', ts)
check("setups.ts lists the same three legs, strategies, sides and books",
      sorted(rows), sorted((s, m["strategy"], m["side"], S.book_of(S.STRATEGIES[m["strategy"]]))
                           for s, m in S.SETUPS.items() if "-H1" in s))

# ---------------- delivery charges (the MTF swing's base; stored stock runs) ----------------

TS_CHARGES = (Path(__file__).resolve().parents[3] / "src" / "lib" / "strategy" / "charges.ts").read_text(encoding="utf-8")
start = TS_CHARGES.index("export const BACKTEST_EQUITY_DELIVERY_RATES = {")
block = TS_CHARGES[start:TS_CHARGES.index("} as const", start)]
check("delivery rates match charges.ts", {k: float(v) for k, v in re.findall(r"(\w+):\s*([\d.]+)", block)},
      {k: float(v) for k, v in charges.EQUITY_DELIVERY_RATES.items()})
close("Rs 35,000 in and out: STT 70 + exchange 2.079 + SEBI 0.07 + stamp 5.25",
      charges.round_trip(35000, 35000, charges.EQUITY_DELIVERY_RATES), 77.399)
dpos = SimpleNamespace(entry=1000.0, exit_price=1000.0, qty=35, context={"cash": {"product": "CNC"}})
close("a delivery position is charged at delivery rates", charges.of_position(dpos), 77.399)
opt = SimpleNamespace(entry=20.0, exit_price=20.0, qty=250, context={})
close("an option is charged as before", charges.of_position(opt), charges.round_trip(5000, 5000))

# ---------------- whole runs over a stand-in archive ----------------
#
# One stock, TEST. Seed sessions trade flat at 1000 with a 4-point range (ATR 4, EMA 1000). Its plan:
# major support S1 990, and R1 1020 marked - so setup B fires on the first 1-hour close over 1020 while
# price holds over 990 and above the 55 EMA.
#
#   day 1  09:15-10:13 at 1018, 10:14 closes 1025 -> B at 10:14, spot 1025
#          the candle's true range against the 1000 close before it: 25 -> ATR (4 x 13 + 25) / 14 = 5.5
#   the ATM call: 20 at the entry -> SL 20 - 2.75 = 17.25 in premium points; cost at +1 ATR = 25.50,
#          +1 ATR locked at 31; day 2 opens 27 (cost), then 32 (SL 25.50); day 3 32 all day -> out at
#          15:15 on the 3rd session, at the last price

DAYS = [dt.date(2026, 10, 12), dt.date(2026, 10, 13), dt.date(2026, 10, 14), dt.date(2026, 10, 15),
        dt.date(2026, 10, 16)]
SEED = [dt.date(2026, 9, 1) + dt.timedelta(days=i) for i in range(40)]
CAL = SEED + DAYS


def level(pivot, value, kind):
    return ConfirmedLevel(pivot=pivot, pivot_value=value, kind=kind, strike=value, call_oi=100.0,
                          put_oi=1000.0, gap_pct=0.0, reach_pct=1.0)


SUP, RES = level("S1", 990.0, "support"), level("R1", 1020.0, "resistance")


def plan(symbol="TEST"):
    return SymbolPlan(symbol=symbol, close=1000.0, lot_size=250, strike_step=10.0,
                      major_resistance=None, major_support=SUP, marked=[SUP, RES], adr_pct=2.0)


def day_bars(day, price_at):
    out = []
    for h in range(9, 16):
        for m in range(60):
            if (h, m) < (9, 15) or (h, m) > (15, 29):
                continue
            p = price_at(h, m)
            if p is not None:
                out.append(mbar(at(day, h, m), p))
    return out


def stock_path(day, h, m):
    if day == DAYS[0]:
        if (h, m) < (10, 14):
            return 1018.0
        return 1025.0 if (h, m) == (10, 14) else 1026.0
    if day == DAYS[1]:
        return 1032.0 if (h, m) < (10, 0) else 1037.0
    return 1037.0


class FakeDb:
    """The db functions hour_swing calls, answered from the data above."""

    def __init__(self, path, option_path=None, expiry=dt.date(2026, 10, 27), symbols=("TEST",)):
        self.path, self.option_path, self.expiry, self.symbols = path, option_path, expiry, symbols

    def trading_days(self, conn, start, end):
        return [d for d in CAL if start <= d <= end]

    def previous_trading_day(self, conn, day):
        earlier = [d for d in CAL if d < day]
        return earlier[-1] if earlier else None

    def corporate_actions(self, conn, symbols, after, upto):
        return {}

    def option_universe(self, conn, day):
        return list(self.symbols)

    def spot_bars(self, conn, day, symbols):
        return {s: day_bars(day, lambda h, m: self.path(day, h, m)) for s in symbols}

    def spot_ohlc_full(self, conn, days, symbol):
        return {d: [mbar(at(d, h, m), 1000.0, 1002.0, 998.0, 1000.0)
                    for h in range(9, 16) for m in range(60) if (9, 15) <= (h, m) <= (15, 14)]
                for d in days}

    def entry_expiry(self, conn, day, symbol):
        return self.expiry

    def option_day(self, conn, day, symbol, expiry, side):
        by_strike, band = {}, {}
        for bar in day_bars(day, lambda h, m: self.option_path(day, h, m)):
            for strike in (1010.0, 1020.0, 1030.0):
                b = dict(bar, strike=strike, offset=int((strike - 1020) // 10), spot=1025.0, volume=100000)
                by_strike.setdefault(strike, {})[bar["at"]] = b
            band[bar["at"]] = (1010.0, 1030.0)
        return by_strike, band

    def atm_strike_at(self, by_strike, band, minute):
        from backtest.db import atm_strike_at
        return atm_strike_at(by_strike, band, minute)

    def strike_day_stats(self, conn, session, symbol, expiry, strike, side, instrument="OPTSTK"):
        return {"open_interest": 1e6, "contracts": 5000.0}

    def chain_max_oi(self, conn, session, symbol, expiry, side, instrument="OPTSTK"):
        return 1e6

    def liquidity_row(self, conn, day, symbol):
        return {"turnover_median": 1e9, "atm_oi_lots": 1e5}


def run(setups, fake, end=DAYS[-1], capital=None):
    real_db, real_plans = H.db, runner._session_plans
    H.db = fake
    runner._session_plans = lambda conn, day, prev, strategies, universe: {
        st["id"]: {s: plan(s) for s in universe} for st in strategies}
    try:
        ids, chosen = S.selection(setups)
        strategies = [S.STRATEGIES[i] for i in ids]
        return H.run_range(None, strategies, chosen, DAYS[0], end, GATE_FLOORS, capital=capital)
    finally:
        H.db, runner._session_plans = real_db, real_plans


def option_run(day, h, m):
    if day == DAYS[0]:
        return 20.0 if (h, m) <= (10, 14) else 21.0
    if day == DAYS[1]:
        return 27.0 if (h, m) < (10, 0) else 32.0
    return 32.0


def flat_option(day, h, m):
    return 20.0


closed, notes, ledger, sessions = run(["B-H1"], FakeDb(stock_path, option_run), end=DAYS[0], capital=70000)
check("one trade (entries on day 1 only)", len(closed), 1)
t = closed[0]
check("B on the 10:14 close over R1", (t.setup, t.entry_at, t.entry), ("B-H1", at(DAYS[0], 10, 14), 20.0))
check("1 lot", t.qty, 250)
close("ATR 5.5 at the entry candle", t.context["h1Atr"]["atr"], 5.5)
close("SL 17.25 at entry", t.context["h1Atr"]["stop"], 17.25)
check("held till the 3rd session", t.context["holdUntil"], DAYS[2].isoformat())
check("cost at day 2's open, then +1 ATR", [round(s["stop"], 2) for s in t.ladder], [20.0, 25.5])
check("out on the 3rd session at the last price, as a time exit",
      (t.exit_reason, t.exit_price, t.exit_at.date()), ("time-exit", 32.0, DAYS[2]))
close("profit (32 - 20) x 250", t.profit, 3000.0)
check("option charges booked in the ledger",
      round(ledger.balance, 2), round(70000 + 3000 - charges.round_trip(20 * 250, 32 * 250), 2))

# One position a stock: the same stock signalling again on day 2 while held is turned away.
closed, notes, _, _ = run(["B-H1"], FakeDb(
    lambda d, h, m: stock_path(DAYS[0], h, m) if d == DAYS[0] else 1026.0, flat_option))
check("never a second position in a stock already held", notes["rejected"].get("already holding the stock", 0) > 0, True)
check("... so one trade on it at a time", len({(p.entry_at) for p in closed if p.entry_at.date() <= DAYS[2]}), 1)


# The option, stopped by an overnight gap: premium 20 at entry, SL 20 - 2.75 = 17.25; day 2 opens at 15.
def option_gap(day, h, m):
    return 20.0 if day == DAYS[0] else 15.0


closed, notes, _, _ = run(["B-H1"], FakeDb(stock_path, option_gap), end=DAYS[0])
check("one option trade (entries on day 1 only)", len(closed), 1)
t = closed[0]
check("the ATM call (offset 0 at the entry minute)", (t.option_type, t.strike, t.entry), ("CE", 1020.0, 20.0))
close("SL 17.25 in premium points", t.stop, 17.25)
check("the overnight gap fills at day 2's open, not the SL", (t.exit_price, t.exit_reason, t.exit_at.date()),
      (15.0, "stop", DAYS[1]))
close("loss (15 - 20) x 250", t.profit, -1250.0)


# An option held into its expiry day: out at 15:15 that day, before its 3 sessions are up.
closed, _, _, _ = run(["B-H1"], FakeDb(stock_path, lambda d, h, m: 20.0, expiry=DAYS[1]))
t = closed[0]
check("out on its expiry day as `expiry`", (t.exit_reason, t.exit_at.date()), ("expiry", DAYS[1]))


# A position still open when the range ends runs on to its own exit; no new entries after the end.
closed, _, _, sessions = run(["B-H1"], FakeDb(stock_path, flat_option), end=DAYS[0])
check("a trade opened on the last day of the range runs on to its 3rd session",
      (len(closed), closed[0].exit_at.date(), closed[0].exit_reason), (1, DAYS[2], "time-exit"))
check("the run counts only the range's sessions", sessions, 1)

# Entries after 13:00 (v2): the first close over R1 on the 13:14 candle, and on the 15:14 candle.
for (h, m), label in (((13, 14), "13:14"), ((15, 14), "15:14")):
    def late(day, hh, mm, h=h, m=m):
        if day != DAYS[0]:
            return 1026.0
        return 1018.0 if (hh, mm) < (h, m) else 1025.0
    closed, _, _, _ = run(["B-H1"], FakeDb(late, flat_option), end=DAYS[0])
    check(f"a 1-hour close over the level at {label} is taken",
          [(p.entry_at.time(), p.entry) for p in closed], [(dt.time(h, m), 20.0)])
check("... and the 15:14 entry is held overnight, not flattened at 15:15 the same day",
      closed[0].exit_at.date() > DAYS[0], True)

# The short 15:15 candle (15:15 to the close) never enters.
closed, _, _, _ = run(["B-H1"], FakeDb(
    lambda d, hh, mm: (1018.0 if (hh, mm) < (15, 20) else 1025.0) if d == DAYS[0] else 1018.0, flat_option),
    end=DAYS[0])
check("a move after 15:15 gives no entry", closed, [])

# A short (C) buys the put.
check("C-H1 buys a put", S.option_type(S.H1_SHORT, "C-H1"), "PE")

print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL " + f)
sys.exit(1 if failed else 0)
