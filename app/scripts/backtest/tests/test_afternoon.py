"""NIFTY's afternoon window (2027-01-01) - PM-EMA / PM-FIB / PM-ST, the trade, the grid and the baseline study.

  - 5-minute candles from 09:15, each known on its last minute; TradingView's Supertrend, by hand
  - the three rules on hand-made candles: the window (13:45 ... 14:15 candles), the huddle at the 21 EMA, the
    Fibonacci pullback (reach, the 78.6% kill, the pivot bonus), the Supertrend flip and pullback, the day filter
  - one trade minute by minute on a stand-in option (premium = 100 + 0.5 x NIFTY's distance to the strike):
    Rs 1,000 a lot (15.35 points on 65), the line on a 1-minute close, cost at +Rs 900 and +Rs 600 locked at
    +Rs 1,200, the 15:00 exit on the 14:59 price, a minute with no option print, the points check
  - the verdict on a combination; the grid's 116 combinations
  - the whole study and the Backtest page's run over a stand-in archive of a few days
  - the registry: three setups on one book, on their own, no time / limit / top; setups.ts lists the same

    py -3.12 tests/test_afternoon.py
"""
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backtest import afternoon as A
from backtest import runner
from backtest import strategies as S
from backtest.config import IST

passed, failed = 0, []


def check(name, got, want):
    global passed
    if got == want:
        passed += 1
    else:
        failed.append(f"{name}\n      got  {got}\n      want {want}")


def refused(fn):
    try:
        fn()
    except SystemExit:
        return True
    return False


DAY = dt.date(2026, 10, 15)


def at(h, m, day=DAY):
    return dt.datetime.combine(day, dt.time(h, m), tzinfo=IST)


def hhmm(t):
    return t.strftime("%H:%M") if t else None


def spot_bars(closes, day=DAY, first=None):
    """1-minute bars from {minute: close}: each opens on the previous close (the first on its own), high / low
    the two."""
    out, prev = [], first if first is not None else closes[min(closes)]
    for t in sorted(closes):
        c = closes[t]
        out.append({"at": t, "open": prev, "high": max(prev, c), "low": min(prev, c), "close": c, "volume": 0})
        prev = c
    return out


def path(points, day=DAY):
    """{minute: price}, straight lines between (h, m, price) points, every minute 09:15-15:29."""
    pts = [(at(h, m, day), float(v)) for h, m, v in points]
    out = {}
    t = at(9, 15, day)
    while t <= at(15, 29, day):
        for (t0, v0), (t1, v1) in zip(pts, pts[1:]):
            if t0 <= t <= t1:
                out[t] = round(v0 + (v1 - v0) * (t - t0).total_seconds() / max(1.0, (t1 - t0).total_seconds()), 2)
                break
        else:
            out[t] = pts[-1][1] if t > pts[-1][0] else pts[0][1]
        t += dt.timedelta(minutes=1)
    return out


def options_of(bars):
    """A stand-in option chain off NIFTY's bars: strikes every 50, ATM +- 5, premium 100 + 0.5 x distance."""
    out = {}
    for side in ("CE", "PE"):
        by_strike, band = {}, {}
        for bar in bars:
            centre = round(bar["close"] / 50) * 50
            prem = (lambda s, k: max(0.05, 100 + 0.5 * (s - k))) if side == "CE" else \
                (lambda s, k: max(0.05, 100 + 0.5 * (k - s)))
            for k in range(centre - 250, centre + 251, 50):
                hi, lo = (bar["high"], bar["low"]) if side == "CE" else (bar["low"], bar["high"])
                by_strike.setdefault(float(k), {})[bar["at"]] = {
                    "at": bar["at"], "strike": float(k), "offset": (k - centre) // 50, "open": prem(bar["open"], k),
                    "high": prem(hi, k), "low": prem(lo, k), "close": prem(bar["close"], k), "volume": 1000,
                    "spot": bar["close"]}
            band[bar["at"]] = (float(centre - 250), float(centre + 250))
        out[side] = (by_strike, band)
    return out


