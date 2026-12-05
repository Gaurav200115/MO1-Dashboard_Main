"""NIFTY 30-minute opening range breakout at 40% (orb30.py) - ORB30. Backtest only.

What this file pins down:

  - the range is 09:15-09:44; buy line = high + 40% of the range, sell line = low - 40%
  - only a 1-minute CLOSE beyond a line trades: ATM call above, ATM put below, 1 lot
  - the stop is the other side of the range, on NIFTY's price; no target - stop or 15:15
  - one trade a day: after the first, nothing; a range with a missing minute skips the day
  - the dashboard lists the same setup

    py -3.12 tests/test_orb30.py
"""
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fake_archive import IST, Result
from backtest import orb30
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


DAY = dt.date(2026, 10, 15)
RULE = S.NIFTY_ORB_30M


def at(h, m):
    return dt.datetime.combine(DAY, dt.time(h, m), tzinfo=IST)


def p(v):
    return int(round(v * 100))


# ---------------- the definition ----------------
check("ORB30: 09:15-09:44, 40%, 1-min close, flat 15:15, 1 a day, ATM, 1 lot",
      ({k: RULE["params"][k] for k in ("rangeStartIst", "rangeEndIst", "linePct", "flattenIst", "maxTradesPerDay")},
       RULE["risk"]["moneyness"], RULE["risk"]["lots"], RULE["setups"]),
      ({"rangeStartIst": "09:15", "rangeEndIst": "09:45", "linePct": 40, "flattenIst": "15:15",
        "maxTradesPerDay": 1}, "ATM", 1, ["ORB30"]))
check("runs alone", (selection(["ORB30"])[0], ), (["nifty-orb-30m-40pct"],))
try:
    selection(["ORB30", "ORB"])
    mixed = False
except SystemExit:
    mixed = True
check("not with the 15-minute ORB", mixed, True)
check("lines: range 26,100-26,200 -> buy 26,240, sell 26,060", orb30.lines(26200.0, 26100.0, 40),
      (26240.0, 26060.0))


# ---------------- whole sessions ----------------
def bars(points, wicks=None, drop=()):
    """[(hh, mm, close)] held minute to minute; wicks {(hh, mm): (low, high)}; drop = minutes missing."""
    out, pts = {}, sorted(points)
    for i in range(375):
        m = at(9, 15) + dt.timedelta(minutes=i)
        if (m.hour, m.minute) in drop:
            continue
        c = None
        for h, mm, v in pts:
            if m >= at(h, mm):
                c = float(v)
        lo, hi = (wicks or {}).get((m.hour, m.minute), (c, c))
        out[m] = (c, max(hi, c), min(lo, c), c)
    return out


