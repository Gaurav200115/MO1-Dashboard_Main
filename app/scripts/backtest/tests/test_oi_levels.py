"""NIFTY OI reversal at pivot + OI levels (oi_levels.py) - OIS5-A1 ... OIB10-A3. Backtest only.

What this file pins down:

  - the twelve versions: single / both sides x 5% / 10% x ATR / 1, 2, 3; each runs alone
  - morning levels: top-2 call strikes above the open / put strikes below by share of a +-10-strike
    band, kept only with a pivot within 50 points; anchored to the open, so a gap re-sides them
  - the zone's OI change: strike +-2, last 15 minutes, only strikes with OI at both minutes
  - the signal: within 25 points; resistance + call OI up -> put, support + put OI up -> call;
    "both sides" also needs the other side down; OI only
  - the stop on NIFTY's price: -1R until +3R, then +2R and +5 per 5 points
  - 1-ITM strike; 2 trades a day, 1 on expiry day; one per level; one open at a time; 15:15 flat
  - the re-pick: a strike 20% stronger for 15 minutes replaces the weakest level
  - the dashboard lists the same twelve

    py -3.12 tests/test_oi_levels.py
"""
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fake_archive import IST, Result
from backtest import oi_levels as O
from backtest import strategies as S
from backtest.levels import fib_pivots
from backtest.runner import replay_session
from backtest.strategies import selection

passed, failed = 0, []


def check(name, got, want):
    global passed
    if got == want:
        passed += 1
    else:
        failed.append(f"{name}\n      got  {got}\n      want {want}")


DAY, PREV = dt.date(2026, 10, 15), dt.date(2026, 10, 14)


def at(h, m, day=DAY):
    return dt.datetime.combine(day, dt.time(h, m), tzinfo=IST)


def p(v):
    return int(round(v * 100))


# ---------------- the twelve versions ----------------
rules = S.OI_LEVELS_RULES
check("twelve versions", [r["setups"][0] for r in rules],
      ["OIS5-A1", "OIS5-A2", "OIS5-A3", "OIS10-A1", "OIS10-A2", "OIS10-A3",
       "OIB5-A1", "OIB5-A2", "OIB5-A3", "OIB10-A1", "OIB10-A2", "OIB10-A3"])
check("signal / threshold / divisor per version",
      [(r["params"]["confirm"], r["params"]["oiChangePct"], r["risk"]["atrStopDivisor"]) for r in rules],
      [(c, t, d) for c in (False, True) for t in (5, 10) for d in (1, 2, 3)])
check("everything else identical across the twelve",
      {str({k: v for k, v in r["params"].items() if k not in ("confirm", "oiChangePct")}) for r in rules}
      | {str({k: v for k, v in r["risk"].items() if k != "atrStopDivisor"}) for r in rules},
      {str(S.OI_LEVELS_PARAMS), str(S.OI_LEVELS_RISK)})
check("his numbers", {k: S.OI_LEVELS_PARAMS[k] for k in (
    "bandStrikes", "levelsPerSide", "pivotWithinPoints", "zoneStrikes", "nearPoints", "oiWindowMinutes",
    "repickMinShareRatio", "repickHoldMinutes", "flattenIst", "maxTradesPerDay", "maxTradesExpiryDay")},
      {"bandStrikes": 10, "levelsPerSide": 2, "pivotWithinPoints": 50, "zoneStrikes": 2, "nearPoints": 25,
       "oiWindowMinutes": 15, "repickMinShareRatio": 1.2, "repickHoldMinutes": 15, "flattenIst": "15:15",
       "maxTradesPerDay": 2, "maxTradesExpiryDay": 1})
check("stop: 5-min ATR(14), +3R -> +2R, 5-point steps, 1 lot, 1 ITM",
      {k: S.OI_LEVELS_RISK[k] for k in ("atrPeriod", "atrIntervalMinutes", "lockAtR", "lockR",
                                        "trailStepPoints", "lots", "moneyness")},
      {"atrPeriod": 14, "atrIntervalMinutes": 5, "lockAtR": 3, "lockR": 2, "trailStepPoints": 5,
       "lots": 1, "moneyness": "ITM1"})


def refused(setups):
    try:
        selection(setups)
    except SystemExit:
        return True
    return False


check("each version runs alone", (refused(["OIS5-A1"]), refused(["OIS5-A1", "OIS5-A2"]),
                                  refused(["OIB10-A3", "B-NATR2"])), (False, True, True))