def a_day(closes, prev_close=23950.0, pivots=None, expiry=DAY + dt.timedelta(days=5)):
    bars = spot_bars(closes)
    return A.Day(DAY, bars, A.candles_of(bars), prev_close, pivots, expiry, 65)


# ---------------- candles and the Supertrend ----------------

cs = A.candles_of(spot_bars({at(9, 15): 1.0, at(9, 16): 3.0, at(9, 19): 2.0, at(9, 20): 5.0, at(9, 22): 4.0,
                             at(9, 26): 6.0}))
check("5-min candles from 09:15: open, high, low, close; known on the last minute (09:19)",
      [(hhmm(c["start"]), c["open"], c["high"], c["low"], c["close"], hhmm(c["at"])) for c in cs][0],
      ("09:15", 1.0, 3.0, 1.0, 2.0, "09:19"))
check("... a candle whose last minute never printed is known on the next one's first minute (09:20-09:24 -> 09:26)",
      [hhmm(c["at"]) for c in cs], ["09:19", "09:26", "09:26"])

st = A.SuperTrend(3, 2)
out = [st.push(101, 99, 100) for _ in range(4)] + [st.push(110, 105, 108)]
check("Supertrend: nothing while the ATR seeds, then down at hl2 + 2 x ATR (104), TradingView's first value",
      out[:4], [None, None, (104.0, -1), (104.0, -1)])
check("... a close over the upper band turns it up: the line is the lower band, hl2 - 2 x ATR(4.667) = 98.17",
      (round(out[4][0], 2), out[4][1]), (98.17, 1))


# ---------------- the rules on hand-made candles ----------------

def candle(h, m, o, hi, lo, c, e21=None, e55=None, st=None, atr=20.0):
    start = at(h, m)
    return {"start": start, "at": start + dt.timedelta(minutes=4), "open": o, "high": hi, "low": lo, "close": c,
            "ema21": e21, "ema55": e55, "st": {(10, 3): st} if st else {}, "stAtr": {(10, 3): atr}}


def day_of(candles, at1345=24010.0, prev_close=23900.0, pivots=None):
    bars = [{"at": at(13, 44), "open": at1345, "high": at1345, "low": at1345, "close": at1345}]
    return A.Day(DAY, bars, candles, prev_close, pivots, DAY + dt.timedelta(days=5), 65)


EMA = {"rule": "ema", "huddleBars": 3, "hugPct": 0.10, "dayFilter": True, "exitIst": "15:15"}


def ema_day(shift=0, huddle_close=24005.0, prev_close=23900.0):
    """Huddle at the 21 EMA (24000; 0.10% = 24) over the 55 (23950), then a close over the huddle's high."""
    base = [divmod(13 * 60 + 30 + shift + k, 60) for k in (0, 5, 10)]
    cs = [candle(9, 15, 23900, 23910, 23890, 23900, None, None)]
    cs += [candle(h, m, 24000, 24020, 23995, c, 24000, 23950)
           for (h, m), c in zip(base, (24010.0, huddle_close, 24012.0))]
    sig_h, sig_m = divmod(13 * 60 + 45 + shift, 60)
    cs.append(candle(sig_h, sig_m, 24012, 24035, 24010, 24030, 24001, 23951))
    return day_of(cs, prev_close=prev_close)


sig = A.ema_signal(ema_day(), EMA)
check("PM-EMA: huddle of 3 at the 21 EMA over the 55, the 13:45 candle closes over it -> long on its close (13:49)",
      (sig.side, hhmm(sig.at), sig.spot, sig.line) if sig else None, ("LONG", "13:49", 24030, ("ema55",)))
check("... the same pattern finishing on the 13:40 candle (before the window): nothing",
      A.ema_signal(ema_day(shift=-5), EMA), None)
check("... on the 14:20 candle (closes 14:25, after the window): nothing", A.ema_signal(ema_day(shift=35), EMA), None)
check("... a huddle close 0.17% off the 21 EMA breaks the huddle (0.10%); at 0.15% it holds",
      (A.ema_signal(ema_day(huddle_close=24040.0), EMA), bool(A.ema_signal(ema_day(huddle_close=24035.0),
                                                                           dict(EMA, hugPct=0.15)))), (None, True))
