"""NIFTY pivot continuation with OI (pivot_continuation.py) - PVC-A1, PVC-A2. Backtest only.

What this file pins down:

  - the two versions (stop at NIFTY 5-min ATR / 1, / 2), each run alone
  - the OI strikes: the 4 at or beyond a level; the call OI change since the start of the day
    (previous close -> latest minute), totalled; long needs < 0 above, short > 0 below
  - whole sessions: a long off R1, a long off P coming up from below P, a short off S1; the
    5-minute break, the EMA touch and the close back; OI checked at the break and at the entry;
    a close back through the level cancels; ATM option; NIFTY-price stop at R; the +15 -> +10 trail
    and its 5-point steps; 15:15 flat; one trade per level; 2 a day; one open at a time
  - the dashboard lists the same two

    py -3.12 tests/test_pivot_continuation.py
"""
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fake_archive import IST, Result
from backtest import pivot_continuation as PC
from backtest import strategies as S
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


# ---------------- the definitions ----------------
A1, A2 = S.PIVOT_CONT_RULES
check("two versions", ([r["setups"][0] for r in S.PIVOT_CONT_RULES],
                       [r["risk"]["atrStopDivisor"] for r in S.PIVOT_CONT_RULES]), (["PVC-A1", "PVC-A2"], [1, 2]))
check("his numbers", ({k: S.PIVOT_CONT_PARAMS[k] for k in ("oiStrikes", "emaPeriod", "emaIntervalMinutes",
                                                           "maxTradesPerDay", "flattenIst")},
                      {k: S.PIVOT_CONT_RISK[k] for k in ("trailStartPoints", "trailLockPoints", "trailStepPoints",
                                                         "atrPeriod", "atrIntervalMinutes", "moneyness", "lots")}),
      ({"oiStrikes": 4, "emaPeriod": 21, "emaIntervalMinutes": 5, "maxTradesPerDay": 2, "flattenIst": "15:15"},
       {"trailStartPoints": 15, "trailLockPoints": 10, "trailStepPoints": 5, "atrPeriod": 14,
        "atrIntervalMinutes": 5, "moneyness": "ATM", "lots": 1}))


def refused(setups):
    try:
        selection(setups)
    except SystemExit:
        return True
    return False


check("each runs alone", (refused(["PVC-A1"]), refused(["PVC-A1", "PVC-A2"]), refused(["PVC-A1", "OIS5-A1"])),
      (False, True, True))

# ---------------- the pieces ----------------
check("4 strikes above R1 26,181.27", PC.oi_strikes(26181.27, 1, 50, 4), [26200, 26250, 26300, 26350])
check("4 strikes below S1 25,952.07", PC.oi_strikes(25952.07, -1, 50, 4), [25950, 25900, 25850, 25800])
check("a level on a strike starts there", PC.oi_strikes(26200.0, 1, 50, 4)[0], 26200)


class Book:
    def __init__(self, f):
        self.f = f

    def at(self, otype, strike, minute):
        return self.f(otype, strike, minute)


base = {26200.0: 10000.0, 26250.0: 10000.0, 26300.0: 10000.0, 26350.0: 10000.0}
check("call OI change since the open: total of the 4",
      PC.call_oi_change(Book(lambda o, k, m: 9000.0), base, [26200.0, 26250.0, 26300.0, 26350.0], at(10, 0)),
      -4000.0)
check("a strike with no minute OI: no reading",
      PC.call_oi_change(Book(lambda o, k, m: None if k == 26350.0 else 9000.0), base,
                        [26200.0, 26250.0, 26300.0, 26350.0], at(10, 0)), None)
check("long needs call OI down, short needs it up",
      (PC.oi_ok(1, -1.0), PC.oi_ok(1, 1.0), PC.oi_ok(-1, 1.0), PC.oi_ok(-1, -1.0), PC.oi_ok(1, None)),
      (True, False, True, False, False))
rk = S.PIVOT_CONT_RISK
check("trail: nothing before +15, then +10, then +5 per 5",
      [PC.trail_stop(26000.0, 1, b, rk) for b in (14.9, 15, 19.9, 20, 27, 30)],
      [None, 26010.0, 26010.0, 26015.0, 26020.0, 26025.0])
