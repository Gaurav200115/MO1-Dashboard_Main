"""The relative-volume variants -RV / -RVX / -RVR (relvol.py, voltrail.py, runner.py) on the stand-in archive.

  - relvol.ratio: 09:15..signal minute today over the mean of the same window before; empty
    sessions left out; no history -> None
  - -RV: at >= 2x the desk's trade is taken unchanged; under 2x, or with no history, refused
  - -RVX: at >= 2x a dip that stops the desk (premium through its stop) does not end the trade -
    the stock stop is 2 x ATR away, on closes - and a later close through the trail ends it;
    under 2x the trade is the desk's exactly
  - -RVR: a >= 2x trade stopped out, stock back past its entry within 15 min -> one re-entry, on the
    desk's exit; under 2x, or not back in time -> none
  - voltrail on its own: the chandelier only tightens; the backstop fires first inside a minute
  - setups.ts lists the nine setups on their books

    py -3.12 tests/test_relvol.py
"""
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fake_archive import FakeArchive, Stock, at
from settings import GATE_FLOORS
from backtest import relvol, voltrail
from backtest.position import Position
from backtest.runner import replay_session
from backtest.strategies import STRATEGIES, selection

DAY = dt.date(2026, 10, 15)
passed, failed = 0, []


def check(name, got, want):
    global passed
    if got == want:
        passed += 1
    else:
        failed.append(f"{name}\n      got  {got}\n      want {want}")


# ---------------- relvol.ratio ----------------

def tbars(spec):
    """{minute: bar} with the given volume for each (h, m)."""
    return {at(DAY, h, m): {"volume": v} for (h, m), v in spec.items()}


today = tbars({(9, 15): 100, (9, 16): 100, (9, 17): 100, (9, 18): 900})
earlier = {dt.date(2026, 10, 13): [(dt.time(9, 15), 50), (dt.time(9, 16), 50), (dt.time(9, 17), 50),
                                   (dt.time(9, 18), 50)],
           dt.date(2026, 10, 14): [(dt.time(9, 15), 100), (dt.time(9, 16), 50), (dt.time(9, 17), 0)],
           dt.date(2026, 10, 12): [(dt.time(10, 0), 999)]}            # nothing in the window: left out
check("ratio to 09:17: 300 / mean(150, 150) = 2.0", relvol.ratio(today, earlier, at(DAY, 9, 17)), 2.0)
check("ratio includes the signal minute: 1200 / mean(200, 150)", round(relvol.ratio(today, earlier, at(DAY, 9, 18)), 4),
      round(1200 / 175, 4))
check("no history -> None", relvol.ratio(today, {}, at(DAY, 9, 17)), None)


# ---------------- sessions ----------------

def chain_dict():
    return {float(k): (1000.0, 100.0) if k == 1020 else (100.0, 1000.0) if k == 980 else (500.0, 500.0)
            for k in range(900, 1121, 10)}


def prices(spec):
    out = {}
    for h, first, last, price in spec:
        for m in range(first, last + 1):
            out[at(DAY, h, m)] = float(price)
    return out


# A breaks R1 (1,022.92) at 09:20, back to 1,000 (the EMA) at 09:25, whole candle back above at 09:40:
# way 1 re-break, entry 09:40 at 1,025. Then a dip to 1,015 at 09:45-09:47 (the option to 19: the
# desk's stop goes), back to 1,030 from 09:48, 1,040 from 10:00, and down to 1,030 from 11:00 (under the trail, 2 x ATR behind 1,040).
PATH = [(9, 15, 19, 1000), (9, 20, 24, 1024), (9, 25, 39, 1000), (9, 40, 44, 1025), (9, 45, 47, 1015),
        (9, 48, 59, 1030), (10, 0, 59, 1040), (11, 0, 59, 1030)]


def premium_for(spot):
    return 25.0 + (spot - 1025.0) * 0.5