check("... day filter: NIFTY at 13:45 under the previous close refuses the long; without the filter it is taken",
      (A.ema_signal(ema_day(prev_close=24100.0), EMA), bool(A.ema_signal(ema_day(prev_close=24100.0),
                                                                         dict(EMA, dayFilter=False)))), (None, True))

FIB = {"rule": "fib", "retraceMin": 0.382, "pivotConfluence": False, "minMovePct": 0.3, "dayFilter": True,
       "exitIst": "15:15"}


def fib_day(low_close=24115.0, turn_close=24130.0, pivots=None, kill=None):
    """Low 24000 at 10:00, high 24200 at 12:30: 38.2% = 24123.6, 50% = 24100, 61.8% = 24076.4, 78.6% = 24042.8."""
    cs = [candle(9, 15, 24010, 24020, 24005, 24010), candle(10, 0, 24010, 24012, 24000, 24005),
          candle(12, 30, 24150, 24200, 24150, 24190), candle(13, 0, 24190, 24190, 24150, 24160)]
    if kill:
        cs.append(candle(13, 20, 24160, 24160, kill - 5, kill))
    cs += [candle(13, 40, 24140, 24128, low_close - 5, low_close),
           candle(13, 45, low_close, turn_close + 2, low_close - 2, turn_close)]
    return day_of(cs, at1345=low_close, pivots=pivots)


sig = A.fib_signal(fib_day(), FIB)
check("PM-FIB: up move (low first); the 13:40 candle reaches the 38.2% (24123.6); the 13:45 candle closes over its "
      "high -> long at 13:49, line the 78.6% level",
      (sig.side, hhmm(sig.at), round(sig.line[1], 1)) if sig else None, ("LONG", "13:49", 24042.8))
check("... reach 50% asked (24100), the pullback went to 24110 only: nothing",
      A.fib_signal(fib_day(), dict(FIB, retraceMin=0.5)), None)
check("... a close under the 78.6% level before the turn kills the day", A.fib_signal(fib_day(kill=24040.0), FIB), None)
check("... the turn must still be under the day's high", A.fib_signal(fib_day(turn_close=24205.0), FIB), None)
check("... pivot bonus on: a pivot inside 38.2-61.8% (P 24090) lets it through, none there (P 23900) stops it",
      (bool(A.fib_signal(fib_day(pivots={"P": 24090.0, "R1": 24400.0}), dict(FIB, pivotConfluence=True))),
       A.fib_signal(fib_day(pivots={"P": 23900.0}), dict(FIB, pivotConfluence=True))), (True, None))
check("... the move must be at least 0.3% of NIFTY: 0.9% asked, 200 points is 0.83%: nothing",
      A.fib_signal(fib_day(), dict(FIB, minMovePct=0.9)), None)

ST = {"rule": "st", "stPeriod": 10, "stMultiplier": 3, "stEntry": "flip", "dayFilter": True, "exitIst": "15:15"}
flip = day_of([candle(9, 15, 0, 0, 0, 0), candle(13, 45, 24000, 24010, 23990, 24000, st=(24050.0, -1)),
               candle(13, 50, 24000, 24070, 24000, 24060, st=(23990.0, 1))])
sig = A.st_signal(flip, ST)
check("PM-ST flip: the 13:50 candle turns it up -> long at 13:54, line the Supertrend",
      (sig.side, hhmm(sig.at), sig.line) if sig else None, ("LONG", "13:54", ("st", (10, 3))))
check("... the pullback version does not take a flip", A.st_signal(flip, dict(ST, stEntry="pullback")), None)
pull = day_of([candle(9, 15, 0, 0, 0, 0), candle(13, 45, 24020, 24030, 24010, 24020, st=(23990.0, 1)),
               candle(13, 50, 24000, 24015, 23998, 24010, st=(23995.0, 1))])
sig = A.st_signal(pull, dict(ST, stEntry="pullback"))
check("PM-ST pullback: still up, the low comes within 0.5 ATR of the line (23998 <= 23990 + 10), a green close "
      "over it -> long at 13:54", (sig.side, hhmm(sig.at)) if sig else None, ("LONG", "13:54"))
