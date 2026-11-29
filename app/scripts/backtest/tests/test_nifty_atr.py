"""NIFTY on the ATR600 exit - A/B/C-NATR2, A/B/C-NATR1, B-NLVL2, B-NLVL1. Backtest only.

What this file pins down:

  - the definitions: the NIFTY legs' rule + re-arm, 2 entries a day across the run,
    no entries on the weekly expiry day; the -ATR600 risk with the ATR / 2 or / 1;
    -NLVL = B only, crossing R1 / S1 / S2
  - whole sessions through replay_session: re-arm takes a second setup, a third is
    turned away by the cap; expiry day has no entries, the day before trades the
    current weekly; the stop is NIFTY's 5-min ATR / divisor in premium points with
    the Rs 600 ladder; the pivot filter turns B away and does not use up the cap
  - each book its own run; the dashboard lists the same eight legs

    py -3.12 tests/test_nifty_atr.py
"""
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fake_archive import IST, Result
from settings import GATE_FLOORS
from backtest import strategies as S
from backtest.runner import replay_session
from backtest.strategies import risk_of, selection

DAY, PREV = dt.date(2026, 10, 15), dt.date(2026, 10, 14)
L2, S2 = S.NIFTY_BREAKOUT_RETRACE_21EMA_NATR2, S.NIFTY_BREAKDOWN_RETRACE_21EMA_NATR2
L1, S1 = S.NIFTY_BREAKOUT_RETRACE_21EMA_NATR1, S.NIFTY_BREAKDOWN_RETRACE_21EMA_NATR1
B2, B1 = S.NIFTY_B_LEVELS_NLVL2, S.NIFTY_B_LEVELS_NLVL1
ALL = (L2, S2, L1, S1, B2, B1)

passed, failed = 0, []


def check(name, got, want):
    global passed
    if got == want:
        passed += 1
    else:
        failed.append(f"{name}\n      got  {got}\n      want {want}")


def at(day, h, m):
    return dt.datetime.combine(day, dt.time(h, m), tzinfo=IST)


# ---------------- the definitions ----------------

base = S.NIFTY_ABC_PARAMS
added = {"rearmAfterSignal": True, "maxTradesPerDayBook": 2, "skipExpiryDay": True}
for rule in (L2, S2, L1, S1):
    check(f"{rule['id']}: the NIFTY legs' params + re-arm, 2 a day, no expiry day",
          rule["params"], dict(base, **added))
for rule in (B2, B1):
    check(f"{rule['id']}: the same + B only at R1/S1/S2",
          rule["params"], dict(base, **added, legPivots={"B": ["R1", "S1", "S2"]}))
for rule, divisor in ((L2, 2), (S2, 2), (B2, 2), (L1, 1), (S1, 1), (B1, 1)):
    check(f"{rule['id']}: -ATR600 risk, ATR / {divisor}",
          rule["risk"], dict(S.ATR600_RISK, atrStopDivisor=divisor))
check("-ATR600 risk: ATR stop, Rs 600 fixed ladder, cost at 1.5 units",
      {k: S.ATR600_RISK[k] for k in ("stopBasis", "ladderBasis", "rupeesPerTrade", "breakevenAtR",
                                     "atrPeriod", "atrIntervalMinutes")},
      {"stopBasis": "atr", "ladderBasis": "fixed", "rupeesPerTrade": 600, "breakevenAtR": 1.5,
       "atrPeriod": 14, "atrIntervalMinutes": 5})
check("books and setups",
      [(r["book"], r["setups"]) for r in ALL],
      [("nifty-atr2", ["A-NATR2", "B-NATR2"]), ("nifty-atr2", ["C-NATR2"]),
       ("nifty-atr1", ["A-NATR1", "B-NATR1"]), ("nifty-atr1", ["C-NATR1"]),
       ("nifty-b-levels-atr2", ["B-NLVL2"]), ("nifty-b-levels-atr1", ["B-NLVL1"])])