def premium_path():
    out = {}
    for minute, spot in prices(PATH).items():
        p = 19.0 if dt.time(9, 45) <= minute.time() <= dt.time(9, 47) else premium_for(spot)
        out[minute] = (p, p, p, p)
    return out


def stock():
    return Stock(symbol="ALPHA", ohlc=(1030.0, 970.0, 1000.0), chain=chain_dict(), prices=prices(PATH), seed=1000.0,
                 atm=1020.0, premium=premium_path(), history=((1010.0, 990.0, 1000.0),) * 14, seed_range=6.0,
                 skew_per_strike=0.0)


def run(setups, base_volume):
    """Replays the day with the earlier sessions at `base_volume` a minute (the archive's today is
    10,000 a minute: 5,000 -> 2x, 20,000 -> 0.5x, None -> no history)."""
    relvol.history = lambda conn, day, symbol, sessions: (
        {} if base_volume is None else
        {dt.date(2026, 10, d): [((dt.datetime.combine(DAY, dt.time(9, 15)) + dt.timedelta(minutes=i)).time(),
                                 base_volume) for i in range(375)] for d in (5, 6, 7, 8, 9)})
    ids, chosen = selection(setups)
    closed, notes = replay_session(FakeArchive(DAY, [stock()]), DAY, [STRATEGIES[s] for s in ids], GATE_FLOORS,
                                   setups=chosen)
    return sorted(closed, key=lambda p: p.entry_at), notes


def row(p):
    return (p.setup, p.entry_at.strftime("%H:%M"), p.exit_at.strftime("%H:%M"), p.exit_reason,
            round(p.entry, 2), round(p.exit_price, 2))


desk, _ = run(["A", "C"], 5000)
check("the desk: A at 09:40, stopped in the 09:45 dip", [row(p)[:4] for p in desk], [("A", "09:40", "09:45", "stop")])

# -RV
rv, notes = run(["A-RV", "C-RV"], 5000)
check("-RV at 2x: the desk's trade, unchanged", [row(p)[1:] for p in rv], [row(p)[1:] for p in desk])
check("-RV records the ratio", (rv[0].context["relVol"]["ratio"], rv[0].context["relVol"]["high"]), (2.0, True))
rv, notes = run(["A-RV", "C-RV"], 20000)
check("-RV at 0.5x: refused", (rv, notes["rejected"].get("relative volume under 2x")), ([], 1))
rv, notes = run(["A-RV", "C-RV"], None)
check("-RV with no history: refused", (rv, notes["rejected"].get("no relative-volume history")), ([], 1))

# -RVX
rvx, _ = run(["A-RVX", "C-RVX"], 5000)
check("-RVX at 2x: one trade, through the dip, out when the stock closes through the trail at 11:00",
      [row(p)[:4] for p in rvx], [("A-RVX", "09:40", "11:00", "trail-stop")])
vt = rvx[0].context["volTrail"]
check("-RVX trail: initial 2 x ATR under 1,025, moved up behind 1,040",
      (round(vt["initialLevel"], 2) == round(1025 - 2 * vt["atrAtEntry"], 2), vt["level"] > vt["initialLevel"],
       vt["best"], vt["moves"] > 0), (True, True, 1040.0, True))
check("-RVX: exits at the option's close of 11:00", round(rvx[0].exit_price, 2), premium_for(1030))
check("-RVX: backstop Rs 2,000 on lot 250 = 8 under the fill", round(vt["backstop"], 2), round(rvx[0].entry - 8.0, 2))
check("-RVX: no what-if shadows on a trail trade", "whatIf" in rvx[0].context, False)
low, _ = run(["A-RVX", "C-RVX"], 20000)
check("-RVX at 0.5x: the desk's trade exactly", [row(p)[1:] for p in low], [row(p)[1:] for p in desk])
check("-RVX at 0.5x: no trail", "volTrail" in low[0].context, False)

# -RVR
rvr, notes = run(["A-RVR", "C-RVR"], 5000)
check("-RVR at 2x: stopped at 09:45, back over 1,025 at 09:48 -> re-entry at 09:48",
      [row(p)[:2] for p in rvr], [("A-RVR", "09:40"), ("A-RVR", "09:48")])