check("... a down day (filter) refuses it", A.st_signal(day_of(pull.candles, prev_close=24100.0),
                                                        dict(ST, stEntry="pullback")), None)


# ---------------- one trade ----------------

def trade(moves, line=("static", 23000.0), side="LONG", exit_ist="15:15", drop=()):
    """Entry at 14:00 with NIFTY at 24100 (the 24100 strike, premium 100); `moves` {(h, m): NIFTY}."""
    closes = {t: v for t, v in path([(9, 15, 24100), (15, 29, 24100)]).items()}
    t = at(14, 1)
    level = 24100.0
    while t <= at(15, 29):
        level = moves.get((t.hour, t.minute), level)
        closes[t] = level
        t += dt.timedelta(minutes=1)
    d = a_day(closes)
    options = options_of(d.bars)
    for minute in drop:                       # minutes with no option print
        for side_name in ("CE", "PE"):
            for bars in options[side_name][0].values():
                bars.pop(at(*minute), None)
    sig = A.Signal("test", side, at(14, 0), 24100.0, line)
    position, why = A.open_trade(sig, d, options, "PM-TEST", "test", 1, S.PM_RISK)
    return A.run_trade(position, sig, d, options, exit_ist, S.PM_RISK), sig, d


p, sig, d = trade({})
check("the trade: the 24100 call at 100, 1 lot of 65; stop 15.35 under (Rs 1,000 a lot, floored to 0.05); "
      "ladder unit Rs 600 / 65; first target +Rs 1,200",
      (p.option_type, p.strike, p.entry, p.qty, p.risk_per_unit, round(p.context["pmStop"]["stop"], 2),
       round(p.ladder_unit * 65, 6), round(p.context["pmStop"]["target"] - 100, 4)),
      ("CE", 24100.0, 100.0, 65, 15.35, 84.65, 600.0, 18.4615))
check("... nothing happens: out at 15:15 on the 15:14 price", (p.exit_reason, hhmm(p.exit_at), p.exit_price),
      ("time-exit", "15:14", 100.0))
p, _, _ = trade({}, exit_ist="15:00")
check("... out at 15:00: on the 14:59 price", (p.exit_reason, hhmm(p.exit_at)), ("time-exit", "14:59"))
p, _, _ = trade({(14, 3): 24085}, line=("static", 24090.0))
check("the line: a 1-minute NIFTY close under it (24085 < 24090) closes at that minute's option close (92.5)",
      (p.exit_reason, hhmm(p.exit_at), p.exit_price), ("line-stop", "14:03", 92.5))
p, _, _ = trade({(14, 3): 24085}, line=("static", 24090.0), drop=[(14, 3)])
check("... on a minute with no option print: at the next print's open", (p.exit_reason, hhmm(p.exit_at)),
      ("line-stop", "14:04"))
p, _, _ = trade({(14, 3): 24060})
check("the Rs 1,000 cap: NIFTY -40 takes the call to 80; the minute opened at 100 and traded down through 84.65 "
      "-> out at 84.65", (p.exit_reason, hhmm(p.exit_at), round(p.exit_price, 2), round(p.profit)),
      ("stop", "14:03", 84.65, -998))
p, _, _ = trade({(14, 1): 24128, (14, 2): 24140, (14, 3): 24110})
check("the ladder: +14 (Rs 910) moves the stop to cost, +20 (Rs 1,300) locks +Rs 600 (109.23); the fall to 105 "
      "is out at 109.23", (p.exit_reason, hhmm(p.exit_at), round(p.exit_price, 2), round(p.profit), p.step),
      ("trail-stop", "14:03", 109.23, 600, 2))
p, _, _ = trade({(14, 3): 24115}, side="SHORT", line=("static", 24110.0))
check("a short buys the put; a close over the line (24115 > 24110) closes it",
      (p.option_type, p.exit_reason, hhmm(p.exit_at), p.exit_price), ("PE", "line-stop", "14:03", 92.5))
pts = A.run_points(A.Signal("test", "LONG", at(14, 0), 24100.0, ("static", 24090.0)),
                   trade({(14, 3): 24085})[2], "15:15")