class Arch:
    def __init__(self, spot, expiry=DAY + dt.timedelta(days=5)):
        self.spot, self.expiry = spot, expiry

    def execute(self, sql, params=()):
        q = " ".join(sql.split())
        if "FROM done" in q:
            return Result([(22,)])
        if "min(expiry_date) FROM option_1min" in q:
            return Result([(self.expiry,)])
        if "SELECT lot_size FROM fo_bhavcopy" in q:
            return Result([(65,)])
        if "FROM option_1min" in q and "option_type = %s" in q:
            side = params[2]
            rows = []
            for m, (o, h, l, c) in sorted(self.spot.items()):
                for k in range(25800, 26601, 50):
                    v = round(80 + max(0.0, (c - k) if side == "CE" else (k - c)), 2)
                    rows.append((m, p(k), (k - round(c / 50) * 50) // 50, p(v), p(v), p(v), p(v), 50_000, p(c)))
            return Result(rows)
        if "FROM spot_1min" in q and "symbol = ANY" in q:
            return Result([("NIFTY", m, p(o), p(h), p(l), p(c), 0) for m, (o, h, l, c) in sorted(self.spot.items())])
        raise AssertionError("unexpected query: " + q[:140])


def run(spot, rule=RULE, **kw):
    return replay_session(Arch(spot, **kw), DAY, [rule], {}, setups={rule["id"]: set(rule["setups"])})


RANGE = [(9, 15, 26150)]
WICKS = {(9, 20): (26150.0, 26200.0), (9, 30): (26100.0, 26150.0)}       # range 26,100 - 26,200
UP = bars(RANGE + [(9, 50, 26245)], WICKS)
up, _ = run(UP)
t = up[0]
check("a 1-min close at 26,245 over the 26,240 line: the ATM call (26,250) at 09:50",
      [(x.option_type, x.entry_at, x.strike, x.qty) for x in up], [("CE", at(9, 50), 26250.0, 65)])
check("the range, its lines and the stop are recorded", t.context["openingRange"],
      {"high": 26200.0, "low": 26100.0, "width": 100.0, "buyLine": 26240.0, "sellLine": 26060.0,
       "spotStop": 26100.0, "riskPoints": 145.0, "bestPoints": 0.0, "worstPoints": 0.0,
       "spotStopAtExit": 26100.0})
check("no target: held to the 15:15 square-off", (t.exit_reason, t.exit_at), ("eod-flatten", at(15, 15)))
check("entry filled at the call's close that minute (the 26,250 call, 5 out of the money: 80)", t.entry, 80.0)

wick_only = bars(RANGE + [(9, 50, 26230)], {**WICKS, (9, 50): (26230.0, 26260.0)})
check("a wick to 26,260 that closes at 26,230: no break, no trade", run(wick_only)[0], [])
check("a close exactly on the line is no break", run(bars(RANGE + [(9, 50, 26240)], WICKS))[0], [])
early = bars([(9, 15, 26150), (9, 40, 26300)], {(9, 20): (26100.0, 26150.0)})
eu, en = run(early)
check("a move to 26,300 at 09:40 is inside the range window: the range widens to 26,100-26,300, "
      "the buy line goes to 26,380, and NIFTY holding 26,300 never closes over it",
      (eu, en["skipped"].get("no close beyond either line before 15:15")), ([], 1))

stopped = bars(RANGE + [(9, 50, 26245), (11, 0, 26100)], WICKS)
st, _ = run(stopped)
check("NIFTY back to the range low (26,100): stopped", [(x.exit_reason, x.exit_at) for x in st],
      [("stop", at(11, 0))])
check("loss = (exit premium - entry premium) x 65", st[0].profit == (st[0].exit_price - st[0].entry) * 65, True)

DOWN = bars(RANGE + [(9, 50, 26055)], WICKS)
dn, _ = run(DOWN)
check("a close at 26,055 under the 26,060 line: the ATM put (26,050)",
      [(x.option_type, x.strike, x.context["openingRange"]["spotStop"]) for x in dn], [("PE", 26050.0, 26200.0)])
dstop = bars(RANGE + [(9, 50, 26055), (10, 30, 26200)], WICKS)
check("the put's stop: NIFTY back to the range high", [x.exit_reason for x in run(dstop)[0]], ["stop"])

both = bars(RANGE + [(9, 50, 26245), (11, 0, 26100), (12, 0, 26000)], WICKS)
bt, _ = run(both)
check("one trade a day: stopped on the call, the later close under the sell line is not taken",
      [(x.option_type, x.exit_reason) for x in bt], [("CE", "stop")])
gap, gn = run(bars(RANGE + [(9, 50, 26245)], WICKS, drop={(9, 33)}))
check("a missing minute in the range: the day is skipped", (gap, gn["skipped"].get("opening range incomplete")),
      ([], 1))
check("expiry day trades the expiring weekly", run(UP, expiry=DAY)[0][0].expiry, DAY)

# ---------------- the 15- and 45-minute ranges ----------------
R15, R45 = S.NIFTY_ORB_15M_40, S.NIFTY_ORB_45M_40
check("three ranges: 15 / 30 / 45 minutes from 09:15, everything else identical",
      ([(r["setups"][0], r["params"]["rangeEndIst"]) for r in (R15, RULE, R45)],
       {str({k: v for k, v in r["params"].items() if k != "rangeEndIst"}) for r in (R15, RULE, R45)} ==
       {str({k: v for k, v in RULE["params"].items() if k != "rangeEndIst"})},
       R15["risk"] == RULE["risk"] == R45["risk"]),
      ([("ORB15-40", "09:30"), ("ORB30", "09:45"), ("ORB45-40", "10:00")], True, True))
# 09:15-09:29 at 26,150 with a 26,170 high and 26,130 low (range 40 -> lines 26,186 / 26,114); at 09:35
# it closes at 26,190. Then 09:50 26,230 (wick to 26,260 - the 30/45-min ranges widen).
SHORTR = bars([(9, 15, 26150), (9, 35, 26190), (9, 50, 26230)],
              {(9, 20): (26150.0, 26170.0), (9, 25): (26130.0, 26150.0), (9, 52): (26230.0, 26260.0)})
s15, _ = run(SHORTR, rule=R15)
check("15-min: range 26,130-26,170, the 09:35 close at 26,190 is over 26,186 -> call; stop 26,130",
      [(x.option_type, x.entry_at, x.context["openingRange"]["buyLine"], x.context["openingRange"]["spotStop"])
       for x in s15], [("CE", at(9, 35), 26186.0, 26130.0)])
check("15-min: the stop is 60 points away - a third of the 30-min example's 145",
      s15[0].context["openingRange"]["riskPoints"], 60.0)
check("30-min: 09:35 is inside its range, so no entry then", [x.entry_at for x in run(SHORTR)[0]][:1] != [at(9, 35)],
      True)
L45 = bars([(9, 15, 26150), (9, 50, 26250), (10, 5, 26300)], {(9, 20): (26100.0, 26150.0)})
s45, _ = run(L45, rule=R45)
check("45-min: 09:50's 26,250 is inside its range (26,100-26,250, buy line 26,310): no early entry, "
      "and 26,300 never closes over 26,310", s45, [])
L45b = bars([(9, 15, 26150), (9, 50, 26250), (10, 5, 26320)], {(9, 20): (26100.0, 26150.0)})
b45, _ = run(L45b, rule=R45)
check("45-min: 26,320 at 10:05 is over 26,310 -> call at 10:05, stop the 26,100 low",
      [(x.option_type, x.entry_at, x.context["openingRange"]["spotStop"]) for x in b45],
      [("CE", at(10, 5), 26100.0)])

# ---------------- the six variants (2026-12-05) ----------------
V = {r["setups"][0]: r for r in S.ORB_40PCT_VARIANTS}
check("six: ORB15-40 / ORB30 x shorts only, + cost at +1R, + 1R trail",
      sorted(V), sorted(["ORB15-40S", "ORB15-40BE", "ORB15-40TR", "ORB30S", "ORB30BE", "ORB30TR"]))
check("all shorts only; BE / TR add only their stop moves",
      [(k, V[k]["params"]["sides"], V[k]["risk"].get("breakevenAtR"), V[k]["risk"].get("trailBehindR"),
        {x: y for x, y in V[k]["params"].items() if x != "sides"} ==
        (R15 if k.startswith("ORB15") else RULE)["params"]) for k in sorted(V)],
      [("ORB15-40BE", "short", 1, None, True), ("ORB15-40S", "short", None, None, True),
       ("ORB15-40TR", "short", 1, 1, True), ("ORB30BE", "short", 1, None, True),
       ("ORB30S", "short", None, None, True), ("ORB30TR", "short", 1, 1, True)])
check("the original rules are untouched (no sides, no stop moves)",
      [("sides" in r["params"], "breakevenAtR" in r["risk"]) for r in (R15, RULE, R45)], [(False, False)] * 3)

check("shorts only: a day whose first break is UP has no trade", run(UP, rule=V["ORB30S"])[0], [])
upfirst = bars(RANGE + [(9, 50, 26245), (11, 0, 26050)], WICKS)
check("... even when a close under the sell line comes later (the first break decides)",
      run(upfirst, rule=V["ORB30S"])[0], [])
ds, _ = run(DOWN, rule=V["ORB30S"])
dd, _ = run(DOWN)
check("shorts only takes the same put as the original on a down day",
      [(x.option_type, x.entry_at, x.strike, x.exit_reason) for x in ds],
      [(x.option_type, x.entry_at, x.strike, x.exit_reason) for x in dd])

# put at 26,055, stop 26,200: R = 145. NIFTY to 25,910 (+1R) at 10:30, back to 26,055 at 11:00.
be_path = bars(RANGE + [(9, 50, 26055), (10, 30, 25910), (11, 0, 26055)], WICKS)
check("original: no move, still open at 15:15", [x.exit_reason for x in run(be_path, rule=V["ORB30S"])[0]],
      ["eod-flatten"])
be, _ = run(be_path, rule=V["ORB30BE"])
check("BE: +1R moves the stop to the entry; back there -> out at cost ('breakeven')",
      [(x.exit_reason, x.exit_at, x.context["openingRange"]["spotStopAtExit"]) for x in be],
      [("breakeven", at(11, 0), 26055.0)])
under = bars(RANGE + [(9, 50, 26055), (10, 30, 25920), (11, 0, 26055), (12, 0, 26200)], WICKS)
check("BE: only 135 in favour (< 1R): the stop stays at the range high",
      [x.exit_reason for x in run(under, rule=V["ORB30BE"])[0]], ["stop"])
tr_path = bars(RANGE + [(9, 50, 26055), (10, 30, 25850), (11, 0, 25995)], WICKS)
tr, _ = run(tr_path, rule=V["ORB30TR"])
check("TR: 205 in favour -> stop 1R behind the best, 25,995; back there -> trail-stop",
      [(x.exit_reason, x.exit_at, x.context["openingRange"]["spotStopAtExit"]) for x in tr],
      [("trail-stop", at(11, 0), 25995.0)])
check("BE on the same path: out at cost, not at 25,995",
      [(x.exit_reason, x.context["openingRange"]["spotStopAtExit"]) for x in run(tr_path, rule=V["ORB30BE"])[0]],
      [("eod-flatten", 26055.0)])
check("every trade records NIFTY's best and worst points (TR trade: best 205, worst 0)",
      (tr[0].context["openingRange"]["bestPoints"], tr[0].context["openingRange"]["worstPoints"]), (205.0, 0.0))
orig, _ = run(stopped)
check("... the original rule's trades too (the stopped call never rose: best 0, worst 145)",
      (orig[0].context["openingRange"]["bestPoints"], orig[0].context["openingRange"]["worstPoints"]), (0.0, 145.0))
s15s, _ = run(bars([(9, 15, 26150), (9, 35, 26110)], {(9, 20): (26150.0, 26170.0), (9, 25): (26130.0, 26150.0)}),
              rule=V["ORB15-40S"])
check("ORB15-40S: the 15-min window's sell line (26,114), put from 09:35",
      [(x.option_type, x.entry_at, x.context["openingRange"]["sellLine"]) for x in s15s], [("PE", at(9, 35), 26114.0)])

# ---------------- the dashboard lists the same setups ----------------
text = (Path(__file__).resolve().parents[3] / "src" / "lib" / "backtest" / "setups.ts").read_text(encoding="utf-8")
for r in (R15, RULE, R45) + S.ORB_40PCT_VARIANTS:
    setup = r["setups"][0]
    body = text.split(f'setup: "{setup}"', 1)
    body = body[1].split("}", 1)[0] if len(body) == 2 else ""
    check(f"setups.ts lists {setup}", (f'strategy: "{r["id"]}"' in body, "version: 1," in body,
                                       "standalone: true" in body, 'book: "nifty-orb-40pct"' in body,
                                       'instrument: "NIFTY"' in body), (True, True, True, True, True))
picker = (Path(__file__).resolve().parents[3] / "src" / "components" / "Backtest.tsx").read_text(encoding="utf-8")
check("pinned in the picker", '"nifty-orb-40pct"' in picker, True)

print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL  " + f)
sys.exit(1 if failed else 0)