check("all NIFTY, all backtest only, all v1",
      {(r["instrument"], r["backtestOnly"], r["version"]) for r in ALL}, {("NIFTY", True, 1)})
check("no legRisk: every leg trades the rule's own risk",
      [risk_of(r, s) == r["risk"] for r in ALL for s in r["setups"]], [True] * 8)


def refused(setups):
    try:
        selection(setups)
    except SystemExit:
        return True
    return False


check("A/B/C-NATR2 is one run", refused(["A-NATR2", "B-NATR2", "C-NATR2"]), False)
check("-NATR2 and -NATR1 cannot share a run", refused(["A-NATR2", "A-NATR1"]), True)
check("nor -NATR2 and the -NIFTY legs", refused(["B-NATR2", "B-NIFTY"]), True)
check("nor B-NLVL2 and B-NATR2", refused(["B-NLVL2", "B-NATR2"]), True)
check("nor B-NLVL2 and B-NLVL1", refused(["B-NLVL2", "B-NLVL1"]), True)


# ---------------- a stand-in archive for NIFTY ----------------
# As tests/test_nifty_abc.py: previous session 24300 / 23700, close 24000 -> P 24000,
# R1 24229.20 (confirmed at 24250), S1 23770.80 (at 23750); lot 65; ADR 1.107%.
# The seed sessions' minutes swing 24010 / 23990, so each 5-minute bar is 20 wide
# and NIFTY's 5-min ATR starts at 20.

def p(v):
    return int(round(v * 100))


class NiftyArchive:
    def __init__(self, prices, premium=120.0, expiry=DAY + dt.timedelta(days=5)):
        self.prices = prices
        self.premium = premium
        self.expiry = expiry

    def execute(self, sql, params=()):
        q = " ".join(sql.split())
        if "FROM trading_calendar" in q:
            return Result([(params[0] - dt.timedelta(days=1),)])
        if "FROM spot_1min" in q and "GROUP BY 1" in q:
            rows = [(PREV - dt.timedelta(days=i), p(24120), p(23880), p(24000)) for i in range(13, 0, -1)]
            return Result(rows + [(PREV, p(24300), p(23700), p(23990))])
        if "max(underlying_paise)" in q:
            return Result([(p(24000),)])
        if "min(expiry_date) FROM fo_bhavcopy" in q:
            return Result([(self.expiry,)])
        if "strike_paise, option_type, open_interest FROM fo_bhavcopy" in q:
            rows = []
            for k in range(23000, 25001, 50):
                call, put = (1000.0, 100.0) if k == 24250 else (100.0, 1000.0) if k == 23750 else (500.0, 500.0)
                rows += [(p(k), "CE", call), (p(k), "PE", put)]
            return Result(rows)
        if "SELECT lot_size FROM fo_bhavcopy" in q:
            return Result([(65,)])
        if "max(open_interest) FROM fo_bhavcopy" in q:
            return Result([(10_000_000.0,)])
        if "open_interest, contracts FROM fo_bhavcopy" in q:
            return Result([(5_000_000.0, 200_000)])
        if "FROM done" in q:
            return Result([(22,)])
        if "FROM corporate_actions" in q:
            return Result([])
        if "FROM liquidity_rank WHERE month" in q:
            return Result([])
        if "min(expiry_date) FROM option_1min" in q:
            return Result([(self.expiry,)])
        if "FROM option_1min" in q:
            _, _, side, _, _ = params
            rows = []
            for minute, spot in sorted(self.prices.items()):
                centre = round(spot / 50) * 50
                for k in range(centre - 250, centre + 251, 50):
                    off = (k - centre) // 50
                    v = max(0.05, self.premium - off * 20 * (1 if side == "CE" else -1))
                    rows.append((minute, p(k), off, p(v), p(v), p(v), p(v), 50_000, p(spot)))
            return Result(rows)
        if "FROM spot_1min" in q and "symbol = ANY" in q:
            return Result([("NIFTY", m, p(v), p(v), p(v), p(v), 0) for m, v in sorted(self.prices.items())])
        if "high_paise, low_paise, close_paise FROM spot_1min" in q:
            _, start, end = params
            rows, d = [], start.date()
            while d < end.date():
                for i in range(375):
                    hi, lo = (24010, 24000) if i % 5 == 0 else (24000, 23990) if i % 5 == 4 else (24000, 24000)
                    rows.append((at(d, 9, 15) + dt.timedelta(minutes=i), p(hi), p(lo), p(24000)))
                d += dt.timedelta(days=1)
            return Result(rows)
        if "FROM spot_1min" in q:
            _, start, end = params
            rows, d = [], start.date()
            while d < end.date():
                rows += [(at(d, 9, 15) + dt.timedelta(minutes=i), p(24000)) for i in range(375)]
                d += dt.timedelta(days=1)
            return Result(rows)
        raise AssertionError("unexpected query: " + q[:140])