check("the points check: the same trade in NIFTY points, no option (-15, the line)", pts, (-15.0, "line-stop"))
mv = trade({(14, 30): 24200})[2]
check("... a move the trade's way held to 15:15: +100", A.run_points(A.Signal("t", "LONG", at(14, 0), 24100.0,
                                                                              ("static", 24000.0)), mv, "15:15"),
      (100.0, "time-exit"))
check("... a moving line reads the value known before the minute (the candle closing at t moves it from t + 1)",
      A.line_track(A.Day(DAY, [], [{"at": at(14, 4), "ema55": 10.0, "st": {}}, {"at": at(14, 9), "ema55": 20.0,
                                                                                 "st": {}}]), ("ema55",))(at(14, 9)),
      10.0)


# ---------------- the verdict and the grid ----------------

def seg(choose, check_, earlier=(0, 0)):
    return {"choose": {"trades": choose[0], "netAfterCharges": choose[1]},
            "check": {"trades": check_[0], "netAfterCharges": check_[1]},
            "earlier": {"trades": earlier[0], "netAfterCharges": earlier[1]}}


check("verdict: 40 trades +8k chosen on, 12 trades +1k checked, no older years -> passes",
      A.verdict(seg((40, 8000), (12, 1000))), {"passes": True, "why": []})
check("... loses in the check months -> out", A.verdict(seg((40, 8000), (12, -10)))["why"], ["loses in the check months"])
check("... too few to read either way -> out",
      A.verdict(seg((19, 8000), (7, 1000)))["why"],
      ["under 20 trades in the months it is chosen on", "under 8 trades in the check months"])
check("... loses in older years with 20+ trades there -> out; 19 there are too few to count",
      (A.verdict(seg((40, 8000), (12, 1000), (20, -1)))["passes"],
       A.verdict(seg((40, 8000), (12, 1000), (19, -1)))["passes"]), (False, True))
g = A.grid()
check("the grid: 36 EMA + 32 FIB + 48 ST = 116, every key different",
      (len(g), sum(1 for x in g if x["rule"] == "ema"), sum(1 for x in g if x["rule"] == "fib"),
       sum(1 for x in g if x["rule"] == "st"), len({A.combo_key(x) for x in g})), (116, 36, 32, 48, 116))
check("... each with and without the day filter, out at 15:00 and 15:15",
      sorted({(x["dayFilter"], x["exitIst"]) for x in g}),
      [(False, "15:00"), (False, "15:15"), (True, "15:00"), (True, "15:15")])


# ---------------- the whole study over a stand-in archive ----------------

D1 = dt.date(2026, 8, 27)        # choose months
D2 = dt.date(2026, 9, 10)        # check months
D3 = dt.date(2025, 6, 5)         # earlier, no option minutes


def fib_path(day):
    """A day like fib_day: low first, high 24200 at 12:30, pullback to 24110 by 13:40, then up to 24250."""
    return path([(9, 15, 24010), (10, 0, 24000), (12, 30, 24200), (13, 40, 24110), (13, 44, 24110),
                 (14, 40, 24250), (15, 29, 24250)], day)


class Source:
    def __init__(self):
        flat = lambda d: path([(9, 15, 23950), (15, 29, 23950)], d)
        self.days = {}
        base = [D3 - dt.timedelta(days=i) for i in range(8, 0, -1)] + [D3]
        # D2's own previous day is flat, so D2 is an up day like the others (after a fib day's 24250 close, the
        # flat day at 23950 is a down day)
        base += [D1 - dt.timedelta(days=i) for i in range(8, 0, -1)] + [D1, D2 - dt.timedelta(days=1), D2]
        for day in base:
            self.days[day] = spot_bars(fib_path(day) if day in (D1, D2, D3) else flat(day), day)
        self.options_read = []

    def trading_days(self, start, end):
        return [d for d in sorted(self.days) if start <= d <= end]

    def bars(self, day):
        return self.days.get(day, [])

    def official_close(self, day):
        return None

    def expiry(self, day):
        return None if day.year == 2025 else day + dt.timedelta(days=5)

    def lot(self, day, expiry):
        return 65

    def options(self, day, expiry):
        self.options_read.append(day)
        return options_of(self.days[day])

    def pause(self, log):
        pass