# ---------------- morning levels ----------------
# Previous session 26,200 / 25,900, close 26,100: P 26,066.67, R1 26,181.27, R2 26,252.07,
# R3 26,366.67, S1 25,952.07, S2 25,881.27, S3 25,766.67.
PIV = fib_pivots(26200, 25900, 26100)
check("Fibonacci pivots: R1 = P + 0.382 x range ...",
      {k: round(v, 2) for k, v in PIV.items()},
      {"R3": 26366.67, "R2": 26252.07, "R1": 26181.27, "P": 26066.67, "S1": 25952.07, "S2": 25881.27,
       "S3": 25766.67})
PAR = S.OI_LEVELS_PARAMS


def chain(calls, puts, lo=25600, hi=26600):
    return {float(k): {"CE": calls.get(k, 100.0), "PE": puts.get(k, 100.0)} for k in range(lo, hi + 1, 50)}


CHAIN = chain({26200: 1000.0, 26500: 900.0}, {25950: 1000.0, 25850: 800.0})
lv = O.morning_levels(CHAIN, 26100, PIV, PAR)
check("resistance 26,200 (R1 19 points away); 26,500 is top-2 but no pivot within 50 -> dropped",
      [(l.kind, l.strike, l.pivot) for l in lv if l.kind == "resistance"], [("resistance", 26200.0, "R1")])
check("supports 25,950 (S1) and 25,850 (S2), biggest share first",
      [(l.kind, l.strike, l.pivot) for l in lv if l.kind == "support"],
      [("support", 25950.0, "S1"), ("support", 25850.0, "S2")])
share_26200 = 1000 / (1000 + 900 + 19 * 100) * 100
check("share = % of the band's call OI", round(lv[0].share, 4), round(share_26200, 4))
check("+-10 strikes around the open: a wall 11 strikes away does not count",
      O.morning_levels(chain({26700: 5000.0}, {}, hi=26800), 26100, PIV, PAR) and
      [l.strike for l in O.morning_levels(chain({26700: 5000.0}, {}, hi=26800), 26100, PIV, PAR)
       if l.kind == "resistance"] == [26700.0], False)
gap = O.morning_levels(chain({26200: 1000.0}, {26200: 1500.0}, hi=26800), 26230, PIV, PAR)
check("gap: anchored to the open - 26,200 is under a 26,230 open, so its put wall is a support",
      [(l.kind, l.strike) for l in gap if l.strike == 26200.0], [("support", 26200.0)])

# ---------------- the zone, the signal, the stop ----------------


class Book:
    def __init__(self, f):
        self.f = f

    def at(self, otype, strike, minute):
        return self.f(otype, strike, minute)


flat = Book(lambda o, k, m: 10000.0)
up12 = Book(lambda o, k, m: 11200.0 if (o == "CE" and m >= at(10, 5)) else 10000.0)
check("zone change: +12% over the last 15 minutes, 5 strikes",
      O.zone_change(up12, "CE", 26200.0, at(10, 5), PAR), (12.0, 5))
check("no change before the jump", O.zone_change(up12, "CE", 26200.0, at(10, 4), PAR), (0.0, 5))
holes = Book(lambda o, k, m: None if k in (26100.0, 26150.0, 26300.0) else 10000.0)
check("fewer than 3 strikes with OI at both minutes: no reading",
      O.zone_change(holes, "CE", 26200.0, at(10, 5), PAR), (None, 2))

R = O.Level("resistance", 26200.0, 30.0, "R1", 26181.27, "morning")
SUP = O.Level("support", 25950.0, 30.0, "S1", 25952.07, "morning")
single = dict(PAR, oiChangePct=10, confirm=False)
both = dict(PAR, oiChangePct=10, confirm=True)
check("resistance + call OI +12% within 25 points -> buy a put",
      O.signal_for(R, up12, 26185.0, at(10, 5), single)[0], "PE")
check("26 points away: nothing", O.signal_for(R, up12, 26174.0, at(10, 5), single), None)
check("15% threshold: +12% is not enough", O.signal_for(R, up12, 26185.0, at(10, 5),
                                                         dict(single, oiChangePct=15)), None)
check("both sides: put OI flat -> no trade", O.signal_for(R, up12, 26185.0, at(10, 5), both), None)
put_down = Book(lambda o, k, m: (11200.0 if m >= at(10, 5) else 10000.0) if o == "CE"
                else (9500.0 if m >= at(10, 5) else 10000.0))
check("both sides: call OI up and put OI down -> buy a put",
      O.signal_for(R, put_down, 26185.0, at(10, 5), both)[0], "PE")