check("-RVR: the first exit is the desk's", row(rvr[0])[1:], row(desk[0])[1:])
re = rvr[1].context["reentry"]
check("-RVR: the re-entry names what it came back for",
      (re["exitReason"], re["afterExitMinutes"], re["entrySpot"], re["spotBack"]), ("stop", 3, 1025.0, 1030.0))
check("-RVR: the re-entry runs on the desk's ATR stop (A)", "atrStop" in rvr[1].context, True)
check("-RVR: counted", notes["skipped"].get("re-entries taken"), 1)
low, _ = run(["A-RVR", "C-RVR"], 20000)
check("-RVR at 0.5x: no re-entry", [row(p)[:2] for p in low], [("A-RVR", "09:40")])


# ---------------- voltrail on its own ----------------

def position(entry=20.0):
    return Position(symbol="X", setup="A-RVX", trading_date=DAY.isoformat(), strategy_id="s", strategy_version=1,
                    option_type="CE", expiry=None, strike=100.0, qty=100, entry=entry, entry_at=at(DAY, 10, 0),
                    risk_per_unit=1.0, risk_capped=False, stop=19.0, target=22.0)


p = voltrail.arm(position(), "LONG", 100.0, 1.0, {"atrMultiple": 2.0, "backstopRupees": 2000})
check("arm: level 98, backstop 20 - 20 = floor", (p.context["volTrail"]["level"], p.stop), (98.0, 0.05))
voltrail.watch(p, {"close": 103.0, "high": 104.0, "low": 102.0}, at(DAY, 10, 1), 1.0)
check("best 104 -> level 102", (p.context["volTrail"]["best"], p.context["volTrail"]["level"]), (104.0, 102.0))
voltrail.watch(p, {"close": 102.5, "high": 103.0, "low": 101.0}, at(DAY, 10, 2), 3.0)
check("a bigger ATR never loosens it", p.context["volTrail"]["level"], 102.0)
voltrail.watch(p, {"close": 102.0, "high": 102.5, "low": 101.5}, at(DAY, 10, 3), 1.0)
check("close at the level ends it", p.context["volTrail"]["hitClose"], 102.0)
v = voltrail.apply_trail_bar(p, {"open": 21.0, "high": 21.5, "low": 20.5, "close": 21.2}, {}, at(DAY, 10, 3))
check("exit at that minute's option close, a trail-stop (level above entry spot)", (v["price"], v["reason"]),
      (21.2, "trail-stop"))
q = voltrail.arm(position(), "SHORT", 100.0, 1.0, {"atrMultiple": 2.0, "backstopRupees": 500})
check("short: level 102, backstop 20 - 5 = 15", (q.context["volTrail"]["level"], q.stop), (102.0, 15.0))
v = voltrail.apply_trail_bar(q, {"open": 16.0, "high": 16.0, "low": 14.0, "close": 15.5}, {}, at(DAY, 10, 1))
check("backstop inside the minute", (v["price"], v["reason"]), (15.0, "backstop"))


# ---------------- the dashboard's list ----------------

text = (Path(__file__).resolve().parents[3] / "src" / "lib" / "backtest" / "setups.ts").read_text(encoding="utf-8")
for suffix in ("RV", "RVX", "RVR"):
    for leg in ("A", "B", "C"):
        setup = f"{leg}-{suffix}"
        rule = next(s for s in STRATEGIES.values() if setup in s["setups"])
        body = text.split(f'setup: "{setup}"', 1)
        body = body[1].split("}", 1)[0] if len(body) == 2 else ""
        check(f"setups.ts lists {setup}", (f'strategy: "{rule["id"]}"' in body, "version: 1," in body,
                                           f'book: "desk-{suffix.lower()}"' in body), (True, True, True))

print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL  " + f)
sys.exit(1 if failed else 0)