src = Source()
doc = A.run_study(src, D3, D2, dt.date(2026, 1, 1), dt.date(2026, 9, 1), spread_ticks=1)
fib_row = next(r for r in doc["grid"] if r["key"] == A.combo_key(dict(FIB, exitIst="15:15")))
check("the study: sessions, option sessions and where they start, the day without options counted",
      (doc["sessions"], doc["optionSessions"], doc["optionsFrom"],
       doc["skipped"].get("days with no NIFTY option minutes (points only)")),
      (12, 11, (D1 - dt.timedelta(days=8)).isoformat(), 1))
check("... the Fibonacci pullback day traded in the choose and the check months (1 each), points on all three days",
      (fib_row["segments"]["choose"]["trades"], fib_row["segments"]["check"]["trades"],
       fib_row["segments"]["earlier"]["trades"], fib_row["points"]["all"]["signals"]), (1, 1, 0, 3))
top = doc["best"]["PM-FIB"]["topByChoose"][0]
check("... the best Fibonacci combination's trades kept for reading: the call, taken at 13:49 on both option days",
      [(t["day"], t["side"], t["entryAt"]) for t in top["trades"]],
      [(D1.isoformat(), "LONG", "13:49"), (D2.isoformat(), "LONG", "13:49")])
check("... a 1-tick spread paid on each (entry raised by 0.05)", fib_row["all"]["trades"], 2)
check("... the grid holds every combination and a verdict for each", (len(doc["grid"]), all("passes" in r["verdict"]
                                                                                            for r in doc["grid"])),
      (116, True))
b = doc["baseline"]["all"]
check("the baseline: 12 days; the three fib days +140 13:45->15:15 the day's way, the flat days 0 (two of them "
      "down days after a fib day, not the day's way)",
      (b["days"], b["medianAbsMove1515"], b["sameWayAsDay1515"]), (12, 0.0, 0.6))
rows = [r for r in doc["baselineRows"] if r["day"] in (D1.isoformat(), D2.isoformat(), D3.isoformat())]
check("... the fib days' own rows: +140 to 15:15, the day up 160 at 13:45",
      [(r["move1515"], r["dayMove"]) for r in rows], [(140.0, 160.0)] * 3)
check("... the yardstick (the day's way at 13:45, no stop) traded every option day with a direction: the fib "
      "days and the flat day after each",
      (doc["baseline"]["naive"]["15:15"]["choose"]["trades"], doc["baseline"]["naive"]["15:15"]["check"]["trades"]),
      (2, 2))
check("... options read only on days with option minutes", sorted(set(src.options_read)) == sorted(
    d for d in src.trading_days(D3, D2) if d.year == 2026), True)
check("... a report to print", doc["report"].startswith("NIFTY afternoon study"), True)

# ---------------- the Backtest page's run ----------------

positions, notes, ledger, sessions = A.run_range(None, [S.PMS[1]], {"nifty-pm-fib": {"PM-FIB"}}, D1, D2,
                                                 capital=70000, source=Source())
check("PM-FIB on the Backtest page: the two option days traded, the call at 13:49, out by 15:15",
      [(p.trading_date, p.setup, p.option_type, hhmm(p.entry_at)) for p in positions],
      [(D1.isoformat(), "PM-FIB", "CE", "13:49"), (D2.isoformat(), "PM-FIB", "CE", "13:49")])
check("... the ledger booked both", (ledger is not None, notes["signals"], dict(notes["bySetup"])),
      (True, 2, {"PM-FIB": 2}))
# Saved the way every trade is (results.trade_document reads the desk's level fields straight): the line stands in
# for the level. results.py needs pymongo, which the VPS has; without it, the fields it reads are checked.
ctx = positions[0].context
check("... the line as the level (the 78.6%, support for a long) and the rule's own details, for the trade's record",
      (ctx["pivot"], ctx["levelKind"], round(ctx["pivotValue"], 1), ctx["rule"], ctx["pmStop"]["capRupees"],
       ctx["expiryDay"], all(k in ctx for k in ("levelStrike", "skew", "gapPct", "emaAtEntry", "retracement",
                                                "spotAtEntry"))),
      ("fixed line", "support", 24042.8, "fib", 1000, False, True))