puts_up = Book(lambda o, k, m: 11200.0 if (o == "PE" and m >= at(10, 5)) else 10000.0)
check("support + put OI +12% -> buy a call", O.signal_for(SUP, puts_up, 25960.0, at(10, 5), single)[0], "CE")
check("a resistance never buys a call: put OI up there is no signal",
      O.signal_for(R, puts_up, 26185.0, at(10, 5), single), None)

check("1 ITM: a call one strike under the ATM, a put one over",
      (O.itm_strike(26185.0, "CE", 50), O.itm_strike(26185.0, "PE", 50)), (26150.0, 26250.0))
rk = S.OI_LEVELS_RISK
check("stop: -1R until +3R",
      [O.spot_stop_after(26000.0, 1, 20.0, b, rk) for b in (0, 30, 59.9)], [25980.0, 25980.0, 25980.0])
check("at +3R the stop is +2R; every further 5 points another 5",
      [O.spot_stop_after(26000.0, 1, 20.0, b, rk) for b in (60, 64.9, 65, 77, 80)],
      [26040.0, 26040.0, 26045.0, 26055.0, 26060.0])
check("the same for a put, the other way",
      [O.spot_stop_after(26000.0, -1, 20.0, b, rk) for b in (0, 60, 70)], [26020.0, 25960.0, 25950.0])

# ---------------- the re-pick ----------------
rp = O.Repicker("resistance")
levels = [O.Level("resistance", 26200.0, 30.0, "R1", 26181.27, "morning")]
strong = Book(lambda o, k, m: 15000.0 if (o == "CE" and k == 26250.0) else 10000.0)
swaps = [rp.step(levels, strong, 26100.0, at(9, 30 + i), PIV, PAR) for i in range(16)]
check("26,250 (R2 within 50) at 1.5x the weakest's share: replaces it after 15 minutes, not before",
      ([i for i, s in enumerate(swaps) if s], levels[0].strike, levels[0].source), ([15], 26250.0, "re-pick"))
rp2 = O.Repicker("resistance")
lv2 = [O.Level("resistance", 26200.0, 30.0, "R1", 26181.27, "morning")]
weak = Book(lambda o, k, m: 11500.0 if (o == "CE" and k == 26250.0) else 10000.0)
check("only 1.15x: never replaces",
      ([rp2.step(lv2, weak, 26100.0, at(9, 30 + i), PIV, PAR) for i in range(20)].count(None), lv2[0].strike),
      (20, 26200.0))
rp3 = O.Repicker("resistance")
lv3 = [O.Level("resistance", 26200.0, 30.0, "R1", 26181.27, "morning")]
blip = Book(lambda o, k, m: 15000.0 if (o == "CE" and k == 26250.0 and m < at(9, 40)) else 10000.0)
check("a 10-minute spike that fades: no re-pick",
      [rp3.step(lv3, blip, 26100.0, at(9, 30 + i), PIV, PAR) for i in range(30)].count(None), 30)
nopiv = Book(lambda o, k, m: 15000.0 if (o == "CE" and k == 26300.0) else 10000.0)
rp4 = O.Repicker("resistance")
lv4 = [O.Level("resistance", 26200.0, 30.0, "R1", 26181.27, "morning")]
check("a stronger strike with no pivot within 50 (26,300 is 48 from R2 - so use 26,450: none)",
      O.nearest_pivot(PIV, 26450.0, 50), None)