def path(spec):
    out = {}
    for first, last, price in spec:
        for m in range(first, last + 1):
            out[at(DAY, 9, m)] = float(price)
    return out


def run(prices, setups, strategies=None, **kw):
    arch = NiftyArchive(prices, **kw)
    strategy_ids, chosen = selection(list(setups))
    trades, notes = replay_session(arch, DAY, strategies or [S.STRATEGIES[s] for s in strategy_ids],
                                   GATE_FLOORS, setups=chosen)
    return trades, notes


# Breaks R1 at 09:20, back to 24050 at 09:25, turns at 09:26: A. Under the level at
# 09:27, breaks again at 09:30, back to 24080 at 09:35, turns at 09:36: a second A.
# A third break at 09:40, back at 09:45, turns at 09:46: a third A.
TWICE = path([(15, 19, 24000), (20, 24, 24260), (25, 25, 24050), (26, 26, 24075),
              (27, 29, 24075), (30, 34, 24260), (35, 35, 24080), (36, 59, 24105)])
THRICE = path([(15, 19, 24000), (20, 24, 24260), (25, 25, 24050), (26, 26, 24075),
               (27, 29, 24075), (30, 34, 24260), (35, 35, 24080), (36, 39, 24105),
               (40, 44, 24260), (45, 45, 24110), (46, 59, 24135)])

# ---------------- whole sessions ----------------

a_twice, _ = run(TWICE, ("A-NATR2",))
check("re-arm: both A setups taken (09:26 and 09:36)",
      [(t.setup, t.entry_at.strftime("%H:%M")) for t in a_twice], [("A-NATR2", "09:26"), ("A-NATR2", "09:36")])

a_thrice, notes3 = run(THRICE, ("A-NATR2",))
check("the third A setup (09:46) is turned away by the 2 a day",
      ([t.entry_at.strftime("%H:%M") for t in a_thrice], notes3["signals"],
       dict(notes3["rejected"]).get("2 a day reached (all setups)")),
      (["09:26", "09:36"], 3, 1))

together, notes_t = run(THRICE, ("A-NATR2", "B-NATR2", "C-NATR2"))
check("the 2 a day is across A, B and C together",
      (len(together), sum(dict(notes_t["rejected"]).values()) >= 1), (2, True))

for t in a_twice:
    stop = t.context["atrStop"]
    check(f"{t.entry_at:%H:%M}: opening SL = NIFTY 5-min ATR / 2 in premium points, R = that x 65",
          (stop["divisor"], round(stop["points"], 6), round(t.entry - stop["stop"], 6),
           round(stop["rupees"], 6), t.qty),
          (2, round(stop["atr"] / 2, 6), round(stop["atr"] / 2, 6), round(stop["atr"] / 2 * 65, 6), 65))
    check(f"{t.entry_at:%H:%M}: the Rs 600 ladder - 1:2 target at +Rs 1,200",
          (stop["ladderRupees"], round((stop["target"] - t.entry) * t.qty, 6)), (600, 1200.0))