try:
    from backtest import results
except ImportError:
    results = None
if results is not None:
    saved = results.trade_document(positions[0], "run1")
    check("... and results.trade_document writes it, with trigger.pm",
          (saved["trigger"]["level"]["pivot"], saved["trigger"]["pm"]["rule"], saved["trigger"]["pm"]["stop"]["capRupees"]),
          ("fixed line", "fib", 1000))

# ---------------- the registry ----------------

check("three setups, one book, long or short, NIFTY, their own engine",
      [(s["setups"][0], s["id"], s["book"], s["sides"][s["setups"][0]], s["params"]["engine"],
        s["params"]["instrument"]) for s in S.PMS],
      [("PM-EMA", "nifty-pm-ema", "pm-afternoon", "BOTH", "afternoon", "NIFTY"),
       ("PM-FIB", "nifty-pm-fib", "pm-afternoon", "BOTH", "afternoon", "NIFTY"),
       ("PM-ST", "nifty-pm-st", "pm-afternoon", "BOTH", "afternoon", "NIFTY")])
check("... the call or the put", [S.SETUPS[s]["option"] for s in ("PM-EMA", "PM-FIB", "PM-ST")], ["CE/PE"] * 3)
check("... the three may run together, never with another set",
      (S.selection(["PM-EMA", "PM-FIB", "PM-ST"])[0], refused(lambda: S.selection(["PM-EMA", "A"])),
       refused(lambda: S.selection(["PM-ST", "B-NBATR"]))),
      (["nifty-pm-ema", "nifty-pm-fib", "nifty-pm-st"], True, True))
check("... no 'entries until' (their own window), no daily loss limit, no top stocks, not one session",
      (runner.entry_until_for(["PM-EMA"], None), refused(lambda: runner.entry_until_for(["PM-EMA"], "15:00")),
       refused(lambda: runner.run_range(None, ["PM-EMA"], D1, D1, {}, day_loss_limit=2500)),
       refused(lambda: runner.run_range(None, ["PM-EMA"], D1, D1, {}, top_stocks=15)),
       refused(lambda: runner.replay_session(None, D1, [S.PMS[0]], {}))),
      (None, True, True, True, True))
check("... v1 carries the grid's middle settings",
      [{k: v for k, v in s["params"].items() if k not in ("engine", "instrument", "rule")} for s in S.PMS],
      [{"dayFilter": True, "exitIst": "15:15", "huddleBars": 3, "hugPct": 0.10},
       {"dayFilter": True, "exitIst": "15:15", "retraceMin": 0.382, "pivotConfluence": False, "minMovePct": 0.3},
       {"dayFilter": True, "exitIst": "15:15", "stPeriod": 10, "stMultiplier": 3, "stEntry": "flip"}])
check("... every v1 setting is one the grid tries",
      all(any(all(g_[k] == v for k, v in s["params"].items() if k in g_) for g_ in A.grid()) for s in S.PMS), True)

ts = (Path(__file__).resolve().parents[3] / "src" / "lib" / "backtest" / "setups.ts").read_text(encoding="utf-8")
block = ts[ts.index("NIFTY's afternoon window (2027-01-01"):]
check("setups.ts lists the same three: id, strategy, name; version 1, book pm-afternoon, NIFTY, CE/PE",
      (all(f'["{s["setups"][0]}", "{s["id"]}", "{s["name"]}"' in block for s in S.PMS),
       'version: 1' in block, 'book: "pm-afternoon"' in block, 'instrument: "NIFTY"' in block,
       'option: "CE/PE"' in block, 'side: "BOTH"' in block), (True,) * 6)
day_limit = (Path(__file__).resolve().parents[3] / "src" / "lib" / "backtest" / "dayLimit.ts").read_text(encoding="utf-8")
check("... dayLimit.ts counts the pm- book as a replay of its own", '"pm-"' in day_limit, True)

print(f"{passed} passed, {len(failed)} failed")
for f in failed:
    print("  FAIL  " + f)
sys.exit(1 if failed else 0)