# ---------------- whole sessions ----------------
class Arch:
    """One NIFTY day: spot path, the previous day's chain, minute OI and option prices."""

    def __init__(self, spot, oi, chain_=CHAIN, expiry=DAY + dt.timedelta(days=5)):
        self.spot, self.oi, self.chain, self.expiry = spot, oi, chain_, expiry

    def execute(self, sql, params=()):
        q = " ".join(sql.split())
        if "FROM trading_calendar" in q:
            return Result([(params[0] - dt.timedelta(days=1),)])
        if "FROM done" in q:
            return Result([(22,)])
        if "min(expiry_date) FROM option_1min" in q:
            return Result([(self.expiry,)])
        if "FROM spot_1min" in q and "GROUP BY 1" in q:
            return Result([(PREV, p(26200), p(25900), p(26090))])
        if "max(underlying_paise)" in q:
            return Result([(p(26100),)])
        if "strike_paise, option_type, open_interest FROM fo_bhavcopy" in q:
            rows = []
            for k, v in self.chain.items():
                rows += [(p(k), "CE", v["CE"]), (p(k), "PE", v["PE"])]
            return Result(rows)
        if "SELECT lot_size FROM fo_bhavcopy" in q:
            return Result([(65,)])
        if "option_type, strike_paise, ts, oi FROM option_1min" in q:
            rows = []
            for otype in ("CE", "PE"):
                for k in range(25600, 26601, 50):
                    for m in sorted(self.spot):
                        rows.append((otype, p(k), m, self.oi(otype, float(k), m)))
            return Result(rows)
        if "FROM option_1min" in q and "option_type = %s" in q:
            side = params[2]
            rows = []
            for m, s in sorted(self.spot.items()):
                for k in range(25600, 26601, 50):
                    intrinsic = max(0.0, (s - k) if side == "CE" else (k - s))
                    v = round(80 + intrinsic, 2)
                    rows.append((m, p(k), (k - round(s / 50) * 50) // 50, p(v), p(v), p(v), p(v), 50_000, p(s)))
            return Result(rows)
        if "FROM spot_1min" in q and "symbol = ANY" in q:
            return Result([("NIFTY", m, p(v), p(v), p(v), p(v), 0) for m, v in sorted(self.spot.items())])
        if "high_paise, low_paise, close_paise FROM spot_1min" in q:
            _, start, end = params
            rows, d = [], start.date()
            while d < end.date():
                for i in range(375):
                    hi, lo = (26110, 26100) if i % 5 == 0 else (26100, 26090) if i % 5 == 4 else (26100, 26100)
                    rows.append((at(9, 15, d) + dt.timedelta(minutes=i), p(hi), p(lo), p(26100)))
                d += dt.timedelta(days=1)
            return Result(rows)
        raise AssertionError("unexpected query: " + q[:140])


def path(points):
    """[(hh, mm, price)] -> every minute 09:15-15:29, each price holding until the next."""
    out, marks = {}, sorted(points)
    for i in range(375):
        m = at(9, 15) + dt.timedelta(minutes=i)
        price = None
        for h, mm, v in marks:
            if m >= at(h, mm):
                price = v
        out[m] = float(price)
    return out


def run(setup, spot, oi, **kw):
    sid = S.SETUPS[setup]["strategy"]
    return replay_session(Arch(spot, oi, **kw), DAY, [S.STRATEGIES[sid]], {}, setups={sid: {setup}})


CALLS_UP = lambda o, k, m: (11200.0 if (o == "CE" and m >= at(10, 5) and 26100 <= k <= 26300) else 10000.0)
near = path([(9, 15, 26100), (10, 0, 26185)])
trades, notes = run("OIS10-A1", near, CALLS_UP)
check("the day's trade: 10:05, a 1-ITM put (26,250) off the 26,200 resistance",
      [(t.entry_at, t.option_type, t.strike, t.context["levelStrike"]) for t in trades],
      [(at(10, 5), "PE", 26250.0, 26200.0)])
t0 = trades[0]
sig = t0.context["oiSignal"]
check("the trade records the zone's change, the level and the NIFTY stop",
      (sig["zoneCallChangePct"], sig["levelSource"], sig["thresholdPct"], sig["confirm"],
       abs(sig["spotStop"] - sig["spotEntry"] - sig["rPoints"]) < 0.01),
      (12.0, "morning", 10, False, True))
check("R = the 5-min ATR / 1", round(sig["rPoints"], 6), round(sig["atr"], 6))
check("held flat all day: squared off on the 15:15 minute", (t0.exit_reason, t0.exit_at), ("eod-flatten", at(15, 15)))
check("1 lot of 65", t0.qty, 65)
check("both sides at 10%: put OI flat -> no trade", run("OIB10-A1", near, CALLS_UP)[0], [])
check("before 10:00 NIFTY is 85 points away: no trade even though OI jumped",
      run("OIS10-A1", path([(9, 15, 26100)]), CALLS_UP)[0], [])

R1 = sig["rPoints"]
E = sig["spotEntry"]
stopped = path([(9, 15, 26100), (10, 0, 26185), (10, 20, E + R1 + 1)])
st, _ = run("OIS10-A1", stopped, CALLS_UP)
check("NIFTY 1R against the put: stopped", [(t.exit_reason, t.exit_at) for t in st], [("stop", at(10, 20))])
a3 = [t for t in run("OIS10-A3", near, CALLS_UP)[0]]
check("ATR/3: R is a third of ATR/1's", abs(a3[0].context["oiSignal"]["rPoints"] * 3 - R1) < 0.001, True)
run3 = path([(9, 15, 26100), (10, 0, 26185), (10, 30, E - 3 * R1 - 12), (10, 40, E - 2 * R1 - 9)])
tr, _ = run("OIS10-A1", run3, CALLS_UP)
check("+3R then 12 more points: stop at +2R + 10; NIFTY back to it -> trail-stop",
      [(t.exit_reason, t.exit_at, round(t.context["oiSignal"]["spotStopAtExit"], 2)) for t in tr],
      [("trail-stop", at(10, 40), round(E - 2 * R1 - 10, 2))])
check("a put bought at 10:05 and sold lower on NIFTY's rise back: profit from the premium",
      tr[0].profit == (tr[0].exit_price - tr[0].entry) * 65, True)

# second trade at the support, after the first is stopped
PUTS_UP_LATER = lambda o, k, m: (11200.0 if (o == "CE" and m >= at(10, 5) and 26100 <= k <= 26300) else
                                 11200.0 if (o == "PE" and m >= at(12, 5) and 25850 <= k <= 26050) else 10000.0)
two = path([(9, 15, 26100), (10, 0, 26185), (10, 20, E + R1 + 1), (11, 30, 26100), (12, 0, 25960)])
tt, _ = run("OIS10-A1", two, PUTS_UP_LATER)
check("2 trades a day: the put at the resistance, then the call at the support",
      [(t.entry_at, t.option_type, t.context["levelStrike"]) for t in tt],
      [(at(10, 5), "PE", 26200.0), (at(12, 5), "CE", 25950.0)])
ex, nex = run("OIS10-A1", two, PUTS_UP_LATER, expiry=DAY)
check("expiry day: 1 trade only", [(t.entry_at, t.option_type) for t in ex], [(at(10, 5), "PE")])
check("expiry day trades the expiring weekly", ex[0].expiry, DAY)
again = path([(9, 15, 26100), (10, 0, 26185), (10, 20, E + R1 + 1), (10, 30, 26185)])
ag, _ = run("OIS10-A1", again, CALLS_UP)
check("one trade per level: back at 26,200 with the OI still up, no second put", len(ag), 1)
busy = path([(9, 15, 26100), (10, 0, 26185), (12, 0, 25960)])
bz, _ = run("OIS10-A1", busy, PUTS_UP_LATER)
check("one open at a time: the support signal while the put is open is not taken",
      [(t.entry_at, t.option_type) for t in bz], [(at(10, 5), "PE")])

# the re-pick in a session
STRONG_26250 = lambda o, k, m: (15000.0 if (o == "CE" and k == 26250.0 and m >= at(9, 30)) else
                                11200.0 if (o == "CE" and m >= at(10, 5) and 26100 <= k <= 26300) else 10000.0)
rpk, rn = run("OIS10-A1", near, STRONG_26250)
check("re-pick: 26,250 takes over from 26,200 at 09:45 - NIFTY at 26,185 is then 65 points away, no trade",
      (rpk, rn["skipped"].get("levels re-picked during the day (not a skip)")), ([], 1))

# the ledger
from backtest.ledger import Ledger  # noqa: E402
lg = Ledger(35000)
lt, _ = replay_session(Arch(two, PUTS_UP_LATER), DAY, [S.STRATEGIES["nifty-oi-reversal-s10-atr1"]], {},
                       setups={"nifty-oi-reversal-s10-atr1": {"OIS10-A1"}}, ledger=lg)
check("the ledger books each trade as it closes", [("ledger" in t.context) for t in lt], [True, True])

# ---------------- the dashboard lists the same twelve ----------------
text = (Path(__file__).resolve().parents[3] / "src" / "lib" / "backtest" / "setups.ts").read_text(encoding="utf-8")
for r in rules:
    setup = r["setups"][0]
    block = text.split(f'setup: "{setup}"', 1)
    body = block[1].split("}", 1)[0] if len(block) == 2 else ""
    check(f"setups.ts lists {setup} under {r['id']} v1",
          (f'strategy: "{r["id"]}"' in body, "version: 1," in body, "standalone: true" in body,
           'book: "nifty-oi-reversal"' in body, 'instrument: "NIFTY"' in body),
          (True, True, True, True, True))
picker = (Path(__file__).resolve().parents[3] / "src" / "components" / "Backtest.tsx").read_text(encoding="utf-8")
check("pinned in the picker", '"nifty-oi-reversal"' in picker, True)

print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL  " + f)
sys.exit(1 if failed else 0)