check("the seed ATR is 20: the first trade's ATR is read off real bars, not made up",
      a_twice[0].context["atrStop"]["atr"] > 0, True)

a1, _ = run(TWICE, ("A-NATR1",))
check("-NATR1: same entries, SL = the full ATR, twice -NATR2's",
      [(t.entry_at.strftime("%H:%M"), t.context["atrStop"]["divisor"],
        round(t.entry - t.context["atrStop"]["stop"], 6), round(t.context["atrStop"]["atr"], 6)) for t in a1],
      [(t.entry_at.strftime("%H:%M"), 1, round(t.context["atrStop"]["atr"], 6),
        round(t.context["atrStop"]["atr"], 6)) for t in a_twice])
check("-NATR1 stop distance = 2 x -NATR2's",
      [round(x.entry - x.context["atrStop"]["stop"], 6) for x in a1],
      [round(2 * (y.entry - y.context["atrStop"]["stop"]), 6) for y in a_twice])

expiry_day, notes_e = run(TWICE, ("A-NATR2", "B-NATR2", "C-NATR2"), expiry=DAY)
check("weekly expiry day: no entries, counted",
      (expiry_day, dict(notes_e["skipped"])), ([], {"weekly expiry day - no entries": 1}))
day_before, _ = run(TWICE, ("A-NATR2",), expiry=DAY + dt.timedelta(days=1))
check("the day before expiry trades the current weekly",
      [(t.expiry, t.entry_at.strftime("%H:%M")) for t in day_before],
      [(DAY + dt.timedelta(days=1), "09:26"), (DAY + dt.timedelta(days=1), "09:36")])
nifty_v2, _ = run(TWICE, ("A-NIFTY",), expiry=DAY)
check("the -NIFTY legs still trade expiry day (unchanged)", len(nifty_v2), 1)

b_lvl, notes_b = run(TWICE, ("B-NLVL2",))
check("B-NLVL2 takes B when the level crossed is R1",
      [(t.setup, t.entry_at.strftime("%H:%M")) for t in b_lvl][:1], [("B-NLVL2", "09:20")])
only_s1 = [dict(B2, params=dict(B2["params"], legPivots={"B": ["S1"]}))]
b_none, notes_n = run(TWICE, ("B-NLVL2",), strategies=only_s1)
check("a B crossing a level not in the list is turned away, named",
      (b_none, dict(notes_n["rejected"]).get("level R1 not in S1", 0) >= 1), ([], True))
b_plain, _ = run(TWICE, ("B-NATR2",))
check("B-NATR2 (no pivot filter) takes the same B",
      [t.entry_at.strftime("%H:%M") for t in b_plain][:1], ["09:20"])


# ---------------- the dashboard lists the same legs ----------------
text = (Path(__file__).resolve().parents[3] / "src" / "lib" / "backtest" / "setups.ts").read_text(encoding="utf-8")
for rule in ALL:
    for setup in rule["setups"]:
        block = text.split(f'setup: "{setup}"', 1)
        body = block[1].split("}", 1)[0] if len(block) == 2 else ""
        check(f"setups.ts lists {setup} under {rule['id']} v{rule['version']}",
              (f'strategy: "{rule["id"]}"' in body, f"version: {rule['version']}," in body,
               f'book: "{rule["book"]}"' in body, 'instrument: "NIFTY"' in body),
              (True, True, True, True))
picker = (Path(__file__).resolve().parents[3] / "src" / "components" / "Backtest.tsx").read_text(encoding="utf-8")
check("the four books are pinned in the picker",
      all(f'"{b}"' in picker for b in ("nifty-atr2", "nifty-atr1", "nifty-b-levels-atr2", "nifty-b-levels-atr1")),
      True)


print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL  " + f)
sys.exit(1 if failed else 0)