check("the trail for a short", [PC.trail_stop(26000.0, -1, b, rk) for b in (15, 25)], [25990.0, 25980.0])

# ---------------- whole sessions ----------------
# Previous session 26,200 / 25,900, official close 26,100: P 26,066.67, R1 26,181.27, R2 26,252.07,
# S1 25,952.07. The seed sessions close at 26,100 every minute, so the 21 EMA starts at 26,100.


def bars_from(points, marks=None):
    """[(hh, mm, close)] held minute to minute; marks {(hh, mm): (low, high)} for a wick."""
    out, pts = {}, sorted(points)
    for i in range(375):
        m = at(9, 15) + dt.timedelta(minutes=i)
        c = None
        for h, mm, v in pts:
            if m >= at(h, mm):
                c = float(v)
        lo, hi = (marks or {}).get((m.hour, m.minute), (c, c))
        out[m] = (c, min(hi, max(hi, c)), lo, c)       # open, high, low, close
    return out


class Arch:
    def __init__(self, bars, call_oi, base_oi=10000.0, expiry=DAY + dt.timedelta(days=5)):
        self.bars, self.call_oi, self.base_oi, self.expiry = bars, call_oi, base_oi, expiry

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
            for k in range(25500, 26701, 50):
                rows += [(p(k), "CE", self.base_oi), (p(k), "PE", self.base_oi)]
            return Result(rows)
        if "SELECT lot_size FROM fo_bhavcopy" in q:
            return Result([(65,)])
        if "option_type, strike_paise, ts, oi FROM option_1min" in q:
            rows = []
            for k in range(25500, 26701, 50):
                for m in sorted(self.bars):
                    rows.append(("CE", p(k), m, self.call_oi(float(k), m)))
                    rows.append(("PE", p(k), m, 10000.0))
            return Result(rows)
        if "FROM option_1min" in q and "option_type = %s" in q:
            side = params[2]
            rows = []
            for m, (o, h, l, c) in sorted(self.bars.items()):
                for k in range(25500, 26701, 50):
                    v = round(80 + max(0.0, (c - k) if side == "CE" else (k - c)), 2)
                    rows.append((m, p(k), (k - round(c / 50) * 50) // 50, p(v), p(v), p(v), p(v), 50_000, p(c)))
            return Result(rows)
        if "FROM spot_1min" in q and "symbol = ANY" in q:
            return Result([("NIFTY", m, p(o), p(h), p(l), p(c), 0) for m, (o, h, l, c) in sorted(self.bars.items())])
        if "high_paise, low_paise, close_paise FROM spot_1min" in q:
            _, start, end = params
            rows, d = [], start.date()
            while d < end.date():
                for i in range(375):
                    hi, lo = (26110, 26100) if i % 5 == 0 else (26100, 26090) if i % 5 == 4 else (26100, 26100)
                    rows.append((at(9, 15, d) + dt.timedelta(minutes=i), p(hi), p(lo), p(26100)))
                d += dt.timedelta(days=1)
            return Result(rows)
        if "SELECT ts, close_paise FROM spot_1min" in q:
            _, start, end = params
            rows, d = [], start.date()
            while d < end.date():
                rows += [(at(9, 15, d) + dt.timedelta(minutes=i), p(26100)) for i in range(375)]
                d += dt.timedelta(days=1)
            return Result(rows)
        raise AssertionError("unexpected query: " + q[:140])


def run(setup, bars, call_oi, rule=None, **kw):
    sid = S.SETUPS[setup]["strategy"]
    strategy = rule or S.STRATEGIES[sid]
    return replay_session(Arch(bars, call_oi, **kw), DAY, [strategy], {}, setups={sid: {setup}})


DOWN = lambda k, m: 9000.0                      # call OI below its previous close everywhere
UP = lambda k, m: 11000.0

# Long off R1: above P from the open; the 09:30 candle closes 26,200 through R1; 09:35-09:44 at
# 26,220; the 09:45 candle dips to 26,100 (under the EMA) and closes 26,190 (still over R1); the
# 09:50 candle closes 26,230 - over the EMA and the touching close: the entry, at 09:54.
LONG = [(9, 15, 26150), (9, 30, 26200), (9, 35, 26220), (9, 45, 26190), (9, 50, 26230)]
WICK = {(9, 46): (26100.0, 26190.0)}
lt, ln = run("PVC-A1", bars_from(LONG, WICK), DOWN)
check("long off R1: the ATM call at 09:54 (26,250, ATM of 26,230)",
      [(t.option_type, t.entry_at, t.strike, t.context["pivot"]) for t in lt], [("CE", at(9, 54), 26250.0, "R1")])
pc = lt[0].context["pivotCont"]
check("the trade records the OI at the break and the entry, the strikes, R",
      (pc["callOiChangeAtBreak"], pc["callOiChangeAtEntry"], pc["oiStrikes"], pc["atrDivisor"],
       abs(pc["spotStop"] - (pc["spotEntry"] - pc["rPoints"])) < 0.01),
      (-4000.0, -4000.0, [26200, 26250, 26300, 26350], 1, True))
check("held flat all day: squared off on the 15:15 minute", (lt[0].exit_reason, lt[0].exit_at),
      ("eod-flatten", at(15, 15)))
check("1 lot of 65", lt[0].qty, 65)

check("call OI up above R1: no long, the break is turned away",
      (run("PVC-A1", bars_from(LONG, WICK), UP)[0],
       dict(run("PVC-A1", bars_from(LONG, WICK), UP)[1]["rejected"]).get("long break of R1: call OI check failed")),
      ([], 1))
flip = lambda k, m: 9000.0 if m < at(9, 50) else 11000.0
fl, fn = run("PVC-A1", bars_from(LONG, WICK), flip)
check("OI right at the break, wrong at the entry: no trade",
      (fl, dict(fn["rejected"]).get("call OI check failed at entry", 0) >= 1), ([], True))
CANCEL = [(9, 15, 26150), (9, 30, 26200), (9, 35, 26220), (9, 45, 26170), (9, 50, 26230)]
check("the pullback closes back under R1: setup cancelled, no entry",
      run("PVC-A1", bars_from(CANCEL, {(9, 46): (26100.0, 26190.0)}), DOWN)[0], [])
NOTOUCH = [(9, 15, 26150), (9, 30, 26200), (9, 35, 26220), (9, 50, 26230)]
check("no pullback to the EMA: no entry", run("PVC-A1", bars_from(NOTOUCH), DOWN)[0], [])

# from P, coming up from below it
FROM_P = [(9, 15, 26000), (9, 30, 26100), (9, 35, 26120), (9, 45, 26105), (9, 50, 26140)]
fp, _ = run("PVC-A1", bars_from(FROM_P, {(9, 46): (26080.0, 26110.0)}), DOWN)
check("long off P coming up from below: P's own break with the 4 strikes above P",
      [(t.option_type, t.context["pivot"], t.context["pivotCont"]["oiStrikes"]) for t in fp],
      [("CE", "P", [26100, 26150, 26200, 26250])])

# short off S1: below P; the 09:30 candle closes 25,930 through S1 (25,952.07); the 09:45 candle
# spikes to 26,100 (over the EMA) and closes 25,945 (still under S1); 09:50 closes 25,900.
SHORT = [(9, 15, 26000), (9, 30, 25930), (9, 35, 25920), (9, 45, 25945), (9, 50, 25900)]
st, _ = run("PVC-A1", bars_from(SHORT, {(9, 46): (25945.0, 26100.0)}), UP)
check("short off S1 with call OI up below: the ATM put at 09:54",
      [(t.option_type, t.entry_at, t.strike, t.context["pivot"], t.context["pivotCont"]["oiStrikes"]) for t in st],
      [("PE", at(9, 54), 25900.0, "S1", [25950, 25900, 25850, 25800])])
check("short with call OI down below: no trade", run("PVC-A1", bars_from(SHORT, {(9, 46): (25945.0, 26100.0)}),
                                                     DOWN)[0], [])

# the stop and the trail
R1 = pc["rPoints"]
E = pc["spotEntry"]
stopped = bars_from(LONG + [(10, 10, E - R1 - 1)], WICK)
sp, _ = run("PVC-A1", stopped, DOWN)
check("NIFTY 1R under the entry: stopped", [(t.exit_reason, t.exit_at) for t in sp], [("stop", at(10, 10))])
trail = bars_from(LONG + [(10, 10, E + 27), (10, 20, E + 20)], WICK)
tr, _ = run("PVC-A1", trail, DOWN)
check("+27: stop at +20; back to +20 -> trail-stop",
      [(t.exit_reason, t.exit_at, t.context["pivotCont"]["spotStopAtExit"]) for t in tr],
      [("trail-stop", at(10, 20), round(E + 20, 2))])
a2, _ = run("PVC-A2", bars_from(LONG, WICK), DOWN)
check("ATR/2: R is half", abs(a2[0].context["pivotCont"]["rPoints"] * 2 - R1) < 0.001, True)

# one per level, 2 a day, one open at a time
AGAIN = LONG + [(10, 10, E - R1 - 1), (10, 30, 26150), (10, 40, 26200), (10, 45, 26220), (10, 55, 26190),
                (11, 0, 26230)]
ag, _ = run("PVC-A1", bars_from(AGAIN, {(9, 46): (26100.0, 26190.0), (10, 56): (26100.0, 26190.0)}), DOWN)
check("R1 again after the stop: one trade per level", len(ag), 1)
TWO = LONG + [(10, 10, E - R1 - 1), (10, 30, 26240), (10, 40, 26270), (10, 45, 26290), (10, 55, 26260),
              (11, 0, 26300)]
TWO_W = {(9, 46): (26100.0, 26190.0), (10, 56): (26150.0, 26260.0)}
tw, _ = run("PVC-A1", bars_from(TWO, TWO_W), DOWN)
check("R1 stopped, then R2 broken and pulled back: the second trade of the day",
      [t.context["pivot"] for t in tw], ["R1", "R2"])
one = dict(A1, params=dict(A1["params"], maxTradesPerDay=1))
check("with a cap of 1, the R2 trade is not taken",
      [t.context["pivot"] for t in run("PVC-A1", bars_from(TWO, TWO_W), DOWN, rule=one)[0]], ["R1"])
OPEN = LONG + [(10, 30, 26240), (10, 40, 26270), (10, 45, 26290), (10, 55, 26260), (11, 0, 26300)]
wide = dict(A1, risk=dict(A1["risk"], atrStopDivisor=0.01, trailStartPoints=10_000))   # never stopped
op, _ = run("PVC-A1", bars_from(OPEN, TWO_W), DOWN, rule=wide)
check("R1 still open (a stop nothing reaches) when R2's entry comes: one open at a time",
      [(t.context["pivot"], t.exit_reason) for t in op], [("R1", "eod-flatten")])
op2, _ = run("PVC-A1", bars_from(OPEN, TWO_W), DOWN)
check("with the real stop, R1 is trailed out first and R2 is taken",
      [(t.context["pivot"], t.exit_reason) for t in op2][:1] + [t.context["pivot"] for t in op2][1:],
      [("R1", "trail-stop"), "R2"])

# ---------------- the dashboard lists the same two ----------------
text = (Path(__file__).resolve().parents[3] / "src" / "lib" / "backtest" / "setups.ts").read_text(encoding="utf-8")
for r in S.PIVOT_CONT_RULES:
    setup = r["setups"][0]
    block = text.split(f'setup: "{setup}"', 1)
    body = block[1].split("}", 1)[0] if len(block) == 2 else ""
    check(f"setups.ts lists {setup} under {r['id']} v1",
          (f'strategy: "{r["id"]}"' in body, "version: 1," in body, "standalone: true" in body,
           'book: "nifty-pivot-continuation"' in body, 'instrument: "NIFTY"' in body),
          (True, True, True, True, True))
picker = (Path(__file__).resolve().parents[3] / "src" / "components" / "Backtest.tsx").read_text(encoding="utf-8")
check("pinned in the picker", '"nifty-pivot-continuation"' in picker, True)

print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL  " + f)
sys.exit(1 if failed else 0)
